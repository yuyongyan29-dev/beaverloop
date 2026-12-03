"""Measure the effect of a prior rejection receipt on a paired Zod proposal."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path
from unittest.mock import patch

from self_improve.agent import Proposer, codex_proposer
from self_improve.engine import Engine, now
from self_improve.project import LoopError, git, write_json

from .replay import REVISION, apply_patch, prepare, recorded, verify

ARMS = ("with_receipt", "without_receipt")


def seed_replies(project: Path, scratch: Path) -> tuple[Proposer, Proposer]:
    tree = scratch / "seed-edits"
    shutil.copytree(project, tree, ignore=shutil.ignore_patterns(".git"))
    apply_patch(tree, 2)
    rejected = recorded(tree, ["tuple"], "Pattern fix that loses the tuple repair")
    git(tree, "apply", "-R", str(Path(__file__).with_name("round-2.patch")))
    apply_patch(tree, 1)
    first = recorded(tree, [], "Restore empty tuple schemas")
    return first, rejected


def seed_trial(engine, project, config, checks, seed, received_at):
    first, rejected = seed
    engine.initialize(project, config, "HEAD", host="codex")
    with engine.controller():
        while engine.step(first):
            pass
    engine.review(1, None)
    observed = verify(engine.worktree, checks, "Shared first repair", (0, 1))
    with patch("self_improve.engine.now", return_value=received_at):
        engine.signal("observed-pattern", "schema.pattern", observed)
    with engine.controller():
        engine.step(rejected)
    state = engine.load()
    notes = list(state["failure_notes"].values())
    if len(state["rounds"]) != 1 or len(notes) != 1 or "Independent check failed: tuple." not in notes[0]:
        raise RuntimeError("Expected one saved rejection from the original tuple regression.")
    verify(engine.worktree, checks, "Shared rejection retained no edits", (0, 1))
    return notes[0]


def matched_prompt(context, receipt, comparable):
    if context["previous_failure"] != receipt or context["attempts_at_this_version"] != 1:
        raise RuntimeError("The proposal did not start at the shared rejected attempt.")
    common = {**context, "previous_failure": None}
    if comparable:
        if common != comparable[0]:
            raise RuntimeError("The same input must reach both groups apart from previous_failure.")
    else:
        comparable.append(common)
    return common


def measured_proposal(engine, checks, arm, receipt, comparable, propose):
    before = engine.load()
    received = []

    def deliver(context, timeout):
        if received:
            raise RuntimeError("Each group can request one proposal after the shared rejection.")
        common = matched_prompt(context, receipt, comparable)
        payload = context if arm == "with_receipt" else common
        try:
            reply = propose(payload, timeout)
        except (LoopError, OSError, ValueError) as error:
            raise RuntimeError(f"Model call did not return a usable proposal: {error}") from error
        received.append(reply)
        return reply

    with engine.controller():
        engine.step(deliver)
    after = engine.load()
    if len(received) != 1 or after["calls_today"] != before["calls_today"] + 1:
        raise RuntimeError("Expected exactly one recorded proposal after the shared rejection.")
    accepted = len(after["rounds"]) == len(before["rounds"]) + 1
    verify(engine.worktree, checks, arm, (0, 0 if accepted else 1))
    return {
        "accepted": accepted,
        "tuple_preserved": True,
        "pattern_fixed": accepted,
        "proposal_calls": 1,
        "proposal": received[0],
        "controller_result": after["activity"],
        "failure_notes": [] if accepted else list(after["failure_notes"].values()),
    }


def run_pair(
    source: Path, output: Path, model: str, *, reverse: bool = False, propose: Proposer | None = None
) -> dict:
    source, output = source.resolve(strict=True), output.resolve()
    harness = Path(__file__).resolve().parents[2]
    if any(output.is_relative_to(path) for path in (source, harness)):
        raise ValueError("Keep the comparison output outside the source and harness.")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    project, config = output / "project", output / "checks.json"
    prepare(source, project, config)
    settings = json.loads(config.read_text())
    settings["model"] = model
    write_json(config, settings)
    checks = settings["checks"]
    seed = seed_replies(project, output)
    replay = propose is not None
    propose = codex_proposer(model) if propose is None else propose
    received_at = now()
    order = tuple(reversed(ARMS)) if reverse else ARMS
    response = {
        "status": "incomplete", "pinned_source": REVISION, "fixture_tree": git(project, "rev-parse", "HEAD^{tree}").strip(),
        "model": model, "order": order, "changed_prompt_field": "previous_failure", "arms": {},
        "proposal_mode": "replay" if replay else "codex",
        "checks_sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
    }
    report = output / "result.json"
    comparable: list[dict[str, object]] = []
    write_json(report, response)
    for arm in order:
        engine = Engine(output / arm)
        receipt = seed_trial(engine, project, config, checks, seed, received_at)
        response["arms"][arm] = measured_proposal(engine, checks, arm, receipt, comparable, propose)
        write_json(report, response)
    if git(project, "status", "--porcelain"):
        raise RuntimeError("The isolated input checkout changed.")
    payload = json.dumps(comparable[0], sort_keys=True).encode()
    response["matched_context_sha256"] = hashlib.sha256(payload).hexdigest()
    response["status"] = "complete"
    write_json(report, response)
    return response


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help=f"Local Zod repository containing {REVISION}.")
    parser.add_argument("--output", type=Path, required=True, help="New external directory.")
    parser.add_argument("--model", required=True, help="Exact Codex model for both arms.")
    parser.add_argument("--reverse", action="store_true", help="Run the no-receipt arm first.")
    args = parser.parse_args()
    run_pair(args.source, args.output, args.model, reverse=args.reverse)
    print(args.output / "result.json")


if __name__ == "__main__":
    main()
