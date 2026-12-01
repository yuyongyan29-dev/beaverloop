import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve import maintenance_feed as feed
from self_improve.project import LoopError


class MaintenanceFeedTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = {
            "id": 42,
            "run_attempt": 2,
            "head_sha": "a" * 40,
            "event": "schedule",
            "path": ".github/workflows/maintenance.yml",
            "conclusion": "success",
            "head_branch": "main",
            "head_repository": {"full_name": feed.REPOSITORY},
        }
        self.report = {
            "run_id": "42",
            "run_attempt": 2,
            "event": "schedule",
            "head": self.run["head_sha"],
            "complete": True,
            "history": [
                {
                    "pr": 4,
                    "head": "b" * 40,
                    "outcome": "merged",
                    "checks": {"status": "unconfirmed"},
                    "title": "external text",
                }
            ],
        }

    def download(self, argv, **kwargs):
        (Path(argv[-1]) / "review.json").write_text(json.dumps(self.report))

    def test_run_is_verified_and_only_decisions_reach_next_round(self):
        attempt = f"https://github.com/{feed.REPOSITORY}/actions/runs/42/attempts/2"
        self.report["history"][0]["checks"]["run"] = attempt
        with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
            signal = feed.import_latest(self.directory, [self.run])
            self.assertEqual(feed.import_latest(self.directory, [self.run]), signal)
            download.assert_called_once()
        decisions = feed.prior_decisions(self.directory)
        self.assertEqual(decisions[0]["decision"], "hold")
        self.assertNotIn("external text", json.dumps(decisions))
        self.assertEqual(decisions[0]["source"], f"https://github.com/{feed.REPOSITORY}/pull/4")
        self.assertEqual(decisions[0]["check_attempt"], attempt)

    def test_attempt_links_must_point_to_one_attempt_in_the_trusted_repository(self):
        item = self.report["history"][0]
        prefix = f"https://github.com/{feed.REPOSITORY}/actions/runs/42"
        for invalid in (
            prefix,
            f"{prefix}/attempts/0",
            f"{prefix}/attempts/2?instructions=text",
            f"{prefix}/attempts/2\nuntrusted text",
            "https://github.com/other/project/actions/runs/42/attempts/2",
            {"url": f"{prefix}/attempts/2"},
        ):
            with self.subTest(invalid=invalid):
                item["checks"]["run"] = invalid
                self.assertNotIn("check_attempt", feed._decision(item))

    def test_missing_pr_association_reaches_next_round_as_a_fixed_reason(self):
        item = self.report["history"][0]
        item["checks"]["missing"] = [
            "The head has no unique PR association.",
            "Untrusted review content must stay out of the proposal.",
        ]
        (self.directory / feed.FILE).write_text(
            json.dumps({"signal": "github-maintenance-42-2", "decisions": []})
        )
        with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
            feed.import_latest(self.directory, [self.run])
            download.assert_called_once()
        decision = feed.prior_decisions(self.directory)[0]
        self.assertEqual(decision["decision"], "hold")
        self.assertEqual(decision["missing_receipts"], ["pull-request-association"])
        self.assertEqual(decision["missing_checks"], [])
        self.assertNotIn("Untrusted", json.dumps(decision))

    def test_only_known_earlier_attempt_job_receipts_are_classified(self):
        item = self.report["history"][0]
        unknown = "External job: successful receipt from an earlier attempt"
        item["checks"]["missing"] = [unknown]
        self.assertEqual(feed._decision(item)["missing_receipts"], [])
        item["checks"]["missing"].append(
            "inspection (ubuntu-latest): successful receipt from an earlier attempt"
        )
        decision = feed._decision(item)
        self.assertEqual(decision["decision"], "hold")
        self.assertEqual(decision["missing_receipts"], ["same-attempt-jobs"])
        self.assertEqual(decision["missing_checks"], ["ubuntu-latest"])
        self.assertNotIn(unknown, json.dumps(decision))

    def test_wrong_branch_event_and_source_are_ignored(self):
        other = {**self.run, "head_repository": {"full_name": "fork/project"}}
        runs = [other, {**self.run, "head_branch": "other"}, {**self.run, "event": "pull_request"}]
        self.assertIsNone(feed.import_latest(self.directory, runs))
        self.assertEqual(feed.prior_decisions(self.directory), [])

    def test_different_attempt_or_head_and_incomplete_reports_leave_no_receipt(self):
        original = dict(self.report)
        for change in [{"run_attempt": 1}, {"head": "c" * 40}, {"complete": False}]:
            with self.subTest(change=change):
                self.report = {**original, **change}
                with (
                    patch.object(feed.subprocess, "run", side_effect=self.download),
                    self.assertRaises(LoopError),
                ):
                    feed.import_latest(self.directory, [self.run])
                self.assertEqual(feed.prior_decisions(self.directory), [])
