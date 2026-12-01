import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.agent import Proposal, apply_edits
from self_improve.delivery import export_reviewed
from self_improve.engine import Engine, contract_digest
from self_improve.project import LoopError, git, safe_path, snapshot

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

    def test_committed_links_are_readable_in_verification_and_kept_in_export(self) -> None:
        (self.repo / "check-entry.py").symlink_to("probe.py")
        (self.repo / "docs-link.py").symlink_to("other.py")
        git(self.repo, "add", "check-entry.py", "docs-link.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "add verification link",
        )
        self.base = git(self.repo, "rev-parse", "HEAD")
        config = json.loads(self.config.read_text())
        config["allow"].append("docs-link.py")
        check = config["checks"][0]
        check["argv"][1] = "check-entry.py"
        check["edit_paths"].append("docs-link.py")
        self.config.write_text(json.dumps(config))
        self.engine = Engine(self.repo.parent / "linked-trial")
        self.engine.initialize(self.repo, self.config, "HEAD")

        def propose(context, timeout):
            self.assertNotIn("docs-link.py", context["sources"])
            return self.proposer(context, timeout)

        self.drain(propose)
        self.assertEqual(self.requests, ["normal"])
        self.engine.review(1, None)
        result = export_reviewed(self.engine, self.repo.parent / "linked-export")
        self.assertEqual((result / "check-entry.py").readlink(), Path("probe.py"))
        self.assertEqual((result / "docs-link.py").readlink(), Path("other.py"))
        self.assert_original_untouched()

    def test_snapshot_rejects_external_and_uncommitted_links(self) -> None:
        external = self.repo.parent / "external.txt"
        external.write_text("outside the project\n")
        link = self.repo / "report.py"
        link.unlink()
        link.symlink_to("../external.txt")
        with (
            self.assertRaisesRegex(LoopError, "outside the trial's editable scope"),
            snapshot(self.repo, {"report.py"}),
        ):
            self.fail("uncommitted link was copied")

        git(self.repo, "add", "report.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "add external link",
        )
        with (
            self.assertRaisesRegex(LoopError, "outside the project"),
            snapshot(self.repo, {"report.py"}),
        ):
            self.fail("out-of-project link was copied")
        self.assertEqual(external.read_text(), "outside the project\n")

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

    def test_restart_before_verification_reuses_returned_proposal(self) -> None:
        with (
            patch.object(self.engine, "verify_proposal", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.engine.step(self.proposer)
        self.assertIn("verifying", self.engine.load())
        self.assertEqual(self.requests, ["normal"])
        self.engine = Engine(self.engine.directory)
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.assertNotIn("verifying", self.engine.load())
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

    def test_preserve_passing_active_checks_in_the_same_round(self) -> None:
        state = self.engine.load()
        state["settings"]["checks"][0]["edit_paths"].append("other.py")
        body = "from pathlib import Path; print(Path('other.py').read_text(), end='')"
        state["settings"]["checks"].extend(
            [
                {
                    "id": "existing",
                    "argv": ["python3", "-c", body],
                    "stdout": "VALUE = 1\n",
                    "stdin": "",
                    "on": ["startup"],
                },
                {
                    "id": "dormant",
                    "argv": ["unavailable-probe"],
                    "stdout": "OK\n",
                    "stdin": "",
                    "on": ["another-event"],
                },
            ]
        )
        state["contract_sha256"] = contract_digest(state["settings"])
        self.engine.save(state)

        def repair(context: dict[str, object], timeout: float) -> Proposal:
            self.assertEqual(context["protected_checks"], ["existing"])
            proposal = self.proposer(context, timeout)
            if len(self.requests) == 1:
                proposal["files"]["other.py"] = "VALUE = 2\n"
            return proposal

        self.drain(repair)
        state = self.engine.load()
        self.assertEqual(self.requests, ["normal", "normal"])
        self.assertEqual(state["rounds"][0]["verified_checks"], ["existing", "normal"])
        self.assertIn(
            "Independent check failed: existing", self.engine.status()["latest_attempts"][0]
        )
        self.assertEqual((self.engine.worktree / "other.py").read_text(), "VALUE = 1\n")

    def test_reject_rechecks_signal_scoped_checks_absent_from_legacy_round(self) -> None:
        state = self.engine.load()
        body = "from pathlib import Path as P; "
        scenarios = [
            ("policy", "startup", "P('other.py').read_text() == 'VALUE = 2\\n'"),
            (
                "existing",
                "release",
                (
                    "P('other.py').read_text() == 'VALUE = 2\\n' or "
                    "not P('report.py').read_text().endswith('# retry disabled\\n')"
                ),
            ),
            ("export", "release", "P('report.py').read_text().endswith('# retry disabled\\n')"),
        ]
        state["settings"]["checks"] = [
            {
                "id": name,
                "argv": ["python3", "-c", body + f"print({condition})"],
                "stdout": "True\n",
                "stdin": "",
                "on": [signal],
            }
            for name, signal, condition in scenarios
        ]
        state["contract_sha256"] = contract_digest(state["settings"])
        self.engine.save(state)

        def repair(context: dict[str, object], _timeout: float) -> Proposal:
            if context["failed_check"]["id"] == "policy":
                return {"summary": "policy", "files": {"other.py": "VALUE = 2\n"}}
            return {
                "summary": "export",
                "files": {
                    "report.py": context["sources"]["report.py"] + "# retry disabled\n",
                },
            }

        self.drain(repair)
        self.engine.signal("export-observed", "release", "Export behavior changed.")
        self.drain(repair)
        state = self.engine.load()
        self.assertEqual(state["rounds"][1]["verified_checks"], ["existing", "export", "policy"])
        state["rounds"][1]["verified_checks"].remove("existing")  # v0.1.1 omitted this check.
        self.engine.save(state)

        self.engine.review(1, "Keep the original policy.")
        self.assertEqual(
            [row["status"] for row in self.engine.load()["rounds"]], ["rejected", "blocked"]
        )
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")
        self.assert_original_untouched()

    def test_two_overlapping_guard_regressions_pause_across_restart(self) -> None:
        self.drain()
        self.engine.signal("retry-round", "report.retry", "Retry duplicated an export")

        def break_guard(context, timeout):
            proposal = self.proposer(context, timeout)
            proposal["files"]["report.py"] = proposal["files"]["report.py"].replace(
                '("customer", "amount")', '("amount", "customer")'
            )
            return proposal

        self.drain(break_guard)
        self.assertEqual(self.requests, ["normal", "retry", "retry"])
        self.assertTrue(self.engine.status()["pause_reason"])
        self.engine = Engine(self.engine.directory)
        self.drain(break_guard)
        self.assertEqual(len(self.requests), 3)
        self.engine.resume()
        self.drain()
        self.assertEqual(len(self.engine.load()["rounds"]), 2)
        self.assertFalse(self.engine.status()["pause_reason"])
        self.assert_original_untouched()

    def test_changed_verifier_is_detected_before_running(self) -> None:
        state = self.engine.load()
        state["settings"]["checks"][0]["stdout"] = "accept anything"
        self.engine.save(state)
        with self.assertRaisesRegex(LoopError, "frozen verification"):
            self.engine.step(self.proposer)
        self.assertFalse(self.requests)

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
