import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
import deliver_cleanup as delivery


class CleanupDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.temp / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.path = "src/pkg/report.py"
        self.file = self.repo / self.path
        self.file.parent.mkdir(parents=True)
        self.file.write_text('description = f"report"\n')
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "base")
        self.head = self.git("rev-parse", "HEAD").decode().strip()
        self.file.write_text('description = "report"\n')
        self.patch = self.git("diff")
        self.git("restore", self.path)
        self.meta = {
            "base": self.head,
            "path": self.path,
            "status": "candidate",
            "sha256": hashlib.sha256(self.patch).hexdigest(),
        }
        self.review = {
            "head": self.head,
            "complete": True,
            "event": "schedule",
            "run_id": "123",
            "run_attempt": 1,
        }
        self.reports = self.temp / "reports"
        self.reports.mkdir()
        self.save()
        self.run = {
            "id": 123,
            "run_attempt": 1,
            "head_sha": self.head,
            "head_branch": "main",
            "repository": {"full_name": delivery.REPOSITORY},
            "head_repository": {"full_name": delivery.REPOSITORY},
            "event": "schedule",
            "path": ".github/workflows/maintenance.yml",
            "status": "completed",
            "conclusion": "success",
        }
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}))
        self.enterContext(patch.object(delivery, "main_sha", return_value=self.head))

    @unittest.skipUnless(shutil.which("ruff"), "requires the cleanup tool")
    def test_real_nonempty_patch_under_default_temp_directory(self):
        module = Path(__file__).resolve().parents[1] / "maintenance/cleanup.py"
        candidate = runpy.run_path(str(module))["candidate"]
        out = self.temp / "rebuilt"
        meta = candidate(self.repo, self.head, out)
        self.assertEqual(meta["path"], self.path)
        self.assertEqual(meta["status"], "candidate")
        self.assertEqual((out / "cleanup.patch").read_bytes(), self.patch)
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def git(self, *args):
        return delivery.git(self.repo, *args)

    def save(self):
        (self.reports / "cleanup.patch").write_bytes(self.patch)
        (self.reports / "review.json").write_text(json.dumps(self.review))
        (self.reports / "cleanup.json").write_text(json.dumps(self.meta))

    def artifact(self, *, success=True, tamper=False):
        contents = delivery.read_files(self.reports)
        copy = self.temp / "trusted"
        copy.mkdir()
        for name, content in contents.items():
            (copy / name).write_bytes(content)
        if tamper:
            (copy / "cleanup.patch").write_bytes(b"different")
        jobs = {
            "jobs": [
                {
                    "name": "Maintenance review",
                    "status": "completed",
                    "conclusion": "success" if success else "failure",
                }
            ]
        }
        with (
            patch.object(delivery, "api", side_effect=[self.run, jobs]),
            patch.object(delivery, "output") as download,
        ):
            delivery.verify_artifact(self.review, contents, copy)
            args = download.call_args.args
            self.assertIn("maintenance-123-1", args)

    def test_requires_authentic_artifact_bytes(self):
        with self.assertRaisesRegex(ValueError, "originating artifact"):
            self.artifact(tamper=True)

    def test_fork_cannot_supply_artifact(self):
        self.run["head_repository"] = {"full_name": "unknown/fork"}
        with self.assertRaisesRegex(ValueError, "main revision"):
            self.artifact()

    def test_reviewer_must_finish(self):
        with self.assertRaisesRegex(ValueError, "job did not succeed"):
            self.artifact(success=False)

    def test_local_replay_cannot_consume_in_progress_or_failed_run(self):
        for state in [("in_progress", None), ("completed", "failure")]:
            self.run.update(zip(("status", "conclusion"), state))
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, "successful"):
                delivery.check_execution(self.run, 1)

    def test_cloud_execution_must_be_the_same_workflow_run(self):
        self.run.update(status="in_progress", conclusion=None)
        env = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": delivery.REPOSITORY,
            "GITHUB_EVENT_NAME": "schedule",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": self.head,
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "1",
        }
        with patch.dict(os.environ, env):
            self.artifact()
            with (
                patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request"}),
                self.assertRaisesRegex(ValueError, "context"),
            ):
                delivery.check_execution(self.run, 1)

    def test_stale_baseline_and_unexpected_event(self):
        with (
            patch.object(delivery, "main_sha", return_value="b" * 40),
            self.assertRaisesRegex(ValueError, "Stale"),
        ):
            delivery.verify_metadata(delivery.read_files(self.reports), self.repo)
        self.review["event"] = "pull_request"
        self.save()
        with self.assertRaisesRegex(ValueError, "periodic"):
            delivery.verify_metadata(delivery.read_files(self.reports), self.repo)

    def test_scope_and_single_file(self):
        with self.assertRaisesRegex(ValueError, "under src"):
            delivery.apply_candidate(
                self.repo, {**self.meta, "path": "../tests/check.py"}, self.patch
            )
        other = self.file.with_name("another.py")
        other.write_text("a = 0\n")
        self.git("add", ".")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "another"
        )
        other.write_text("a = 1\n")
        both = self.patch + self.git("diff")
        self.git("restore", ".")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            delivery.apply_candidate(self.repo, self.meta, both)

    def test_dry_run_applies_only_to_independent_clone(self):
        def validate(clone, temp):
            self.assertNotEqual(clone, self.repo)
            self.assertEqual((clone / self.path).read_text(), 'description = "report"\n')

        with (
            patch.object(delivery, "verify_artifact"),
            patch.object(delivery, "reproduce") as reproduce,
            patch.object(delivery, "validate", side_effect=validate) as verify,
            patch.object(delivery, "publish") as publish,
        ):
            self.assertEqual(delivery.deliver(self.reports, self.repo)["status"], "verified")
            reproduce.assert_called_once()
            verify.assert_called_once()
            publish.assert_not_called()
        self.assertFalse(self.git("status", "--porcelain"))

    def test_mismatching_recomputed_candidate_is_refused_before_validation(self):
        tools = self.repo / "maintenance"
        tools.mkdir()
        (tools / "requirements-cleanup.txt").write_text("ruff==1.2.3 --hash=sha256:unused\n")
        with (
            patch.object(delivery, "output", return_value=b"ruff 1.2.3\n"),
            patch.object(delivery.runpy, "run_path", return_value={"candidate": lambda *args: {}}),
            self.assertRaisesRegex(ValueError, "metadata differs"),
        ):
            delivery.reproduce(self.repo, self.temp / "new", self.meta, self.patch)

    def test_linux_cleanup_propagates_a_failed_trial_suite_without_publisher_credentials(self):
        tests = self.repo / "tests"
        tests.mkdir()
        for name in ("inspection", "architecture", "maintenance_lessons", "cleanup_delivery"):
            (tests / f"test_{name}.py").touch()
        seen = []

        def execute(command, **kwargs):
            seen.append(command)
            self.assertNotIn("GH_TOKEN", kwargs["env"])
            if command[-1] == "maintenance/linux_trials.py":
                raise subprocess.CalledProcessError(23, command)

        with (
            patch.object(sys, "platform", "linux"),
            patch.dict(os.environ, GH_TOKEN="fixture"),
            patch.object(delivery.subprocess, "run", side_effect=execute),
            self.assertRaises(subprocess.CalledProcessError) as failure,
        ):
            delivery.validate(self.repo, self.temp)
        self.assertEqual(failure.exception.returncode, 23)
        self.assertEqual(seen[-1], [sys.executable, "-I", "maintenance/linux_trials.py"])

    def test_no_patch_and_failed_checks_never_publish(self):
        with (
            patch.object(delivery, "verify_artifact"),
            patch.object(delivery, "reproduce"),
            patch.object(delivery, "validate", side_effect=ValueError("failed tests")) as validate,
            patch.object(delivery, "publish") as publish,
        ):
            with self.assertRaisesRegex(ValueError, "failed tests"):
                delivery.deliver(self.reports, self.repo, True)
            self.patch = b""
            self.meta.update(
                path=None, status="no-safe-fix", sha256=hashlib.sha256(b"").hexdigest()
            )
            self.save()
            self.assertEqual(
                delivery.deliver(self.reports, self.repo, True)["status"], "no-safe-fix"
            )
            self.assertEqual(validate.call_count, 1)
            publish.assert_not_called()

    def test_repeated_or_previously_closed_delivery_is_not_reopened(self):
        delivery.apply_candidate(self.repo, self.meta, self.patch)
        sha = delivery.make_commit(self.repo, self.head, self.path)
        with (
            patch.object(delivery, "ensure_branch") as branch,
            patch.object(
                delivery,
                "api",
                return_value=[
                    {
                        "head": {"repo": {"full_name": delivery.REPOSITORY}, "sha": sha},
                        "state": "closed",
                        "html_url": "https://github.com/example",
                    }
                ],
            ) as api,
        ):
            self.assertEqual(
                delivery.publish(self.repo, self.meta, self.review)["status"], "closed"
            )
            branch.assert_not_called()
            self.assertEqual(api.call_count, 1)

    def test_existing_branch_has_to_match_and_lost_pr_response_is_reconciled(self):
        delivery.apply_candidate(self.repo, self.meta, self.patch)
        sha = delivery.make_commit(self.repo, self.head, self.path)
        with (
            patch.object(
                delivery,
                "api",
                return_value=[{"ref": "refs/heads/cleanup", "object": {"sha": "wrong"}}],
            ),
            self.assertRaisesRegex(ValueError, "different work"),
        ):
            delivery.ensure_branch(self.repo, "cleanup", sha)
        seen = {"status": "open", "pr": "https://github.com/example", "head": sha}
        error = subprocess.CalledProcessError(1, "gh")
        with (
            patch.object(delivery, "existing_pr", side_effect=[None, seen]),
            patch.object(delivery, "ensure_branch"),
            patch.object(delivery, "api", side_effect=error) as api,
        ):
            self.assertEqual(delivery.publish(self.repo, self.meta, self.review), seen)
            self.assertEqual(api.call_args.args, ("pulls",))


if __name__ == "__main__":
    unittest.main()
