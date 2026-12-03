import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
import report

REPO = "owner/beaverloop"
BASE = "a" * 40
HEAD = "b" * 40


class ContributionReportTests(unittest.TestCase):
    def setUp(self):
        ref = patch.dict(os.environ, {"GITHUB_REF": "refs/heads/main"})
        ref.start()
        self.addCleanup(ref.stop)
        self.pr = {
            "number": 17,
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
            "head": {"ref": "candidate", "sha": HEAD, "repo": {"full_name": "fork/beaverloop"}},
        }
        self.run = {
            "id": 42, "run_attempt": 1, "event": "pull_request", "path": ".github/workflows/checks.yml",
            "status": "completed", "repository": {"full_name": REPO}, "head_sha": HEAD,
            "head_branch": "candidate", "head_repository": {"full_name": "fork/beaverloop"},
            "pull_requests": [{"number": 17, "base": {"sha": BASE}}],
        }

    def test_pr_run_fetches_only_the_exact_objects_from_the_trusted_checkout(self):
        with (
            patch.object(report, "api", return_value=self.pr) as api,
            patch.object(report, "git", side_effect=[BASE, "", HEAD, BASE]) as git,
        ):
            self.assertEqual(
                report.select_revisions(REPO, "workflow_run", {"workflow_run": self.run}),
                (HEAD, BASE, [self.pr]),
            )
        api.assert_called_once_with(f"repos/{REPO}/pulls/17")
        self.assertEqual(
            [item.args for item in git.call_args_list],
            [
                ("rev-parse", "HEAD"),
                ("fetch", "--no-tags", "origin", "refs/pull/17/head"),
                ("rev-parse", "FETCH_HEAD"),
                ("merge-base", BASE, HEAD),
            ],
        )

    def test_empty_pr_links_require_a_unique_association_and_run_receipt(self):
        self.run["pull_requests"] = []
        with (
            patch.object(report, "api", side_effect=[[{"number": 17}], self.pr]),
            patch.object(report, "attached_runs", return_value={42}) as attached,
        ):
            self.assertEqual(report.workflow_pull(REPO, {"workflow_run": self.run}), self.pr)
        attached.assert_called_once_with(REPO, self.pr)
        with (
            patch.object(report, "api", side_effect=[[{"number": 17}], self.pr]),
            patch.object(report, "attached_runs", return_value={99}),
            self.assertRaisesRegex(ValueError, "no confirmed association"),
        ):
            report.workflow_pull(REPO, {"workflow_run": self.run})

    def test_other_workflows_and_ambiguous_pr_links_are_rejected(self):
        with (
            patch.object(report, "api") as api,
            self.assertRaisesRegex(ValueError, "exactly one pull request"),
        ):
            run = {**self.run, "pull_requests": [{"number": 17}, {"number": 18}]}
            report.workflow_pull(REPO, {"workflow_run": run})
        api.assert_not_called()
        with (
            patch.object(report, "api") as api,
            self.assertRaisesRegex(ValueError, "pull request run from Checks"),
        ):
            run = {**self.run, "path": ".github/workflows/other.yml"}
            report.workflow_pull(REPO, {"workflow_run": run})
        api.assert_not_called()

    def test_changed_head_and_untrusted_ref_are_rejected_before_fetch(self):
        with (
            patch.object(report, "api", return_value=self.pr),
            patch.object(report, "git", return_value=BASE) as git,
            self.assertRaisesRegex(ValueError, "no longer matches"),
        ):
            run = {**self.run, "head_sha": "c" * 40}
            report.select_revisions(REPO, "workflow_run", {"workflow_run": run})
        git.assert_called_once_with("rev-parse", "HEAD")
        with (
            patch.dict(os.environ, {"GITHUB_REF": "refs/heads/candidate"}),
            patch.object(report, "api") as api,
            patch.object(report, "git", return_value=BASE) as git,
            self.assertRaisesRegex(ValueError, "trusted main"),
        ):
            report.select_revisions(REPO, "workflow_run", {"workflow_run": self.run})
        git.assert_called_once_with("rev-parse", "HEAD")
        api.assert_not_called()

    def test_advanced_main_still_scans_but_does_not_attribute_stale_checks(self):
        advanced = "c" * 40
        self.pr["base"]["sha"] = advanced
        with (
            patch.object(report, "api", return_value=self.pr),
            patch.object(report, "git", side_effect=[advanced, "", HEAD, BASE]) as git,
        ):
            self.assertEqual(
                report.select_revisions(REPO, "workflow_run", {"workflow_run": self.run}),
                (HEAD, BASE, [self.pr]),
            )
        self.assertEqual(git.call_args.args, ("merge-base", advanced, HEAD))
        with patch.object(report, "checks_at_decision") as checks_at_decision:
            checks = report.checks_for_trigger(REPO, self.pr, self.run, BASE)
        self.assertEqual(checks["status"], "unconfirmed")
        self.assertIn("scanned base", checks["reason"])
        checks_at_decision.assert_not_called()

    def test_missing_base_link_reports_unconfirmed_checks_even_with_a_run_link(self):
        self.run["pull_requests"] = []
        with patch.object(report, "checks_at_decision") as checks_at_decision:
            checks = report.checks_for_trigger(REPO, self.pr, self.run, BASE)
        self.assertEqual(checks["status"], "unconfirmed")
        self.assertIn("scanned base", checks["reason"])
        checks_at_decision.assert_not_called()

    def test_an_older_scan_base_cannot_verify_checks_when_github_keeps_it_on_the_pr(self):
        with (
            patch.object(report, "git", return_value="c" * 40) as git,
            patch.object(report, "checks_at_decision") as checks_at_decision,
        ):
            checks = report.checks_for_trigger(REPO, self.pr, self.run, BASE)
        self.assertIn("older than the trusted main snapshot", checks["reason"])
        git.assert_called_once_with("rev-parse", "HEAD")
        checks_at_decision.assert_not_called()

    def test_current_candidate_must_show_the_same_checks_attempt(self):
        attempt = f"https://github.com/{REPO}/actions/runs/42/attempts/1"
        checked = {"status": "verified", "run": attempt}
        with (
            patch.object(report, "git", return_value=BASE),
            patch.object(report, "checks_at_decision", return_value=checked),
        ):
            self.assertEqual(report.checks_for_trigger(REPO, self.pr, self.run, BASE), checked)
            self.run["run_attempt"] = 2
            result = report.checks_for_trigger(REPO, self.pr, self.run, BASE)
            self.assertEqual(result["status"], "unconfirmed")
            self.assertTrue(result["run"].endswith("/attempts/2"))
        with (
            patch.object(report, "git", side_effect=[BASE, "c" * 40]),
            patch.object(report, "checks_at_decision") as checks_at_decision,
        ):
            checks = report.checks_for_trigger(REPO, self.pr, self.run, BASE)
        self.assertIn("single commit", checks["reason"])
        checks_at_decision.assert_not_called()
