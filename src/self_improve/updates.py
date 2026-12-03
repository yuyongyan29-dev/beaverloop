"""Observe committed source revisions and transfer an idle trial to a fresh worktree."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import cast

from .check_evidence import observation_order, record_probe, result_kind
from .engine import (
    Check,
    Engine,
    Event,
    State,
    contract_digest,
    now,
    selected_entry_scope,
    verifier_paths,
)
from .local_budget import RESOURCE_PAUSE_PREFIX, LocalAdmissionError, LocalBudgetError
from .maintenance_delivery import inherit_cleanup
from .maintenance_feed import inherit_decisions
from .project import (
    LoopError,
    committed_snapshot,
    config_allows,
    content_at,
    git,
    materialize,
    read_json,
    safe_path,
    snapshot,
    write_json,
)
from .revision_replay import replay_reviewed
from .sandbox import SandboxError
from .structure import structure_regression

STOP_REQUEST = "stop.requested"
_MAX_RETAINED_CHECKOUTS = 3
_FRESH_BASELINE = "Fresh committed baseline; previous trial changes remain in their original worktree."
DAILY_CHECK_MESSAGE = "Recheck the project's daily offline checks."
_REVISION_MESSAGE = "Inspect committed source {sha} in its own worktree."
_RECHECK_MESSAGE = "Reproduce these previously guarded checks on the new committed baseline."
_COMMIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_UTC_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LEGACY_AUTOMATIC_SIGNALS = {
    "revision": (_COMMIT_ID, "revision", _REVISION_MESSAGE),
    "recheck": (_COMMIT_ID, "regression", _RECHECK_MESSAGE),
    "scheduled": (_UTC_DAY, "scheduled", DAILY_CHECK_MESSAGE),
}


def _revision(state: State, revision: str) -> str:
    return git(
        Path(state["repo"]), "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
    ).strip()


def _blocker(engine: Engine, state: State) -> str:
    if state["pending_write"] or state.get("verifying"):
        return "Finish the interrupted write in the original trial before switching revisions."
    pending = [str(r["number"]) for r in state["rounds"] if r["status"] == "pending"]
    if pending:
        return "Review or reject the pending rounds before switching revisions: " + ", ".join(
            pending
        )
    try:
        engine.ensure_baseline(state)
    except LoopError as error:
        return str(error)
    if _checkout_limit_reached(engine, state):
        return "Three trial checkouts are retained. Archive an older checkout and keep its trial state before continuing."
    return ""


def _notice(engine: Engine, state: State, sha: str, reason: str) -> None:
    notice = {**state.get("revision_notice", {}), "sha": sha, "reason": reason}
    if state.get("revision_notice") != notice:
        state["revision_notice"] = notice
        engine.save(state)


def _register(engine: Engine, state: State, child: Engine, sha: str) -> None:
    state["successor"] = str(child.directory)
    state["revision_notice"] = {
        **state.get("revision_notice", {}),
        "sha": sha,
        "reason": "Continued in a separate trial at this commit.",
    }
    engine.save(state)


def _event(child: Engine, event: Event) -> None:
    write_json(child.inbox / (event["id"] + ".json"), event)



def _automatic_signal(path: Path, state: State) -> bool:
    prefix, _, revision = path.stem.removeprefix("_").partition("-")
    legacy = _LEGACY_AUTOMATIC_SIGNALS.get(prefix)
    if legacy is None:
        return False
    event = cast(Event, read_json(path))
    if "automatic" in event:
        return event["automatic"]
    if prefix != "scheduled" and not state.get("predecessor"):
        return False
    pattern, kind, message = legacy
    return (
        pattern.fullmatch(revision) is not None
        and event["kind"] == kind
        and event["message"] == message.format(sha=revision)
    )


def _inbox_ids(engine: Engine, state: State) -> set[str]:
    return {
        path.stem for path in engine.inbox.glob("*.json")
        if path.stem != "startup" and not _automatic_signal(path, state)
    }


def _predecessor(engine: Engine, state: State) -> tuple[Engine, State] | None:
    if not (path := state.get("predecessor")):
        return None
    previous = Engine(Path(path))
    if not previous.state_path.is_file():
        return None
    recorded = previous.load()
    if recorded.get("successor") != str(engine.directory):
        raise LoopError("The previous trial does not link to this trial.")
    _check_successor(previous, recorded, state)
    return previous, recorded


def _checkout_limit_reached(engine: Engine, state: State) -> bool:
    seen: set[Path] = set()
    retained = 0
    while engine.directory not in seen:
        seen.add(engine.directory)
        retained += int(engine.worktree.exists() or engine.worktree.is_symlink())
        if retained >= _MAX_RETAINED_CHECKOUTS:
            return True
        previous = _predecessor(engine, state)
        if previous is None:
            return False
        engine, state = previous
    raise LoopError("The predecessor chain contains a cycle.")


def inherited_signal_ids(engine: Engine, state: State) -> set[str]:
    """Use recorded IDs, or recover them from connected archives for older trials."""
    delivered: set[str] = set()
    seen: set[Path] = set()
    while "inherited_signal_ids" not in state and state.get("predecessor"):
        if engine.directory in seen:
            raise LoopError("The predecessor chain contains a cycle.")
        seen.add(engine.directory)
        previous = _predecessor(engine, state)
        if previous is None:
            break
        engine, state = previous
        delivered.update(_inbox_ids(engine, state))
    return delivered | set(state.get("inherited_signal_ids", []))


def _stale_inspection_event(event: Event, path: Path, old: State) -> bool:
    if not old.get("inspection_only"):
        return False
    same_revision = event["id"].removeprefix("_") == f"revision-{old['base']}"
    return (event["kind"] == "scheduled" or same_revision) and _automatic_signal(path, old)


def _inherit_signals(engine: Engine, old: State, child: Engine, new: State) -> None:
    new["inherited_signal_ids"] = sorted(inherited_signal_ids(engine, old) | _inbox_ids(engine, old))
    for event in engine.events(old):
        # Related-check events belong to numbered rounds in the original trial.
        event_id = event["id"]
        path = engine.inbox / (event_id + ".json")
        if event_id == "startup" or not path.is_file():
            continue
        if _stale_inspection_event(event, path, old):
            continue
        _event(child, event)
    if not new.get("inspection_only"):
        sha = new["base"]
        _event(child, {
            "id": f"_revision-{sha}",
            "kind": "revision",
            "automatic": True,
            "created": now(),
            "message": _REVISION_MESSAGE.format(sha=sha),
        })


def _carry_structure_checks(
    engine: Engine, new: State, previous: dict[str, Check], guarded: set[str]
) -> None:
    checks = new["settings"]["checks"]
    discovered = {check["id"]: check for check in checks}
    for check_id in sorted(guarded & previous.keys()):
        old = previous[check_id]
        platform = old.get("platform", {})
        if platform.get("kind") != "python-structure":
            continue
        if "regression_limits" not in platform:
            source = content_at(engine.worktree, platform["file"])
            frozen = None if source is None else structure_regression(platform, source)
            if frozen is None:
                continue
            platform = frozen
        if active := discovered.get(check_id):
            renamed: Check = {**active, "id": f"{check_id}-{new['base'][:12]}"}
            checks[checks.index(active)] = renamed
        retained: Check = {**old, "on": ["regression"], "platform": platform}
        previous[check_id] = retained
        checks.append(retained)


def _inherit_appended_checks(old: State, new: State) -> None:
    appended = old.get("appended_checks", [])
    if appended:
        settings = new["settings"]
        checks = {check["id"]: check for check in settings["checks"]}
        for check in old["settings"]["checks"]:
            if check["id"] not in appended:
                continue
            # Explicit configurations have already frozen these checks on the new commit.
            if old.get("auto_discovery") or check["id"] not in checks:
                checks[check["id"]] = check
        settings["checks"] = list(checks.values())
        new["appended_checks"] = appended.copy()
        _restore_appended_entry_scope(old, new)


def _restore_appended_entry_scope(old: State, new: State) -> None:
    if not new.get("inspection_only"):
        return
    try:
        scope = selected_entry_scope(new)
    except LoopError:
        return
    new["settings"]["allow"] = scope
    new["settings"]["goal"] = old["settings"]["goal"]
    new["inspection_only"] = ""


def _guard_result(child: Engine, new: State, fresh: Path, check: Check) -> str:
    try:
        child.observe_at(new, f"_revision-{new['base']}", fresh, check, [])
    except SandboxError:
        return "inconclusive"
    return new["observations"][check["id"]]["outcome"]


def schedule_origin_day(engine: Engine, state: State) -> str:
    if recorded := state.get("schedule_origin_day"):
        return recorded
    try:
        return str(read_json(engine.inbox / "startup.json")["created"])[:10]
    except FileNotFoundError:
        return ""


def _legacy_daily_origin(
    engine: Engine, state: State, event_id: str, *, require_runnable: bool
) -> bool:
    # Older trials copied the same marker even when a read-only trial ran no checks.
    seen: set[Path] = set()
    while event_id in state["processed"] and engine.directory not in seen:
        seen.add(engine.directory)
        path = engine.inbox / f"{event_id}.json"
        usable = not state.get("inspection_only") or not require_runnable
        if usable and path.is_file() and _automatic_signal(path, state):
            return True
        previous = _predecessor(engine, state)
        if previous is None:
            break
        engine, state = previous
    return False


def _legacy_daily_feedback(engine: Engine, state: State, event_id: str) -> Event | None:
    if not event_id.startswith("scheduled-") or not _UTC_DAY.fullmatch(event_id.removeprefix("scheduled-")):
        return None
    path = engine.inbox / f"{event_id}.json"
    if not path.is_file():
        return None
    event = cast(Event, read_json(path))
    if "automatic" in event or _automatic_signal(path, state):
        return None
    return event


def _feedback_was_checked(state: State, event_id: str) -> bool:
    return any(row["event"] == event_id for row in state["rounds"]) or any(
        observation.get("event") == event_id for observation in state.get("observations", {}).values()
    )


def _eligible_for_legacy_feedback_recovery(state: State) -> bool:
    return (
        not state.get("inspection_only")
        and not state.get("legacy_feedback_restored")
        and not state.get("successor")
        and bool(state.get("predecessor"))
        and bool(state["processed"])
    )


def pending_legacy_daily_feedback(engine: Engine, state: State) -> list[Event]:
    if not _eligible_for_legacy_feedback_recovery(state):
        return []
    # The legacy handoff inserted the daily marker before the successor could process a signal.
    event_id = state["processed"][0]
    event = _legacy_daily_feedback(engine, state, event_id)
    if event is None or _feedback_was_checked(state, event_id):
        return []
    previous = _predecessor(engine, state)
    if previous is not None and _legacy_daily_origin(*previous, event_id, require_runnable=False):
        return [{**event, "automatic": False}]
    return []


def restore_legacy_daily_feedback(engine: Engine, state: State) -> None:
    events = pending_legacy_daily_feedback(engine, state)
    if not events:
        return
    event, = events
    event_id = event["id"]
    day = event_id.removeprefix("scheduled-")
    recorded = daily_check_recorded(engine, state, day)
    state["processed"].remove(event_id)
    marker = f"_{event_id}"
    if recorded and marker not in state["processed"]:
        state["processed"].append(marker)
    state["legacy_feedback_restored"] = True
    engine.save(state)


def daily_check_recorded(engine: Engine, state: State, day: str, *, pending: bool = False) -> bool:
    legacy = f"scheduled-{day}"
    current = f"_{legacy}"
    # A finished check can cross a read-only revision. Legacy trials never wrote this marker.
    if current in state["processed"] or (pending and (engine.inbox / f"{current}.json").is_file()):
        return True
    path = engine.inbox / f"{legacy}.json"
    if pending and path.is_file() and _automatic_signal(path, state):
        return True
    return _legacy_daily_origin(engine, state, legacy, require_runnable=True)


def _inherit_schedule(engine: Engine, old: State, new: State) -> None:
    if origin_day := schedule_origin_day(engine, old):
        new["schedule_origin_day"] = origin_day
    day = now()[:10]
    if daily_check_recorded(engine, old, day):
        new["processed"].append(f"_scheduled-{day}")


def _cycle_guards(old: State, new: State, guarded: set[str]) -> None:
    # A successful repair removes its own discovery signal. Reattach the original
    # contract only when its independent behavior check is still available unchanged.
    settings = new["settings"]
    current = {c["id"]: c for c in settings["checks"]}
    previous = {c["id"]: c for c in old["settings"]["checks"]}
    for key in sorted(guarded - current.keys()):
        check = previous.get(key)
        if check and _has_cycle_witness(check, current, previous):
            settings["checks"].append(check)
            if new.get("auto_discovery"):
                settings["allow"] = sorted(set(settings["allow"] + check.get("edit_paths", [])))


def _has_cycle_witness(check: Check, current: dict[str, Check], previous: dict[str, Check]) -> bool:
    platform = check.get("platform", {})
    if platform.get("kind") != "python-import-cycle":
        return False
    key = platform["witness"]["id"]
    return key in current and current[key] == previous.get(key)


def _guard_outcome(child: Engine, root: Path, check: Check, state: State) -> str:
    try:
        result = child.check(root, check, state["settings"])
    except SandboxError:
        return "unconfirmed"
    kind = result_kind(result, check["stdout"], "inconclusive_exit" in check)
    return {"passed": "inherited", "inconclusive": "unconfirmed"}.get(kind, "failing")


def _copy_revisions(fresh: Path, replay: Path, names: set[str]) -> None:
    for name in sorted(names):
        source, target = safe_path(fresh, name), safe_path(replay, name)
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        else:
            target.unlink(missing_ok=True)


def _revision_guard(
    parent: Engine,
    child: Engine,
    state: State,
    fresh: Path,
    check: Check,
    outside: set[str],
) -> str:
    if check.get("platform", {}).get("kind") != "python-import-cycle":
        return "unconfirmed"
    # Test the new implementation against both generations' verification inputs. A doc
    # update can accompany adoption, but a changed expectation must never earn old credit.
    prior = parent.load()
    try:
        with (
            committed_snapshot(Path(prior["repo"]), prior["base"]) as old_inputs,
            snapshot(fresh, set(state["tracked"])) as replay,
        ):
            _copy_revisions(old_inputs, replay, outside)
            original = _guard_outcome(child, replay, check, state)
    except (OSError, LoopError):
        return "unconfirmed"
    labels = {"passed": "inherited", "failed_once": "failing", "inconclusive": "unconfirmed"}
    current = labels[_guard_result(child, state, fresh, check)]
    if current == original:
        return current
    record_probe(
        state, f"_revision-{state['base']}", check, [],
        SandboxError("Prior and current verification inputs disagree on the new implementation."),
        None,
    )
    return "unconfirmed"


def _compare_guard(
    engine: Engine, child: Engine, state: State, fresh: Path, prior: Check | None, check: Check | None,
    changed: set[str], changed_inputs: set[str],
) -> str:
    if state.get("inspection_only") or prior is None or check is None:
        return "inconclusive"
    protected = verifier_paths(check, fresh)
    protected.update(arg.removeprefix("./").casefold() for arg in check.get("preview", []))
    if prior != check or protected.intersection(map(str.casefold, changed)):
        return "verifier_changed"
    if changed_inputs:
        result = _revision_guard(engine, child, state, fresh, check, changed_inputs)
        return {"inherited": "passed", "failing": "failed_once", "unconfirmed": "inconclusive"}[result]
    return _guard_result(child, state, fresh, check)


def _record_revision_guard_results(
    child: Engine, new: State, old_base: str, outcomes: dict[str, set[str]], available: set[str]
) -> None:
    new["inherited_guards"] = sorted(outcomes["passed"])
    changed, failing = outcomes["verifier_changed"], outcomes["failed_once"]
    unconfirmed = outcomes["inconclusive"] | changed
    sha = new["base"]
    new["revision_notice"] = {
        "sha": sha,
        "previous_base": old_base,
        "reason": _FRESH_BASELINE,
    }
    if unconfirmed:
        new["revision_notice"]["changed_or_unconfirmed_checks"] = ", ".join(sorted(unconfirmed))
    if changed:
        new["revision_notice"]["changed_verifiers"] = ", ".join(sorted(changed))
    if failing:
        new["revision_notice"]["checks_to_reproduce"] = ", ".join(sorted(failing))
    replayed = Engine.guards(new) - Engine.committed_guards(new)
    revisit = sorted((failing | (unconfirmed & available)) - replayed)
    if revisit and not new.get("inspection_only"):
        _event(child, {
            "id": f"_recheck-{sha}",
            "kind": "regression",
            "automatic": True,
            "created": now(),
            "checks": revisit,
            "message": _RECHECK_MESSAGE,
        })


def _inherit(engine: Engine, old: State, child: Engine, new: State, *, reuse_reviewed: bool) -> None:
    inherit_decisions(engine.directory, child.directory)
    _inherit_appended_checks(old, new)
    inherit_cleanup(engine.directory, child.directory)
    new["predecessor"] = str(engine.directory)
    _inherit_schedule(engine, old, new)
    new["follow_head"] = old.get("follow_head", True)
    new["controller_installation"] = old.get("controller_installation")
    new["feedback"] = list(old["feedback"])
    new["review_feedback"] = list(old.get("review_feedback", []))
    new_settings, old_settings = new["settings"], old["settings"]
    if not old.get("inspection_only"):
        new_settings["goal"] = old_settings["goal"]
    new_settings["host"] = old_settings.get("host", "codex")
    new_settings["model"] = old_settings["model"]
    new_settings["max_pending"] = old_settings["max_pending"]
    new_settings["max_calls_per_day"] = old_settings["max_calls_per_day"]
    new_settings["agent_timeout"] = old_settings["agent_timeout"]
    new_settings["check_timeout"] = old_settings["check_timeout"]
    new["budget_day"], new["calls_today"] = old["budget_day"], old["calls_today"]
    new["failures"] = dict(old["failures"])
    new["failure_notes"] = dict(old["failure_notes"])
    if old.get("pause_reason"):
        new["pause_reason"] = old["pause_reason"]
        new["guard_collisions"] = list(old.get("guard_collisions", []))
    rejected_checks, rejected_areas = engine.rejected_targets(old)
    new["rejected_checks"] = sorted(rejected_checks)
    new["rejected_areas"] = sorted(rejected_areas)
    _inherit_signals(engine, old, child, new)

    guarded = Engine.guards(old)
    prior_notice = Engine.revision_notice(old).get("changed_or_unconfirmed_checks", "")
    awaiting = set(prior_notice.split(", ")) if prior_notice else set()
    _cycle_guards(old, new, guarded | awaiting)
    previous, replay_error = _prepare_reviewed_handoff(engine, old, child, new, guarded, reuse_reviewed)
    new["contract_sha256"] = contract_digest(new["settings"])
    current = {check["id"]: check for check in new["settings"]["checks"]}
    changed = {
        name
        for name in git(
            Path(old["repo"]),
            "diff",
            "--no-ext-diff",
            "--no-renames",
            "--name-only",
            "-z",
            old["base"],
            new["base"],
            "--",
        ).split("\0")
        if name
    }
    # A changed frozen input must establish a new expectation. The config can refer to
    # fixtures indirectly, so a change outside implementation scope warrants rechecking
    # both versions of the evidence before carrying a regression claim.
    changed_inputs = {name for name in changed if not config_allows(name, old["settings"]["allow"])}
    outcomes: dict[str, set[str]] = {
        "passed": set(), "failed_once": set(), "inconclusive": set(), "verifier_changed": set(),
    }
    if rechecks := guarded | awaiting:
        with snapshot(child.worktree, child.snapshot_paths(new, set(new["tracked"]))) as fresh:
            for check_id in sorted(rechecks):
                outcome = _compare_guard(
                    engine, child, new, fresh, previous.get(check_id), current.get(check_id),
                    changed, changed_inputs,
                )
                outcomes[outcome].add(check_id)
    _finish_revision(child, new, old["base"], outcomes, set(current), replay_error)


def _prepare_reviewed_handoff(
    engine: Engine, old: State, child: Engine, new: State, guarded: set[str], reuse_reviewed: bool,
) -> tuple[dict[str, Check], str | None]:
    previous = {check["id"]: check for check in old["settings"]["checks"]}
    replay_error = None
    if reuse_reviewed and not new.get("inspection_only"):
        replay_error = replay_reviewed(engine, old, child, new)
    if not new["rounds"]:
        # A structural repair still needs its original check while replaying. On a
        # fresh baseline, carry its frozen post-repair constraint as a separate guard.
        _carry_structure_checks(engine, new, previous, guarded)
    return previous, replay_error


def _finish_revision(
    child: Engine, new: State, old_base: str, outcomes: dict[str, set[str]],
    available: set[str], replay_error: str | None,
) -> None:
    _record_revision_guard_results(child, new, old_base, outcomes, available)
    for number, row in enumerate(new["rounds"], 1):
        row["number"] = number
        row["verification_event"] = f"_revision-{new['base']}"
        row["verification_order"] = observation_order(new)
        row["contract_sha256"] = new["contract_sha256"]
    if replay_error:
        new["revision_notice"]["reviewed_replay_failure"] = replay_error
    if new["rounds"]:
        new["revision_notice"]["replayed_reviewed_rounds"] = str(len(new["rounds"]))
        new["revision_notice"]["reason"] = "Rechecked reviewed edits in the new isolated worktree."


class _Successor(Engine):
    """Install inherited limits and evidence before the new controller can see state.json."""

    def __init__(self, directory: Path, parent: Engine, old: State, *, reuse_reviewed: bool) -> None:
        super().__init__(directory)
        self.parent = parent
        self.old = old
        self.reuse_reviewed = reuse_reviewed

    def save(self, state: State) -> None:
        if self.state_path.exists():
            super().save(state)
            return
        with self.parent.signal_route():
            self._prepare_inheritance(state)
            # Finish the private worktree before the parent makes it discoverable.
            materialize(self.worktree, state["pending_write"])
            state["pending_write"] = []
            if (self.parent.directory / STOP_REQUEST).is_file():
                (self.directory / STOP_REQUEST).touch()
            staged = self.directory / "handoff-state.json"
            write_json(staged, state)
            # Retire the old model-call budget before making the successor runnable. The
            # staged state can be promoted when a process dies between these two writes.
            _register(self.parent, self.old, self, state["base"])
            os.replace(staged, self.state_path)


    def _prepare_inheritance(self, state: State) -> None:
        try:
            _inherit(self.parent, self.old, self, state, reuse_reviewed=self.reuse_reviewed)
        except (LocalAdmissionError, LocalBudgetError):
            # This checkout was just created by initialize and has no published recovery link.
            shutil.rmtree(self.directory)
            raise


def _check_successor(engine: Engine, old: State, fresh: State) -> None:
    if (
        not isinstance(fresh, dict)
        or fresh.get("version") != 1
        or fresh.get("predecessor") != str(engine.directory)
        or fresh.get("repo") != old["repo"]
        or fresh.get("base") != old["revision_notice"]["sha"]
    ):
        raise LoopError("The linked successor does not match this trial and source commit.")


def _recover_successor(engine: Engine, old: State, child: Engine) -> None:
    staged = child.directory / "handoff-state.json"
    if not child.state_path.exists() and staged.is_file():
        _check_successor(engine, old, cast(State, read_json(staged)))
        os.replace(staged, child.state_path)


def linked_successor(engine: Engine, old: State, *, recover: bool = True) -> Engine:
    child = Engine(Path(old["successor"]))
    if recover:
        _recover_successor(engine, old, child)
    _check_successor(engine, old, child.load())
    if recover and not (child.inbox / "startup.json").is_file():
        child.signal("startup", "startup", "Check the project from its initial version.", automatic=True)
    return child


def _refresh(
    engine: Engine, old: State, target: Path, sha: str, *, reuse_reviewed: bool = False,
) -> Engine:
    if target.exists() or target.is_symlink():
        raise LoopError(
            "Choose a new unused directory for the successor; existing files are preserved."
        )
    for protected in (engine.directory, Path(old["repo"])):
        if target == protected or protected in target.parents:
            raise LoopError("Put the successor outside the source repository and old trial.")
    child = _Successor(target, engine, old, reuse_reviewed=reuse_reviewed)
    source = Path(old["repo"])
    focus = old.get("focus", "repairs")
    goal = old.get("requested_goal")
    entry = old.get("selected_entry")
    if old.get("auto_discovery") or old.get("inspection_only"):
        child.initialize(source, None, sha, focus=focus, goal=goal, entry=entry)
    else:
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "frozen-config.json"
            write_json(config, old["settings"])
            child.initialize(source, config, sha, focus=focus, goal=goal, entry=entry)
    return Engine(target)


def refresh_trial(engine: Engine, destination: Path, revision: str = "HEAD") -> Engine:
    """Follow a requested revision without moving the original trial or user worktree."""
    with engine.controller():
        old = engine.load()
        target = destination.resolve()
        if destination.is_symlink():
            raise LoopError("Choose an unused successor directory, without a symbolic link.")
        sha = _revision(old, revision)
        if old.get("successor"):
            child = linked_successor(engine, old)
            if child.directory == target and child.load()["base"] == sha:
                return child
            raise LoopError(f"This trial has already continued in {child.directory}.")
        if sha == old["base"]:
            raise LoopError("The source revision is already the current trial baseline.")
        reason = _blocker(engine, old)
        if reason:
            _notice(engine, old, sha, reason)
            raise LoopError(reason)
        return _refresh(engine, old, target, sha)


def _follow_blocker(engine: Engine, state: State, sha: str) -> str:
    pause = state.get("pause_reason", "")
    if pause.startswith(RESOURCE_PAUSE_PREFIX):
        return pause
    try:
        common = git(Path(state["repo"]), "merge-base", state["base"], sha).strip()
    except LoopError:
        common = ""
    if common != state["base"]:
        return "Source HEAD is on a different history. Use an explicit refresh to choose this revision."
    return _blocker(engine, state)


def ready_source_revision(engine: Engine) -> str | None:
    """Read whether a bound session can continue this trial, without starting work."""
    state = engine.load()
    if not state.get("follow_head") or state.get("successor"):
        return None
    sha = _revision(state, "HEAD")
    return sha if sha != state["base"] and not _follow_blocker(engine, state, sha) else None


def observe_revision(engine: Engine) -> Engine | None:
    """Return the successor for a newly committed descendant; repeated polls are idempotent."""
    with engine.controller():
        old = engine.load()
        if old.get("successor"):
            return linked_successor(engine, old)
        sha = _revision(old, "HEAD")
        if sha == old["base"]:
            _restore_current_notice(engine, old)
            return None
        reason = _follow_blocker(engine, old, sha)
        if reason:
            _notice(engine, old, sha, reason)
            return None
        family = hashlib.sha256(str(engine.directory).encode()).hexdigest()[:10]
        stem = f"beaverloop-{family}-{sha[:16]}"
        target = engine.directory.parent / stem
        # A process may have died while initializing a worktree, before any model could run.
        # Keep partial worktrees and independently occupied directories intact.
        index = 1
        while target.exists() or target.is_symlink():
            index += 1
            target = engine.directory.parent / f"{stem}-{index}"
        return _refresh(engine, old, target, sha, reuse_reviewed=_can_reuse_reviewed(old, sha))


def _can_reuse_reviewed(old: State, revision: str) -> bool:
    if old.get("pause_reason") or not any(row["status"] == "reviewed" for row in old["rounds"]):
        return False
    repo = Path(old["repo"])
    trees = git(repo, "rev-parse", f"{old['base']}^{{tree}}", f"{revision}^{{tree}}").splitlines()
    return len(trees) == 2 and trees[0] == trees[1]


def _restore_current_notice(engine: Engine, state: State) -> None:
    notice = state.get("revision_notice", {})
    if notice.get("sha") in {None, state["base"]}:
        return
    if "previous_base" in notice:
        _notice(engine, state, state["base"], _FRESH_BASELINE)
        return
    state.pop("revision_notice", None)
    engine.save(state)


def trial_chain(engine: Engine, *, recover: bool = True) -> list[Engine]:
    """Follow verified successor links from this trial to the active one."""
    chain: list[Engine] = []
    seen: set[Path] = set()
    while engine.directory not in seen:
        chain.append(engine)
        state = engine.load()
        if not state.get("successor"):
            return chain
        seen.add(engine.directory)
        engine = linked_successor(engine, state, recover=recover)
    raise LoopError("The successor chain contains a cycle.")


def active_trial(engine: Engine, *, recover: bool = True) -> Engine:
    return trial_chain(engine, recover=recover)[-1]


def request_stop(engine: Engine) -> None:
    """Send a stop to the active trial, serialized with the handoff."""
    while True:
        with engine.signal_route():
            state = engine.load()
            if not state.get("successor"):
                (engine.directory / STOP_REQUEST).touch()
                return
        engine = linked_successor(engine, state)
