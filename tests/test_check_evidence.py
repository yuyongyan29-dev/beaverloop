import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from self_improve.check_evidence import check_evidence, probe_fingerprint
from self_improve.cli import main
from self_improve.engine import Engine
from self_improve.project import git
from self_improve.sandbox import ProbeResult, SandboxError
from self_improve.updates import refresh_trial

PASS = ProbeResult(0, "PASS\n", "")
FAIL = ProbeResult(1, "FAIL first\n", "")


class FailureFingerprintTests(unittest.TestCase):
    def test_diagnostic_stream_boundaries_are_part_of_the_identity(self):
        first = ProbeResult(1, "same log\nstderr: warning", "actual error")
        second = ProbeResult(1, "same log", "warning\nstderr: actual error")

        self.assertNotEqual(probe_fingerprint(first), probe_fingerprint(second))


class CheckEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "value").write_text("before")
        self.commit("baseline")
        self.engine = Engine(self.root / "trial")
        self.unexpected_proposal = Mock(side_effect=AssertionError("unexpected model call"))

    def commit(self, message):
        git(self.repo, "add", "value")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            message,
        )

    def initialize(self, checks):
        frozen = []
        for name, event, optional in checks:
            check = {"id": name, "on": [event], "argv": ["python3", "-"], "stdout": "PASS\n"}
            if optional:
                check["inconclusive_exit"] = 77
            frozen.append(check)
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"goal": "Check value", "allow": ["value"], "checks": frozen}))
        self.engine.initialize(self.repo, cfg, "HEAD")

    def test_return_reads_results_for_each_actual_signal_without_reexecuting_checks(self):
        self.initialize(
            [
                ("good", "startup", True),
                ("varies", "startup", True),
                ("missing", "startup", True),
                ("later", "feedback", True),
            ]
        )
        initial = self.engine.status()["check_evidence"]
        self.assertEqual({row["outcome"] for row in initial.values()}, {"unrecorded"})
        outputs = [PASS, FAIL, ProbeResult(1, "FAIL second\n", ""), ProbeResult(77, "", "no tool")]
        with patch.object(Engine, "check", side_effect=outputs) as probe:
            self.assertFalse(self.engine.step(self.unexpected_proposal))
        self.assertEqual(probe.call_count, 4)
        self.engine.signal("another-event", "unrelated", "No matching check")
        with patch.object(Engine, "check", side_effect=AssertionError("unexpected rerun")):
            self.assertFalse(self.engine.step(self.unexpected_proposal))
            frozen_state = (self.engine.directory / "state.json").read_bytes()
            returned = Engine(self.engine.directory).status()
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                self.assertEqual(
                    main(["--state", str(self.engine.directory), "status", "--summary"]), 0
                )
            self.assertEqual((self.engine.directory / "state.json").read_bytes(), frozen_state)
        self.assertEqual(returned["last_processed_signal"], "another-event")
        evidence = returned["check_evidence"]
        self.assertEqual(evidence["good"]["outcome"], "passed")
        self.assertEqual(evidence["good"]["event"], "startup")
        self.assertEqual(evidence["varies"]["outcome"], "unstable")
        self.assertIn("FAIL first", evidence["varies"]["first"])
        self.assertIn("FAIL second", evidence["varies"]["repeat"])
        self.assertIn("no tool", returned["inconclusive_checks"]["missing"])
        self.assertEqual(evidence["later"], {"outcome": "unrecorded"})
        self.assertIn("later: no execution recorded", text.getvalue())
        self.assertIn("results differed on repeat", text.getvalue())
        self.assertEqual((returned["agent_calls_today"], returned["rounds"]), (0, []))

    def test_optional_repeat_timeout_keeps_first_result_and_continues(self):
        self.initialize([("first", "startup", True), ("next", "startup", True)])
        with patch.object(Engine, "check", side_effect=[FAIL, SandboxError("timed out"), PASS]):
            self.assertFalse(self.engine.step(self.unexpected_proposal))
        checks = self.engine.status()["check_evidence"]
        self.assertEqual(checks["first"]["outcome"], "inconclusive")
        self.assertIn("FAIL first", checks["first"]["first"])
        self.assertEqual(checks["first"]["repeat"], "timed out")
        self.assertEqual(checks["next"]["outcome"], "passed")

    def test_mandatory_error_persists_progress_and_propagates(self):
        self.initialize([("good", "startup", False), ("required", "startup", False)])
        with (
            patch.object(Engine, "check", side_effect=[PASS, FAIL, SandboxError("unavailable")]),
            self.assertRaisesRegex(SandboxError, "unavailable"),
        ):
            self.engine.step(self.unexpected_proposal)
        status = self.engine.status()
        self.assertIsNone(status["last_processed_signal"])
        self.assertEqual(status["check_evidence"]["good"]["outcome"], "passed")
        self.assertEqual(status["check_evidence"]["required"]["repeat"], "unavailable")

    def test_repaired_round_rejection_and_revision_each_show_their_own_proof(self):
        self.initialize([("repair", "startup", False), ("guard", "startup", True)])

        def probe(snapshot, check, _settings):
            if check["id"] == "guard" or (snapshot / "value").read_text() == "fixed":
                return PASS
            return FAIL

        with patch.object(Engine, "check", side_effect=probe):
            self.assertTrue(
                self.engine.step(lambda *_: {"summary": "fix", "files": {"value": "fixed"}})
            )
        pending = self.engine.status()
        self.assertEqual(pending["rounds"][0]["paths"], ["value"])
        self.assertEqual(set(pending["rounds"][0]["verification"]), {"repair", "guard"})
        self.assertEqual(pending["check_evidence"]["guard"]["source"], "round")
        self.assertEqual(pending["check_evidence"]["repair"]["after_rounds"], [1])
        self.engine.review(1, "keep original")
        rejected = self.engine.status()
        self.assertEqual(rejected["check_evidence"]["repair"]["outcome"], "reproduced")
        self.assertEqual(rejected["check_evidence"]["guard"]["source"], "baseline")
        self.assertIn("PASS", rejected["rounds"][0]["verification"]["repair"])
        (self.repo / "value").write_text("new revision")
        self.commit("changed")
        successor = refresh_trial(self.engine, self.root / "next")
        self.assertNotEqual(successor.status()["base"], rejected["base"])
        self.assertEqual(successor.status()["check_evidence"]["repair"], {"outcome": "unrecorded"})

    def test_legacy_and_incomplete_verification_only_report_existing_evidence(self):
        self.initialize([("old", "startup", True), ("known", "startup", True)])
        state = self.engine.load()
        state["inconclusive"] = {"old": "legacy runner unavailable"}
        row = {
            "number": 1,
            "event": "startup",
            "status": "pending",
            "changes": [],
            "verified_checks": ["old", "known"],
            "verification": {"known": "actually ran"},
        }
        state["verifying"] = {"row": row}
        self.assertEqual(check_evidence(state)["old"]["source"], "legacy")
        self.assertEqual(check_evidence(state)["known"]["outcome"], "unrecorded")
        state["rounds"] = [row]
        self.assertEqual(check_evidence(state)["known"]["current_code"], True)
        row["status"] = "blocked"
        self.assertEqual(check_evidence(state)["known"]["current_code"], False)
        state["rounds"].append(
            {
                "number": 2,
                "check": "old",
                "event": "old-signal",
                "before": "actual legacy failure",
                "status": "rejected",
                "changes": [],
            }
        )
        self.engine.save(state)
        self.assertEqual(
            self.engine.status()["inconclusive_checks"], {"old": "legacy runner unavailable"}
        )
        state.pop("inconclusive")
        self.assertEqual(check_evidence(state)["old"]["first"], "actual legacy failure")

    def test_old_unconfirmed_probe_survives_upgrade_with_an_undated_passing_round(self):
        self.initialize([("entry", "startup", True)])
        state = self.engine.load()
        state["inconclusive"] = {"entry": "exit 77: runner unavailable on return"}
        state["rounds"] = [
            {
                "number": 1,
                "check": "entry",
                "before": "FAIL original",
                "event": "startup",
                "summary": "repair entry",
                "verified_checks": ["entry"],
                "status": "reviewed",
                "changes": [],
                "verification": {"entry": "exit 0: prior pass"},
            }
        ]
        self.engine.save(state)
        status = self.engine.status()
        proof = status["check_evidence"]["entry"]
        self.assertEqual(proof["outcome"], "inconclusive")
        self.assertNotIn("current_code", proof)
        self.assertIn("runner unavailable", status["inconclusive_checks"]["entry"])
        self.assertIn("prior pass", status["rounds"][0]["verification"]["entry"])
        state["rounds"][0]["verification_order"] = 1
        self.assertEqual(check_evidence(state)["entry"]["outcome"], "passed")

    def test_replay_replaces_an_older_unstable_result_on_the_same_rounds(self):
        self.initialize([("a", "a", False), ("b", "b", False)])

        def probe(root, check, _settings):
            return PASS if check["id"].upper() in (root / "value").read_text() else FAIL

        self.engine.step(self.unexpected_proposal)
        with patch.object(Engine, "check", side_effect=probe):
            self.engine.signal("repair-a", "a", "")
            self.engine.step(lambda *_: {"summary": "repair a", "files": {"value": "A"}})
            self.engine.step(self.unexpected_proposal)
        self.engine.signal("wobble", "a", "")
        with patch.object(Engine, "check", side_effect=[FAIL, ProbeResult(1, "changed", "")]):
            self.engine.step(self.unexpected_proposal)
        self.assertEqual(self.engine.status()["check_evidence"]["a"]["outcome"], "unstable")
        with patch.object(Engine, "check", side_effect=probe):
            self.engine.signal("repair-b", "b", "")
            self.engine.step(lambda *_: {"summary": "repair b", "files": {"value": "AB"}})
            self.engine.review(2, "keep just the first change")
        view = self.engine.status()
        self.assertEqual(view["inconclusive_checks"], {})
        self.assertEqual(view["check_evidence"]["a"]["outcome"], "passed")
        self.assertEqual(view["check_evidence"]["a"]["event"], "reject-2")
        self.assertEqual((self.engine.worktree / "value").read_text(), "A")

    def test_interrupted_write_never_labels_a_candidate_as_the_current_worktree(self):
        self.initialize([("a", "startup", False)])

        def stop_before_write(state):
            if state["pending_write"]:
                raise RuntimeError("interrupted")

        with (
            patch.object(Engine, "check", side_effect=[FAIL, FAIL, PASS]),
            patch.object(self.engine, "recover", side_effect=stop_before_write),
            self.assertRaisesRegex(RuntimeError, "interrupted"),
        ):
            self.engine.step(lambda *_: {"summary": "repair", "files": {"value": "fixed"}})
        status = self.engine.status()
        self.assertTrue(status["worktree_write_pending"])
        self.assertNotIn("current_code", status["check_evidence"]["a"])
        self.assertEqual((self.engine.worktree / "value").read_text(), "before")
        self.engine.recover(self.engine.load())
        self.assertTrue(self.engine.status()["check_evidence"]["a"]["current_code"])
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")


if __name__ == "__main__":
    unittest.main()
