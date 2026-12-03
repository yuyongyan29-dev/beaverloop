"""Check experimental controls with deterministic proposals, without measuring Codex quality."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

from benchmarks.compare import (
    START,
    clone,
    drive,
    freeze,
    measure,
    metrics,
    new_log,
    prompt_arm,
    read_signals,
    tree,
)
from benchmarks.review import score
from benchmarks.revisions import prepare_revisions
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

    def test_external_revision_changes_have_separate_metrics(self):
        def result(first, second, third):
            return {name: {"pass": value} for name, value in zip(
                ("first", "second", "third"), (first, second, third), strict=True
            )}

        log = new_log(result(False, True, False))
        log["attempts"] = [
            {"slot": 0, "targets": ["first"], "source_digest": "old", "after": result(True, True, False)},
            {"slot": 2, "targets": ["second"], "source_digest": "new", "after": result(False, True, True)},
        ]
        log["revisions"] = [
            {"slot": 2, "revision": "new", "after": result(False, False, True)}
        ]
        score = metrics(log)
        self.assertEqual(score["improved_checks"], ["second"])
        self.assertEqual(score["regression_transitions"], 0)
        self.assertEqual(score["external_regression_transitions"], 2)
        self.assertEqual(score["revision_epochs"][0]["improved_checks"], ["first"])
        self.assertEqual(score["revision_epochs"][1]["improved_checks"], ["second"])

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_four_arms_switch_to_the_same_committed_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fixture = folder / "fixture"
            fixture.mkdir()
            (fixture / "app.py").write_text("main = 0\nexternal = 0\n")
            source = folder / "source"
            freeze(fixture, {"app.py"}, source)
            initial = git(source, "rev-parse", "HEAD").strip()
            (source / "app.py").write_text("main = 0\nexternal = 1\n")
            git(source, "add", "app.py")
            git(source, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "Externally change the source")
            next_revision = git(source, "rev-parse", "HEAD").strip()
            base = folder / "base"
            clone(source, base, initial)
            config = folder / "config.json"
            write_json(config, {
                "goal": "Preserve the current inputs and repair the failed output.",
                "allow": ["app.py"],
                "checks": [
                    {"id": "main", "on": ["startup", "revision"], "stdout": "1\n",
                     "argv": ["python3", "-c", "from app import main; print(main)"]},
                    {"id": "external", "on": ["health"], "stdout": "1\n",
                     "argv": ["python3", "-c", "from app import external; print(external)"]},
                ],
                "max_calls_per_day": 4,
            })
            signals = folder / "signals.json"
            write_json(signals, [
                None, {"id": "new-version", "kind": "revision", "message": "Check this revision.",
                       "revision": next_revision}, None,
            ])
            schedule = read_signals(signals)
            settings = load_settings(config)
            prepare_revisions(source, base, initial, schedule, settings, custom_project=True)
            baseline = measure(base, {"app.py"}, settings)
            revised = {}

            def proposer(context, _timeout):
                files = {}
                if context.get("failed_check") or context.get("failing_targets"):
                    current = context["sources"]["app.py"]
                    files["app.py"] = current.replace("main = 0", "main = 1")
                return {"summary": "Restore the output.", "files": files}

            for arm in ("full", "no_memory", "once", "scheduled"):
                output = folder / arm
                output.mkdir()
                log = new_log(baseline)
                revised[arm] = log
                if arm == "full":
                    anchor = drive(
                        output, base, config, schedule, settings, proposer, log, lambda: None
                    )
                elif arm == "no_memory":
                    fork, slot, prefix = anchor
                    log.update(copy.deepcopy(prefix))
                    drive(
                        output, fork, config, schedule, settings, proposer, log, lambda: None,
                        memoryless=True, start_slot=slot, retained=1, revision_source=base,
                    )
                else:
                    prompt_arm(output, base, schedule, settings, proposer, log, arm == "once", lambda: None)
            external_trees = {log["revisions"][0]["tree"] for log in revised.values()}
            self.assertEqual(external_trees, {tree(source)})
            for arm, log in revised.items():
                score = metrics(log)
                self.assertEqual(score["regression_transitions"], 0)
                self.assertEqual(score["external_regression_transitions"], 1)
                self.assertEqual(score["improved_checks"], [] if arm == "once" else ["main"])
            self.assertEqual([metrics(log)["calls"] for log in revised.values()], [2, 2, 1, 4])
            self.assertEqual(git(source, "status", "--porcelain"), "")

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
