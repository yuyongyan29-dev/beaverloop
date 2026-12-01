from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from .agent import Proposal, Proposer
from .cases import CASES, case_context
from .discovery import discover_config, project_map
from .frontend_context import frontend_context, validate_references
from .lessons import lessons_for
from .maintenance_feed import prior_decisions
from .native_checks import check_platform, platform_contract
from .preview import comparison, render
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
from .sandbox import ProbeResult, SandboxError, run_probe

FOCUS_EVIDENCE = {
    "frontend": "Use the actual user task and its rendered behavior. Reuse existing design choices and compare equivalent browser conditions.",
    "backend": "Follow an actual request or job through success, failure and recovery. Check results and side effects.",
    "database": "Use an isolated database and read back the real records. Check retry, legacy data and restoration when relevant.",
    "architecture": "Start with an observed problem in a real flow. Keep its behavior passing and measure the affected dependencies or change surface.",
}
ACTIVE_FOCI = ("repairs", *FOCUS_EVIDENCE)
TRIAL_FOCI = (*ACTIVE_FOCI, "structure")


class Check(TypedDict):
    id: str
    argv: list[str]
    stdin: str
    stdout: str
    on: list[str]
    edit_paths: NotRequired[list[str]]
    inconclusive_exit: NotRequired[int]
    platform: NotRequired[dict[str, Any]]
    related: NotRequired[list[str]]
    cases: NotRequired[list[str]]
    preview: NotRequired[list[str]]
    area: NotRequired[str]
    focus: NotRequired[str]


class Settings(TypedDict):
    goal: str
    allow: list[str]
    checks: list[Check]
    model: str | None
    host: NotRequired[str]
    max_pending: int
    max_calls_per_day: int
    agent_timeout: int
    check_timeout: int
    frontend_references: NotRequired[list[str]]


class Event(TypedDict):
    id: str
    kind: str
    message: str
    created: str
    checks: NotRequired[list[str]]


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
    preview_html: NotRequired[str]
    area: NotRequired[str]
    verification: NotRequired[dict[str, str]]
    contract_sha256: NotRequired[str]


class PendingVerification(TypedDict):
    row: Round
    failure_key: str
    protected: list[str]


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
    project_map: NotRequired[dict[str, object]]
    contract_sha256: NotRequired[str]
    guard_collisions: NotRequired[list[dict[str, str]]]
    pause_reason: NotRequired[str]
    inconclusive: NotRequired[dict[str, str]]
    inspection_only: NotRequired[str]
    deferred: NotRequired[dict[str, list[str]]]
    inherited_guards: NotRequired[list[str]]
    successor: NotRequired[str]
    predecessor: NotRequired[str]
    revision_notice: NotRequired[dict[str, str]]
    rejected_checks: NotRequired[list[str]]
    auto_discovery: NotRequired[bool]
    focus: NotRequired[str]
    structure_note: NotRequired[str]
    follow_head: NotRequired[bool]
    verifying: NotRequired[PendingVerification]


def now() -> str:
    return datetime.now(UTC).isoformat()


