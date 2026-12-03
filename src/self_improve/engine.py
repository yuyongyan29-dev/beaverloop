from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial, wraps
from glob import escape, has_magic
from pathlib import Path
from time import monotonic
from typing import Any, Literal, NotRequired, TypedDict, cast

from .agent import (
    SUPPORTED_HOSTS,
    Proposal,
    ProposalSource,
    Proposer,
    missing_proposal_host,
    proposal_source,
)
from .cases import CASES, case_context
from .check_evidence import (
    CheckEvidence,
    active_rounds,
    check_evidence,
    committed_pass,
    covered_handoff_check,
    excerpt,
    observation_order,
    probe_fingerprint,
    probe_text,
    record_probe,
    result_kind,
    revision_reproduction_status,
    unconfirmed_checks,
)
from .discovery import discover_config, discover_entry, project_map
from .frontend_context import frontend_context, reference_target, validate_references
from .lessons import lessons_for
from .local_budget import (
    RESOURCE_PAUSE_PREFIX,
    LocalAdmissionError,
    LocalBudget,
    LocalBudgetError,
    local_budget,
)
from .maintenance_delivery import prior_cleanup
from .maintenance_feed import prior_decisions, prior_scan_coverage
from .native_checks import check_platform, platform_contract, validate_platform_edit
from .preview import comparison, render, reopen_comparison, same_comparison
from .project import (
    MAX_SOURCE_BYTES,
    MAX_TRIAL_SOURCE_BYTES,
    Change,
    LoopError,
    committed_blobs,
    committed_snapshot,
    committed_target_entry,
    config_allows,
    content_at,
    git,
    invert_changes,
    materialize,
    project_path_parts,
    project_target,
    read_json,
    replay_changes,
    require_committed_entry,
    resolved_project_path,
    safe_path,
    snapshot,
    source_limit_for_existing,
    tracked,
    trial_content_at,
    write_json,
)
from .pytest_runtime import (
    pytest_wait_key,
    recover_initial_pytest,
    reverify_pytest,
    runtime_evidence,
    waiting_pytest_signals,
)
from .sandbox import ProbeResult, SandboxError, run_probe
from .trial_location import register_trial_worktree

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
    requires_loopback: NotRequired[Literal[True]]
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
    automatic: NotRequired[bool]
    checks: NotRequired[list[str]]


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
    before_fingerprint: NotRequired[str]
    proposer: NotRequired[ProposalSource | None]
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
    proposal: NotRequired[Proposal]


class WaitingProposal(TypedDict):
    check: str
    host: str | None


class ProposalWait(TypedDict):
    basis: str
    events: dict[str, WaitingProposal]


class ReviewFeedback(TypedDict):
    base: str
    round: int
    check: str
    area: str
    decision: Literal["accepted", "rejected"]
    reason: str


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
    legacy_feedback_restored: NotRequired[bool]
    calls_today: int
    feedback: list[str]
    review_feedback: NotRequired[list[ReviewFeedback]]
    activity: str
    pytest_baseline: NotRequired[dict[str, dict[str, Any]]]
    project_map: NotRequired[dict[str, object]]
    contract_sha256: NotRequired[str]
    guard_collisions: NotRequired[list[dict[str, str]]]
    pause_reason: NotRequired[str]
    inconclusive: NotRequired[dict[str, str]]
    observations: NotRequired[dict[str, CheckEvidence]]
    observation_count: NotRequired[int]
    pytest_runtime_protected: NotRequired[list[str]]
    pytest_inventory_mismatches: NotRequired[dict[str, str]]
    pytest_recheck_attempts: NotRequired[dict[str, str]]
    pytest_wait: NotRequired[dict[str, str]]
    inspection_only: NotRequired[str]
    requested_goal: NotRequired[str | None]
    deferred: NotRequired[dict[str, list[str]]]
    inherited_guards: NotRequired[list[str]]
    appended_checks: NotRequired[list[str]]
    successor: NotRequired[str]
    predecessor: NotRequired[str]
    inherited_signal_ids: NotRequired[list[str]]
    revision_notice: NotRequired[dict[str, str]]
    rejected_checks: NotRequired[list[str]]
    rejected_areas: NotRequired[list[str]]
    auto_discovery: NotRequired[bool]
    focus: NotRequired[str]
    structure_note: NotRequired[str]
    follow_head: NotRequired[bool]
    controller_installation: NotRequired[str | None]
    verifying: NotRequired[PendingVerification]
    proposal_wait: NotRequired[ProposalWait]


def now() -> str:
    return datetime.now(UTC).isoformat()


