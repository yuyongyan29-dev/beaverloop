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

# Expected bytes are independent of the developer's Git diff settings.
REPORT_PATCH = b"""diff --git a/src/pkg/report.py b/src/pkg/report.py
index e2655a0..3288e2e 100644
--- a/src/pkg/report.py
+++ b/src/pkg/report.py
@@ -1 +1 @@
-description = f"report"
+description = "report"
"""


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
        self.patch = REPORT_PATCH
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
        self.history = self.enterContext(patch.object(delivery, "read_history", return_value=[]))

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

    @unittest.skipUnless(shutil.which("ruff"), "requires the cleanup tool")
    def test_unrelated_main_revisions_advance_beyond_previously_proposed_patches(self):
        candidate = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "maintenance/cleanup.py")
        )["candidate"]
        out = self.temp / "recomputed"
        old = {
            "pr": 14, "base": self.head, "head": "c" * 40, "status": "open",
            "path": self.path, "sha256": self.meta["sha256"],
        }
        history = [{**old, "pr": 10, "status": "closed-unmerged"}, old]
        next_path = "src/pkg/second.py"
        (self.repo / next_path).write_text('name = f"second"\n')
        self.git("add", next_path)
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "second")
        base = self.git("rev-parse", "HEAD").decode().strip()
        selected = candidate(self.repo, base, out, history)
        self.assertEqual((selected["status"], selected["path"]), ("candidate", next_path))
        self.assertEqual(selected["skipped"], history)
        patch_bytes = (out / "cleanup.patch").read_bytes()
        self.assertNotIn(self.path.encode(), patch_bytes)
        self.assertEqual(hashlib.sha256(patch_bytes).hexdigest(), selected["sha256"])
        seen = {**old, "pr": 15, "base": base, "path": next_path, "sha256": selected["sha256"]}
        exhausted = candidate(self.repo, base, out, [*history, seen])
        self.assertEqual((exhausted["status"], exhausted["path"]), ("no-new-cleanup", None))
        self.assertEqual(exhausted["skipped"], [*history, seen])
        self.assertEqual((out / "cleanup.patch").read_bytes(), b"")
        self.file.write_text('description = f"new display"\n')
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qam", "new")
        changed = candidate(self.repo, self.git("rev-parse", "HEAD").decode().strip(), out, history)
        self.assertEqual(changed["path"], self.path)
        self.assertNotEqual(changed["sha256"], old["sha256"])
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
            (copy / tamper).write_bytes(b"different")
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
            self.artifact(tamper="cleanup.patch")

    def test_history_snapshot_is_part_of_the_authenticated_artifact(self):
        (self.reports / "cleanup-history.json").write_text("[]")
        contents = delivery.read_files(self.reports)
        self.assertEqual(contents["cleanup-history.json"], b"[]")
        with self.assertRaisesRegex(ValueError, "originating artifact"):
            self.artifact(tamper="cleanup-history.json")
        self.meta["skipped"] = []
        self.save()
        (self.reports / "cleanup-history.json").unlink()
        with self.assertRaisesRegex(ValueError, "frozen cleanup history"):
            delivery.verify_metadata(delivery.read_files(self.reports), self.repo)

    @unittest.skipUnless(shutil.which("ruff"), "requires the cleanup tool")
    def test_replay_requires_the_exact_history_queries_including_empty_answers(self):
        folder = self.repo / "maintenance"
        folder.mkdir()
        selector = folder / "cleanup.py"
        shutil.copyfile(Path(delivery.__file__).with_name("cleanup.py"), selector)
        version = delivery.output("ruff", "--version").decode().split()[1]
        (folder / "requirements-cleanup.txt").write_text(f"ruff=={version}\n")
        next_path = "src/pkg/second.py"
        (self.repo / next_path).write_text('name = f"second"\n')
        self.git("add", "maintenance", next_path)
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "tools")
        base = self.git("rev-parse", "HEAD").decode().strip()
        original = self.temp / "original"
        capture = runpy.run_path(str(selector))["capture_candidate"]
        prior = {
            "pr": 14, "path": self.path, "sha256": self.meta["sha256"],
            "base": self.head, "head": "c" * 40, "status": "open",
        }
        meta = capture(
            self.repo, base, original, lambda sha: [prior] if sha == prior["sha256"] else []
        )
        self.assertEqual((meta["skipped"], meta["path"]), ([prior], next_path))
        frozen = json.loads((original / "cleanup-history.json").read_bytes())
        self.assertEqual(frozen, {prior["sha256"]: [prior], meta["sha256"]: []})
        patch_bytes = (original / "cleanup.patch").read_bytes()
        replay = self.temp / "replay"
        personal = self.temp / "xdg" / "git"
        personal.mkdir(parents=True)
        (personal / "attributes").write_text("*.py -diff\n")
        with patch.dict(os.environ, {
            "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.abbrev",
            "GIT_CONFIG_VALUE_0": "12", "GIT_CONFIG_KEY_1": "diff.noprefix",
            "GIT_CONFIG_VALUE_1": "true", "GIT_DIFF_OPTS": "--unified=0",
            "XDG_CONFIG_HOME": str(personal.parent),
        }):
            delivery.reproduce(self.repo, replay, meta, patch_bytes, frozen)
        self.assertEqual((replay / "cleanup.patch").read_bytes(), patch_bytes)
        with self.assertRaisesRegex(ValueError, "frozen lookup"):
            delivery.reproduce(self.repo, replay, meta, patch_bytes, None)
        with self.assertRaises(KeyError):
            delivery.reproduce(self.repo, replay, meta, patch_bytes, {prior["sha256"]: [prior]})
        with self.assertRaisesRegex(ValueError, "history queries differ"):
            delivery.reproduce(self.repo, replay, meta, patch_bytes, {**frozen, "f" * 64: []})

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
        both = self.patch + self.git(
            "-c", f"core.attributesFile={os.devnull}", "diff", "--src-prefix=a/", "--dst-prefix=b/"
        )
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
            patch.object(delivery, "open_cleanup_requests", return_value=[]),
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

    def test_later_empty_delivery_reads_the_open_cleanup_waiting_for_checks(self):
        self.patch = b""
        self.meta.update(path=None, status="no-safe-fix", sha256=hashlib.sha256(b"").hexdigest())
        self.save()
        repo = {"full_name": delivery.REPOSITORY}
        owner = delivery.REPOSITORY.partition("/")[0]
        old_base = "a" * 40
        head = "b" * 40
        branch = f"maintenance/cleanup-{old_base[:12]}-{'c' * 12}"
        older = {
            "number": 74, "state": "open", "merged_at": None,
            "user": {"id": 41898282, "type": "Bot"},
            "head": {"sha": head, "ref": branch, "repo": repo, "label": f"{owner}:{branch}"},
            "base": {"sha": old_base, "ref": "main", "repo": repo},
        }
        other = {**older, "number": 75, "user": {"id": 29, "type": "User"}}
        run = {
            "id": 456, "run_attempt": 1, "event": "pull_request",
            "head_repository": repo, "head_branch": branch, "head_sha": head,
            "pull_requests": [{"number": 74}], "conclusion": "action_required",
        }
        with (
            patch("cleanup_history._get", return_value=json.dumps([older, other]).encode()) as pulls,
            patch.object(delivery, "api", return_value={"total_count": 1, "workflow_runs": [run]}) as api,
            patch.object(delivery, "verify_artifact"),
            patch.object(delivery, "reproduce"),
            patch.object(delivery, "publish") as publish,
        ):
            receipt = delivery.deliver(self.reports, self.repo, True)

        self.assertEqual(receipt["status"], "no-safe-fix")
        self.assertEqual(receipt["open_cleanup_checks"], {
            "state": "observed",
            "pull_requests": [{
                "pr": 74, "branch": branch, "head": head, "base": old_base,
                "checks": {"state": "approval-required", "run": 456},
            }],
        })
        self.assertIn("state=open", pulls.call_args.args[0])
        self.assertIn(f"head_sha={head}", api.call_args.args[0])
        publish.assert_not_called()
        summary = delivery.delivery_summary(receipt)
        for evidence in ("/pull/74", "/actions/runs/456", "平台检查仍待批准", "记录的基准不同"):
            self.assertIn(evidence, summary)
        self.assertNotIn("/pull/75", summary)

    def test_open_cleanup_reads_share_a_deadline_and_report_remaining_requests(self):
        rows = [
            {"pr": number, "branch": f"branch-{number}", "head": self.head, "base": self.head}
            for number in (74, 75)
        ]
        with (
            patch.object(delivery, "open_cleanup_requests", return_value=rows) as requests,
            patch.object(delivery, "monotonic", side_effect=[100, 103, 114], create=True),
            patch.object(delivery, "platform_checks", return_value={"state": "unconfirmed"}) as checks,
        ):
            queue = delivery.open_cleanup_checks()

        requests.assert_called_once_with(delivery.REPOSITORY, deadline=112)
        checks.assert_called_once_with("branch-74", self.head, 74, timeout=9)
        self.assertEqual([row["checks"]["state"] for row in queue["pull_requests"]],
                         ["unconfirmed", "unconfirmed"])

    def test_unavailable_open_cleanup_list_is_reported_as_unconfirmed(self):
        with patch("cleanup_history._get", side_effect=OSError("unavailable")):
            queue = delivery.open_cleanup_checks()

        self.assertEqual(queue, {"state": "unconfirmed", "pull_requests": []})
        summary = delivery.delivery_summary({
            "open_cleanup_checks": queue, "status": "no-safe-fix",
            "path": None, "base": self.head, "skipped": [],
        })
        self.assertIn("无法回读其他开放清理请求", summary)

    def test_new_cleanup_pr_is_in_english_and_keeps_its_historical_commit_identity(self):
        delivery.apply_candidate(self.repo, self.meta, self.patch)
        receipt = {"status": "open", "pr": f"https://github.com/{delivery.REPOSITORY}/pull/74"}
        with (
            patch.object(delivery, "existing_pr", side_effect=[None, receipt]) as read_pr,
            patch.object(delivery, "ensure_branch") as create_branch,
            patch.object(delivery, "api") as api,
        ):
            self.assertEqual(delivery.publish(self.repo, self.meta, self.review), receipt)

        _, branch, commit = create_branch.call_args.args
        read_pr.assert_called_with(branch, commit)
        title = self.git("show", "-s", "--format=%s", commit).decode().strip()
        self.assertEqual(title, f"清理 {self.path} 中已验证的冗余写法")
        api.assert_called_once()
        self.assertEqual(api.call_args.args, ("pulls",))
        proposal = api.call_args.kwargs["body"]
        self.assertEqual(proposal["title"], f"Remove verified redundancy in {self.path}")
        self.assertEqual((proposal["head"], proposal["base"]), (branch, "main"))
        self.assertIn("passed type checking, linting, and the applicable tests", proposal["body"])
        self.assertIn(f"Base commit `{self.head}`.", proposal["body"])
        self.assertIn(f"[Maintenance run](https://github.com/{delivery.REPOSITORY}/actions/runs/123)", proposal["body"])

    def test_repeated_or_previously_closed_delivery_is_not_reopened(self):
        delivery.apply_candidate(self.repo, self.meta, self.patch)
        sha = delivery.make_commit(self.repo, self.head, self.path)
        repo = {"full_name": delivery.REPOSITORY}
        branch_name = f"maintenance/cleanup-{self.head[:12]}-{self.meta['sha256'][:12]}"
        owner = delivery.REPOSITORY.partition("/")[0]
        pr = {
            "user": {"id": 41898282, "type": "Bot"},
            "base": {"repo": repo, "ref": "main"},
            "head": {"repo": repo, "ref": branch_name, "label": f"{owner}:{branch_name}", "sha": sha},
            "state": "closed", "merged_at": None,
            "html_url": f"https://github.com/{delivery.REPOSITORY}/pull/14",
        }
        with (
            patch.object(delivery, "ensure_branch") as branch,
            patch.object(delivery, "api", return_value=[pr]) as api,
        ):
            self.assertEqual(
                delivery.publish(self.repo, self.meta, self.review)["status"], "closed"
            )
            branch.assert_not_called()
            self.assertEqual(api.call_count, 1)
            with patch.dict(pr["user"], id=123), self.assertRaisesRegex(ValueError, "unrelated"):
                delivery.publish(self.repo, self.meta, self.review)
            branch.assert_not_called()

    @unittest.skipUnless(shutil.which("ruff"), "requires the cleanup tool")
    def test_history_appearing_after_selection_stops_publication_and_guides_the_next_run(self):
        delivery.apply_candidate(self.repo, self.meta, self.patch)
        old = {
            "path": self.path, "sha256": self.meta["sha256"], "pr": 14, "status": "open",
            "base": "a" * 40, "head": "b" * 40,
        }
        self.history.return_value = [old]
        with (
            patch.object(delivery, "existing_pr", return_value=None),
            patch.object(delivery, "ensure_branch") as create,
            patch.object(delivery, "api") as write,
        ):
            result = delivery.publish(self.repo, self.meta, self.review)
        self.assertEqual(result, {"status": "already-proposed", "skipped": [old]})
        self.history.assert_called_once_with(delivery.REPOSITORY, only_digest=self.meta["sha256"])
        create.assert_not_called()
        write.assert_not_called()
        summary = delivery.delivery_summary({**result, "base": self.head, "path": self.path})
        self.assertIn("/pull/14", summary)
        self.assertIn("主线已前进", summary)
        self.assertIn("下次巡检", summary)
        self.git("restore", "--staged", "--worktree", "--", self.path)
        second = "src/pkg/second.py"
        (self.repo / second).write_text('item = f"next"\n')
        self.git("add", second)
        self.git("-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-qm", "next")
        selector = Path(delivery.__file__).with_name("cleanup.py")
        capture = runpy.run_path(str(selector))["capture_candidate"]
        fresh = capture(
            self.repo, self.git("rev-parse", "HEAD").decode().strip(), self.temp / "next",
            lambda digest: [row for row in result["skipped"] if row["sha256"] == digest],
        )
        self.assertEqual((fresh["path"], fresh["skipped"]), (second, [old]))

    def test_delivery_summary_distinguishes_waiting_for_check_approval(self):
        receipt = {
            "status": "open",
            "pr": f"https://github.com/{delivery.REPOSITORY}/pull/43",
            "head": self.head,
            "base": self.head,
            "path": self.path,
            "skipped": [],
            "platform_checks": {"state": "approval-required", "run": 123},
        }
        summary = delivery.delivery_summary(receipt)
        self.assertIn("平台检查仍待批准", summary)
        self.assertIn("/actions/runs/123", summary)

    def test_platform_check_report_only_accepts_the_exact_pull_request(self):
        branch = "maintenance/cleanup-example"
        repo = {"full_name": delivery.REPOSITORY}
        run = {
            "id": 123,
            "run_attempt": 1,
            "event": "pull_request",
            "head_repository": repo,
            "head_branch": branch,
            "head_sha": self.head,
            "pull_requests": [{"number": 43}],
            "conclusion": "action_required",
        }
        payload = {"total_count": 1, "workflow_runs": [run]}
        with patch.object(delivery, "api", return_value=payload) as api:
            self.assertEqual(
                delivery.platform_checks(branch, self.head, 43),
                {
                    "state": "approval-required",
                    "run": 123,
                },
            )
            self.assertIn("head_sha=" + self.head, api.call_args.args[0])
            self.assertEqual(
                delivery.platform_checks(branch, self.head, 14),
                {
                    "state": "not-observed",
                },
            )
        with patch.object(delivery, "api", side_effect=OSError("unavailable")):
            self.assertEqual(
                delivery.platform_checks(branch, self.head, 43),
                {
                    "state": "unconfirmed",
                },
            )

    def test_unreadable_publication_history_cannot_create_a_branch(self):
        delivery.apply_candidate(self.repo, self.meta, self.patch)
        self.history.side_effect = OSError("unavailable")
        with (
            patch.object(delivery, "existing_pr", return_value=None),
            patch.object(delivery, "ensure_branch") as create,
            self.assertRaises(OSError),
        ):
            delivery.publish(self.repo, self.meta, self.review)
        create.assert_not_called()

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
