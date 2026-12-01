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
        attempt = f"https://github.com/{feed.REPOSITORY}/actions/runs/42/attempts/2"
        self.report["history"][0]["checks"]["run"] = attempt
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
        self.assertEqual(decisions[0]["check_attempt"], attempt)
        self.assertIsNone(feed.prior_scan_coverage(self.directory))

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

    def test_coverage_is_bounded_to_verified_head_counts_and_source_revision(self):
        counts = {
            "python_entries": 84,
            "python_scanned": 84,
            "python_gaps": 0,
            "other_entries": 70,
        }
        self.report["coverage"] = {
            "head": {**counts, "extra": "external text"},
            "base": {"description": "not the selected commit"},
        }
        with patch.object(feed.subprocess, "run", side_effect=self.download):
            feed.import_latest(self.directory, [self.run])
        self.assertEqual(feed.prior_scan_coverage(self.directory), {
            "source_revision": self.run["head_sha"], **counts,
        })
        self.assertNotIn("external text", (self.directory / feed.FILE).read_text())

    def test_invalid_counts_are_unknown_and_do_not_remove_verified_decisions(self):
        valid = {
            "python_entries": 1,
            "python_scanned": 1,
            "python_gaps": 0,
            "other_entries": 2,
        }
        for extra in (
            {"python_scanned": True},
            {"python_scanned": 0},
            {"other_entries": -1},
            {"python_gaps": None},
        ):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as folder:
                self.report["coverage"] = {"head": {**valid, **extra}}
                trial = Path(folder)
                with patch.object(feed.subprocess, "run", side_effect=self.download):
                    feed.import_latest(trial, [self.run])
                self.assertIsNone(feed.prior_scan_coverage(trial))
                self.assertEqual(feed.prior_decisions(trial)[0]["pr"], 4)

    def test_status_coverage_is_unknown_when_the_local_receipt_cannot_be_read(self):
        path = self.directory / feed.FILE
        for contents in ("{", "[]"):
            with self.subTest(contents=contents):
                path.write_text(contents, encoding="utf-8")
                self.assertIsNone(feed.prior_scan_coverage(self.directory))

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

    def test_malformed_run_identity_cannot_reach_the_next_proposal(self):
        path = self.directory / feed.FILE
        with patch.object(feed.subprocess, "run", side_effect=self.download):
            feed.import_latest(self.directory, [self.run])
        saved = json.loads(path.read_text())
        for change in ({"signal": "unknown-run"}, {"source_revision": "unknown-sha"}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**saved, **change}))
                self.assertEqual(feed.prior_decisions(self.directory), [])
                self.assertIsNone(feed.prior_run(self.directory))

    def test_unreadable_new_report_invalidates_older_evidence_and_can_recover(self):
        with patch.object(feed.subprocess, "run", side_effect=self.download):
            feed.import_latest(self.directory, [self.run])
        self.assertEqual(feed.prior_decisions(self.directory)[0]["pr"], 4)
        latest = {**self.run, "id": 43, "run_attempt": 1}
        with (
            patch.object(feed.subprocess, "run", side_effect=OSError("missing receipt")),
            self.assertRaises(LoopError),
        ):
            feed.import_latest(self.directory, [self.run, latest])
        self.assertEqual(feed.prior_decisions(self.directory), [])
        self.assertIsNone(feed.prior_run(self.directory))
        self.report.update({"run_id": "43", "run_attempt": 1})
        with patch.object(feed.subprocess, "run", side_effect=self.download):
            key = feed.import_latest(self.directory, [self.run, latest])
        self.assertEqual(feed.prior_run(self.directory), (key, latest["head_sha"]))
        self.assertEqual(feed.prior_decisions(self.directory)[0]["pr"], 4)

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