def token(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", value):
        raise LoopError(f"Invalid identifier: {value!r}")
    return value


def load_settings(path: Path) -> Settings:
    return validate_settings(read_json(path))


def _set_loopback_requirement(check: Check, requested: object) -> None:
    if type(requested) is not bool:
        raise LoopError(f"Check {check['id']} needs a boolean requires_loopback.")
    if requested is False:
        return
    if "platform" in check:
        raise LoopError(f"Check {check['id']} can require loopback only for a command verifier.")
    check["requires_loopback"] = True
    check.setdefault("inconclusive_exit", 77)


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
        _set_loopback_requirement(check, item.get("requires_loopback", False))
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
    if "area" in check:
        context["review_feedback"] = [
            note for note in state.get("review_feedback", []) if note["area"] == check["area"]
        ]
    return context


def _record_review_feedback(
    state: State, row: Round, reason: str | None, decision: Literal["accepted", "rejected"]
) -> None:
    if reason is None:
        return
    if "area" not in row:
        if decision == "accepted":
            raise LoopError("Use accept without a reason for rounds without a visual area.")
        state["feedback"].append(reason[:1000])
        return
    state.setdefault("review_feedback", []).append({
        "base": state["base"],
        "round": row["number"],
        "check": row["check"],
        "area": row["area"],
        "decision": decision,
        "reason": reason[:1000],
    })


def _require_review_for_changed_preview(state: State, row: Round, previous_preview: str | None) -> None:
    if row["status"] != "reviewed" or same_comparison(previous_preview, row.get("preview_html")):
        return
    row["status"] = "pending"
    if "review_feedback" in state:
        accepted = (state["base"], row["number"], "accepted")
        state["review_feedback"] = [
            note for note in state["review_feedback"]
            if (note["base"], note["round"], note["decision"]) != accepted
        ]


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


def _wait_for_local_capacity(step: Callable[[Engine, Proposer], bool]) -> Callable[[Engine, Proposer], bool]:
    @wraps(step)
    def run(engine: Engine, propose: Proposer) -> bool:
        if monotonic() < engine._local_retry_at:
            return False
        try:
            return step(engine, propose)
        except (LocalAdmissionError, LocalBudgetError) as error:
            engine.defer_local_work(error)
            return False

    return run


class Engine:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        self.worktree = self.directory / "worktree"
        self.state_path = self.directory / "state.json"
        self.inbox = self.directory / "signals"
        self._checked_wait_basis = ""
        self._local_retry_at = 0.0
        self._retried_entry_discovery = False
        self._checked_initial_pytest = False
        self._pytest_attempts: set[tuple[str, str]] = set()
        self._pytest_pending: set[str] = set()
        self._pytest_guard_pending: set[str] = set()
        self._pytest_wait: set[str] = set()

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
        self.signal("startup", "startup", "Check the project from its initial version.", automatic=True)

    def _create_worktree(self, root: Path, base: str) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        try:
            self.inbox.mkdir(mode=0o700)
            with local_budget(self.directory) as budget:
                self._checkout_trial(root, base, budget)
            register_trial_worktree(self.worktree, root)
        except (LoopError, LocalAdmissionError, LocalBudgetError, OSError, ValueError, subprocess.TimeoutExpired):
            shutil.rmtree(self.directory)
            raise

    def _checkout_trial(self, root: Path, base: str, budget: LocalBudget) -> None:
        object_format = git(root, "rev-parse", "--show-object-format").strip()
        git(
            self.directory, "init", "--quiet", "--template=",
            f"--object-format={object_format}", str(self.worktree),
        )
        git(
            self.worktree, "fetch", "--quiet", "--depth=1", "--no-tags",
            "--no-write-fetch-head", "--", str(root), base, budget=budget,
        )
        if git(root, "config", "--bool", "--default=true", "--get", "core.symlinks").strip() == "false":
            git(self.worktree, "config", "core.symlinks", "false")
        git(self.worktree, "switch", "--quiet", "--detach", base, budget=budget)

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
        from .updates import inherited_signal_ids, linked_successor

        token(event_id.removeprefix("_") if automatic else event_id)
        kind = token(kind)
        self.load()
        engine = self
        while True:
            with engine.signal_route():
                state = engine.load()
                if not state.get("successor"):
                    if event_id != "startup" and event_id in inherited_signal_ids(engine, state):
                        return False
                    return engine._enqueue(event_id, kind, message, automatic=automatic)
            engine = linked_successor(engine, state)

    def _enqueue(self, event_id: str, kind: str, message: str, *, automatic: bool) -> bool:
        event: Event = {
            "id": event_id,
            "kind": kind,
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
        evidence, stale = runtime_evidence(state)
        review_feedback = state.get("review_feedback", [])
        return {
            "state_directory": str(self.directory),
            "worktree": str(self.worktree),
            "successor": state.get("successor"),
            "predecessor": state.get("predecessor"),
            "revision_notice": revision_reproduction_status(self.revision_notice(state), evidence),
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
            "pytest_runtime_pending": stale,
            "inspection_only": state.get("inspection_only", ""),
            "check_evidence": evidence,
            "worktree_write_pending": bool(state.get("pending_write")),
            "inconclusive_checks": unconfirmed_checks(evidence),
            "last_processed_signal": next(reversed(_processed_signals(state)), None),
            "repository_scan_coverage": prior_scan_coverage(self.directory),
            "project_map": self.map_with_changes(state),
            "feedback": [*state["feedback"], *(note["reason"] for note in review_feedback)],
            "review_feedback": review_feedback,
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
        from .updates import pending_legacy_daily_feedback

        processed = set(_processed_signals(state))
        pending = [
            cast(Event, read_json(path))
            for path in self.inbox.glob("*.json")
            if path.stem not in processed
        ]
        pending.extend(pending_legacy_daily_feedback(self, state))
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
            trial_content_at(self.worktree, name) != change["after"] for name, change in expected.items()
        ):
            raise LoopError(
                "The trial worktree contains manual changes. Preserve them before resuming."
            )

    def _prepare_pytest_runtime(self, state: State) -> None:
        if not self._checked_initial_pytest:
            if recover_initial_pytest(self, state):
                state["contract_sha256"] = contract_digest(state["settings"])
                self.activity(state, "First pytest inventory recovered. The original signals are queued.")
            self._checked_initial_pytest = True
        stale, checked = reverify_pytest(self, state, self._pytest_attempts)
        guarded_stale = stale & self.guards(state)
        if stale != self._pytest_pending or guarded_stale != self._pytest_guard_pending:
            self._pytest_wait.clear()
        self._pytest_pending = stale
        self._pytest_guard_pending = guarded_stale
        if checked:
            state["contract_sha256"] = contract_digest(state["settings"])
            self.save(state)

    def _retry_entry_discovery(self, state: State) -> None:
        entry = state.get("selected_entry")
        if (
            self._retried_entry_discovery or not entry or not state.get("auto_discovery")
            or state["settings"]["checks"] or state.get("pause_reason")
        ):
            return
        root, base = Path(state["repo"]), state["base"]
        discovered, reason = _initial_settings(root, base, None, entry)
        if reason:
            state["inspection_only"] = reason
        else:
            settings: Settings = {**state["settings"], "allow": [escape(entry)], "checks": discovered["checks"]}
            settings["goal"] = _trial_goal(state.get("requested_goal"), discovered["goal"])
            self._freeze_first_checks(state, settings)
            self.activity(state, "Entry checks discovered. The original signals are queued.")
        self._retried_entry_discovery = True

    def _freeze_first_checks(self, state: State, settings: Settings) -> None:
        from .pytest_checks import freeze_pytest

        self.ensure_baseline(state)
        root, base = Path(state["repo"]), state["base"]
        reports = freeze_pytest(root, base, state["tracked"], settings, automatic=False)
        if state.get("focus") == "structure":
            settings, state["structure_note"] = _structure_settings(
                root, base, settings, True, settings["goal"]
            )
        state["settings"] = settings
        state["pytest_baseline"] = reports
        state["contract_sha256"] = contract_digest(settings)
        state["processed"] = []
        state["inspection_only"] = ""

    def _wait_for_entry_checks(self, state: State) -> bool:
        self._retry_entry_discovery(state)
        if not state.get("inspection_only"):
            return False
        reason = (
            f"Inspection only: {state['inspection_only']} "
            "Signals stay queued until checks are available."
        )
        if state["activity"] != reason:
            self.activity(state, reason)
        return True

    def defer_local_work(self, error: Exception) -> None:
        state = self.load()
        if isinstance(error, LocalBudgetError):
            state["pause_reason"] = RESOURCE_PAUSE_PREFIX + str(error)
            self.activity(state, f"Paused local work; queued work is preserved. {error}")
            return
        self._local_retry_at = monotonic() + 10
        reason = f"Waiting for local resources; work remains queued. {error}"
        if state["activity"] != reason:
            self.activity(state, reason)

    @_wait_for_local_capacity
    def step(self, propose: Proposer) -> bool:
        from .updates import restore_legacy_daily_feedback

        state = self.load()
        self.recover(state)
        if state.get("successor"):
            return False
        if state.get("inspection_only") and self._wait_for_entry_checks(state):
            return False
        if state.get("pause_reason"):
            return False
        restore_legacy_daily_feedback(self, state)
        self._prepare_pytest_runtime(state)
        if state.get("verifying") and self._resume_verification(state):
            return True
        queue = self.events(state)
        if not queue:
            self._wait_for_signals(state)
            return False
        settings = state["settings"]
        if self._review_queue_full(state):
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
        waiting = self._pytest_pending.intersection(item["id"] for item in candidates)
        runnable = [item for item in candidates if item["id"] not in waiting]
        if self._investigate_signal(state, event, runnable, propose):
            return self._unblocked_event(state, queue) is not None
        self._defer_area_checks(state, event)
        return self._finish_checked_signal(state, event["id"], waiting)

    def _wait_for_signals(self, state: State) -> None:
        if not state.get("verifying"):
            self.activity(state, "Waiting for a new signal.")

    @staticmethod
    def _review_queue_full(state: State) -> bool:
        if state.get("verifying"):
            return False
        pending = sum(row["status"] == "pending" for row in state["rounds"])
        return pending >= state["settings"]["max_pending"]

    @staticmethod
    def _defer_area_checks(state: State, event: Event) -> None:
        pending_areas = {row.get("area") for row in state["rounds"] if row["status"] == "pending"}
        for item in state["settings"]["checks"]:
            if "area" in item and item["area"] in pending_areas and applies_to(item, event["kind"]):
                deferred = state.setdefault("deferred", {}).setdefault(item["area"], [])
                if event["id"] not in deferred:
                    deferred.append(event["id"])

    def _investigate_signal(
        self, state: State, event: Event, checks: list[Check], propose: Proposer
    ) -> bool:
        if not checks:
            return False
        names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
        focus = state.get("focus", "repairs")
        with snapshot(self.worktree, self.snapshot_paths(state, names)) as baseline:
            return any(
                self.investigate(state, event, baseline, names, check, propose)
                for check in sorted(checks, key=lambda item: _check_focus(item) != focus)
            )

    def _finish_checked_signal(self, state: State, event_id: str, waiting: set[str]) -> bool:
        if waiting:
            self._remember_pytest_wait(state, event_id)
            if not state.get("verifying"):
                self.activity(state, "Waiting for pytest revalidation. The signal is still queued.")
            return self._unblocked_event(state, self.events(state)) is not None
        state["processed"].append(event_id)
        state.get("pytest_wait", {}).pop(event_id, None)
        if state.get("verifying"):
            self.save(state)
            return self._unblocked_event(state, self.events(state)) is not None
        self.activity(
            state,
            self._proposal_wait_message(state["proposal_wait"]["events"])
            or (
                "Waiting for runnable verification; see inconclusive_checks."
                if unconfirmed_checks(check_evidence(state))
                else "Signal checked; waiting for new evidence."
            ),
        )
        return self._unblocked_event(state, self.events(state)) is not None

    def _unblocked_event(self, state: State, queue: list[Event]) -> Event | None:
        waiting = set(state["proposal_wait"]["events"]) | self._pytest_wait
        return next((event for event in queue if event["id"] not in waiting), None)

    def _remember_pytest_wait(self, state: State, event_id: str) -> None:
        self._pytest_wait.add(event_id)
        key = pytest_wait_key(state)
        if key is not None:
            state["pytest_wait"] = {
                **{name: recorded for name, recorded in state.get("pytest_wait", {}).items() if recorded == key},
                event_id: key,
            }

    def ready_signals(self, propose: Proposer) -> bool:
        """Read whether a hook can advance work without retrying a known wait."""
        state = self.load()
        paused = (state.get("successor"), state.get("inspection_only"), state.get("pause_reason"))
        if any(paused) or self._review_queue_full(state):
            return False
        waiting = waiting_pytest_signals(state)
        if (pending := state.get("verifying")) and pending["row"]["event"] not in waiting:
            return True
        if state["pending_write"]:
            return True
        queue = [event for event in self.events(state) if event["id"] not in waiting]
        return self._ready_event(state, queue, propose) is not None

    def _refresh_proposal_wait(self, state: State) -> ProposalWait:
        day = now()[:10]
        if state["budget_day"] != day:
            state["budget_day"], state["calls_today"] = day, 0
        # Recording an independent check does not invalidate a failure already observed.
        inputs = {
            key: value for key, value in state.items()
            if key not in {
                "processed", "activity", "inconclusive", "observations", "observation_count",
                "inherited_guards", "proposal_wait", "pytest_wait", "pytest_recheck_attempts",
            }
        }
        basis = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        saved = state.get("proposal_wait")
        if saved is None or saved["basis"] != basis:
            saved = state["proposal_wait"] = {"basis": basis, "events": {}}
        elif saved["events"] and self._checked_wait_basis != basis:
            self.ensure_baseline(state)
        self._checked_wait_basis = basis
        return saved

    def _ready_event(self, state: State, queue: list[Event], propose: Proposer) -> Event | None:
        if not queue:
            return None
        waiting = self._refresh_proposal_wait(state)
        pending = {event["id"] for event in queue}
        unavailable = missing_proposal_host(propose)
        waiting["events"] = {
            event_id: entry for event_id, entry in waiting["events"].items()
            if event_id in pending and (entry["host"] is None or entry["host"] == unavailable)
        }
        return self._unblocked_event(state, queue)

    def _defer_proposal(self, state: State, event_id: str, check: str, propose: Proposer) -> bool:
        waiting = (self._pytest_pending & self.guards(state)) | self._pending_pytest_checks(state)
        if waiting:
            self._remember_pytest_wait(state, event_id)
            if not state.get("verifying"):
                self.activity(
                    state,
                    f"Waiting for pytest revalidation of {', '.join(sorted(waiting))}. The signal is still queued.",
                )
            return True
        host = None
        if state["calls_today"] < state["settings"]["max_calls_per_day"]:
            host = missing_proposal_host(propose)
            if host is None:
                return False
        events = state["proposal_wait"]["events"]
        events[event_id] = {"check": check, "host": host}
        self.activity(state, self._proposal_wait_message(events))
        return True

    @staticmethod
    def _proposal_wait_message(waiting: dict[str, WaitingProposal]) -> str:
        if not waiting:
            return ""
        event_id, entry = next(iter(waiting.items()))
        check, host = entry["check"], entry["host"]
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
        if covered_handoff_check(state, event, check):
            return False
        before = self.read_baseline(state, event, root, check)
        if before is None:
            return False
        if passed(before, check):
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
        evidence = probe_fingerprint(before)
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
        return run_probe(
            root, tuple(check["argv"]), check["stdin"], settings["check_timeout"],
            requires_loopback=check.get("requires_loopback", False),
        )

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
    def committed_guards(state: State) -> set[str]:
        return set(state.get("inherited_guards", [])) | {
            name for name, item in state.get("observations", {}).items() if committed_pass(item)
        }

    @staticmethod
    def guards(state: State) -> set[str]:
        return Engine.committed_guards(state) | {
            check_id
            for row in state["rounds"]
            if row["status"] in {"pending", "reviewed"}
            for check_id in row["verified_checks"]
        }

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
            limit = _proposal_source_limit(check, name)
            value = content_at(root, name, max_bytes=limit)
            if value is None:
                continue
            total += len(value.encode())
            if total > (MAX_TRIAL_SOURCE_BYTES if limit == MAX_TRIAL_SOURCE_BYTES else 125_000):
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
            proposal = self._call_proposer(
                state,
                propose,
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
                    "observed": probe_text(before),
                    "protected_checks": sorted(protected),
                    "prior_checks_needing_fresh_evidence": self.revision_notice(state).get(
                        "changed_or_unconfirmed_checks"
                    ),
                    "changed_verifiers": state.get("revision_notice", {}).get("changed_verifiers"),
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
        except (LoopError, OSError, ValueError) as error:
            self.fail(state, failure_key, str(error))
            return
        row: Round = {
            "number": len(state["rounds"]) + 1,
            "check": check["id"],
            "event": event["id"],
            "signal": event,
            "summary": proposal["summary"][:1000],
            "before": probe_text(before),
            "before_fingerprint": probe_fingerprint(before),
            "proposer": proposal_source(propose),
            "verified_checks": sorted(protected | {check["id"]}),
            "changes": [],
            "status": "pending",
            "verification": {},
            "contract_sha256": contract_digest(settings),
        }
        state["verifying"] = {
            "row": row,
            "failure_key": failure_key,
            "protected": sorted(protected),
            "proposal": proposal,
        }
        self._verify_saved_proposal(state, baseline)

    def _call_proposer(
        self, state: State, propose: Proposer, context: dict[str, object], timeout: float
    ) -> Proposal:
        try:
            return propose(context, timeout)
        except LocalAdmissionError:
            state["calls_today"] -= 1
            self.save(state)
            raise

    def _verify_saved_proposal(self, state: State, baseline: Path) -> None:
        pending = state["verifying"]
        check_id = pending["row"]["check"]
        try:
            self.activity(state, f"Verifying the proposal for {check_id}.")
        except UnicodeEncodeError:
            self.fail(state, pending["failure_key"], "Proposal text is not valid UTF-8.")
            return
        if self._verification_ready(state):
            self._continue_verification(state, baseline)

    def _pending_pytest_checks(self, state: State) -> set[str]:
        pending = state.get("verifying")
        if pending is None:
            return set()
        required = set(pending["row"]["verified_checks"]) | self.guards(state)
        return self._pytest_pending & required

    def _verification_ready(self, state: State) -> bool:
        pending = state["verifying"]
        row = pending["row"]
        if waiting := self._pending_pytest_checks(state):
            recorded = state.get("pytest_wait", {}).get(row["event"])
            self._remember_pytest_wait(state, row["event"])
            reason = (
                f"Waiting for pytest revalidation of {', '.join(sorted(waiting))} "
                "before verifying the saved proposal."
            )
            if state["activity"] != reason:
                self.activity(state, reason)
            elif state.get("pytest_wait", {}).get(row["event"]) != recorded:
                self.save(state)
            return False
        # A baseline recheck can promote a guard while this proposal waits.
        protected = set(pending["protected"]) | self.guards(state)
        pending["protected"] = sorted(protected)
        row["verified_checks"] = sorted(set(row["verified_checks"]) | protected)
        digest = contract_digest(state["settings"])
        if row.get("contract_sha256") != digest:
            row["verification"] = {}
            row["contract_sha256"] = digest
        return True

    def _resume_verification(self, state: State) -> bool:
        if not self._verification_ready(state):
            return False
        self.ensure_baseline(state)
        names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
        with snapshot(self.worktree, self.snapshot_paths(state, names)) as baseline:
            self._continue_verification(state, baseline)
        return True

    def _continue_verification(self, state: State, baseline: Path) -> None:
        pending = state["verifying"]
        if "proposal" in pending:
            row = pending["row"]
            settings = state["settings"]
            check = next(item for item in settings["checks"] if item["id"] == row["check"])
            try:
                row["changes"] = proposal_changes(baseline, pending["proposal"], settings, check)
            except (LoopError, OSError, ValueError) as error:
                self.fail(state, pending["failure_key"], str(error))
                return
            del pending["proposal"]
            self.save(state)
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
                        f"Independent check failed: {key}.\n{probe_text(result)}",
                        {item["path"] for item in changes} if key in pending["protected"] else None,
                    )
                    return
                verification[key] = probe_text(result)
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
        pending = state.pop("verifying", None)
        count = state["failures"].get(key, 0) + 1
        state["failures"][key] = count
        suffix = " This candidate is cooling down." if count >= 2 else ""
        detail = excerpt(reason.encode("utf-8", "replace").decode("utf-8"), 3300)
        message = f"{key.split(':', 1)[0]} failed: {detail}{suffix}"
        if pending is not None:
            summary = pending["row"]["summary"].encode("utf-8", "replace").decode("utf-8")
            message += f"\nRejected proposal summary: {excerpt(summary, 300)}"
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
            "proposer": row.get("proposer"),
            "missing_check_outputs": sorted(set(row["verified_checks"]) - row.get("verification", {}).keys()),
            **{key: value for key, value in row.items() if key not in {"summary", "preview_html", "proposer"}},
        }

    def preview(self, number: int, *, language: str = "en") -> Path:
        rows = self.load()["rounds"]
        if not 1 <= number <= len(rows) or "preview_html" not in rows[number - 1]:
            raise LoopError("Choose a round with a visual preview.")
        target = self.directory / f"round-{number}-preview.html"
        target.write_text(
            reopen_comparison(rows[number - 1]["preview_html"], language=language), encoding="utf-8",
        )
        return target

    def configure(
        self,
        goal: str | None,
        daily: int | None,
        pending: int | None,
        *,
        model: str | None = None,
        host: str | None = None,
        focus: str | None = None,
    ) -> None:
        adjust_settings = any(value is not None for value in (goal, daily, pending, model, host))
        if not adjust_settings and focus is None:
            raise LoopError("Specify a trial goal, direction, host, model or limit.")
        _validate_trial_configuration(goal, daily, pending, host, model, focus)
        with self.controller():
            state = self.load()
            if focus is not None:
                _change_trial_focus(state, focus)
            if goal is not None:
                state["settings"]["goal"] = goal
                state["requested_goal"] = goal
            if daily is not None:
                state["settings"]["max_calls_per_day"] = daily
            if pending is not None:
                state["settings"]["max_pending"] = pending
            _configure_proposer(state["settings"], host, model)
            message = "Trial settings updated." if focus is None else f"Next proposal will prioritize {focus}."
            self.activity(state, message)

    def configure_initial_checks(self, path: Path) -> None:
        """Freeze the first explicit scope and checks of a whole-project trial."""
        raw = read_json(path)
        if not isinstance(raw, dict):
            raise LoopError("Configuration must contain a text goal.")
        with self.controller():
            state = self.load()
            previous = state["settings"]
            existing_work = (
                state.get("successor"), previous["checks"], previous["allow"],
                state["rounds"], state.get("verifying"), state["pending_write"],
            )
            if not state.get("inspection_only") or state.get("selected_entry") or any(existing_work):
                raise LoopError("Initial configuration requires a whole-project trial without frozen checks.")
            settings = validate_settings({**previous, "goal": None, **raw})
            declared = _declared_initial_edit_paths(settings)
            if settings.get("host") != previous.get("host", "codex") and "model" not in raw:
                settings["model"] = None
            settings["goal"] = _trial_goal(state.get("requested_goal"), settings["goal"])
            self._freeze_first_checks(state, settings)
            _require_initial_edit_target(state["settings"], self.worktree, set(state["tracked"]), declared)
            state["auto_discovery"] = False
            self.activity(state, "Initial verification configured. The original signals are queued.")

    def add_check(self, path: Path) -> None:
        """Extend the frozen contract without replacing any prior expectation."""
        raw = read_json(path)
        with self.controller():
            state = self.load()
            if state.get("successor"):
                raise LoopError("Add a check to an active trial with an approved edit scope.")
            if state.get("verifying") or state["pending_write"]:
                raise LoopError("Finish the current verification with run before adding a check.")
            settings = _settings_for_added_check(state)
            self.ensure_baseline(state)
            appended, reports = _prepare_appended_check(state, settings, raw)
            check_id = appended["id"]
            modified = {name.casefold() for name in effective_changes(state["rounds"])}
            if modified.intersection(verifier_paths(appended, self.worktree)):
                raise LoopError("A check cannot use a verifier file modified by an active round.")
            settings["checks"] = [*settings["checks"], appended]
            state["settings"] = settings
            for test, report in reports.items():
                state.setdefault("pytest_baseline", {}).setdefault(test, report)
            state["contract_sha256"] = contract_digest(settings)
            state.setdefault("appended_checks", []).append(check_id)
            if state.get("inspection_only"):
                _require_initial_edit_target(
                    settings, self.worktree, set(state["tracked"]), _declared_initial_edit_paths(settings)
                )
                state["processed"] = []
                state["inspection_only"] = ""
                self.activity(state, f"Added frozen check {check_id}. The original signals are queued.")
            else:
                self.activity(state, f"Added frozen check {check_id}. Queue a matching signal to run it.")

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
        self, replay: Path, settings: Settings, required: set[str], recorded: set[str]
    ) -> tuple[dict[str, str], ReplayFailure | None]:
        checks = _require_replay_checks(settings, required | recorded)

        def probe(item: Check) -> ProbeResult:
            return self.check(replay, item, settings)

        verification: dict[str, str] = {}
        for name, item in checks.items():
            if name not in required:
                continue
            result = _probe_for_replay(item, probe)
            if not passed(result, item):
                return verification, {
                    "reason": "check-failed", "check": name, "observed": probe_text(result)
                }
            verification[name] = probe_text(result)
        return verification, None

    def _apply_replayed_round(
        self, replay: Path, settings: Settings, row: Round, changes: list[Change],
        required: set[str], *, refresh_preview: bool,
    ) -> ReplayFailure | None:
        primary = _require_replay_checks(settings, {row["check"]})[row["check"]]
        if changes != row["changes"] and (failure := _rebased_scope_failure(replay, settings, primary, changes)):
            return failure
        preview = primary.get("preview") if refresh_preview else None
        before = render(replay, preview, settings["check_timeout"]) if preview else ""
        materialize(replay, changes)
        verification, failure = self._replay_verification(
            replay, settings, required, set(row["verified_checks"]),
        )
        if failure is None and preview:
            failure = _refresh_replayed_preview(replay, settings, row, preview, before)
        if failure:
            materialize(replay, invert_changes(changes))
            return failure
        row["changes"] = changes
        row["verification"] = verification
        return None

    def review(
        self, number: int, reject_reason: str | None, *, accept_reason: str | None = None
    ) -> None:
        with self.controller():
            state = self.load()
            self.recover(state)
            self.ensure_baseline(state)
            if state.get("verifying"):
                raise LoopError("Finish verification with run before reviewing prior rounds.")
            rows = state["rounds"]
            if not 1 <= number <= len(rows) or rows[number - 1]["status"] != "pending":
                raise LoopError("Choose a pending round.")
            chosen = rows[number - 1]
            area = chosen.get("area")
            if area:
                for event_id in state.get("deferred", {}).pop(area, []):
                    if event_id in state["processed"]:
                        state["processed"].remove(event_id)
            if reject_reason is None:
                _record_review_feedback(state, chosen, accept_reason, "accepted")
                chosen["status"] = "reviewed"
                self.activity(state, f"Round {number} marked reviewed in the local worktree.")
                return
            previous = effective_changes(rows)
            chosen["status"] = "rejected"
            _record_review_feedback(state, chosen, reject_reason, "rejected")
            settings = state["settings"]
            names = set(state["tracked"]) | set(previous)
            with snapshot(self.worktree, self.snapshot_paths(state, names)) as replay:
                materialize(replay, invert_changes(previous.values()))
                active = self.committed_guards(state)
                applied: list[int] = []
                review_event = f"reject-{number}"

                def observe(item: Check) -> ProbeResult:
                    return self.observe_at(state, review_event, replay, item, applied)

                for row in rows:
                    if row["status"] not in {"pending", "reviewed"}:
                        continue
                    changes, conflicts = replay_changes(replay, row["changes"])
                    if conflicts:
                        row["replay_failure"] = {"reason": "source-changed", "paths": conflicts}
                        row["status"] = "blocked"
                        continue
                    required = active | {row["check"]}
                    original_event = self.round_event(row)
                    event_kind = original_event["kind"] if original_event else None
                    # Older rounds recorded only repair checks. The original signal recovers
                    # the applicable checks without changing the saved trial format.
                    recorded = set(row["verified_checks"])
                    candidates = recorded | {
                        item["id"] for item in settings["checks"] if applies_to(item, event_kind)
                    }
                    candidates.update(state.get("appended_checks", []))
                    required.update(
                        self.passing_checks(
                            replay,
                            settings,
                            candidates - required,
                            read=partial(_probe_for_replay, probe=observe, previously_verified=recorded),
                        )
                    )
                    previous_preview = row.get("preview_html")
                    failure = self._apply_replayed_round(
                        replay, settings, row, changes, required, refresh_preview=row["number"] > number,
                    )
                    if failure:
                        row["replay_failure"] = failure
                        row["status"] = "blocked"
                        continue
                    _require_review_for_changed_preview(state, row, previous_preview)
                    row["verification_order"] = observation_order(state)
                    row["verification_event"] = review_event
                    row["verified_checks"] = sorted(required)
                    applied.append(row["number"])
                    active.update(required)
                updated = effective_changes(rows)
                state["pending_write"] = [
                    {
                        "path": path,
                        "before": trial_content_at(self.worktree, path),
                        "after": trial_content_at(replay, path),
                    }
                    for path in sorted(previous.keys() | updated.keys())
                ]
            self.activity(
                state, f"Round {number} rejected. See round status for replay results."
            )
            self.recover(state)


