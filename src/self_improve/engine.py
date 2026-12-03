from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from glob import has_magic
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from .agent import SUPPORTED_HOSTS, Proposal, Proposer, missing_proposal_host
from .cases import CASES, case_context
from .check_evidence import (
    CheckEvidence,
    active_rounds,
    check_evidence,
    observation_order,
    record_probe,
    result_kind,
    unconfirmed_checks,
)
from .discovery import discover_config, discover_entry, project_map
from .frontend_context import frontend_context, reference_target, validate_references
from .lessons import lessons_for
from .maintenance_delivery import prior_cleanup
from .maintenance_feed import prior_decisions, prior_scan_coverage
from .native_checks import check_platform, platform_contract, validate_platform_edit
from .preview import comparison, render, reopen_comparison
from .project import (
    Change,
    LoopError,
    committed_blobs,
    committed_snapshot,
    committed_target_entry,
    config_allows,
    content_at,
    git,
    materialize,
    project_target,
    read_json,
    resolved_project_path,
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
    automatic: NotRequired[bool]


RoundStatus = Literal["pending", "reviewed", "rejected", "blocked"]


class ReplaySourceChanged(TypedDict):
    reason: Literal["source-changed"]
    paths: list[str]


class ReplayCheckFailed(TypedDict):
    reason: Literal["check-failed"]
    check: str
    observed: str


class ReplayCheckMissing(TypedDict):
    reason: Literal["check-missing"]
    checks: list[str]


ReplayFailure = ReplaySourceChanged | ReplayCheckFailed | ReplayCheckMissing


class Round(TypedDict):
    number: int
    check: str
    event: str
    signal: NotRequired[Event]
    summary: str
    before: str
    verified_checks: list[str]
    changes: list[Change]
    status: RoundStatus
    preview_html: NotRequired[str]
    area: NotRequired[str]
    verification: NotRequired[dict[str, str]]
    verification_order: NotRequired[int]
    verification_event: NotRequired[str]
    contract_sha256: NotRequired[str]
    replay_failure: NotRequired[ReplayFailure]


class PendingVerification(TypedDict):
    row: Round
    failure_key: str
    protected: list[str]


class State(TypedDict):
    version: int
    repo: str
    base: str
    selected_entry: NotRequired[str | None]
    tracked: list[str]
    settings: Settings
    rounds: list[Round]
    pending_write: list[Change]
    processed: list[str]
    failures: dict[str, int]
    failure_notes: dict[str, str]
    budget_day: str
    schedule_origin_day: NotRequired[str]
    calls_today: int
    feedback: list[str]
    activity: str
    pytest_baseline: NotRequired[dict[str, dict[str, Any]]]
    project_map: NotRequired[dict[str, object]]
    contract_sha256: NotRequired[str]
    guard_collisions: NotRequired[list[dict[str, str]]]
    pause_reason: NotRequired[str]
    inconclusive: NotRequired[dict[str, str]]
    observations: NotRequired[dict[str, CheckEvidence]]
    observation_count: NotRequired[int]
    inspection_only: NotRequired[str]
    requested_goal: NotRequired[str | None]
    deferred: NotRequired[dict[str, list[str]]]
    inherited_guards: NotRequired[list[str]]
    appended_checks: NotRequired[list[str]]
    successor: NotRequired[str]
    predecessor: NotRequired[str]
    revision_notice: NotRequired[dict[str, str]]
    rejected_checks: NotRequired[list[str]]
    rejected_areas: NotRequired[list[str]]
    auto_discovery: NotRequired[bool]
    focus: NotRequired[str]
    structure_note: NotRequired[str]
    follow_head: NotRequired[bool]
    controller_installation: NotRequired[str | None]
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
    if host not in SUPPORTED_HOSTS:
        raise LoopError(f"Choose a supported proposal host ({', '.join(SUPPORTED_HOSTS)}).")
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
        "selected_entry": state.get("selected_entry"),
    }
    if focus == "frontend":
        context["frontend_design"] = frontend_context(
            baseline, state["settings"].get("frontend_references", [])
        )
    return context


