import argparse
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
from benchmarks import compare


class ForkMetricsTest(unittest.TestCase):
    def test_each_arm_counts_its_own_work_after_the_shared_first_round(self):
        def result(first, second):
            return {"first": {"pass": first}, "second": {"pass": second}}

        def drive(folder, base, config, schedule, settings, propose, log, save, **kwargs):
            def append(slot, target, after):
                log["attempts"].append(
                    {"slot": slot, "targets": [target], "source_digest": str(slot), "after": after}
                )

            if kwargs.get("memoryless"):
                append(1, "second", result(True, True))
                return
            append(0, "first", result(True, False))
            anchor = (folder, 0, copy.deepcopy(log))
            append(1, "second", result(True, True))
            return anchor

        with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as stack:
            workspace = Path(temporary)
            repo = workspace / "source"
            repo.mkdir()
            output = workspace / "result"
            evidence = Path.cwd() / "benchmarks/report-signals.json"
            args = argparse.Namespace(
                repo=repo,
                config=evidence,
                signals=evidence,
                output=output,
                revision="HEAD",
                model="test",
                budget=4,
            )
            for name, value in {
                "git": "test",
                "tree": "tree",
                "tracked": [],
                "clone": None,
                "read_signals": [],
                "read_json": {},
                "load_settings": {"model": "fake"},
                "measure": result(False, False),
                "codex_proposer": None,
                "prompt_arm": None,
            }.items():
                stack.enter_context(patch.object(compare, name, return_value=value))
            stack.enter_context(patch.object(compare, "drive", side_effect=drive))
            stack.enter_context(
                patch.object(
                    compare.subprocess, "run", return_value=argparse.Namespace(stdout="test")
                )
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(compare.run(args), 0)
            recorded = json.loads((output / "result.json").read_text())
            self.assertEqual(recorded["first_round_fork"]["shared_calls"], 1)
            for key in ("full", "no_memory"):
                metrics = recorded["arms"][key]["after_first_round_metrics"]
                self.assertEqual(metrics["calls"], 1, f"{key} omitted the second call")
                self.assertEqual(metrics["improved_checks"], ["second"])


if __name__ == "__main__":
    ForkMetricsTest(
        "test_each_arm_counts_its_own_work_after_the_shared_first_round"
    ).test_each_arm_counts_its_own_work_after_the_shared_first_round()
    print("OK")