def _require_replay_checks(settings: Settings, required: set[str]) -> dict[str, Check]:
    checks = {item["id"]: item for item in settings["checks"]}
    missing = sorted(required - checks.keys())
    if missing:
        raise LoopError(
            "Cannot complete rejection while required checks are missing. "
            f"Before retrying, restore {', '.join(missing)} to the verification configuration."
        )
    return checks


def _rebased_scope_failure(
    replay: Path, settings: Settings, check: Check, changes: list[Change]
) -> ReplayFailure | None:
    forbidden = sorted(
        item["path"] for item in changes if not editable(item["path"], settings, check, root=replay)
    )
    if forbidden:
        return {"reason": "source-changed", "paths": forbidden}
    try:
        validate_platform_edit(check.get("platform", {}), changes)
    except LoopError as error:
        return {"reason": "check-failed", "check": check["id"], "observed": str(error)}
    return None


def _refresh_replayed_preview(
    replay: Path, settings: Settings, row: Round, command: list[str], before: str
) -> ReplayFailure | None:
    after = render(replay, command, settings["check_timeout"])
    if before == after:
        return {
            "reason": "check-failed",
            "check": row["check"],
            "observed": "The rendered preview did not change during replay.",
        }
    row["preview_html"] = comparison(before, after)
    return None


