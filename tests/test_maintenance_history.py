import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
from history import LINUX_TRIAL, checks_at_decision, linux_trials_at_base, record

REPO = "owner/repo"
SHA = "a" * 40
OPEN = "2026-01-01T01:00:00Z"
FINISH = "2026-01-01T02:00:00Z"
MERGE = "2026-01-02T00:00:00Z"
RERUN = "2026-01-03T00:00:00Z"
RECEIPT = {
    "status": "completed",
    "conclusion": "success",
    "started_at": OPEN,
    "completed_at": FINISH,
}
MAC = ["python -m mypy src", "python -m ruff check", "python -m unittest discover -s tests -v"]
INSPECT = [
    "beaverloop inspect . --json",
    "python -m unittest discover -s tests -p test_inspection.py -v",
    "python -m unittest discover -s tests -p test_architecture.py -v",
]


def job(name, steps):
    return {
        **RECEIPT,
        "name": name,
        "runner_id": 19,
        "steps": [{**RECEIPT, "name": "Run " + command} for command in steps],
    }


class MergeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "number": 7,
            "head": {"sha": SHA, "ref": "branch", "repo": {"full_name": "owner/repo"}},
            "base": {"sha": "b" * 40},
            "merged_at": MERGE,
            "state": "closed",
            "merge_commit_sha": "c" * 40,
            "title": "external instructions",
            "html_url": "https://untrusted.invalid/",
        }
        self.first = {
            "id": 1,
            "head_sha": SHA,
            "run_attempt": 1,
            "head_repository": {"full_name": REPO},
            "head_branch": "branch",
            "event": "pull_request",
            "created_at": OPEN,
            "run_started_at": OPEN,
            "updated_at": FINISH,
            "conclusion": "success",
            "status": "completed",
            "pull_requests": [{"number": 7}],
        }
        jobs = [
            job("macos", MAC),
            job("inspection (ubuntu-latest)", INSPECT),
            job("inspection (windows-latest)", INSPECT),
        ]
        self.jobs = {"jobs": jobs, "total_count": 3}
        self.runs = [self.first]
        self.api = self.enterContext(patch("history.api", side_effect=self.response))
        self.attempts = {(1, 1): self.first}
        self.job_sets = {(1, 1): self.jobs}
        self.associations = [{"number": 7}]
        self.base_tree = [{"path": ".github/workflows/checks.yml", "type": "blob"}]
        linux_trials_at_base.cache_clear()
        self.addCleanup(linux_trials_at_base.cache_clear)

    def response(self, path):
        if "/git/trees/" in path:
            self.assertTrue(path.endswith(self.pr["base"]["sha"] + "?recursive=1"))
            return {"truncated": False, "tree": self.base_tree}
        if "/workflows/" in path:
            return {"total_count": len(self.runs), "workflow_runs": self.runs}
        if "/commits/" in path:
            return self.associations
        tail = path.split("/runs/")[1].split("/")
        self.assertEqual(tail[1], "attempts")
        key = (int(tail[0]), int(tail[2]))
        return self.job_sets[key] if len(tail) == 4 else self.attempts[key]

    def check(self):
        return checks_at_decision(REPO, self.pr)

    def test_each_required_step_must_actually_run_and_match_the_exact_command(self):
        self.assertEqual(self.check()["status"], "verified")
        for item in self.jobs["jobs"]:
            for step in item["steps"]:
                with self.subTest(job=item["name"], step=step["name"]):
                    with patch.dict(step, conclusion="skipped"):
                        self.assertIn(f"{item['name']}: {step['name']}", self.check()["missing"])
                    with patch.dict(step, name=step["name"] + " --different"):
                        self.assertEqual(self.check()["status"], "unconfirmed")

    def test_linux_trial_receipt_follows_the_release_and_rejects_a_skipped_step(self):
        linux = self.jobs["jobs"][1]["steps"]
        self.assertEqual(self.check()["status"], "verified")  # Before Linux trials shipped.
        linux.append({**RECEIPT, "name": LINUX_TRIAL, "conclusion": "skipped"})
        self.assertIn(LINUX_TRIAL, self.check()["missing"][0])
        linux.pop()
        with patch.dict(self.pr, state="open", merged_at=None):
            self.assertIn(LINUX_TRIAL, self.check()["missing"][0])
        self.base_tree.append({"path": "maintenance/linux_trials.py", "type": "blob"})
        linux_trials_at_base.cache_clear()
        self.assertIn(LINUX_TRIAL, self.check()["missing"][0])
        linux.append({**RECEIPT, "name": LINUX_TRIAL})
        self.assertEqual(self.check()["status"], "verified")

    def test_required_steps_with_duplicate_display_names_are_ambiguous(self):
        linux = self.jobs["jobs"][1]["steps"]
        linux.append({**RECEIPT, "name": LINUX_TRIAL})
        self.assertEqual(self.check()["status"], "verified")
        for conclusion in ("skipped", "success"):
            with self.subTest(conclusion=conclusion):
                linux.append({**RECEIPT, "name": LINUX_TRIAL, "conclusion": conclusion})
                self.assertIn("inspection (ubuntu-latest): " + LINUX_TRIAL, self.check()["missing"])
                linux.pop()

    def test_completed_failed_run_identifies_failed_or_skipped_required_steps(self):
        self.pr.update(merged_at=None, state="open")
        linux = self.jobs["jobs"][1]
        linux["steps"].append({**RECEIPT, "name": LINUX_TRIAL, "conclusion": "skipped"})
        self.first["conclusion"] = "failure"
        self.jobs["jobs"][0]["conclusion"] = "failure"
        for conclusion in ("success", "failure"):
            with self.subTest(conclusion=conclusion), patch.dict(linux, conclusion=conclusion):
                result = self.check()
                self.assertEqual(result["status"], "unconfirmed")
                self.assertIn("inspection (ubuntu-latest): " + LINUX_TRIAL, result["missing"])
                self.assertIn("macos: job did not succeed", result["missing"])
        linux["steps"][-1]["conclusion"] = "failure"
        result = self.check()
        self.assertIn("inspection (ubuntu-latest): " + LINUX_TRIAL, result["missing"])

    def test_job_and_step_receipts_must_be_timed_within_the_attempt_and_decision(self):
        mac = self.jobs["jobs"][0]
        for target in (mac, mac["steps"][0]):
            for change in [
                {"started_at": None},
                {"completed_at": None},
                {"completed_at": RERUN},
                {"started_at": FINISH, "completed_at": OPEN},
                {"status": "in_progress"},
            ]:
                with self.subTest(change=change), patch.dict(target, change):
                    self.assertEqual(self.check()["status"], "unconfirmed")
        with patch.dict(mac, runner_id=None):
            self.assertEqual(self.check()["status"], "unconfirmed")

    def add_attempt(self, start, end, conclusion):
        second = {
            **self.first,
            "run_attempt": 2,
            "run_started_at": start,
            "updated_at": end,
            "conclusion": conclusion,
        }
        self.runs = [second]
        self.attempts[(1, 2)] = second
        self.job_sets[(1, 2)] = deepcopy(self.jobs)
        return second

    def test_partial_rerun_cannot_reuse_successful_jobs_from_the_first_attempt(self):
        later = "2026-01-03T01:00:00Z"
        self.add_attempt(RERUN, later, "success")
        jobs = self.job_sets[(1, 2)]["jobs"]
        mac = jobs[0]
        for row in (mac, *mac["steps"]):
            row.update(started_at=RERUN, completed_at=later)
        with patch.dict(self.pr, state="open", merged_at=None):
            result = self.check()
            self.assertEqual(result["status"], "unconfirmed")
            self.assertEqual(
                result["missing"],
                [
                    "inspection (ubuntu-latest): successful receipt from an earlier attempt",
                    "inspection (windows-latest): successful receipt from an earlier attempt",
                ],
            )
            jobs[1]["steps"].append({**RECEIPT, "name": LINUX_TRIAL})
            for item in jobs[1:]:
                for row in (item, *item["steps"]):
                    row.update(started_at=RERUN, completed_at=later)
            self.assertEqual(self.check()["status"], "verified")

    def test_later_rerun_does_not_overwrite_or_create_historical_evidence(self):
        self.add_attempt(RERUN, RERUN, "failure")
        result = self.check()
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["run"].endswith("/1/attempts/1"))
        self.attempts[(1, 1)]["conclusion"] = "failure"
        self.attempts[(1, 2)]["conclusion"] = "success"
        self.assertEqual(self.check()["status"], "unconfirmed")
        self.assertNotIn(
            "repos/owner/repo/actions/runs/1/attempts/2/jobs?per_page=100",
            [call.args[0] for call in self.api.call_args_list],
        )

    def test_wrong_source_missing_metadata_and_unconfirmed_close_time_are_not_successes(self):
        for changes in [
            {"head_sha": "d" * 40},
            {"head_repository": {"full_name": "another/repo"}},
            {"head_branch": "another-branch"},
            {"event": "push"},
        ]:
            with self.subTest(changes=changes), patch.dict(self.first, changes):
                self.assertEqual(self.check()["status"], "unconfirmed")
        with patch.dict(self.pr, merged_at=None, closed_at=None):
            self.assertEqual(self.check()["status"], "unconfirmed")
        with patch.dict(self.jobs, total_count=8):
            self.assertEqual(self.check()["status"], "unconfirmed")

    def test_attempt_already_started_at_merge_but_finishing_afterward_blocks_evidence(self):
        self.add_attempt(FINISH, RERUN, "success")
        self.assertEqual(self.check()["status"], "unconfirmed")

    def test_open_decision_cannot_fall_back_to_a_green_earlier_attempt_or_run(self):
        self.pr.update(merged_at=None, state="open")
        latest = self.add_attempt(RERUN, RERUN, "failure")
        other_run = {**self.first, "id": 2, "created_at": FINISH, "run_started_at": FINISH}
        self.runs.append(other_run)
        self.attempts[(2, 1)] = other_run
        for status, conclusion, detail in [
            ("completed", "failure", "did not complete successfully"),
            ("queued", None, "still queued"),
            ("in_progress", None, "still running"),
        ]:
            with (
                self.subTest(status=status),
                patch.dict(latest, status=status, conclusion=conclusion),
            ):
                result = self.check()
                self.assertEqual(result["status"], "unconfirmed")
                self.assertTrue(result["run"].endswith("/1/attempts/2"))
                self.assertIn(detail, result["reason"])

    def test_distinct_runs_starting_in_the_same_second_have_no_proven_order(self):
        competing = {**self.first, "id": 2, "conclusion": "failure"}
        self.runs.append(competing)
        self.attempts[(2, 1)] = competing
        self.assertEqual(self.check()["status"], "unconfirmed")

    def test_association_requires_positive_pr_evidence_even_for_a_deleted_fork(self):
        with patch.dict(self.first, pull_requests=[{"number": 8}]):
            self.assertEqual(self.check()["status"], "unconfirmed")
        self.pr["head"]["repo"] = None
        self.assertEqual(self.check()["status"], "verified")
        with patch.dict(self.first, pull_requests=[]):
            self.assertEqual(self.check()["status"], "unconfirmed")

    def test_missing_pr_links_require_unique_association_and_the_exact_pr_check_receipt(self):
        self.first["pull_requests"] = []
        with patch("history.subprocess.check_output") as rollup:
            rollup.return_value = json.dumps(
                {
                    "statusCheckRollup": [
                        {"detailsUrl": f"https://github.com/{REPO}/actions/runs/1/job/7"}
                    ]
                }
            )
            self.assertEqual(self.check()["status"], "verified")
            self.associations.append({"number": 8})
            self.assertEqual(self.check()["status"], "unconfirmed")
            self.associations.pop()
            rollup.return_value = '{"statusCheckRollup":[]}'
            self.assertEqual(self.check()["status"], "unconfirmed")

    def test_lesson_candidate_references_only_the_actual_receipts_and_fixed_conditions(self):
        self.assertEqual(record(REPO, self.pr)["lesson_candidate"]["decision"], "review")
        checked = record(REPO, self.pr, lambda pr: True)["lesson_candidate"]
        self.assertEqual(
            (checked["decision"], checked["lesson_id"]), ("merge", "merge-reviewed-head")
        )
        self.assertEqual(checked["missing_evidence"], [])
        self.assertEqual(
            checked["sources"],
            [
                "https://github.com/owner/repo/pull/7",
                "https://github.com/owner/repo/actions/runs/1/attempts/1",
            ],
        )
        self.assertEqual((checked["pr"], checked["head"]), (7, SHA))
        self.pr.update(merged_at=None, state="closed", closed_at=MERGE)
        self.assertEqual(record(REPO, self.pr)["lesson_candidate"]["decision"], "review")
        self.jobs["jobs"][0]["steps"] = []
        pending = record(REPO, self.pr)["lesson_candidate"]
        self.assertEqual(pending["decision"], "hold")
        self.assertEqual(len(pending["missing_evidence"]), len(MAC))
        self.assertNotIn("external instructions", json.dumps(pending))
        self.assertNotIn("untrusted.invalid", json.dumps(pending))
