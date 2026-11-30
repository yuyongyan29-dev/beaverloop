import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
from history import JOBS, checks_at_decision


class MergeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "number": 7,
            "head": {"sha": "a" * 40, "ref": "branch", "repo": {"full_name": "owner/repo"}},
            "merged_at": "2026-01-03",
        }
        self.run = {
            "id": 1,
            "head_sha": "a" * 40,
            "head_repository": {"full_name": "owner/repo"},
            "head_branch": "branch",
            "event": "pull_request",
            "created_at": "2026-01-01",
            "updated_at": "2026-01-02",
            "conclusion": "success",
            "html_url": "https://github.com/owner/repo/actions/runs/1",
            "pull_requests": [{"number": 7}],
        }
        self.jobs = {
            "total_count": 3,
            "jobs": [
                {
                    "runner_id": 1,
                    "conclusion": "success",
                    "completed_at": "2026-01-02",
                    "name": name,
                    "steps": [{"name": "Run python -m unittest discover", "conclusion": "success"}],
                }
                for name in JOBS
            ],
        }

    def check(self, runs):
        with patch(
            "history.api",
            side_effect=lambda path: self.jobs if "/jobs?" in path else {"workflow_runs": runs},
        ):
            return checks_at_decision("owner/repo", self.pr)["status"]

    def test_older_green_does_not_mask_new_failed_attempt(self):
        self.assertEqual(self.check([self.run]), "verified")
        newer = {**self.run, "id": 2, "created_at": "2026-01-02", "conclusion": "failure"}
        self.assertEqual(self.check([self.run, newer]), "unconfirmed")

    def test_wrong_head_or_green_after_merge_is_not_evidence(self):
        for change in [
            {"head_sha": "b" * 40},
            {"updated_at": "2026-01-04"},
            {"pull_requests": [{"number": 2}]},
        ]:
            with self.subTest(change=change):
                self.assertEqual(self.check([{**self.run, **change}]), "unconfirmed")
        self.jobs["jobs"][1]["steps"] = []
        self.assertEqual(self.check([self.run]), "unconfirmed")