def _probe_for_replay(
    check: Check, probe: Callable[[Check], ProbeResult], *, previously_verified: set[str] | None = None
) -> ProbeResult:
    if previously_verified is not None and check["id"] not in previously_verified:
        return probe(check)
    try:
        result = probe(check)
        if result_kind(result, check["stdout"], "inconclusive_exit" in check) != "inconclusive":
            return result
        detail = probe_text(result)
    except SandboxError as error:
        detail = str(error)
    raise LoopError(
        f"Cannot complete rejection because {check['id']} could not be verified.\n"
        f"{detail}\nRetry from an environment that can run the original checks."
    )


def _declared_initial_edit_paths(settings: Settings) -> set[str]:
    scopes = [settings["allow"], *(check.get("edit_paths", []) for check in settings["checks"])]
    paths: set[str] = set()
    for scope in scopes:
        for pattern in scope:
            try:
                project_path_parts(pattern)
            except LoopError as error:
                raise LoopError(f"{error}. Use paths or patterns relative to the project root.") from error
            # A pattern that round-trips through escape() names one literal path.
            name = re.sub(r"\[([*?\[])\]", r"\1", pattern)
            if escape(name) == pattern:
                paths.add(name)
    return paths


def _creatable_source(root: Path, name: str) -> bool:
    try:
        path = safe_path(root, name)
        parent = next(parent for parent in path.parents if parent.exists())
        return not path.exists() and parent.is_dir()
    except (LoopError, OSError, StopIteration):
        return False


