from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

from .agent import Proposal, Proposer
from .project import (
    Change,
    LoopError,
    config_allows,
    content_at,
    git,
    materialize,
    read_json,
    snapshot,
    tracked,
    write_json,
)
from .sandbox import ProbeResult, run_probe


class Check(TypedDict):
    id: str
    argv: list[str]
    stdin: str
    stdout: str
    on: list[str]
    edit_paths: NotRequired[list[str]]


class Settings(TypedDict):
    goal: str
    allow: list[str]
    checks: list[Check]
    model: str | None
    max_pending: int
    max_calls_per_day: int
    agent_timeout: int
    check_timeout: int


class Event(TypedDict):
    id: str
    kind: str
    message: str
    created: str


RoundStatus = Literal["pending", "reviewed", "rejected", "blocked"]


class Round(TypedDict):
    number: int
    check: str
    event: str
    summary: str
    before: str
    verified_checks: list[str]
    changes: list[Change]
    status: RoundStatus


class State(TypedDict):
    version: int
    repo: str
    base: str
    tracked: list[str]
    settings: Settings
    rounds: list[Round]
    pending_write: list[Change]
    processed: list[str]
    failures: dict[str, int]
    failure_notes: dict[str, str]
    budget_day: str
    calls_today: int
    feedback: list[str]
    activity: str


def now() -> str:
    return datetime.now(UTC).isoformat()


