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
        with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
            signal = feed.import_latest(self.directory, [self.run])
            self.assertEqual(feed.import_latest(self.directory, [self.run]), signal)
            download.assert_called_once()
        decisions = feed.prior_decisions(self.directory)
        self.assertEqual(decisions[0]["decision"], "hold")
        self.assertNotIn("external text", json.dumps(decisions))
        self.assertEqual(decisions[0]["source"], f"https://github.com/{feed.REPOSITORY}/pull/4")

    def test_wrong_branch_event_and_source_are_ignored(self):
        other = {**self.run, "head_repository": {"full_name": "fork/project"}}
        runs = [other, {**self.run, "head_branch": "other"}, {**self.run, "event": "pull_request"}]
        self.assertIsNone(feed.import_latest(self.directory, runs))
        self.assertEqual(feed.prior_decisions(self.directory), [])

    def test_invalid_local_receipt_is_ignored_and_recovered_from_the_same_run(self):
        path = self.directory / feed.FILE
        for data in (
            '{"signal":',
            json.dumps({"signal": "github-maintenance-42-2", "source_revision": "a" * 40}),
            json.dumps({
                "signal": "github-maintenance-42-2",
                "source_revision": "a" * 40,
                "decisions": [{"pr": 4}],
            }),
        ):
            with self.subTest(data=data):
                path.write_text(data)
                self.assertEqual(feed.prior_decisions(self.directory), [])
                with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
                    self.assertEqual(feed.import_latest(self.directory, [self.run]),
                                     "github-maintenance-42-2")
                    feed.import_latest(self.directory, [self.run])
                    download.assert_called_once()
                self.assertEqual(feed.prior_decisions(self.directory)[0]["pr"], 4)

    def test_cached_decisions_must_match_the_verified_summary(self):
        path = self.directory / feed.FILE
        with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
            key = feed.import_latest(self.directory, [self.run])
            verified = json.loads(path.read_text())
            decision = verified["decisions"][0]
            changes = (
                {"pr": True},
                {"head": "invalid"},
                {"decision": "merge", "lesson_id": "merge-reviewed-head"},
                {"outcome": "unknown"},
                {"source": "unexpected source"},
                {"missing_checks": ["unknown check"]},
                {"missing_checks": [False]},
                {"extra": "unexpected field"},
            )
            for change in changes:
                with self.subTest(change=change):
                    damaged = {**decision, **change}
                    path.write_text(json.dumps({**verified, "decisions": [damaged]}))
                    self.assertEqual(feed.prior_decisions(self.directory), [])
                    self.assertEqual(feed.import_latest(self.directory, [self.run]), key)
                    self.assertEqual(feed.prior_decisions(self.directory), [decision])
            feed.import_latest(self.directory, [self.run])
            self.assertEqual(download.call_count, 1 + len(changes))

    def test_receipt_for_same_run_with_wrong_revision_is_rechecked(self):
        with patch.object(feed.subprocess, "run", side_effect=self.download) as download:
            feed.import_latest(self.directory, [self.run])
            path = self.directory / feed.FILE
            receipt = json.loads(path.read_text())
            path.write_text(json.dumps({**receipt, "source_revision": "c" * 40}))
            feed.import_latest(self.directory, [self.run])
            self.assertEqual(download.call_count, 2)
            self.assertEqual(json.loads(path.read_text())["source_revision"], "a" * 40)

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
