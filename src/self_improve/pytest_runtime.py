"""Reverify an existing pytest contract with the installed verifier."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .check_evidence import CheckEvidence, active_rounds, check_evidence, record_probe
from .project import LoopError, snapshot
from .pytest_checks import (
    PytestInventoryMismatch,
    _runtime,
    freeze_pytest,
    missing_pytest_installation,
    verify_runtime_change,
)
from .sandbox import ProbeResult, SandboxError

if TYPE_CHECKING:
    from .engine import Check, Engine, State


def pytest_witness(check: Check) -> dict[str, Any]:
    platform = check.get("platform", {})
    if platform.get("kind") == "pytest":
        return platform
    if platform.get("kind") == "python-structure":
        return cast(dict[str, Any], platform.get("pytest", {}))
    return {}


def pytest_implementation(checks: Iterable[Check]) -> set[str]:
    return {path for check in checks for path in pytest_witness(check).get("implementation", [])}


def without_pytest_runtime(check: Check) -> Check:
    """Retain frozen case and input identities when comparing verifier upgrades."""
    comparable = deepcopy(check)
    pytest_witness(comparable).pop("runtime", None)
    return comparable


def validate_frozen_pytest_inputs(
    root: Path, checks: list[Check], timeout: int, implementation: set[str],
) -> None:
    for check in checks:
        witness = pytest_witness(check)
        if not witness:
            continue
        result = verify_runtime_change(root, witness, timeout, implementation)
        if result.returncode not in {0, 1}:
            detail = result.stdout.strip()
            raise LoopError(f"The verifier for {check['id']} did not preserve its frozen inputs. {detail}")


def _available_runtime() -> str:
    try:
        return _runtime()[2]
    except (LoopError, OSError):
        return ""


def runtime_changes(checks: list[Check]) -> tuple[str, set[str]]:
    sealed = {check["id"]: spec["runtime"] for check in checks if "runtime" in (spec := pytest_witness(check))}
    if not sealed:
        return "", set()
    installed = _available_runtime()
    if not installed:
        return "", set(sealed)
    return installed, {name for name, runtime in sealed.items() if runtime != installed}


def _initial_pytest_unavailable(state: State) -> bool:
    checks = state["settings"]["checks"]
    if state.get("focus") == "structure" or state["rounds"] or state.get("verifying"):
        return False
    return bool(checks) and all(
        check.get("platform", {}).get("kind") == "pytest" and missing_pytest_installation(pytest_witness(check))
        for check in checks
    )


def recover_initial_pytest(engine: Engine, state: State) -> bool:
    """Freeze the first inventory after an installation that ran no checks."""
    if not _initial_pytest_unavailable(state) or not _available_runtime():
        return False
    engine.ensure_baseline(state)
    settings = deepcopy(state["settings"])
    reports = freeze_pytest(
        Path(state["repo"]), state["base"], state["tracked"], settings, automatic=False,
    )
    if all(missing_pytest_installation(pytest_witness(check)) for check in settings["checks"]):
        return False
    state["settings"] = settings
    state["pytest_baseline"] = reports
    state["processed"] = []
    return True


def runtime_evidence(state: State) -> tuple[dict[str, CheckEvidence], list[str]]:
    evidence = check_evidence(state)
    _, stale = runtime_changes(state["settings"]["checks"])
    for name in stale:
        if evidence[name]["outcome"] == "passed":
            evidence[name]["current_code"] = False
            evidence[name]["stale_verifier"] = True
    return evidence, sorted(stale)


def _recheck(
    engine: Engine, root: Path, state: State, check: Check, runtime: str, implementation: set[str]
) -> tuple[Check, ProbeResult | SandboxError]:
    candidate = {**pytest_witness(check), "runtime": runtime}
    try:
        result = verify_runtime_change(root, candidate, state["settings"]["check_timeout"], implementation)
    except (LoopError, OSError, ValueError, SandboxError) as error:
        return check, SandboxError(str(error))
    if result.returncode not in {0, 1}:
        return check, result
    platform = check["platform"]
    if platform["kind"] == "pytest":
        return {**check, "platform": candidate}, result
    updated: Check = {**check, "platform": {**platform, "pytest": candidate}}
    try:
        result = engine.check(root, updated, state["settings"])
    except SandboxError as error:
        return check, error
    return (updated if result.returncode in {0, 1} else check), result


def _previous_passes(engine: Engine, state: State) -> set[str]:
    return engine.guards(state) | set(state.get("pytest_runtime_protected", [])) | {
        name for name, item in check_evidence(state).items()
        if item["outcome"] == "passed" and item.get("current_code")
    }


def _protect_previous_pass(
    check: Check, updated: Check, result: ProbeResult | SandboxError, protected: bool
) -> tuple[Check, ProbeResult | SandboxError]:
    if protected and isinstance(result, ProbeResult) and result.returncode == 1:
        return check, ProbeResult(
            77, "UNCONFIRMED a previously passing check failed after upgrade\n",
            result.stdout + result.stderr,
        )
    return updated, result


def _recheck_contracts(
    engine: Engine, state: State, current: Path, due: set[str], runtime: str
) -> tuple[set[str], set[str]]:
    checks = state["settings"]["checks"]
    rounds = [round_["number"] for round_ in active_rounds(state)]
    implementation = pytest_implementation(checks)
    protected = _previous_passes(engine, state)
    renewed: set[str] = set()
    mismatches: set[str] = set()
    for index, check in enumerate(checks):
        name = check["id"]
        if name not in due:
            continue
        updated, result = _recheck(engine, current, state, check, runtime, implementation)
        if isinstance(result, PytestInventoryMismatch):
            mismatches.add(name)
        updated, result = _protect_previous_pass(check, updated, result, name in protected)
        checks[index] = updated
        if updated is not check:
            renewed.add(name)
        record_probe(state, "pytest-runtime-recheck", updated, rounds, result, None)
    carried = set(state.get("pytest_runtime_protected", []))
    state["pytest_runtime_protected"] = sorted((carried | (protected & due)) - renewed)
    return renewed, mismatches


def _recheck_due(
    engine: Engine, state: State, runtime: str, edited_paths: AbstractSet[str],
    identities: dict[str, str], remembered: dict[str, str], attempted: set[tuple[str, str]],
) -> tuple[set[str], bool]:
    due = identities.keys() - remembered.keys()
    attempted.intersection_update((name, identities[name]) for name in due)
    due.difference_update(name for name, _ in attempted)
    if not due:
        return set(), False

    engine.ensure_baseline(state)
    names = set(state["tracked"]) | edited_paths
    with snapshot(engine.worktree, engine.snapshot_paths(state, names)) as current:
        renewed, mismatches = _recheck_contracts(engine, state, current, due, runtime)
    remembered.update((name, identities[name]) for name in mismatches)
    unconfirmed = due - renewed
    attempted.update((name, identities[name]) for name in unconfirmed - mismatches)
    # The hook stays quiet on unresolved checks. An explicit controller run may retry.
    if unconfirmed:
        state.setdefault("pytest_recheck_attempts", {}).update(
            (name, identities[name]) for name in unconfirmed
        )
    return renewed, True


def _save_inventory_mismatches(state: State, remembered: dict[str, str]) -> None:
    if remembered:
        state["pytest_inventory_mismatches"] = remembered
    else:
        state.pop("pytest_inventory_mismatches", None)


def _check_identities(
    state: State, runtime: str, changed: set[str], edits: dict[str, Any]
) -> dict[str, str]:
    from .engine import now

    # A complete receipt can still have data-dependent case IDs. Leave a daily retry.
    snapshot_key = hashlib.sha256(json.dumps(
        [runtime, state["base"], edits, now()[:10]], sort_keys=True
    ).encode()).digest()
    return {
        check["id"]: hashlib.sha256(snapshot_key + json.dumps(check, sort_keys=True).encode()).hexdigest()
        for check in state["settings"]["checks"]
        if check["id"] in changed
    }


def _frozen_recheck_due(state: State) -> bool:
    from .engine import effective_changes

    runtime, changed = runtime_changes(state["settings"]["checks"])
    if not runtime or not changed:
        return False
    identities = _check_identities(state, runtime, changed, effective_changes(state["rounds"]))
    attempted = state.get("pytest_recheck_attempts", {})
    mismatches = state.get("pytest_inventory_mismatches", {})
    return any(key not in (attempted.get(name), mismatches.get(name)) for name, key in identities.items())


def ready_pytest_runtime(engine: Engine) -> bool:
    """Check whether an idle Codex session can request a fresh verifier run."""
    state = engine.load()
    blocked = (state.get("successor"), state["pending_write"],
               state.get("inspection_only"), state.get("pause_reason"))
    if any(blocked):
        return False
    due = _available_runtime() if _initial_pytest_unavailable(state) else _frozen_recheck_due(state)
    if not due:
        return False
    try:
        engine.ensure_baseline(state)
    except (LoopError, OSError, UnicodeError):
        return False
    return True


def pytest_wait_key(state: State) -> str | None:
    from .engine import effective_changes

    runtime, changed = runtime_changes(state["settings"]["checks"])
    if not changed:
        return None
    identities = _check_identities(state, runtime, changed, effective_changes(state["rounds"]))
    return hashlib.sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()


def waiting_pytest_signals(state: State) -> set[str]:
    recorded = state.get("pytest_wait", {})
    if not recorded:
        return set()
    key = pytest_wait_key(state)
    return {name for name, recorded_key in recorded.items() if recorded_key == key}


def reverify_pytest(
    engine: Engine, state: State, attempted: set[tuple[str, str]]
) -> tuple[set[str], bool]:
    from .engine import effective_changes

    runtime, changed = runtime_changes(state["settings"]["checks"])
    previous = state.get("pytest_inventory_mismatches", {})
    if not changed:
        attempted.clear()
        state.pop("pytest_inventory_mismatches", None)
        old_attempts = state.pop("pytest_recheck_attempts", None)
        return changed, bool(previous or old_attempts)
    if not runtime:
        return changed, False

    edits = effective_changes(state["rounds"])
    identities = _check_identities(state, runtime, changed, edits)
    remembered = {name: key for name, key in identities.items() if previous.get(name) == key}
    renewed, ran = _recheck_due(engine, state, runtime, edits.keys(), identities, remembered, attempted)
    mismatches_changed = remembered != previous
    if mismatches_changed:
        _save_inventory_mismatches(state, remembered)
    return changed - renewed, ran or mismatches_changed