def token(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", value):
        raise LoopError(f"Invalid identifier: {value!r}")
    return value


def load_settings(path: Path) -> Settings:
    raw = read_json(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("goal"), str):
        raise LoopError("Configuration must contain a text goal.")
    allow = raw.get("allow")
    if (
        not isinstance(allow, list)
        or not allow
        or not all(isinstance(item, str) and item for item in allow)
    ):
        raise LoopError("Configure at least one allowed source path in 'allow'.")
    checks: list[Check] = []
    if not isinstance(raw.get("checks"), list) or not raw["checks"]:
        raise LoopError("Configure at least one independent check in 'checks'.")
    for item in raw["checks"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise LoopError("Each check needs a unique id.")
        name = token(item["id"])
        if name in {check["id"] for check in checks}:
            raise LoopError(f"Duplicate check id: {name}")
        argv, stdout = item.get("argv"), item.get("stdout")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(arg, str) and arg for arg in argv)
            or not isinstance(stdout, str)
        ):
            raise LoopError(f"Check {name} needs a nonempty argv and an expected stdout string.")
        on, stdin = item.get("on", ["*"]), item.get("stdin", "")
        if not isinstance(on, list) or not on or not all(isinstance(x, str) for x in on):
            raise LoopError(f"Check {name} needs at least one signal kind.")
        if not isinstance(stdin, str):
            raise LoopError(f"Check {name} needs text stdin.")
        check: Check = {"id": name, "argv": argv, "stdin": stdin, "stdout": stdout, "on": on}
        if "edit_paths" in item:
            paths = item["edit_paths"]
            if (
                not isinstance(paths, list)
                or not paths
                or not all(isinstance(path, str) and path for path in paths)
            ):
                raise LoopError(f"Check {name} needs a nonempty list of edit_paths.")
            check["edit_paths"] = paths
        checks.append(check)
    model = raw.get("model")
    if model is not None and not isinstance(model, str):
        raise LoopError("The configured model must be a string.")

    def bound(key: str, default: int, maximum: int) -> int:
        value = raw.get(key, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise LoopError(f"{key} must be an integer between 1 and {maximum}.")
        return value

    return {
        "goal": raw["goal"],
        "allow": allow,
        "checks": checks,
        "model": model,
        "max_pending": bound("max_pending", 3, 20),
        "max_calls_per_day": bound("max_calls_per_day", 12, 100),
        "agent_timeout": bound("agent_timeout", 120, 900),
        "check_timeout": bound("check_timeout", 30, 300),
    }


class Engine:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        self.worktree = self.directory / "worktree"
        self.state_path = self.directory / "state.json"
        self.inbox = self.directory / "signals"

    def initialize(self, repo: Path, config: Path, revision: str) -> None:
        settings = load_settings(config.resolve())
        root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel").strip()).resolve()
        if self.directory == root or root in self.directory.parents:
            raise LoopError("Put the trial directory outside the original project.")
        base = git(
            root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
        ).strip()
        names = tracked(root, base)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.inbox.mkdir(mode=0o700)
        try:
            git(root, "worktree", "add", "--detach", str(self.worktree), base)
        except LoopError:
            self.inbox.rmdir()
            self.directory.rmdir()
            raise
        state: State = {
            "version": 1,
            "repo": str(root),
            "base": base,
            "tracked": names,
            "settings": settings,
            "rounds": [],
            "pending_write": [],
            "processed": [],
            "failures": {},
            "failure_notes": {},
            "budget_day": "",
            "calls_today": 0,
            "feedback": [],
            "activity": "Ready; the initial signal is queued.",
        }
        self.save(state)
        self.signal("startup", "startup", "Check the project from its initial version.")

    def load(self) -> State:
        if not self.state_path.is_file():
            raise LoopError(f"Trial has not been initialized: {self.directory}")
        state = cast(State, read_json(self.state_path))
        if state["version"] != 1:
            raise LoopError("Unsupported trial format.")
        return state

    def save(self, state: State) -> None:
        write_json(self.state_path, state)

    @contextmanager
    def controller(self, role: str = "controller") -> Iterator[None]:
        self.load()
        with (self.directory / f"{role}.lock").open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise BusyError(f"Another {role} owns the trial lock.") from error
            yield

    def running(self) -> bool:
        try:
            with self.controller("watcher"):
                return False
        except BusyError:
            return True

    def signal(self, event_id: str, kind: str, message: str) -> bool:
        self.load()
        event: Event = {
            "id": token(event_id),
            "kind": token(kind),
            "message": message[:2000],
            "created": now(),
        }
        destination = self.inbox / f"{event_id}.json"
        with tempfile.TemporaryDirectory(prefix=".signal-", dir=self.inbox) as temporary:
            source = Path(temporary) / "event.json"
            write_json(source, event)
            try:
                os.link(source, destination)
            except FileExistsError:
                return False
        return True

    def status(self) -> dict[str, object]:
        state = self.load()
        return {
            "worktree": str(self.worktree),
            "base": state["base"],
            "activity": state["activity"],
            "background_running": self.running(),
            "budget_day_utc": state["budget_day"],
            "agent_calls_today": state["calls_today"],
            "budget_limit": state["settings"]["max_calls_per_day"],
            "pending_signals": len(self.events(state)),
            "latest_attempts": list(state["failure_notes"].values())[-8:],
            "rounds": [
                {key: value for key, value in row.items() if key != "changes"}
                for row in state["rounds"]
            ],
        }

    def events(self, state: State) -> list[Event]:
        processed = set(state["processed"])
        pending = [
            cast(Event, read_json(path))
            for path in self.inbox.glob("*.json")
            if path.stem not in processed
        ]
        return sorted(pending, key=lambda event: (event["created"], event["id"]))

    def recover(self, state: State) -> None:
        if state["pending_write"]:
            materialize(self.worktree, state["pending_write"])
            state["pending_write"] = []
            self.save(state)

    def ensure_baseline(self, state: State) -> None:
        if git(self.worktree, "rev-parse", "HEAD").strip() != state["base"]:
            raise LoopError(
                "Trial HEAD changed. Create a new trial to use another project version."
            )
        expected = effective_changes(state["rounds"])
        actual = {
            item
            for item in git(self.worktree, "diff", "--name-only", "-z", "HEAD").split("\0")
            if item
        }
        actual.update(
            item for item in git(self.worktree, "ls-files", "-z", "--others").split("\0") if item
        )
        if actual != set(expected) or any(
            content_at(self.worktree, name) != change["after"] for name, change in expected.items()
        ):
            raise LoopError(
                "The trial worktree contains manual changes. Preserve them before resuming."
            )

    def step(self, propose: Proposer) -> bool:
        state = self.load()
        self.recover(state)
        queue = self.events(state)
        if not queue:
            self.activity(state, "Waiting for a new signal.")
            return False
        settings = state["settings"]
        if sum(row["status"] == "pending" for row in state["rounds"]) >= settings["max_pending"]:
            self.activity(state, "Waiting for review; the local review queue is full.")
            return False
        day = now()[:10]
        if state["budget_day"] != day:
            state["budget_day"], state["calls_today"] = day, 0
        if state["calls_today"] >= settings["max_calls_per_day"]:
            self.activity(state, "Waiting for the daily Codex call budget to reset.")
            return False
        self.ensure_baseline(state)
        event = queue[0]
        rejected = {row["check"] for row in state["rounds"] if row["status"] == "rejected"}
        candidates = [
            item
            for item in settings["checks"]
            if item["id"] not in rejected and applies_to(item, event["kind"])
        ]
        names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
        with snapshot(self.worktree, names) as baseline:
            for check in candidates:
                before = self.check(baseline, check, settings)
                if passed(before, check):
                    continue
                sources = self.sources(baseline, names, settings, check)
                source_version = hashlib.sha256(
                    json.dumps(sources, sort_keys=True).encode()
                ).hexdigest()
                evidence = hashlib.sha256(observed(before).encode()).hexdigest()
                failure_key = f"{check['id']}:{source_version}:{evidence}"
                if state["failures"].get(failure_key, 0) >= 2:
                    continue
                repeated = self.check(baseline, check, settings)
                if before != repeated:
                    continue
                self.attempt(state, event, check, before, sources, baseline, failure_key, propose)
                return True
        state["processed"].append(event["id"])
        self.activity(state, "Signal checked; waiting for new evidence.")
        return bool(self.events(state))

    def activity(self, state: State, text: str) -> None:
        if state["activity"] == text and text == "Waiting for a new signal.":
            return
        state["activity"] = text
        self.save(state)

    @staticmethod
    def check(root: Path, check: Check, settings: Settings) -> ProbeResult:
        return run_probe(root, tuple(check["argv"]), check["stdin"], settings["check_timeout"])

    @staticmethod
    def guards(state: State) -> set[str]:
        return {row["check"] for row in state["rounds"] if row["status"] in {"pending", "reviewed"}}

    def passing_checks(self, root: Path, settings: Settings, candidates: set[str]) -> set[str]:
        return {
            check["id"]
            for check in settings["checks"]
            if check["id"] in candidates and passed(self.check(root, check, settings), check)
        }

    @staticmethod
    def sources(root: Path, names: set[str], settings: Settings, check: Check) -> dict[str, str]:
        sources: dict[str, str] = {}
        total = 0
        for name in sorted(names):
            if not editable(name, settings, check):
                continue
            value = content_at(root, name)
            if value is None:
                continue
            total += len(value.encode())
            if total > 125_000:
                raise LoopError("Proposal context is too large. Narrow the allowed source paths.")
            sources[name] = value
        return sources

    def attempt(
        self,
        state: State,
        event: Event,
        check: Check,
        before: ProbeResult,
        sources: dict[str, str],
        baseline: Path,
        failure_key: str,
        propose: Proposer,
    ) -> None:
        settings = state["settings"]
        protected = self.guards(state)
        applicable = {item["id"] for item in settings["checks"] if applies_to(item, event["kind"])}
        protected.update(
            self.passing_checks(baseline, settings, applicable - protected - {check["id"]})
        )
        state["calls_today"] += 1
        self.activity(state, f"Trying {check['id']} for signal {event['id']}.")
        try:
            proposal = propose(
                {
                    "goal": settings["goal"],
                    "signal": event,
                    "failed_check": check,
                    "observed": observed(before),
                    "protected_checks": sorted(protected),
                    "allowed_paths": check.get("edit_paths", settings["allow"]),
                    "project_edit_limit": settings["allow"],
                    "sources": sources,
                    "attempts_at_this_version": state["failures"].get(failure_key, 0),
                    "previous_failure": state["failure_notes"].get(failure_key),
                    "user_feedback": state["feedback"][-10:],
                },
                settings["agent_timeout"],
            )
            changes = proposal_changes(baseline, proposal, settings, check)
        except (LoopError, OSError, ValueError) as error:
            self.fail(state, failure_key, str(error))
            return
        materialize(baseline, changes)
        active = protected | {check["id"]}
        for required in settings["checks"]:
            if required["id"] in active:
                result = self.check(baseline, required, settings)
                if not passed(result, required):
                    self.fail(
                        state,
                        failure_key,
                        f"Independent check failed: {required['id']}.\n{observed(result)}",
                    )
                    return
        self.ensure_baseline(state)
        row: Round = {
            "number": len(state["rounds"]) + 1,
            "check": check["id"],
            "event": event["id"],
            "summary": proposal["summary"][:1000],
            "before": observed(before),
            "verified_checks": sorted(active),
            "changes": changes,
            "status": "pending",
        }
        state["rounds"].append(row)
        state["pending_write"] = changes
        self.activity(
            state, f"Round {row['number']} passed; changes are available in the trial worktree."
        )
        self.recover(state)

    def fail(self, state: State, key: str, reason: str) -> None:
        count = state["failures"].get(key, 0) + 1
        state["failures"][key] = count
        suffix = " This candidate is cooling down." if count >= 2 else ""
        message = f"{key.split(':', 1)[0]} failed: {reason[:1200]}{suffix}"
        state["failure_notes"][key] = message
        self.activity(state, message)

    def review(self, number: int, reject_reason: str | None) -> None:
        with self.controller():
            state = self.load()
            self.recover(state)
            self.ensure_baseline(state)
            rows = state["rounds"]
            if not 1 <= number <= len(rows) or rows[number - 1]["status"] != "pending":
                raise LoopError("Choose a pending round.")
            if reject_reason is None:
                rows[number - 1]["status"] = "reviewed"
                self.activity(state, f"Round {number} marked reviewed in the local worktree.")
                return
            previous = effective_changes(rows)
            rows[number - 1]["status"] = "rejected"
            state["feedback"].append(reject_reason[:1000])
            settings = state["settings"]
            names = set(state["tracked"]) | set(previous)
            with snapshot(self.worktree, names) as replay:
                materialize(
                    replay,
                    [
                        {"path": path, "before": item["after"], "after": item["before"]}
                        for path, item in previous.items()
                    ],
                )
                active: set[str] = set()
                for row in rows:
                    if row["status"] not in {"pending", "reviewed"}:
                        continue
                    changes = row["changes"]
                    if any(content_at(replay, item["path"]) != item["before"] for item in changes):
                        row["status"] = "blocked"
                        continue
                    required = active | {row["check"]}
                    event_file = self.inbox / f"{token(row['event'])}.json"
                    event_kind = (
                        cast(Event, read_json(event_file))["kind"] if event_file.is_file() else None
                    )
                    # Older rounds recorded only repair checks. The original signal recovers
                    # the applicable checks without changing the saved trial format.
                    candidates = set(row["verified_checks"]) | {
                        item["id"] for item in settings["checks"] if applies_to(item, event_kind)
                    }
                    required.update(self.passing_checks(replay, settings, candidates - required))
                    materialize(replay, changes)
                    if not all(
                        passed(self.check(replay, item, settings), item)
                        for item in settings["checks"]
                        if item["id"] in required
                    ):
                        materialize(
                            replay,
                            [
                                {
                                    "path": item["path"],
                                    "before": item["after"],
                                    "after": item["before"],
                                }
                                for item in changes
                            ],
                        )
                        row["status"] = "blocked"
                        continue
                    row["verified_checks"] = sorted(required)
                    active.add(row["check"])
                updated = effective_changes(rows)
                state["pending_write"] = [
                    {
                        "path": path,
                        "before": content_at(self.worktree, path),
                        "after": content_at(replay, path),
                    }
                    for path in sorted(previous.keys() | updated.keys())
                ]
            self.activity(
                state, f"Round {number} rejected. Independent rounds replayed and verified."
            )
            self.recover(state)


def applies_to(check: Check, kind: str | None) -> bool:
    return "*" in check["on"] or kind in check["on"]


def check_source(name: str, settings: Settings) -> bool:
    return any(
        name.casefold() in {arg.removeprefix("./").casefold() for arg in check["argv"]}
        for check in settings["checks"]
    )


def observed(result: ProbeResult) -> str:
    return (
        f"exit {result.returncode}\nstdout: {result.stdout[:3500]}\nstderr: {result.stderr[:3500]}"
    )


def passed(result: ProbeResult, check: Check) -> bool:
    return result.returncode == 0 and result.stdout == check["stdout"]


def editable(name: str, settings: Settings, check: Check) -> bool:
    scope = check.get("edit_paths")
    return (
        config_allows(name, settings["allow"])
        and not check_source(name, settings)
        and (scope is None or config_allows(name, scope))
    )


def proposal_changes(
    root: Path,
    proposal: Proposal,
    settings: Settings,
    check: Check,
) -> list[Change]:
    changes: list[Change] = []
    for name, value in proposal["files"].items():
        if not editable(name, settings, check):
            raise LoopError(f"Proposal touched a protected or unapproved path: {name}")
        if not isinstance(value, str) or len(value.encode()) > 128_000:
            raise LoopError(f"Proposal must contain small UTF-8 source files: {name}")
        original = content_at(root, name)
        if original != value:
            changes.append({"path": name, "before": original, "after": value})
    if not changes or len(changes) > 10:
        raise LoopError("A proposal must change between one and ten allowed source files.")
    return changes


def effective_changes(rows: list[Round]) -> dict[str, Change]:
    combined: dict[str, Change] = {}
    for row in rows:
        if row["status"] not in {"pending", "reviewed"}:
            continue
        for item in row["changes"]:
            name = item["path"]
            original = combined[name]["before"] if name in combined else item["before"]
            combined[name] = {"path": name, "before": original, "after": item["after"]}
    return {name: item for name, item in combined.items() if item["before"] != item["after"]}


class BusyError(LoopError):
    pass