def token(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", value):
        raise LoopError(f"Invalid identifier: {value!r}")
    return value


def load_settings(path: Path) -> Settings:
    return validate_settings(read_json(path))


def validate_settings(raw: object) -> Settings:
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
        platform = platform_contract(item["platform"]) if "platform" in item else None
        if platform is not None:
            argv, stdout = ["beaverloop-platform", platform["kind"]], "PASS\n"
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
        if platform is not None:
            check["platform"] = platform
            check["inconclusive_exit"] = 77
        if "edit_paths" in item:
            paths = item["edit_paths"]
            if (
                not isinstance(paths, list)
                or not paths
                or not all(isinstance(path, str) and path for path in paths)
            ):
                raise LoopError(f"Check {name} needs a nonempty list of edit_paths.")
            check["edit_paths"] = paths
        if "inconclusive_exit" in item:
            if (
                type(item["inconclusive_exit"]) is not int
                or not 2 <= item["inconclusive_exit"] <= 255
            ):
                raise LoopError(f"Check {name} needs an inconclusive_exit between 2 and 255.")
            check["inconclusive_exit"] = item["inconclusive_exit"]
        if "preview" in item or "area" in item:
            preview, area = item.get("preview"), item.get("area")
            if (
                not isinstance(preview, list)
                or not preview
                or not all(isinstance(part, str) and part for part in preview)
                or not isinstance(area, str)
            ):
                raise LoopError(f"Check {name} needs a preview command and named review area.")
            check["preview"], check["area"] = preview, token(area)
        if "cases" in item:
            ids = item["cases"]
            if not isinstance(ids, list) or not all(
                isinstance(key, str) and key in CASES for key in ids
            ):
                raise LoopError(
                    f"Check {name} contains an unknown experience case. Choose from {', '.join(CASES)}."
                )
            check["cases"] = ids
        if "related" in item:
            siblings = item["related"]
            if not isinstance(siblings, list) or not all(
                isinstance(entry, str) for entry in siblings
            ):
                raise LoopError(f"Check {name} needs a list of related check IDs.")
            check["related"] = siblings
        _set_check_focus(check, item)
        checks.append(check)
    identifiers = {item["id"] for item in checks}
    for contract in checks:
        if set(contract.get("related", [])) - identifiers:
            raise LoopError(f"Unknown related check for {contract['id']}.")
    model = raw.get("model")
    if model is not None and not isinstance(model, str):
        raise LoopError("The configured model must be a string.")

    def bound(key: str, default: int, maximum: int) -> int:
        value = raw.get(key, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise LoopError(f"{key} must be an integer between 1 and {maximum}.")
        return value

    host = raw.get("host", "codex")
    if host not in ("codex", "pi"):
        raise LoopError("Choose codex or pi as the proposal host.")
    return {
        "host": host,
        "goal": raw["goal"],
        "allow": allow,
        "checks": checks,
        "model": model,
        "max_pending": bound("max_pending", 3, 20),
        "max_calls_per_day": bound("max_calls_per_day", 12, 100),
        "agent_timeout": bound("agent_timeout", 120, 900),
        "check_timeout": bound("check_timeout", 30, 300),
        "frontend_references": validate_references(raw.get("frontend_references", [])),
    }


def _set_check_focus(check: Check, raw: dict[str, Any]) -> None:
    if "focus" in raw:
        focus = raw["focus"]
        if not isinstance(focus, str) or focus not in FOCUS_EVIDENCE:
            raise LoopError(f"Check {check['id']} needs one of: {', '.join(FOCUS_EVIDENCE)}.")
        check["focus"] = focus


def _check_focus(check: Check) -> str | None:
    declared = check.get("focus")
    if declared is not None:
        return declared
    return "frontend" if check["id"].startswith("auto-html-") else None


def _investigation_context(state: State, check: Check, baseline: Path) -> dict[str, object]:
    priority = state.get("focus", "repairs")
    focus = _check_focus(check) or priority
    context: dict[str, object] = {
        "focus": priority,
        "check_focus": focus,
        "focus_evidence": FOCUS_EVIDENCE.get(focus, ""),
    }
    if focus == "frontend":
        context["frontend_design"] = frontend_context(
            baseline, state["settings"].get("frontend_references", [])
        )
    return context


class Engine:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        self.worktree = self.directory / "worktree"
        self.state_path = self.directory / "state.json"
        self.inbox = self.directory / "signals"

    def initialize(
        self,
        repo: Path,
        config: Path | None,
        revision: str,
        *,
        focus: str = "repairs",
        host: str | None = None,
    ) -> None:
        if focus not in TRIAL_FOCI or (config and focus == "structure"):
            raise LoopError(
                "Use structure focus with automatic checks, or a custom checks configuration."
            )
        root = Path(git(repo.resolve(), "rev-parse", "--show-toplevel").strip()).resolve()
        if self.directory == root or root in self.directory.parents:
            raise LoopError("Put the trial directory outside the original project.")
        base = git(
            root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
        ).strip()
        inspection_only = ""
        if config:
            settings = load_settings(config.resolve())
        else:
            try:
                settings = validate_settings(discover_config(root, base))
            except LoopError as error:
                inspection_only = str(error)
                settings = {
                    "goal": "Inspect the project without edits.",
                    "allow": [],
                    "checks": [],
                    "model": None,
                    "max_pending": 3,
                    "max_calls_per_day": 12,
                    "agent_timeout": 120,
                    "check_timeout": 30,
                }
        if host is not None:
            if host not in {"codex", "pi"}:
                raise LoopError("Choose codex or pi as the proposal host.")
            settings["host"] = host
        elif not config and not shutil.which("codex") and shutil.which("pi"):
            settings["host"] = "pi"
        names = tracked(root, base)
        mapping = project_map(root, base)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.inbox.mkdir(mode=0o700)
        try:
            git(root, "worktree", "add", "--detach", str(self.worktree), base)
        except LoopError:
            self.inbox.rmdir()
            self.directory.rmdir()
            raise
        structure_note = ""
        if focus == "structure" and not inspection_only:
            from .structure import select_structure

            try:
                with snapshot(self.worktree, set(names)) as baseline:
                    contract, structure_note = select_structure(baseline, settings["checks"])
                if contract:
                    settings = validate_settings(
                        {
                            **settings,
                            "goal": "Preserve observable behavior and reduce verified Python decision complexity by extracting focused private helpers.",
                            "checks": [*settings["checks"], contract],
                        }
                    )
            except (LoopError, OSError, ValueError, SandboxError) as error:
                structure_note = f"Could not confirm a behavior-tested structural change: {error}"
        state: State = {
            "version": 1,
            "focus": focus,
            "structure_note": structure_note,
            "repo": str(root),
            "base": base,
            "tracked": names,
            "settings": settings,
            "project_map": mapping,
            "inspection_only": inspection_only,
            "auto_discovery": config is None,
            "follow_head": revision == "HEAD",
            "contract_sha256": contract_digest(settings),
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
        if state.get("contract_sha256") and state["contract_sha256"] != contract_digest(
            state["settings"]
        ):
            raise LoopError(
                "The frozen verification contract changed. Start a new trial for new checks."
            )
        return state

    def save(self, state: State) -> None:
        write_json(self.state_path, state)

    @contextmanager
    def controller(self, role: str = "controller") -> Iterator[None]:
        import fcntl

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

    @contextmanager
    def signal_route(self) -> Iterator[None]:
        import fcntl

        with (self.directory / "signal-route.lock").open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def signal(self, event_id: str, kind: str, message: str) -> bool:
        self.load()
        engine = self
        while True:
            with engine.signal_route():
                state = engine.load()
                if not state.get("successor"):
                    return engine._enqueue(event_id, kind, message)
            from .updates import linked_successor

            engine = linked_successor(engine, state)

    def _enqueue(self, event_id: str, kind: str, message: str) -> bool:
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
            "successor": state.get("successor"),
            "predecessor": state.get("predecessor"),
            "revision_notice": state.get("revision_notice", {}),
            "base": state["base"],
            "activity": state["activity"],
            "background_running": self.running(),
            "focus": state.get("focus", "repairs"),
            "structure_note": state.get("structure_note", ""),
            "budget_day_utc": state["budget_day"],
            "agent_calls_today": state["calls_today"] if state["budget_day"] == now()[:10] else 0,
            "host": state["settings"].get("host", "codex"),
            "pause_reason": state.get("pause_reason"),
            "inspection_only": state.get("inspection_only", ""),
            "inconclusive_checks": state.get("inconclusive", {}),
            "project_map": self.map_with_changes(state),
            "feedback": state["feedback"],
            "budget_limit": state["settings"]["max_calls_per_day"],
            "pending_signals": len(self.events(state)),
            "latest_attempts": list(state["failure_notes"].values())[-8:],
            "rounds": [
                {
                    **{
                        key: value
                        for key, value in row.items()
                        if key not in {"changes", "preview_html"}
                    },
                    "paths": [change["path"] for change in row["changes"]],
                }
                for row in state["rounds"]
            ],
        }

    @staticmethod
    def map_with_changes(state: State) -> dict[str, object]:
        mapping = dict(state.get("project_map", {}))
        mapping["modified_paths"] = sorted(effective_changes(state["rounds"]))[:100]
        mapping["regression_checks"] = sorted(Engine.guards(state))
        return mapping

    def events(self, state: State) -> list[Event]:
        processed = set(state["processed"])
        pending = [
            cast(Event, read_json(path))
            for path in self.inbox.glob("*.json")
            if path.stem not in processed
        ]
        for row in state.get("rounds", []):
            event_id = f"_related-{row['number']}"
            if event_id in processed or row["status"] not in {"pending", "reviewed"}:
                continue
            contracts = state["settings"]["checks"]
            source = next((check for check in contracts if check["id"] == row["check"]), None)
            if source:
                related = set(source.get("related", []))
                if source["id"].startswith("auto-"):
                    updated_paths = {item["path"] for item in row["changes"]}
                    related.update(
                        item["id"]
                        for item in contracts
                        if item["id"].startswith("auto-")
                        and updated_paths.intersection(item.get("edit_paths", []))
                    )
                related.difference_update(row["verified_checks"])
                if related:
                    pending.append(
                        {
                            "id": event_id,
                            "kind": "related",
                            "message": f"Check related entries after round {row['number']}.",
                            "created": "",
                            "checks": sorted(related),
                        }
                    )
        priorities = {
            "runtime.error": 0,
            "test.failure": 0,
            "regression": 0,
            "feedback": 0,
            "github.issue": 0,
            "github.ci": 0,
            "performance": 1,
            "data.retry": 1,
        }
        return sorted(
            pending,
            key=lambda event: (priorities.get(event["kind"], 2), event["created"], event["id"]),
        )

    def round_event(self, row: Round) -> Event | None:
        if re.fullmatch(r"_related-[1-9][0-9]*", row["event"]):
            return None
        event = self.inbox / f"{token(row['event'])}.json"
        return cast(Event, read_json(event)) if event.is_file() else None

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
        if state.get("successor"):
            return False
        if state.get("inspection_only"):
            reason = "Inspection only: " + state["inspection_only"]
            events = self.events(state)
            if events or state["activity"] != reason:
                state["processed"].extend(event["id"] for event in events)
                self.activity(state, reason)
            return False
        if state.get("pause_reason"):
            return False
        if state.get("verifying"):
            self.ensure_baseline(state)
            names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
            with snapshot(self.worktree, names) as baseline:
                self.verify_proposal(state, baseline)
            return True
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
            self.activity(state, "Waiting for the daily model call budget to reset.")
            return False
        self.ensure_baseline(state)
        event = queue[0]
        rejected = {row["check"] for row in state["rounds"] if row["status"] == "rejected"}
        rejected.update(state.get("rejected_checks", []))
        waiting_areas = {
            row.get("area") for row in state["rounds"] if row["status"] in {"pending", "rejected"}
        }
        candidates = [
            item
            for item in settings["checks"]
            if item["id"] not in rejected
            and (
                item["id"] in event["checks"]
                if "checks" in event
                else applies_to(item, event["kind"])
            )
            and ("area" not in item or item["area"] not in waiting_areas)
        ]
        names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
        with snapshot(self.worktree, names) as baseline:
            focus = state.get("focus", "repairs")
            for check in sorted(candidates, key=lambda item: _check_focus(item) != focus):
                try:
                    before = self.check(baseline, check, settings)
                except SandboxError as error:
                    if "inconclusive_exit" not in check:
                        raise
                    state.setdefault("inconclusive", {})[check["id"]] = str(error)[:600]
                    continue
                if (
                    "inconclusive_exit" in check
                    and not passed(before, check)
                    and not (before.returncode == 1 and before.stdout.startswith("FAIL "))
                ):
                    state.setdefault("inconclusive", {})[check["id"]] = observed(before)[:600]
                    continue
                state.get("inconclusive", {}).pop(check["id"], None)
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
        pending_areas = {row.get("area") for row in state["rounds"] if row["status"] == "pending"}
        for item in settings["checks"]:
            if "area" in item and item["area"] in pending_areas and applies_to(item, event["kind"]):
                deferred = state.setdefault("deferred", {}).setdefault(item["area"], [])
                if event["id"] not in deferred:
                    deferred.append(event["id"])
        state["processed"].append(event["id"])
        self.activity(
            state,
            "Waiting for runnable verification; see inconclusive_checks."
            if state.get("inconclusive")
            else "Signal checked; waiting for new evidence.",
        )
        return bool(self.events(state))

    def activity(self, state: State, text: str) -> None:
        if state["activity"] == text and text == "Waiting for a new signal.":
            return
        state["activity"] = text
        self.save(state)

    @staticmethod
    def check(root: Path, check: Check, settings: Settings) -> ProbeResult:
        if "platform" in check:
            return check_platform(root, check["platform"], settings["check_timeout"])
        return run_probe(root, tuple(check["argv"]), check["stdin"], settings["check_timeout"])

    @staticmethod
    def guards(state: State) -> set[str]:
        return set(state.get("inherited_guards", [])) | {
            check_id
            for row in state["rounds"]
            if row["status"] in {"pending", "reviewed"}
            for check_id in row["verified_checks"]
        }

    def passing_checks(self, root: Path, settings: Settings, candidates: set[str]) -> set[str]:
        passing = set()
        for check in settings["checks"]:
            if check["id"] not in candidates:
                continue
            try:
                result = self.check(root, check, settings)
            except SandboxError:
                if "inconclusive_exit" in check:
                    continue
                raise
            if passed(result, check):
                passing.add(check["id"])
        return passing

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
                    **_investigation_context(state, check, baseline),
                    "signal": event,
                    "failed_check": check,
                    "experience_cases": case_context(check.get("cases", [])),
                    "repository_decisions": prior_decisions(self.directory),
                    "maintenance_lessons": lessons_for(
                        list(sources),
                        event["kind"],
                        purpose=check.get("platform", {}).get("kind", ""),
                    ),
                    "observed": observed(before),
                    "protected_checks": sorted(protected),
                    "allowed_paths": check.get("edit_paths", settings["allow"]),
                    "project_edit_limit": settings["allow"],
                    "sources": sources,
                    "attempts_at_this_version": state["failures"].get(failure_key, 0),
                    "previous_failure": state["failure_notes"].get(failure_key),
                    "user_feedback": state["feedback"],
                    "project_map": self.map_with_changes(state),
                    "related_checks": [
                        item["id"]
                        for item in settings["checks"]
                        if item.get("edit_paths") == check.get("edit_paths")
                        and item["id"] != check["id"]
                    ][:20],
                    "previous_round": [
                        {
                            "check": row["check"],
                            "summary": row["summary"],
                            "verified": row["verified_checks"],
                        }
                        for row in state["rounds"]
                        if row["status"] in {"pending", "reviewed"}
                    ][-3:],
                },
                settings["agent_timeout"],
            )
            changes = proposal_changes(baseline, proposal, settings, check)
        except (LoopError, OSError, ValueError) as error:
            self.fail(state, failure_key, str(error))
            return
        row: Round = {
            "number": len(state["rounds"]) + 1,
            "check": check["id"],
            "event": event["id"],
            "summary": proposal["summary"][:1000],
            "before": observed(before),
            "verified_checks": sorted(protected | {check["id"]}),
            "changes": changes,
            "status": "pending",
            "verification": {},
            "contract_sha256": contract_digest(settings),
        }
        state["verifying"] = {
            "row": row,
            "failure_key": failure_key,
            "protected": sorted(protected),
        }
        self.activity(state, f"Verifying the proposal for {check['id']}.")
        self.verify_proposal(state, baseline)

    def verify_proposal(self, state: State, baseline: Path) -> None:
        pending = state["verifying"]
        row = pending["row"]
        settings = state["settings"]
        check = next(item for item in settings["checks"] if item["id"] == row["check"])
        changes = row["changes"]
        failure_key = pending["failure_key"]
        previous_preview = (
            render(baseline, check["preview"], settings["check_timeout"])
            if "preview" in check
            else ""
        )
        materialize(baseline, changes)
        verification = row["verification"]
        for required in settings["checks"]:
            key = required["id"]
            if key in row["verified_checks"] and key not in verification:
                result = self.check(baseline, required, settings)
                if not passed(result, required):
                    self.fail(
                        state,
                        failure_key,
                        f"Independent check failed: {key}.\n{observed(result)}",
                        {item["path"] for item in changes} if key in pending["protected"] else None,
                    )
                    return
                verification[key] = observed(result)
                self.save(state)
        self.ensure_baseline(state)
        if "preview" in check:
            next_preview = render(baseline, check["preview"], settings["check_timeout"])
            if previous_preview == next_preview:
                self.fail(state, failure_key, "The rendered preview did not change.")
                return
            row["preview_html"] = comparison(previous_preview, next_preview)
            row["area"] = check["area"]
        state["guard_collisions"] = []
        state.pop("verifying", None)
        state["rounds"].append(row)
        state["pending_write"] = changes
        self.activity(
            state, f"Round {row['number']} passed; changes are available in the trial worktree."
        )
        self.recover(state)

    def fail(
        self, state: State, key: str, reason: str, guard_paths: set[str] | None = None
    ) -> None:
        state.pop("verifying", None)
        count = state["failures"].get(key, 0) + 1
        state["failures"][key] = count
        suffix = " This candidate is cooling down." if count >= 2 else ""
        message = f"{key.split(':', 1)[0]} failed: {reason[:1200]}{suffix}"
        state["failure_notes"][key] = message
        recent = state.get("guard_collisions", [])
        current = [{"key": key, "path": path} for path in sorted(guard_paths or ())]
        if guard_paths and guard_paths.intersection(item["path"] for item in recent):
            message = "Paused: successive proposals broke verified behaviour in overlapping files. Review the evidence before resume."
            state["pause_reason"] = message
            current = recent + current
        state["guard_collisions"] = current
        self.activity(state, message)

    def preview(self, number: int) -> Path:
        rows = self.load()["rounds"]
        if not 1 <= number <= len(rows) or "preview_html" not in rows[number - 1]:
            raise LoopError("Choose a round with a visual preview.")
        target = self.directory / f"round-{number}-preview.html"
        target.write_text(rows[number - 1]["preview_html"], encoding="utf-8")
        return target

    def configure(self, goal: str | None, daily: int | None, pending: int | None) -> None:
        if goal is None and daily is None and pending is None:
            raise LoopError("Specify the trial goal, daily call limit or pending round limit.")
        if goal is not None and not goal.strip():
            raise LoopError("Give a nonempty trial goal.")
        if daily is not None and not 1 <= daily <= 100:
            raise LoopError("The daily call limit must be between 1 and 100.")
        if pending is not None and not 1 <= pending <= 20:
            raise LoopError("The pending round limit must be between 1 and 20.")
        with self.controller():
            state = self.load()
            if goal is not None:
                state["settings"]["goal"] = goal
            if daily is not None:
                state["settings"]["max_calls_per_day"] = daily
            if pending is not None:
                state["settings"]["max_pending"] = pending
            self.activity(state, "Trial goal and limits updated.")

    def set_focus(self, focus: str) -> None:
        if focus not in ACTIVE_FOCI:
            raise LoopError("Choose a supported investigation direction.")
        with self.controller():
            state = self.load()
            if state.get("successor"):
                raise LoopError("Change focus in the active trial.")
            if state.get("focus") == "structure":
                raise LoopError("Structural trials use a fixed verifier. Start a separate trial to change direction.")
            state["focus"] = focus
            self.activity(state, f"Next proposal will prioritize {focus}.")

    def resume(self) -> None:
        with self.controller():
            state = self.load()
            if not state.get("pause_reason"):
                raise LoopError("No regression pause is active.")
            for collision in state.get("guard_collisions", []):
                state["failures"].pop(collision["key"], None)
            state["guard_collisions"] = []
            state["pause_reason"] = ""
            self.activity(state, "Reviewed regression pause released.")

    def review(self, number: int, reject_reason: str | None) -> None:
        with self.controller():
            state = self.load()
            self.recover(state)
            self.ensure_baseline(state)
            if state.get("verifying"):
                raise LoopError("Finish verification with run before reviewing prior rounds.")
            rows = state["rounds"]
            if not 1 <= number <= len(rows) or rows[number - 1]["status"] != "pending":
                raise LoopError("Choose a pending round.")
            area = rows[number - 1].get("area")
            if area:
                for event_id in state.get("deferred", {}).pop(area, []):
                    if event_id in state["processed"]:
                        state["processed"].remove(event_id)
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
                active: set[str] = set(state.get("inherited_guards", []))
                for row in rows:
                    if row["status"] not in {"pending", "reviewed"}:
                        continue
                    changes = row["changes"]
                    if any(content_at(replay, item["path"]) != item["before"] for item in changes):
                        row["status"] = "blocked"
                        continue
                    required = active | {row["check"]}
                    original_event = self.round_event(row)
                    event_kind = original_event["kind"] if original_event else None
                    # Older rounds recorded only repair checks. The original signal recovers
                    # the applicable checks without changing the saved trial format.
                    candidates = set(row["verified_checks"]) | {
                        item["id"] for item in settings["checks"] if applies_to(item, event_kind)
                    }
                    required.update(self.passing_checks(replay, settings, candidates - required))
                    materialize(replay, changes)
                    verification = {}
                    for item in settings["checks"]:
                        if item["id"] in required:
                            result = self.check(replay, item, settings)
                            if not passed(result, item):
                                break
                            verification[item["id"]] = observed(result)
                    if verification.keys() != required:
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
                    row["verification"] = verification
                    row["verified_checks"] = sorted(required)
                    active.update(required)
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


def contract_digest(settings: Settings) -> str:
    contract = {"checks": settings["checks"], "allow": settings["allow"]}
    if references := settings.get("frontend_references"):
        contract["frontend_references"] = references
    return hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()


def applies_to(check: Check, kind: str | None) -> bool:
    return "*" in check["on"] or kind in check["on"]


def check_source(name: str, settings: Settings) -> bool:
    for check in settings["checks"]:
        verifier_files = list(check["argv"])
        platform = check.get("platform", {})
        if platform.get("kind") == "python-structure":
            verifier_files.append(platform["test"])
        preview = check.get("preview", [])
        if preview[:1] != ["cat"]:
            verifier_files.extend(preview)
        if any(name.casefold() == arg.removeprefix("./").casefold() for arg in verifier_files):
            return True
    return False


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
        and name.casefold() not in {path.casefold() for path in settings.get("frontend_references", [])}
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
