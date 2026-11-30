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
                    "checks": {
                        "status": "unconfirmed",
                        "missing": ["inspection (ubuntu-latest): Run isolated Linux trials as the runner user"],
                    },
                    "title": "external text",
                }
            ],
        }

    def download(self, argv, **kwargs):
        (Path(argv[-1]) / "review.json").write_text(json.dumps(self.report))

    def test_run_is_verified_and_only_decisions_reach_next_round(self):
        with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
            signal = feed.import_latest(self.directory, [self.run])
            self.assertEqual(feed.import_latest(self.directory, [self.run]), signal)
            download.assert_called_once()
        decisions = feed.prior_decisions(self.directory)
        self.assertEqual(decisions[0]["decision"], "hold")
        self.assertEqual(
            decisions[0]["missing_checks"], ["ubuntu-latest", "Run isolated Linux trials as the runner user"]
        )
        self.assertNotIn("external text", json.dumps(decisions))
        self.assertEqual(decisions[0]["source"], f"https://github.com/{feed.REPOSITORY}/pull/4")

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
