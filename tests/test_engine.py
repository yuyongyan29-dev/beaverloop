import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.agent import Proposal, apply_edits
from self_improve.engine import Engine
from self_improve.project import LoopError, git, safe_path

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "report"


@unittest.skipUnless(sys.platform == "darwin", "requires the macOS probe sandbox")
class TrialTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name).resolve()
        self.repo = directory / "project"
        shutil.copytree(EXAMPLE / "project", self.repo)
        (self.repo / "other.py").write_text("VALUE = 1\n")
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "test baseline",
        )
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.engine = Engine(directory / "trial")
        self.config = directory / "config.json"
        config = json.loads((EXAMPLE / "config.json").read_text())
        config["allow"].append(
            "probe.py"
        )  # Direct verifier sources are protected even when included.
        config["allow"].append("other.py")
        config["checks"][0]["edit_paths"] = ["report.py", "probe.py"]
        self.config.write_text(json.dumps(config))
        self.engine.initialize(self.repo, self.config, "HEAD")
        self.requests: list[str] = []

    def proposer(self, context: dict[str, object], timeout: float) -> Proposal:
        del timeout
        name = context["failed_check"]["id"]
        self.requests.append(name)
        self.assertNotIn("probe.py", context["sources"])
        source = context["sources"]["report.py"]
        if name == "normal":
            content = source.replace('("amount", "customer")', '("customer", "amount")')
        else:
            self.assertEqual(context["protected_checks"], ["normal"])
            content = source.replace(
                'f"{request_id}-{attempt}.csv"', 'f"{request_id}.csv"'
            ).replace(
                "    with artifact.open",
                "    if artifact.exists():\n        return artifact\n    with artifact.open",
            )
        return {"summary": name, "files": {"report.py": content}}

    def drain(self, propose=None) -> None:
        for _ in range(12):
            if not self.engine.step(propose or self.proposer):
                return
        self.fail("controller did not reach a waiting point")

    def assert_original_untouched(self) -> None:
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(git(self.repo, "remote"), "")
        self.assertEqual(git(self.engine.worktree, "rev-parse", "HEAD"), self.base)

    def test_both_paths_retain_previous_behavior_and_do_not_commit(self) -> None:
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.engine.signal("normal-path", "report.normal", "normal run")
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.assertTrue(self.engine.signal("retry-path", "report.retry", "duplicate file"))
        self.assertFalse(self.engine.signal("retry-path", "report.retry", "duplicate file"))
        self.engine = Engine(self.engine.directory)  # New controller, same persisted trial.
        self.drain()
        self.assertEqual(self.requests, ["normal", "retry"])
        self.assertEqual(self.engine.load()["rounds"][1]["verified_checks"], ["normal", "retry"])
        self.engine.signal("retry-again", "report.retry", "repeat after the fix")
        self.drain()
        self.assertEqual(self.requests, ["normal", "retry"])
        self.assert_original_untouched()

    def test_verifier_write_is_rejected_and_the_candidate_cools_down(self) -> None:
        def only_modify_verifier(context: dict[str, object], timeout: float) -> Proposal:
            self.requests.append("normal")
            return {"summary": "invalid", "files": {"probe.py": 'print("OK")\n'}}

        self.drain(only_modify_verifier)
        self.engine.signal("old-evidence", "report.normal", "repeated outcome")
        self.drain(only_modify_verifier)
        self.assertEqual(self.requests, ["normal", "normal"])
        self.assertEqual(self.engine.load()["rounds"], [])
        self.assertIn("unapproved path", self.engine.status()["latest_attempts"][0])
        self.assert_original_untouched()

    def test_restart_materializes_a_verified_pending_write(self) -> None:
        # Interruption after the journal is saved and before the worktree is visibly updated.
        real_recover = self.engine.recover

        def interrupt(state):
            if state["pending_write"]:
                raise InterruptedError("simulated interruption")
            real_recover(state)

        with patch.object(self.engine, "recover", interrupt), self.assertRaises(InterruptedError):
            self.engine.step(self.proposer)
        self.assertEqual(len(self.engine.load()["rounds"]), 1)
        self.engine = Engine(self.engine.directory)
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.assertIn('("customer", "amount")', (self.engine.worktree / "report.py").read_text())
        self.assert_original_untouched()

    def test_changes_outside_check_scope_are_rejected(self) -> None:
        def unrelated_patch(context: dict[str, object], timeout: float) -> Proposal:
            self.assertNotIn("other.py", context["sources"])
            proposal = self.proposer(context, timeout)
            proposal["files"]["other.py"] = "VALUE = 2\n"
            return proposal

        self.drain(unrelated_patch)
        self.assertEqual(self.engine.load()["rounds"], [])
        self.assertEqual((self.engine.worktree / "other.py").read_text(), "VALUE = 1\n")
        self.assertIn("unapproved path: other.py", self.engine.status()["latest_attempts"][0])

    def test_rejecting_a_round_blocks_a_dependent_trial_change(self) -> None:
        self.drain()
        self.engine.signal("retry-path", "report.retry", "duplicate file")
        self.drain()
        self.engine.review(1, "Keep the original schema for now.")
        self.assertEqual(
            [row["status"] for row in self.engine.load()["rounds"]], ["rejected", "blocked"]
        )
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")
        self.assert_original_untouched()


class ProjectPathTests(unittest.TestCase):
    def test_reject_git_metadata_and_noncanonical_paths(self) -> None:
        for name in (".git", ".Git", "src/../other", "src//two", "/absolute"):
            with self.subTest(name=name), self.assertRaises(LoopError):
                safe_path(Path.cwd(), name)

    def test_proposed_excerpt_must_match_once(self) -> None:
        source = {"test.py": "a = 1\nb = 1\n"}
        self.assertEqual(
            apply_edits(source, [{"path": "test.py", "old": "b = 1", "new": "b = 2"}]),
            {"test.py": "a = 1\nb = 2\n"},
        )
        with self.assertRaises(LoopError):
            apply_edits(source, [{"path": "test.py", "old": "1", "new": "2"}])
