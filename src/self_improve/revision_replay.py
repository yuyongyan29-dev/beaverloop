"""Recheck previously reviewed edits when only the source commit identity changes."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .check_evidence import probe_fingerprint, probe_text, result_kind
from .engine import Check, Engine, Round, Settings, State, editable, effective_changes
from .native_checks import validate_platform_edit
from .preview import same_comparison
from .project import LoopError, snapshot, trial_content_at
from .pytest_runtime import (
    pytest_implementation,
    validate_frozen_pytest_inputs,
    without_pytest_runtime,
)
from .sandbox import ProbeResult, SandboxError


def _require_applicable_changes(root: Path, settings: Settings, check: Check, row: Round) -> None:
    for change in row["changes"]:
        path = change["path"]
        if not editable(path, settings, check, root=root) or trial_content_at(root, path) != change["before"]:
            raise LoopError(f"The same reviewed edit cannot be applied to {path}.")
    validate_platform_edit(check.get("platform", {}), row["changes"])


def _matches_reviewed_failure(result: ProbeResult, row: Round) -> bool:
    if fingerprint := row.get("before_fingerprint"):
        return probe_fingerprint(result) == fingerprint
    # Legacy reports could clip a stream at 3500 characters, or show a shortened display.
    original = row["before"]
    if "\n[output shortened; sha256 " in original:
        return False
    if any("\nstderr: " in stream for stream in (result.stdout, result.stderr)):
        return False
    length = max(len(result.stdout), len(result.stderr))
    return length < 3500 and original == probe_text(result, limit=length)


def _require_original_failure(
    child: Engine, root: Path, settings: Settings, check: Check, row: Round,
) -> str:
    before = child.check(root, check, settings)
    if (
        result_kind(before, check["stdout"], "inconclusive_exit" in check) != "failed_once"
        or child.check(root, check, settings) != before
    ):
        raise LoopError(f"The original failure in {check['id']} was not reproduced twice.")
    if not _matches_reviewed_failure(before, row):
        raise LoopError(f"The observed failure in {check['id']} differs from the reviewed failure.")
    return probe_fingerprint(before)


def _round_for_replay(
    child: Engine, root: Path, settings: Settings, old: Round, check: Check, required: set[str],
) -> Round:
    _require_applicable_changes(root, settings, check, old)
    fingerprint = _require_original_failure(child, root, settings, check, old)
    row = deepcopy(old)
    row["before_fingerprint"] = fingerprint
    failure = child._apply_replayed_round(
        root, settings, row, old["changes"], required, refresh_preview=True,
    )
    if failure:
        detail = failure.get("observed") or "The saved edit did not pass the frozen checks."
        raise LoopError(f"Revalidation failed for {failure.get('check', check['id'])}. {detail}")
    if not same_comparison(old.get("preview_html"), row.get("preview_html")):
        raise LoopError(f"The reviewed preview for {check['id']} changed.")
    row["verified_checks"] = sorted(required)
    row.pop("replay_failure", None)
    return row


def _matching_checks(
    previous: dict[str, Check], current: dict[str, Check], names: set[str],
) -> list[Check]:
    matched: list[Check] = []
    for name in sorted(names):
        if name not in previous or name not in current:
            raise LoopError(f"The frozen check {name} is missing.")
        if without_pytest_runtime(previous[name]) != without_pytest_runtime(current[name]):
            raise LoopError(f"The frozen check {name} changed.")
        matched.append(current[name])
    return matched


def _replay_sequence(
    parent: Engine, prior: State, child: Engine, state: State, root: Path,
) -> list[Round]:
    settings = state["settings"]
    previous = {check["id"]: check for check in prior["settings"]["checks"]}
    current = {check["id"]: check for check in settings["checks"]}
    implementation = pytest_implementation(previous.values())
    required = Engine.committed_guards(prior)
    staged: list[Round] = []
    for old in prior["rounds"]:
        if old["status"] != "reviewed":
            continue
        required.update({old["check"], *old["verified_checks"]})
        matched = _matching_checks(previous, current, required)
        validate_frozen_pytest_inputs(root, matched, settings["check_timeout"], implementation)
        row = _round_for_replay(child, root, settings, old, current[old["check"]], required)
        validate_frozen_pytest_inputs(root, matched, settings["check_timeout"], implementation)
        if signal := old.get("signal") or parent.round_event(old):
            row["signal"] = signal
        staged.append(row)
    return staged


def replay_reviewed(parent: Engine, prior: State, child: Engine, state: State) -> str | None:
    """Stage a verified sequence, leaving the new baseline clean if any round fails."""
    if set(state["settings"]["allow"]) != set(prior["settings"]["allow"]):
        return "The approved edit scope changed."
    try:
        with snapshot(child.worktree, child.snapshot_paths(state, set(state["tracked"]))) as root:
            staged = _replay_sequence(parent, prior, child, state, root)
    except (LoopError, OSError, SandboxError, ValueError) as error:
        return str(error)
    state["rounds"] = staged
    state["pending_write"] = list(effective_changes(staged).values())
    return None