def _planned_edit_targets(settings: Settings, root: Path, declared: set[str]) -> set[str]:
    planned: set[str] = set()
    for name in sorted(declared):
        if not any(editable(name, settings, check, root=root) for check in settings["checks"]):
            continue
        if not _creatable_source(root, name):
            raise LoopError(f"Cannot create source file {name!r}. Choose a new path under a directory.")
        planned.add(name)
    return planned


def _require_initial_edit_target(
    settings: Settings, root: Path, tracked: set[str], declared: set[str]
) -> None:
    planned = _planned_edit_targets(settings, root, declared - tracked)
    usable = False
    for check in settings["checks"]:
        try:
            sources = Engine.sources(root, tracked, settings, check)
        except (LoopError, OSError, UnicodeError) as error:
            raise LoopError(
                f"Cannot read the allowed sources for check {check['id']!r}. "
                f"Narrow its edit paths. {error}"
            ) from error
        usable |= bool(sources or any(editable(name, settings, check, root=root) for name in planned))
    if not usable:
        raise LoopError(
            "No check can edit an approved path. Give at least one check an editable UTF-8 "
            "source file within 'allow', or name a new file explicitly under a directory."
        )


def selected_entry_scope(state: State) -> list[str]:
    entry = state.get("selected_entry")
    if not entry or not state.get("auto_discovery"):
        raise LoopError("Add a check to an active trial with an approved edit scope.")
    require_committed_entry(Path(state["repo"]), state["base"], entry)
    return [escape(entry)]


