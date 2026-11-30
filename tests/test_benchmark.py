"""Check experimental controls with deterministic proposals, without measuring Codex quality."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

from benchmarks.compare import START, drive, freeze, measure, metrics, new_log, prompt_arm
from benchmarks.review import score
from self_improve.engine import load_settings
from self_improve.project import git, write_json


class BenchmarkTest(unittest.TestCase):
    def test_regression_and_repeated_failure_metrics(self):
        def results(first, second):
            return {"a": {"pass": first}, "b": {"pass": second}}

        log = new_log(results(False, True))
        for result in [results(False, True), results(False, True), results(True, False)]:
            log["attempts"].append({"after": result, "targets": ["a"], "source_digest": "same"})
        measured = metrics(log)
        self.assertEqual(measured["effective_improvements"], 1)
        self.assertEqual(measured["regression_transitions"], 1)
        self.assertEqual(measured["repeated_failed_attempts"], 1)
        self.assertIsNone(measured["human_corrections"])
        report = {
            "status": "complete",
            "arms": {"arm": {"metrics": measured}},
            "schedule": [START],
            "revision": "fixed",
            "initial_tree": "shared",
        }
        self.assertEqual(score(report, {"arm": []})["arms"]["arm"]["human_corrections"], 0)
        with self.assertRaises(ValueError):
            score(report, {"arm": [{"slot": 8, "reason": "unknown slot"}]})

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_shared_first_round_guard_ablation_and_prompt_cadence(self):
        first = "first = 1\nsecond = 0\n"
        regression = "first = 0\nsecond = 1\n"
        raw = {
            "goal": "Fix reported behavior.",
            "allow": ["app.py"],
            "max_calls_per_day": 4,
            "checks": [
                {
                    "id": name,
                    "argv": ["python3", "-c", f"from app import {name}; print({name})"],
                    "stdout": "1\n",
                    "on": [kind],
                }
                for name, kind in [("first", "startup"), ("second", "error")]
            ],
        }
        schedule = [START, None, {"id": "error", "kind": "error", "message": "Second is broken."}]

        def proposer(ctx, timeout):
            if "failed_check" in ctx:
                target = ctx["failed_check"]["id"]
            else:
                target = next(iter(ctx["failing_targets"]), None)
            files = {} if target is None else {"app.py": first if target == "first" else regression}
            return {"summary": "Test-only scripted proposal.", "files": files}

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fixture = folder / "fixture"
            fixture.mkdir()
            (fixture / "app.py").write_text("first = 0\nsecond = 0\n")
            base = folder / "base"
            freeze(fixture, {"app.py"}, base)
            config = folder / "config.json"
            write_json(config, raw)
            settings = load_settings(config)
            initial = measure(base, {"app.py"}, settings)
            logs = {}
            for arm in ["full", "no_memory", "once", "scheduled"]:
                output = folder / arm
                output.mkdir()
                log = new_log(initial)
                logs[arm] = log
                if arm == "full":
                    anchor = drive(
                        output, base, config, schedule, settings, proposer, log, lambda: None
                    )
                    fork, slot, prefix = anchor
                    self.assertEqual((fork / "app.py").read_text(), first)
                elif arm == "no_memory":
                    log.update(copy.deepcopy(prefix))
                    drive(
                        output,
                        fork,
                        config,
                        schedule,
                        settings,
                        proposer,
                        log,
                        lambda: None,
                        memoryless=True,
                        start_slot=slot,
                        retained=1,
                    )
                else:
                    prompt_arm(
                        output, base, schedule, settings, proposer, log, arm == "once", lambda: None
                    )
            self.assertEqual(logs["full"]["attempts"][0], logs["no_memory"]["attempts"][0])
            self.assertEqual(metrics(logs["full"])["regression_transitions"], 0)
            self.assertEqual(metrics(logs["no_memory"])["regression_transitions"], 1)
            self.assertEqual(metrics(logs["full"])["repeated_failed_attempts"], 1)
            self.assertEqual([x["calls"] for x in logs["once"]["timeline"]], [1, 0, 0])
            self.assertEqual([x["calls"] for x in logs["scheduled"]["timeline"]], [1, 1, 1])
            self.assertTrue(all(len(log["attempts"]) <= 4 for log in logs.values()))
            self.assertEqual(git(base, "status", "--porcelain"), "")
