"""Observe committed source revisions and transfer an idle trial to a fresh worktree."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import cast

from .engine import Check, Engine, Event, State, behavior_arguments, contract_digest, now, passed
from .project import LoopError, config_allows, git, read_json, safe_path, snapshot, write_json
from .sandbox import SandboxError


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
    return ""


def _notice(engine: Engine, state: State, sha: str, reason: str) -> None:
    notice = {"sha": sha, "reason": reason}
    if state.get("revision_notice") != notice:
        state["revision_notice"] = notice
        engine.save(state)


def _register(engine: Engine, state: State, child: Engine, sha: str) -> None:
    state["successor"] = str(child.directory)
    state["revision_notice"] = {
        "sha": sha,
        "reason": "Continued in a separate trial at this commit.",
    }
    engine.save(state)


def _event(child: Engine, event: Event) -> None:
    write_json(child.inbox / (event["id"] + ".json"), event)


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
    new["contract_sha256"] = contract_digest(settings)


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
    if passed(result, check):
        return "inherited"
    return "unconfirmed" if result.returncode == check.get("inconclusive_exit") else "failing"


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
    changed: set[str],
    outside: set[str],
) -> str:
    inputs = {
        arg.removeprefix("./") for arg in [*behavior_arguments(check), *check.get("preview", [])]
    }
    if changed.intersection(inputs):
        return "unconfirmed"
    if not outside:
        return _guard_outcome(child, fresh, check, state)
    if check.get("platform", {}).get("kind") != "python-import-cycle":
        return "unconfirmed"
    # Test the new implementation against both generations' verification inputs. A doc
    # update can accompany adoption, but a changed expectation must never earn old credit.
    try:
        with snapshot(fresh, set(state["tracked"])) as replay:
            _copy_revisions(parent.worktree, replay, outside)
            original = _guard_outcome(child, replay, check, state)
    except (OSError, LoopError):
        return "unconfirmed"
    current = _guard_outcome(child, fresh, check, state)
    return current if current == original else "unconfirmed"


def _inherit(engine: Engine, old: State, child: Engine, new: State) -> None:
    new["predecessor"] = str(engine.directory)
    new["follow_head"] = old.get("follow_head", True)
    new["feedback"] = list(old["feedback"])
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
    new["rejected_checks"] = sorted(
        set(old.get("rejected_checks", []))
        | {row["check"] for row in old["rounds"] if row["status"] == "rejected"}
    )
    for event in engine.events(old):
        # Related-check events belong to numbered rounds in the old trial.
        if (engine.inbox / (event["id"] + ".json")).is_file() and event["id"] != "startup":
            _event(child, event)

    guarded = Engine.guards(old)
    _cycle_guards(old, new, guarded)
    previous = {check["id"]: check for check in old["settings"]["checks"]}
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
    inherited: set[str] = set()
    unconfirmed: set[str] = set()
    failing: set[str] = set()
    if guarded:
        with snapshot(child.worktree, set(new["tracked"])) as fresh:
            for check_id in sorted(guarded):
                if check_id not in previous or current.get(check_id) != previous[check_id]:
                    unconfirmed.add(check_id)
                    continue
                outcome = _revision_guard(
                    engine, child, new, fresh, current[check_id], changed, changed_inputs
                )
                {"inherited": inherited, "unconfirmed": unconfirmed, "failing": failing}[
                    outcome
                ].add(check_id)
    new["inherited_guards"] = sorted(inherited)
    new["revision_notice"] = {
        "sha": new["base"],
        "previous_base": old["base"],
        "reason": "Fresh committed baseline; previous trial changes remain in their original worktree.",
    }
    if unconfirmed:
        new["revision_notice"]["changed_or_unconfirmed_checks"] = ", ".join(sorted(unconfirmed))
    if failing:
        new["revision_notice"]["checks_to_reproduce"] = ", ".join(sorted(failing))
    sha = new["base"]
    _event(
        child,
        {
            "id": f"revision-{sha}",
            "kind": "revision",
            "created": now(),
            "message": f"Inspect committed source {sha} in its own worktree.",
        },
    )
    revisit = sorted(failing | (unconfirmed & current.keys()))
    if revisit:
        _event(
            child,
            {
                "id": f"recheck-{sha}",
                "kind": "regression",
                "created": now(),
                "checks": revisit,
                "message": "Reproduce these previously guarded checks on the new committed baseline.",
            },
        )


class _Successor(Engine):
    """Install inherited limits and evidence before the new controller can see state.json."""

    def __init__(self, directory: Path, parent: Engine, old: State) -> None:
        super().__init__(directory)
        self.parent = parent
        self.old = old

    def save(self, state: State) -> None:
        if self.state_path.exists():
            super().save(state)
            return
        with self.parent.signal_route():
            _inherit(self.parent, self.old, self, state)
            staged = self.directory / "handoff-state.json"
            write_json(staged, state)
            # Retire the old model-call budget before making the successor runnable. The
            # staged state can be promoted when a process dies between these two writes.
            _register(self.parent, self.old, self, state["base"])
            os.replace(staged, self.state_path)


def linked_successor(engine: Engine, old: State) -> Engine:
    child = Engine(Path(old["successor"]))
    staged = child.directory / "handoff-state.json"
    if not child.state_path.exists() and staged.is_file():
        pending = cast(State, read_json(staged))
        if (
            pending.get("predecessor") != str(engine.directory)
            or pending["base"] != old["revision_notice"]["sha"]
        ):
            raise LoopError("The staged successor does not match the revision handoff.")
        os.replace(staged, child.state_path)
    fresh = child.load()
    if (
        fresh.get("predecessor") != str(engine.directory)
        or fresh["repo"] != old["repo"]
        or fresh["base"] != old["revision_notice"]["sha"]
    ):
        raise LoopError("The linked successor does not match this trial and source commit.")
    if not (child.inbox / "startup.json").is_file():
        child.signal("startup", "startup", "Check the project from its initial version.")
    return child


def _refresh(engine: Engine, old: State, target: Path, sha: str) -> Engine:
    if target.exists() or target.is_symlink():
        raise LoopError(
            "Choose a new unused directory for the successor; existing files are preserved."
        )
    for protected in (engine.directory, Path(old["repo"])):
        if target == protected or protected in target.parents:
            raise LoopError("Put the successor outside the source repository and old trial.")
    child = _Successor(target, engine, old)
    source = Path(old["repo"])
    if old.get("auto_discovery") or old.get("inspection_only"):
        child.initialize(source, None, sha, focus=old.get("focus", "repairs"))
    else:
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "frozen-config.json"
            write_json(config, old["settings"])
            child.initialize(source, config, sha, focus=old.get("focus", "repairs"))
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


def observe_revision(engine: Engine) -> Engine | None:
    """Return the successor for a newly committed descendant; repeated polls are idempotent."""
    with engine.controller():
        old = engine.load()
        if old.get("successor"):
            return linked_successor(engine, old)
        sha = _revision(old, "HEAD")
        if sha == old["base"]:
            if old.get("revision_notice", {}).get("sha") not in {None, sha}:
                old.pop("revision_notice", None)
                engine.save(old)
            return None
        try:
            common = git(Path(old["repo"]), "merge-base", old["base"], sha).strip()
        except LoopError:
            common = ""
        reason = (
            "Source HEAD is on a different history. Use an explicit refresh to choose this revision."
            if common != old["base"]
            else _blocker(engine, old)
        )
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
        return _refresh(engine, old, target, sha)


def active_trial(engine: Engine) -> Engine:
    seen: set[Path] = set()
    while True:
        state = engine.load()
        if not state.get("successor"):
            return engine
        if engine.directory in seen:
            raise LoopError("The successor chain contains a cycle.")
        seen.add(engine.directory)
        engine = linked_successor(engine, state)