def _settings_for_added_check(state: State) -> Settings:
    settings = state["settings"]
    if not state.get("inspection_only"):
        return settings
    allow = selected_entry_scope(state)
    goal = _trial_goal(
        state.get("requested_goal"), f"Verify and improve observable behavior at {state['selected_entry']}."
    )
    return {**settings, "allow": allow, "goal": goal}


def _prepare_appended_check(
    state: State, settings: Settings, raw: object
) -> tuple[Check, dict[str, dict[str, Any]]]:
    from .pytest_checks import freeze_pytest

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


def _validate_trial_configuration(
    goal: str | None, daily: int | None, pending: int | None,
    host: str | None, model: str | None, focus: str | None,
) -> None:
    """Validate request values before acquiring the trial state lock."""
    if host is not None and host not in SUPPORTED_HOSTS:
        raise LoopError(f"Choose a supported proposal host ({', '.join(SUPPORTED_HOSTS)}).")
    if model is not None and not model.strip():
        raise LoopError("Give a nonempty model name.")
    if focus is not None and focus not in ACTIVE_FOCI:
        raise LoopError("Choose a supported investigation direction.")
    _trial_goal(goal, "")
    _validate_trial_limits(daily, pending)


def _validate_trial_limits(daily: int | None, pending: int | None) -> None:
    if daily is not None and not 1 <= daily <= 100:
        raise LoopError("The daily call limit must be between 1 and 100.")
    if pending is not None and not 1 <= pending <= 20:
        raise LoopError("The pending round limit must be between 1 and 20.")


def _change_trial_focus(state: State, focus: str) -> None:
    if state.get("successor"):
        raise LoopError("Change focus in the active trial.")
    if state.get("focus") == "structure":
        raise LoopError("Structural trials use a fixed verifier. Start a separate trial to change direction.")
    state["focus"] = focus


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



def _proposal_source_limit(check: Check, path: str) -> int:
    if not check.get("platform") and check.get("edit_paths") == [path] and not has_magic(path):
        return MAX_TRIAL_SOURCE_BYTES
    return MAX_SOURCE_BYTES


def _checked_proposal_original(root: Path, check: Check, path: str, value: str) -> str | None:
    limit = _proposal_source_limit(check, path)
    original = content_at(root, path, max_bytes=limit)
    limit = min(limit, source_limit_for_existing(len((original or "").encode())))
    if not isinstance(value, str) or len(value.encode()) > limit:
        raise LoopError(f"Proposal exceeded the UTF-8 source file size limit: {path}")
    return original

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
        original = _checked_proposal_original(root, check, name, value)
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
