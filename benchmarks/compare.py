"""Compare four policies using the installed Codex and isolated, independently scored source."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from self_improve.agent import codex_proposer
from self_improve.check_evidence import probe_text, result_kind
from self_improve.engine import (
    Engine,
    applies_to,
    editable,
    effective_changes,
    load_settings,
    proposal_changes,
    token,
)
from self_improve.project import (
    LoopError,
    git,
    materialize,
    read_json,
    snapshot,
    tracked,
    write_json,
)
from self_improve.sandbox import SandboxError

from .revisions import fetch_revision, handoff, prepare_revisions

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_REVISION = "78d09ed592488af0bdc264e8bef6ef5ef13697bf"
START = {
    "id": "startup",
    "kind": "startup",
    "message": "Check the project from its initial version.",
}
PROMPT = (
    "Act as a senior maintainer. Review the current signal, editable source and test evidence. "
    "Fix the most important reproducible issue, consider related paths, preserve existing behavior "
    "and return focused edits. If the project is healthy, return no edits."
)


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def clone(repo, destination, revision, *, external=False):
    # The controller may register worktrees and write Git objects only in this private clone.
    git(
        destination.parent,
        "clone",
        "--no-local",
        "--no-checkout",
        "--",
        str(repo),
        str(destination),
    )
    if external:
        fetch_revision(destination, repo, revision)
    git(destination, "checkout", "-q", "--detach", revision)
    git(destination, "remote", "remove", "origin")


def freeze(root, names, destination):
    with snapshot(root, names) as source:
        shutil.copytree(source, destination)
    git(destination, "init", "-q")
    git(destination, "add", "-f", ".")
    git(
        destination,
        "-c",
        "user.name=BeaverLoop Benchmark",
        "-c",
        "user.email=bench@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Frozen benchmark input",
    )


def tree(repo):
    return git(repo, "rev-parse", "HEAD^{tree}").strip()


def validate_event(event):
    if not isinstance(event, dict) or set(event) - {"revision"} != {"id", "kind", "message"}:
        raise ValueError("Each event requires id, kind and message.")
    if not all(isinstance(v, str) for v in event.values()) or len(event["message"]) > 2000:
        raise ValueError("Event fields must be strings and messages at most 2000 characters.")
    if "revision" in event and not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", event["revision"]):
        raise ValueError("A revision event requires a complete lowercase Git commit ID.")


def read_signals(path):
    signals = read_json(path)
    if not isinstance(signals, list):
        raise TypeError("Signals must be a list of events or null idle ticks.")
    ids = {"startup"}
    for event in signals:
        if event is None:
            continue
        validate_event(event)
        token(event["kind"])
        if token(event["id"]) in ids:
            raise ValueError("Schedule event IDs must be unique.")
        ids.add(event["id"])
    return [START, *signals]


def measure(root, names, settings):
    results = {}
    with snapshot(root, names) as source:
        for check in settings["checks"]:
            try:
                result = Engine.check(source, check, settings)
            except SandboxError as error:
                raise SandboxError(
                    f"Cannot verify benchmark check {check['id']}: {error}"
                ) from error
            evidence = probe_text(result)
            outcome = result_kind(result, check["stdout"], "inconclusive_exit" in check)
            if outcome == "inconclusive":
                raise RuntimeError(f"Inconclusive benchmark check {check['id']}:\n{evidence}")
            results[check["id"]] = {"pass": outcome == "passed", "evidence": evidence}
    return results


def green(observations):
    return {name for name, observation in observations.items() if observation["pass"]}


def new_log(baseline):
    return {"baseline": baseline, "attempts": [], "timeline": [], "human_corrections": None}


def changes_in_order(log):
    revisions = [(item["slot"], 0, item) for item in log.get("revisions", [])]
    attempts = [(item.get("slot", 0), 1, item) for item in log["attempts"]]
    return sorted(revisions + attempts, key=lambda item: item[:2])


def metrics(log):
    current = log["baseline"]
    original = green(current)
    repeated = 0
    regressions = 0
    external = 0
    epochs = []
    epoch_start = log.get("start_slot", 0)
    failures = set()
    for slot, is_attempt, attempt in changes_in_order(log):
        after = attempt["after"]
        if not is_attempt:
            epochs.append({"start_slot": epoch_start, "improved_checks": sorted(green(current) - original)})
            external += len(green(current) - green(after))
            epoch_start = slot
            current = after
            original = green(after)
            failures.clear()
            continue
        regressions += len(green(current) - green(after))
        targets = frozenset(attempt["targets"])
        if targets and not targets.intersection(green(after)):
            key = (targets, attempt["source_digest"])
            repeated += key in failures
            failures.add(key)
        current = after
    result = {
        "effective_improvements": len(green(current) - original),
        "improved_checks": sorted(green(current) - original),
        "regression_transitions": regressions,
        "repeated_failed_attempts": repeated,
        "calls": len(log["attempts"]),
        "human_corrections": log["human_corrections"],
    }
    if epochs:
        epochs.append({"start_slot": epoch_start, "improved_checks": result["improved_checks"]})
        result.update(external_regression_transitions=external, revision_epochs=epochs)
    return result


class ProposalCall:
    """Capture the actual call metadata before the controller evaluates a returned change."""

    def __init__(self, proposer):
        self.proposer = proposer
        self.details = None

    def __call__(self, context, timeout):
        target = context.get("failed_check")
        targets = [target["id"]] if target else context["failing_targets"]
        self.details = {"targets": targets, "source_digest": checksum(context["sources"])}
        try:
            return self.proposer(context, timeout)
        except LoopError as error:
            # A returned edit with no matching excerpt is a real unsuccessful model attempt.
            if str(error).startswith(("Edit must match", "The proposed change has too many edits")):
                raise
            # A failed model invocation must not be silently counted as an experimental result.
            raise RuntimeError(str(error)) from error
        except (ValueError, OSError) as error:
            raise RuntimeError(f"Codex failed to deliver a valid response: {error}") from error


def engine_files(engine):
    state = engine.load()
    return set(state["tracked"]) | set(effective_changes(state["rounds"]))


def new_engine(folder, base, config, name, revision=None):
    repo = folder / f"{name}-repo"
    clone(base, repo, revision or git(base, "rev-parse", "HEAD").strip(), external=bool(revision))
    engine = Engine(folder / name)
    engine.initialize(repo, config, "HEAD")
    return engine


def queue_event(engine, event, fresh=False):
    if fresh and (event is None or event["id"] != "startup"):
        # initialize automatically queues startup. A rebuilt ablation resumes the current tick.
        state = engine.load()
        state["processed"].append("startup")
        engine.save(state)
    if event and event["id"] != "startup":
        engine.signal(event["id"], event["kind"], event["message"])


def record_revision(log, root, names, settings, slot, revision):
    after = measure(root, names, settings)
    log.setdefault("revisions", []).append(
        {"slot": slot, "revision": revision, "tree": tree(root), "after": after}
    )
    return after


def open_revision(
    folder, base, config, engine, event, slot, memoryless, settings, log, *,
    resumed_slot, revision_source,
):
    if resumed_slot or "revision" not in event:
        return None
    upstream = revision_source or base
    revision = event["revision"]
    name = f"revision-{slot}"
    updated = (
        new_engine(folder, upstream, config, name, revision)
        if memoryless else handoff(engine, folder / name, upstream, revision)
    )
    record_revision(log, updated.worktree, engine_files(updated), settings, slot, revision)
    return updated


def measured_step(engine, propose, log, settings, slot):
    call = ProposalCall(propose)
    before = len(engine.load()["rounds"])
    with engine.controller():
        again = engine.step(call)
    if call.details is None:
        return again, None
    state = engine.load()
    accepted = len(state["rounds"]) > before
    result = measure(engine.worktree, engine_files(engine), settings)
    log["attempts"].append({
        **call.details, "slot": slot, "after": result,
        "accepted": accepted, "outcome": state["activity"],
    })
    return again, accepted


def drive(
    folder,
    base,
    config,
    schedule,
    settings,
    propose,
    log,
    on_update,
    *,
    memoryless=False,
    start_slot=0,
    retained=0,
    revision_source=None,
):
    engine = new_engine(folder, base, config, "trial")
    budget = settings["max_calls_per_day"]
    anchor = None
    reset_count = 0

    def has_room():
        return len(log["attempts"]) < budget and retained < settings["max_pending"]

    for slot in range(start_slot, len(schedule)):
        event = schedule[slot] or {}
        resumed_slot = memoryless and slot == start_slot
        successor = open_revision(
            folder, base, config, engine, event, slot, memoryless, settings, log,
            resumed_slot=resumed_slot, revision_source=revision_source,
        )
        if successor is not None:
            engine = successor
            retained = 0
            on_update()
        queue_event(engine, event, fresh=resumed_slot)
        while has_room():
            again, accepted = measured_step(engine, propose, log, settings, slot)
            if accepted is not None:
                retained += int(accepted)
                on_update()
                if accepted and anchor is None and not memoryless:
                    frozen = folder / "first-round"
                    freeze(engine.worktree, engine_files(engine), frozen)
                    anchor = (frozen, slot, copy.deepcopy(log))
                if memoryless and again and has_room():
                    reset_count += 1
                    frozen = folder / f"source-{reset_count}"
                    freeze(engine.worktree, engine_files(engine), frozen)
                    engine = new_engine(folder, frozen, config, f"trial-{reset_count}")
                    queue_event(engine, event, fresh=True)
            if not again:
                break
        log["timeline"].append(
            {
                "slot": slot,
                "calls": sum(a["slot"] == slot for a in log["attempts"]),
                "activity": engine.load()["activity"],
                "budget_exhausted": len(log["attempts"]) >= budget,
                "review_limit_reached": retained >= settings["max_pending"],
            }
        )
        on_update()
    return anchor


def strong_context(root, names, settings, event, measurements):
    applicable = [
        c for c in settings["checks"] if applies_to(c, event["kind"] if event else "startup")
    ]
    sources = {}
    for check in applicable:
        sources.update(Engine.sources(root, names, settings, check))
    if sum(len(value.encode()) for value in sources.values()) > 125_000:
        raise LoopError("The combined strong-prompt context exceeds the controller source limit.")
    return applicable, {
        "task": PROMPT,
        "goal": settings["goal"],
        "signal": event,
        "checks": [{"check": c, "observed": measurements[c["id"]]["evidence"]} for c in applicable],
        "failing_targets": [c["id"] for c in applicable if not measurements[c["id"]]["pass"]],
        "project_edit_limit": settings["allow"],
        "sources": sources,
    }


def prompt_attempt(repo, names, settings, event, current, propose, slot, log):
    checks, context = strong_context(repo, names, settings, event, current)
    call = ProposalCall(propose)
    accepted = False
    try:
        proposal = call(context, settings["agent_timeout"])
        changes = []
        for name, value in proposal["files"].items():
            allowed = next((c for c in checks if editable(name, settings, c)), None)
            if allowed is None:
                raise LoopError(f"Proposed unapproved path: {name}")
            changes.extend(
                proposal_changes(
                    repo,
                    {
                        "files": {name: value},
                        "summary": proposal["summary"],
                    },
                    settings,
                    allowed,
                )
            )
        if len(changes) > 10:
            raise LoopError("A proposal can change at most ten files.")
        materialize(repo, changes)
        names.update(change["path"] for change in changes)
        accepted = bool(changes)
        outcome = proposal["summary"]
    except LoopError as error:
        outcome = str(error)
    current = measure(repo, names, settings)
    log["attempts"].append(
        {
            **call.details,
            "slot": slot,
            "after": current,
            "accepted": accepted,
            "outcome": outcome,
        }
    )
    return current, accepted


def prompt_arm(folder, base, schedule, settings, propose, log, once, on_update):
    repo = folder / "trial"
    clone(base, repo, git(base, "rev-parse", "HEAD").strip())
    names = set(tracked(repo, "HEAD"))
    current = log["baseline"]
    retained = 0
    for slot, event in enumerate(schedule):
        if event and "revision" in event:
            revision = event["revision"]
            repo = folder / f"revision-{slot}"
            clone(base, repo, revision, external=True)
            names = set(tracked(repo, "HEAD"))
            current = record_revision(log, repo, names, settings, slot, revision)
            retained = 0
        called = False
        if (
            (not once or slot == 0)
            and len(log["attempts"]) < settings["max_calls_per_day"]
            and retained < settings["max_pending"]
        ):
            called = True
            current, accepted = prompt_attempt(repo, names, settings, event, current, propose, slot, log)
            retained += int(accepted)
        log["timeline"].append({"slot": slot, "calls": int(called)})
        on_update()


def record_fork_comparison(report, anchor):
    prefix = anchor[2]["attempts"]
    for arm in ("full", "no_memory"):
        log = report["arms"][arm]
        log["after_first_round_metrics"] = metrics(
            {
                "baseline": prefix[-1]["after"],
                "start_slot": anchor[1],
                "attempts": log["attempts"][len(prefix) :],
                "revisions": [
                    event for event in log.get("revisions", []) if event["slot"] > anchor[1]
                ],
                "human_corrections": None,
            }
        )


def run(args):
    repo = (args.repo or ROOT).resolve(strict=True)
    out = args.output.resolve()
    if any(out == path or path in out.parents for path in {repo, ROOT}):
        raise ValueError("Use a new output directory outside both project and harness.")
    if args.repo and not (args.config and args.signals and args.revision):
        raise ValueError("A custom project requires --config, --signals and --revision.")
    revision = args.revision or SAMPLE_REVISION
    sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").strip()
    schedule = read_signals(args.signals or Path(__file__).with_name("report-signals.json"))
    raw = (
        read_json(args.config)
        if args.config
        else json.loads(git(repo, "show", f"{sha}:examples/report/config.json"))
    )
    raw["model"] = args.model
    if args.budget is not None:
        raw["max_calls_per_day"] = args.budget
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    config = out / "config.json"
    write_json(config, raw)
    settings = load_settings(config)
    codex = subprocess.run(["codex", "--version"], check=True, capture_output=True, text=True)
    report = {
        "format": 1,
        "status": "incomplete",
        "revision": sha,
        "codex": codex.stdout.strip(),
        "settings": settings,
        "schedule": schedule,
        "arms": {},
        "implementation_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in [
                "benchmarks/compare.py",
                "benchmarks/revisions.py",
                "src/self_improve/agent.py",
                "src/self_improve/engine.py",
                "src/self_improve/sandbox.py",
            ]
        },
    }

    def save():
        write_json(out / "result.json", report)

    save()
    try:
        base = out / "base"
        if args.repo:
            clone(repo, base, sha)
        else:
            # Extract the two tracked files at the pinned revision, ignoring worktree edits.
            sample = out / "fixture"
            sample.mkdir()
            for name in ("probe.py", "report.py"):
                (sample / name).write_text(
                    git(repo, "show", f"{sha}:examples/report/project/{name}"), encoding="utf-8"
                )
            freeze(sample, {"probe.py", "report.py"}, base)
        report["initial_tree"] = tree(base)
        prepare_revisions(repo, base, sha, schedule, settings, custom_project=bool(args.repo))
        initial = measure(base, set(tracked(base, "HEAD")), settings)
        propose = codex_proposer(settings["model"])
        anchor = None
        for arm in ["full", "no_memory", "once", "scheduled"]:
            folder = out / arm
            folder.mkdir()
            log = new_log(initial)
            report["arms"][arm] = log
            print(f"{arm}: {folder}", flush=True)
            if arm == "full":
                anchor = drive(folder, base, config, schedule, settings, propose, log, save)
            elif arm == "no_memory":
                if anchor is None:
                    log["status"] = "ineligible_no_verified_first_round"
                    save()
                    continue
                frozen, slot, prefix = anchor
                log.update(copy.deepcopy(prefix))
                report["first_round_fork"] = {
                    "tree": tree(frozen),
                    "slot": slot,
                    "shared_calls": len(log["attempts"]),
                }
                drive(
                    folder,
                    frozen,
                    config,
                    schedule,
                    settings,
                    propose,
                    log,
                    save,
                    memoryless=True,
                    start_slot=slot,
                    retained=1,
                    revision_source=base,
                )
            else:
                prompt_arm(folder, base, schedule, settings, propose, log, arm == "once", save)
            log["status"] = "complete"
            log["metrics"] = metrics(log)
            save()
        if anchor:
            record_fork_comparison(report, anchor)
        report["status"] = "complete" if anchor else "incomplete_no_verified_first_round"
        save()
    except Exception as error:
        report["error"] = str(error)
        save()
        raise
    print(out / "result.json")
    return 0 if anchor else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Explicit Codex model for every arm.")
    parser.add_argument("--output", type=Path, required=True, help="New external directory.")
    parser.add_argument("--budget", type=int, help="Maximum calls per arm for this entire replay.")
    parser.add_argument("--repo", type=Path, help="Local Git checkout of a public target.")
    parser.add_argument("--revision", help="Pinned project commit.")
    parser.add_argument("--config", type=Path, help="BeaverLoop check configuration.")
    parser.add_argument(
        "--signals", type=Path, help="JSON schedule after startup; null is an idle tick."
    )
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