def add_structure_check(
    settings: Settings, contract: dict[str, Any], configured: bool, goal: str | None
) -> Settings:
    if any(
        c["id"] == contract["id"] and c.get("platform") == contract["platform"]
        for c in settings["checks"]
    ):
        return settings
    return validate_settings(
        {
            **settings,
            "goal": settings["goal"]
            if configured
            else _trial_goal(goal, "Preserve observed behavior while improving the verified Python structure."),
            "allow": settings["allow"]
            if configured
            else sorted(set(settings["allow"] + contract["edit_paths"])),
            "checks": [*settings["checks"], contract],
        }
    )


def _initial_settings(
    root: Path, base: str, config: Path | None, entry: str | None
) -> tuple[Settings, str]:
    if config is not None:
        return load_settings(config.resolve()), ""
    try:
        discovered = discover_config(root, base) if entry is None else discover_entry(root, base, entry)
        return validate_settings(discovered), ""
    except LoopError as error:
        return {
            "goal": "Inspect the project without edits.",
            "allow": [],
            "checks": [],
            "model": None,
            "max_pending": 3,
            "max_calls_per_day": 12,
            "agent_timeout": 120,
            "check_timeout": 30,
        }, str(error)


def _structure_settings(
    root: Path, base: str, settings: Settings, scope_limited: bool, goal: str | None
) -> tuple[Settings, str]:
    from .structure import select_structural_change

    try:
        with committed_snapshot(root, base) as baseline:
            contract, note = select_structural_change(
                baseline, settings["checks"], settings["allow"] if scope_limited else None
            )
        if contract:
            settings = add_structure_check(settings, contract, scope_limited, goal)
        return settings, note
    except (LoopError, OSError, ValueError, SandboxError) as error:
        return settings, f"Could not confirm a behavior-tested structural change: {error}"


def _processed_signals(state: State) -> list[str]:
    # Older inspection-only trials marked inbox entries processed without a check.
    return [] if state.get("inspection_only") else state["processed"]


