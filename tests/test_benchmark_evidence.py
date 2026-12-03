import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmarks.compare import measure
from benchmarks.review import score
from examples.zod_json_schema.failure_feedback import matched_prompt
from self_improve.sandbox import ProbeResult, SandboxError


class BenchmarkEvidenceTest(unittest.TestCase):
    def test_inconclusive_probe_cannot_be_scored_as_a_failed_check(self):
        check = {"id": "render", "stdout": "PASS\n", "inconclusive_exit": 77}
        observations = [
            (ProbeResult(0, "PASS\n", ""), True),
            (ProbeResult(1, "FAIL missing text\n", ""), False),
            (ProbeResult(77, "", "renderer unavailable"), None),
            (ProbeResult(1, "", "interpreter error"), None),
            (ProbeResult(2, "FAIL runner error", ""), None),
            (ProbeResult(1, "FAIL", ""), None),
            (ProbeResult(0, "unrecognized output", ""), None),
        ]
        with tempfile.TemporaryDirectory() as directory:
            for result, expected in observations:
                with (
                    self.subTest(result=result),
                    patch("benchmarks.compare.Engine.check", return_value=result),
                ):
                    if expected is None:
                        with self.assertRaisesRegex(RuntimeError, "render"):
                            measure(Path(directory), set(), {"checks": [check]})
                    else:
                        entry = measure(Path(directory), set(), {"checks": [check]})
                        self.assertIs(entry["render"]["pass"], expected)
            with (
                patch(
                    "benchmarks.compare.Engine.check", side_effect=SandboxError("viewer missing")
                ),
                self.assertRaisesRegex(SandboxError, "render.*viewer missing"),
            ):
                measure(Path(directory), set(), {"checks": [check]})
            with patch("benchmarks.compare.Engine.check", return_value=ProbeResult(1, "", "")):
                ordinary = {"id": "unit", "stdout": "ok"}
                self.assertFalse(
                    measure(Path(directory), set(), {"checks": [ordinary]})["unit"]["pass"]
                )

    def test_a_rejection_comparison_can_mask_only_the_receipt(self):
        note = "The previous proposal lost a verified check."
        original = {
            "previous_failure": note,
            "attempts_at_this_version": 1,
            "protected_checks": ["earlier"],
            "sources": {"file.py": "before"},
        }
        compared = []
        masked = matched_prompt(original, note, compared)
        self.assertEqual(masked, {**original, "previous_failure": None})
        self.assertEqual(original["previous_failure"], note)
        self.assertEqual(matched_prompt(dict(original), note, compared), masked)
        with self.assertRaisesRegex(RuntimeError, "same input"):
            matched_prompt({**original, "protected_checks": []}, note, compared)
        with self.assertRaisesRegex(RuntimeError, "shared rejected attempt"):
            matched_prompt({**original, "attempts_at_this_version": 0}, note, compared)

    def test_duplicate_corrections_do_not_inflate_a_review(self):
        report = {
            "status": "complete",
            "arms": {"full": {"metrics": {}}},
            "revision": "fixed",
            "initial_tree": "fixed",
            "schedule": [{}],
        }
        first = {"slot": 0, "reason": "Title is missing"}
        duplicate = {"slot": 0, "reason": " Title is missing "}
        independent = {"slot": 0, "reason": "Retry loses the filter"}
        with self.assertRaises(ValueError):
            score(report, {"full": [first, duplicate]})
        self.assertEqual(
            score(report, {"full": [first, independent]})["arms"]["full"]["human_corrections"], 2
        )
        self.assertEqual(score(report, {"full": []})["arms"]["full"]["human_corrections"], 0)