class Engine:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        self.worktree = self.directory / "worktree"
        self.state_path = self.directory / "state.json"
        self.inbox = self.directory / "signals"
        self._proposal_wait: dict[str, tuple[str, str | None]] = {}
        self._wait_state: dict[str, object] = {}

    def initialize(
        self,
        repo: Path,
        config: Path | None,
        revision: str,
        *,
        focus: str = "repairs",
        host: str | None = None,
        goal: str | None = None,
        controller_installation: str | None = None,
        entry: str | None = None,
    ) -> None:
        if focus not in TRIAL_FOCI:
            raise LoopError("Choose repairs, structure, frontend, backend, database, or architecture focus.")
        root, path = project_target(repo, revision)
        if self.directory == root or root in self.directory.parents:
            raise LoopError("Put the trial directory outside the original project.")
        base = git(
            root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
        ).strip()
        input_entry = committed_target_entry(root, base, path)
        selected_entry = input_entry if input_entry is not None else entry
        settings, inspection_only = _initial_settings(root, base, config, selected_entry)
        settings["goal"] = _trial_goal(goal, settings["goal"])
        if host is not None:
            if host not in SUPPORTED_HOSTS:
                raise LoopError(f"Choose a supported proposal host ({', '.join(SUPPORTED_HOSTS)}).")
            settings["host"] = host
        elif not config:
            settings["host"] = next(
                (candidate for candidate in SUPPORTED_HOSTS if shutil.which(candidate)), "codex"
            )
        names = tracked(root, base)
        mapping = project_map(root, base)
        if self.directory.exists():
            raise FileExistsError(self.directory)
        from .pytest_checks import freeze_pytest

        scope_limited = config is not None or selected_entry is not None
        pytest_baseline = freeze_pytest(root, base, names, settings, automatic=not scope_limited)
        structure_note = ""
        if focus == "structure" and not inspection_only:
            settings, structure_note = _structure_settings(root, base, settings, scope_limited, goal)
        state: State = {
            "version": 1,
            "focus": focus,
            "structure_note": structure_note,
            "repo": str(root),
            "base": base,
            "selected_entry": selected_entry,
            "tracked": names,
            "settings": settings,
            "project_map": mapping,
            "pytest_baseline": pytest_baseline,
            "inspection_only": inspection_only,
            "requested_goal": goal,
            "auto_discovery": config is None,
            "follow_head": revision == "HEAD",
            "controller_installation": controller_installation,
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
        self._create_worktree(root, base)
        self.save(state)
        self.signal("startup", "startup", "Check the project from its initial version.")

    def _create_worktree(self, root: Path, base: str) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.inbox.mkdir(mode=0o700)
        try:
            git(root, "worktree", "add", "--detach", str(self.worktree), base)
        except LoopError:
            self.inbox.rmdir()
            self.directory.rmdir()
            raise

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
                "The frozen verification contract changed outside BeaverLoop. Restore the trial state."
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

    def signal(self, event_id: str, kind: str, message: str, *, automatic: bool = False) -> bool:
        self.load()
        engine = self
        while True:
            with engine.signal_route():
                state = engine.load()
                if not state.get("successor"):
                    return engine._enqueue(event_id, kind, message, automatic=automatic)
            from .updates import linked_successor

            engine = linked_successor(engine, state)

    def _enqueue(self, event_id: str, kind: str, message: str, *, automatic: bool) -> bool:
        token(event_id.removeprefix("_") if automatic else event_id)
        event: Event = {
            "id": event_id,
            "kind": token(kind),
            "automatic": automatic,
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

    def status(self, *, state: State | None = None) -> dict[str, object]:
        if state is None:
            state = self.load()
        evidence = check_evidence(state)
        return {
            "worktree": str(self.worktree),
            "successor": state.get("successor"),
            "predecessor": state.get("predecessor"),
            "revision_notice": self.revision_notice(state),
            "base": state["base"],
            "selected_entry": state.get("selected_entry"),
            "activity": state["activity"],
            "background_running": self.running(),
            "focus": state.get("focus", "repairs"),
            "goal": state["settings"].get("goal"),
            "structure_note": state.get("structure_note", ""),
            "budget_day_utc": state["budget_day"],
            "agent_calls_today": state["calls_today"] if state["budget_day"] == now()[:10] else 0,
            "host": state["settings"].get("host", "codex"),
            "model": state["settings"].get("model"),
            "pause_reason": state.get("pause_reason"),
            "pytest_baseline": state.get("pytest_baseline", {}),
            "inspection_only": state.get("inspection_only", ""),
            "check_evidence": evidence,
            "worktree_write_pending": bool(state.get("pending_write")),
            "inconclusive_checks": unconfirmed_checks(evidence),
            "last_processed_signal": next(reversed(_processed_signals(state)), None),
            "repository_scan_coverage": prior_scan_coverage(self.directory),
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
                        if key not in {"changes", "preview_html", "signal"}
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
        processed = set(_processed_signals(state))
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
        event_id = row["event"]
        if re.fullmatch(r"_related-[1-9][0-9]*", event_id):
            return None
        token(event_id.removeprefix("_"))
        event = self.inbox / f"{event_id}.json"
        return cast(Event, read_json(event)) if event.is_file() else None

    def recover(self, state: State) -> None:
        if state["pending_write"]:
            materialize(self.worktree, state["pending_write"])
            state["pending_write"] = []
            self.save(state)

    def snapshot_paths(
        self, state: State, names: set[str], *, root: Path | None = None
    ) -> set[str]:
        """Select the complete declared input set for a standalone native template trial."""
        templates = _template_inputs(state)
        if not templates:
            return names
        committed_blobs(root or self.worktree, state["base"], templates)
        return templates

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
            reason = (
                f"Inspection only: {state['inspection_only']} "
                "Signals stay queued until checks are available."
            )
            if state["activity"] != reason:
                self.activity(state, reason)
            return False
        if state.get("pause_reason"):
            return False
        if state.get("verifying"):
            self.ensure_baseline(state)
            names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
            with snapshot(self.worktree, self.snapshot_paths(state, names)) as baseline:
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
        event = self._ready_event(state, queue, propose)
        if event is None:
            return False
        self.ensure_baseline(state)
        rejected, rejected_areas = self.rejected_targets(state)
        waiting_areas = rejected_areas | {
            row["area"] for row in state["rounds"] if row["status"] == "pending" and "area" in row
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
        with snapshot(self.worktree, self.snapshot_paths(state, names)) as baseline:
            focus = state.get("focus", "repairs")
            for check in sorted(candidates, key=lambda item: _check_focus(item) != focus):
                if self.investigate(state, event, baseline, names, check, propose):
                    return (
                        event["id"] not in self._proposal_wait
                        or self._unblocked_event(queue) is not None
                    )
        pending_areas = {row.get("area") for row in state["rounds"] if row["status"] == "pending"}
        for item in settings["checks"]:
            if "area" in item and item["area"] in pending_areas and applies_to(item, event["kind"]):
                deferred = state.setdefault("deferred", {}).setdefault(item["area"], [])
                if event["id"] not in deferred:
                    deferred.append(event["id"])
        return self._finish_checked_signal(state, event["id"])

    def _finish_checked_signal(self, state: State, event_id: str) -> bool:
        state["processed"].append(event_id)
        self.activity(
            state,
            self._proposal_wait_message()
            or (
                "Waiting for runnable verification; see inconclusive_checks."
                if unconfirmed_checks(check_evidence(state))
                else "Signal checked; waiting for new evidence."
            ),
        )
        return self._unblocked_event(self.events(state)) is not None

    def _unblocked_event(self, queue: list[Event]) -> Event | None:
        return next((event for event in queue if event["id"] not in self._proposal_wait), None)

    def _refresh_proposal_wait(self, state: State) -> None:
        day = now()[:10]
        if state["budget_day"] != day:
            state["budget_day"], state["calls_today"] = day, 0
        # Recording an independent check does not invalidate a failure already observed.
        basis = {
            key: value for key, value in state.items()
            if key not in {
                "processed", "activity", "inconclusive", "observations", "observation_count",
            }
        }
        if basis != self._wait_state:
            self._wait_state = basis
            self._proposal_wait.clear()

    def _ready_event(self, state: State, queue: list[Event], propose: Proposer) -> Event | None:
        self._refresh_proposal_wait(state)
        pending = {event["id"] for event in queue}
        unavailable = missing_proposal_host(propose)
        self._proposal_wait = {
            event_id: entry for event_id, entry in self._proposal_wait.items()
            if event_id in pending and (entry[1] is None or entry[1] == unavailable)
        }
        return self._unblocked_event(queue)

    def _defer_proposal(self, state: State, event_id: str, check: str, propose: Proposer) -> bool:
        host = None
        if state["calls_today"] < state["settings"]["max_calls_per_day"]:
            host = missing_proposal_host(propose)
            if host is None:
                return False
        self._proposal_wait[event_id] = (check, host)
        self.activity(state, self._proposal_wait_message())
        return True

    def _proposal_wait_message(self) -> str:
        if not self._proposal_wait:
            return ""
        event_id, (check, host) = next(iter(self._proposal_wait.items()))
        if host is not None:
            return f"Waiting for proposal host '{host}' on PATH. The signal is still queued."
        return (
            f"Confirmed failure in {check} for signal {event_id}. "
            "Waiting for the daily model call budget to reset."
        )

    def read_baseline(
        self, state: State, event: Event, root: Path, check: Check, first: ProbeResult | None = None
    ) -> ProbeResult | None:
        rounds = [row["number"] for row in active_rounds(state)]
        try:
            return self.observe_at(state, event["id"], root, check, rounds, first)
        except SandboxError:
            if "inconclusive_exit" in check:
                return None
            raise
        finally:
            self.save(state)

    def observe_at(
        self,
        state: State,
        event_id: str,
        root: Path,
        check: Check,
        rounds: list[int],
        first: ProbeResult | None = None,
    ) -> ProbeResult:
        """Record an observation in the caller's transaction at the snapshot actually tested."""
        try:
            result = self.check(root, check, state["settings"])
        except SandboxError as error:
            record_probe(state, event_id, check, rounds, error, first)
            raise
        record_probe(state, event_id, check, rounds, result, first)
        return result

    def investigate(
        self,
        state: State,
        event: Event,
        root: Path,
        names: set[str],
        check: Check,
        propose: Proposer,
    ) -> bool:
        before = self.read_baseline(state, event, root, check)
        if before is None:
            return False
        if passed(before, check):
            self.remember_revision_pass(state, event, check["id"])
            return False
        return self._investigate_failure(state, event, root, names, check, before, propose)

    def _investigate_failure(
        self,
        state: State,
        event: Event,
        root: Path,
        names: set[str],
        check: Check,
        before: ProbeResult,
        propose: Proposer,
    ) -> bool:
        if result_kind(before, check["stdout"], "inconclusive_exit" in check) != "failed_once":
            return False
        sources = self.sources(root, names, state["settings"], check)
        source_version = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
        evidence = hashlib.sha256(observed(before).encode()).hexdigest()
        failure_key = f"{check['id']}:{source_version}:{evidence}"
        if state["failures"].get(failure_key, 0) >= 2:
            return False
        if self.read_baseline(state, event, root, check, before) != before:
            return False
        if not self._defer_proposal(state, event["id"], check["id"], propose):
            self.attempt(state, event, check, before, sources, root, failure_key, propose)
        return True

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
    def rejected_targets(state: State) -> tuple[set[str], set[str]]:
        checks = set(state.get("rejected_checks", []))
        areas = set(state.get("rejected_areas", []))
        if "rejected_areas" not in state:
            areas.update(
                check["area"]
                for check in state["settings"]["checks"]
                if check["id"] in checks and "area" in check
            )
        for row in state["rounds"]:
            if row["status"] == "rejected":
                checks.add(row["check"])
                if "area" in row:
                    areas.add(row["area"])
        return checks, areas

    @staticmethod
    def guards(state: State) -> set[str]:
        return set(state.get("inherited_guards", [])) | {
            check_id
            for row in state["rounds"]
            if row["status"] in {"pending", "reviewed"}
            for check_id in row["verified_checks"]
        }

    @staticmethod
    def remember_revision_pass(state: State, event: Event, check_id: str) -> None:
        if "checks" not in event or event["id"].removeprefix("_") != f"recheck-{state['base']}":
            return
        # Only a pass on the committed baseline survives the rejection of any later edit.
        if effective_changes(state["rounds"]):
            return
        state["inherited_guards"] = sorted({*state.get("inherited_guards", []), check_id})

    @staticmethod
    def revision_notice(state: State) -> dict[str, str]:
        notice = dict(state.get("revision_notice", {}))
        awaiting = notice.pop("changed_or_unconfirmed_checks", "")
        guarded = Engine.guards(state)
        if remaining := ", ".join(name for name in awaiting.split(", ") if name not in guarded):
            notice["changed_or_unconfirmed_checks"] = remaining
        return notice

    def passing_checks(
        self,
        root: Path,
        settings: Settings,
        candidates: set[str],
        *,
        read: Callable[[Check], ProbeResult | None] | None = None,
    ) -> set[str]:
        passing = set()
        for check in settings["checks"]:
            if check["id"] not in candidates:
                continue
            try:
                result = read(check) if read is not None else self.check(root, check, settings)
            except SandboxError:
                if "inconclusive_exit" in check:
                    continue
                raise
            if result is not None and passed(result, check):
                passing.add(check["id"])
        return passing

    @staticmethod
    def sources(root: Path, names: set[str], settings: Settings, check: Check) -> dict[str, str]:
        sources: dict[str, str] = {}
        total = 0
        for name in sorted(names):
            if not editable(name, settings, check, root=root) or (root / name).is_symlink():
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
        applicable.update(event.get("checks", []))
        applicable.update(state.get("appended_checks", []))
        protected.update(
            self.passing_checks(
                baseline,
                settings,
                applicable - protected - {check["id"]},
                read=lambda guard: self.read_baseline(state, event, baseline, guard),
            )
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
                    "repository_cleanup": prior_cleanup(self.directory),
                    "repository_scan_coverage": prior_scan_coverage(self.directory),
                    "maintenance_lessons": lessons_for(
                        list(sources),
                        event["kind"],
                        purpose=check.get("platform", {}).get("kind", check["id"]),
                        visual_review="preview" in check,
                    ),
                    "observed": observed(before),
                    "protected_checks": sorted(protected),
                    "prior_checks_needing_fresh_evidence": self.revision_notice(state).get(
                        "changed_or_unconfirmed_checks"
                    ),
                    "allowed_paths": check.get("platform", {}).get(
                        "implementation", check.get("edit_paths", settings["allow"])
                    ),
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
            "signal": event,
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
        row["verification_order"] = observation_order(state)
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

    def review_evidence(self, number: int) -> dict[str, object]:
        state = self.load()
        rows = state["rounds"]
        if not 1 <= number <= len(rows):
            raise LoopError("Choose a round listed by status.")
        row = rows[number - 1]
        return {
            "base": state["base"],
            "signal": row.get("signal") or self.round_event(row),
            "missing_check_outputs": sorted(set(row["verified_checks"]) - row.get("verification", {}).keys()),
            **{key: value for key, value in row.items() if key not in {"summary", "preview_html"}},
        }

    def preview(self, number: int) -> Path:
        rows = self.load()["rounds"]
        if not 1 <= number <= len(rows) or "preview_html" not in rows[number - 1]:
            raise LoopError("Choose a round with a visual preview.")
        target = self.directory / f"round-{number}-preview.html"
        target.write_text(reopen_comparison(rows[number - 1]["preview_html"]), encoding="utf-8")
        return target

    def configure(
        self,
        goal: str | None,
        daily: int | None,
        pending: int | None,
        *,
        model: str | None = None,
        host: str | None = None,
    ) -> None:
        if all(value is None for value in (goal, daily, pending, model, host)):
            raise LoopError("Specify a trial goal, host, model or limit.")
        if host is not None and host not in SUPPORTED_HOSTS:
            raise LoopError(f"Choose a supported proposal host ({', '.join(SUPPORTED_HOSTS)}).")
        if model is not None and not model.strip():
            raise LoopError("Give a nonempty model name.")
        _validate_trial_limits(daily, pending)
        with self.controller():
            state = self.load()
            if goal is not None:
                state["settings"]["goal"] = _trial_goal(goal, "")
                state["requested_goal"] = goal
            if daily is not None:
                state["settings"]["max_calls_per_day"] = daily
            if pending is not None:
                state["settings"]["max_pending"] = pending
            _configure_proposer(state["settings"], host, model)
            self.activity(state, "Trial settings updated.")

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

    def add_check(self, path: Path) -> None:
        """Extend the frozen contract without replacing any prior expectation."""
        raw = read_json(path)
        with self.controller():
            state = self.load()
            if state.get("successor") or state.get("inspection_only"):
                raise LoopError("Add a check to an active trial with an approved edit scope.")
            if state.get("verifying") or state["pending_write"]:
                raise LoopError("Finish the current verification with run before adding a check.")
            self.ensure_baseline(state)
            settings = state["settings"]
            appended, reports = _prepare_appended_check(state, raw)
            check_id = appended["id"]
            modified = {name.casefold() for name in effective_changes(state["rounds"])}
            if modified.intersection(verifier_paths(appended, self.worktree)):
                raise LoopError("A check cannot use a verifier file modified by an active round.")
            settings["checks"] = [*settings["checks"], appended]
            for test, report in reports.items():
                state.setdefault("pytest_baseline", {}).setdefault(test, report)
            state["contract_sha256"] = contract_digest(settings)
            state.setdefault("appended_checks", []).append(check_id)
            self.activity(
                state, f"Added frozen check {check_id}. Queue a matching signal to run it."
            )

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

    def _replay_verification(
        self, replay: Path, settings: Settings, required: set[str]
    ) -> tuple[dict[str, str], ReplayFailure | None]:
        verification: dict[str, str] = {}
        for item in settings["checks"]:
            name = item["id"]
            if name not in required:
                continue
            result = self.check(replay, item, settings)
            if not passed(result, item):
                return verification, {
                    "reason": "check-failed", "check": name, "observed": observed(result)
                }
            verification[name] = observed(result)
        missing = sorted(required - verification.keys())
        if missing:
            return verification, {"reason": "check-missing", "checks": missing}
        return verification, None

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
            with snapshot(self.worktree, self.snapshot_paths(state, names)) as replay:
                materialize(
                    replay,
                    [
                        {"path": path, "before": item["after"], "after": item["before"]}
                        for path, item in previous.items()
                    ],
                )
                active: set[str] = set(state.get("inherited_guards", []))
                applied: list[int] = []
                review_event = f"reject-{number}"
                for row in rows:
                    if row["status"] not in {"pending", "reviewed"}:
                        continue
                    changes = row["changes"]
                    changed_paths = sorted(
                        item["path"]
                        for item in changes
                        if content_at(replay, item["path"]) != item["before"]
                    )
                    if changed_paths:
                        row["replay_failure"] = {"reason": "source-changed", "paths": changed_paths}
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
                    candidates.update(state.get("appended_checks", []))
                    required.update(
                        self.passing_checks(
                            replay,
                            settings,
                            candidates - required,
                            read=lambda item: self.observe_at(
                                state, review_event, replay, item, applied
                            ),
                        )
                    )
                    materialize(replay, changes)
                    verification, failure = self._replay_verification(replay, settings, required)
                    if failure:
                        row["replay_failure"] = failure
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
                    row["verification_order"] = observation_order(state)
                    row["verification_event"] = review_event
                    row["verified_checks"] = sorted(required)
                    applied.append(row["number"])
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
                state, f"Round {number} rejected. See round status for replay results."
            )
            self.recover(state)


def _prepare_appended_check(
    state: State, raw: object
) -> tuple[Check, dict[str, dict[str, Any]]]:
    from .pytest_checks import freeze_pytest

    settings = state["settings"]
    validated = validate_settings({**settings, "checks": [*settings["checks"], raw]})
    appended = validated["checks"][-1]
    if appended["id"].startswith(("auto-", "structure-")):
        raise LoopError("Choose a check ID without the reserved auto- or structure- prefix.")
    # Compile the new verifier against committed files. Existing contracts keep their evidence.
    reports = freeze_pytest(
        Path(state["repo"]), state["base"], state["tracked"],
        {**settings, "checks": [appended]}, automatic=False,
        previous_checks=settings["checks"],
    )
    for report in reports.values():
        if report["outcome"] == "unknown":
            raise LoopError(f"Could not freeze the appended pytest check: {report['detail']}")
    return appended, reports


def _configure_proposer(settings: Settings, host: str | None, model: str | None) -> None:
    if host is not None and host != settings.get("host", "codex"):
        settings["host"] = host
        settings["model"] = None
    if model is not None:
        settings["model"] = model.strip()


def _trial_goal(goal: str | None, default: str) -> str:
    if goal is None:
        return default
    if not goal.strip():
        raise LoopError("Give a nonempty trial goal.")
    return goal


def _validate_trial_limits(daily: int | None, pending: int | None) -> None:
    if daily is not None and not 1 <= daily <= 100:
        raise LoopError("The daily call limit must be between 1 and 100.")
    if pending is not None and not 1 <= pending <= 20:
        raise LoopError("The pending round limit must be between 1 and 20.")


def _template_inputs(state: State) -> set[str]:
    settings = state["settings"]
    if (
        state.get("auto_discovery") is not False
        or settings.get("frontend_references")
        or any(map(has_magic, settings["allow"]))
    ):
        return set()
    templates = set()
    for check in settings["checks"]:
        platform = check.get("platform", {})
        if platform.get("kind") != "wechat-template" or "preview" in check:
            return set()
        templates.add(platform["file"])
    return templates if set(settings["allow"]) <= templates else set()


def contract_digest(settings: Settings) -> str:
    contract = {"checks": settings["checks"], "allow": settings["allow"]}
    if references := settings.get("frontend_references"):
        contract["frontend_references"] = references
    return hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()


def applies_to(check: Check, kind: str | None) -> bool:
    return "*" in check["on"] or kind in check["on"]


def verifier_paths(check: Check, root: Path | None = None) -> set[str]:
    args = list(check["argv"])
    platform = check.get("platform", {})
    if platform.get("kind") in {"python-structure", "pytest"}:
        args.append(platform["test"])
        args.extend(platform.get("inputs", {}))
    if platform.get("kind") == "python-import-cycle":
        args.extend(platform["witness"]["argv"])
    preview = check.get("preview", [])
    if preview[:1] != ["cat"]:
        args.extend(preview)
    paths = {arg.removeprefix("./").casefold() for arg in args}
    paths.update(resolved_project_path(root, arg).casefold() for arg in args)
    return paths - {""}


def observed(result: ProbeResult) -> str:
    return (
        f"exit {result.returncode}\nstdout: {result.stdout[:3500]}\nstderr: {result.stderr[:3500]}"
    )


def passed(result: ProbeResult, check: Check) -> bool:
    return result_kind(result, check["stdout"], False) == "passed"


def editable(name: str, settings: Settings, check: Check, *, root: Path | None = None) -> bool:
    scope = check.get("platform", {}).get("implementation", check.get("edit_paths"))
    path_key = name.casefold()
    return (
        config_allows(name, settings["allow"])
        and (scope is None or config_allows(name, scope))
        and not any(
            path_key in (path.casefold(), reference_target(root, path).casefold())
            for path in settings.get("frontend_references", [])
        )
        and not any(path_key in verifier_paths(item, root) for item in settings["checks"])
    )


def proposal_changes(
    root: Path,
    proposal: Proposal,
    settings: Settings,
    check: Check,
) -> list[Change]:
    changes: list[Change] = []
    for name, value in proposal["files"].items():
        if not editable(name, settings, check, root=root):
            raise LoopError(f"Proposal touched a protected or unapproved path: {name}")
        if not isinstance(value, str) or len(value.encode()) > 128_000:
            raise LoopError(f"Proposal must contain small UTF-8 source files: {name}")
        original = content_at(root, name)
        if original != value:
            changes.append({"path": name, "before": original, "after": value})
    if not changes or len(changes) > 10:
        raise LoopError("A proposal must change between one and ten allowed source files.")
    validate_platform_edit(check.get("platform", {}), changes)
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
