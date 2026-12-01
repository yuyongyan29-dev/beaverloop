import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
import gate


class GateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.base = self.commit("base")
        self.git("branch", "base", self.base)
        self.head = self.commit("change")
        self.git("branch", "proposal", self.head)
        self.tree = self.git("rev-parse", "HEAD^{tree}")
        self.receipt = gate.Receipt(3, self.base, self.head, self.tree, False, "verified run")
        self.pr = {
            "number": 3,
            "user": {"login": "alice"},
            "head": {"sha": self.head},
            "base": {"ref": "main", "sha": self.base, "repo": {"full_name": gate.REPO}},
            "state": "open",
            "draft": False,
            "mergeable": True,
            "mergeable_state": "clean",
        }
        self.rules = {
            "required_status_checks": {
                "strict": True,
                "checks": [{"context": job, "app_id": 15368} for job in gate.JOBS],
            },
            "enforce_admins": {"enabled": True},
            "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False},
        }
        self.green = {
            "__typename": "CheckRun",
            "name": "unit",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
        }
        self.approval = {
            "user": {"login": "Bob", "type": "User"},
            "state": "APPROVED",
            "commit_id": self.head,
        }

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self, content):
        (self.root / "file").write_text(content)
        self.git("add", "file")
        self.git("commit", "-qm", content)
        return self.git("rev-parse", "HEAD")

    def test_reviewed_tree_requires_a_single_ordinary_commit(self):
        self.assertEqual(gate.object_tree(self.root, self.base, self.head), self.tree)
        later = self.commit("later")
        self.git("branch", "-f", "proposal", later)
        with self.assertRaises(gate.Hold):
            gate.object_tree(self.root, self.base, later)
        merged = self.git("commit-tree", self.tree, "-p", self.base, "-p", later, "-m", "merge")
        self.git("branch", "-f", "proposal", merged)
        with self.assertRaises(gate.Hold):
            gate.object_tree(self.root, self.base, merged)

    def test_structural_debt_and_incomplete_results_cannot_be_approved(self):
        data = {
            "base": self.base,
            "head": self.head,
            "complete": True,
            "findings": [{"rule": "trusted-path", "severity": "review"}],
        }
        self.assertTrue(gate.scan_review(data, 1, self.base, self.head))
        for rule in ["complex-function", "import-cycle", "unrecognized-rule"]:
            with self.subTest(rule=rule), self.assertRaises(gate.Hold):
                gate.scan_review(
                    {**data, "findings": [{"rule": rule, "severity": "review"}]},
                    1,
                    self.base,
                    self.head,
                )
        with self.assertRaises(gate.Hold):
            gate.scan_review({**data, "complete": False}, 2, self.base, self.head)

    def test_last_effective_review_and_permission_are_required_on_exact_head(self):
        receipt = replace(self.receipt, review_needed=True)
        votes = [self.approval, {**self.approval, "state": "COMMENTED"}]
        with patch.object(
            gate,
            "api",
            side_effect=lambda url: votes if "/reviews?" in url else {"permission": "write"},
        ):
            gate.check_votes(self.pr, receipt)
            votes.append({**self.approval, "state": "CHANGES_REQUESTED"})
            with self.assertRaisesRegex(gate.Hold, "requests changes"):
                gate.check_votes(self.pr, self.receipt)
            votes.append({**self.approval, "state": "DISMISSED"})
            with self.assertRaises(gate.NeedReview):
                gate.check_votes(self.pr, receipt)
            votes.append({**self.approval, "commit_id": self.base})
            with self.assertRaises(gate.NeedReview):
                gate.check_votes(self.pr, receipt)
        with (
            patch.object(gate, "api", side_effect=[[self.approval], {"permission": "read"}]),
            self.assertRaises(gate.NeedReview),
        ):
            gate.check_votes(self.pr, receipt)
        with (
            patch.object(
                gate,
                "api",
                return_value=[{**self.approval, "user": {"login": "ALICE", "type": "User"}}],
            ),
            self.assertRaises(gate.NeedReview),
        ):
            gate.check_votes(self.pr, receipt)

    def test_all_named_checks_must_have_success_on_the_requested_head(self):
        def view(rows, head):
            return json.dumps({"headRefOid": head, "statusCheckRollup": rows})

        cases = [
            view([self.green], self.base),
            view([], self.head),
            view([self.green, {**self.green, "name": "other", "conclusion": "FAILURE"}], self.head),
            view(
                [
                    self.green,
                    {"__typename": "StatusContext", "context": "lint", "state": "PENDING"},
                ],
                self.head,
            ),
        ]
        for data in cases:
            with patch.object(gate, "run", return_value=data), self.assertRaises(gate.Hold):
                gate.check_rollup(3, self.head, {"unit"})
        with patch.object(gate, "run", return_value=view([self.green], self.head)):
            gate.check_rollup(3, self.head, {"unit"})

    def test_read_only_verdict_does_not_require_or_modify_branch_protection(self):
        with (
            patch.object(gate, "assess", return_value=self.receipt),
            patch.object(
                gate,
                "api",
                side_effect=AssertionError("read-only verdict wrote or requested protection"),
            ),
        ):
            self.assertEqual(gate.verdict(3, self.head), ("merge", "verified run"))
        invalid = {**self.rules, "required_status_checks": {"strict": False, "contexts": ["unit"]}}
        with (
            patch.object(gate, "pull", return_value=self.pr),
            patch.object(gate, "verified_ci"),
            patch.object(gate, "api", return_value=invalid),
            patch.object(gate, "run") as runner,
        ):
            with self.assertRaisesRegex(gate.Hold, "up-to-date branch"):
                gate.merge(self.receipt)
            runner.assert_not_called()

    def test_sensitive_changes_need_enforced_current_approval(self):
        with (
            patch.object(gate, "api", return_value=self.rules),
            self.assertRaisesRegex(gate.Hold, "Server-enforced"),
        ):
            gate.strict_protection(replace(self.receipt, review_needed=True))
        rule = {"required_approving_review_count": 1, "dismiss_stale_reviews": True}
        gate.review_protection({"required_pull_request_reviews": rule})
        with self.assertRaises(gate.Hold):
            gate.review_protection(
                {
                    "required_pull_request_reviews": {
                        **rule,
                        "bypass_pull_request_allowances": {"teams": [1]},
                    }
                }
            )

    def test_owner_receipt_requires_the_authored_head_and_current_sole_writer(self):
        own_pr = {**self.pr, "user": {"login": gate.OWNER}}
        receipt = replace(self.receipt, review_needed=True, owner_authorized=True)
        owner = {"login": gate.OWNER, "permissions": {"push": True}}
        eligible = ({"login": gate.OWNER}, [owner])
        with (
            patch.object(gate, "approval", return_value=False),
            patch.object(gate, "api", side_effect=eligible),
        ):
            gate.check_votes(own_pr, receipt)
        for responses in (
            ({"login": "alice"}, [owner]),
            ({"login": gate.OWNER}, [owner, {"login": "alice", "permissions": {"push": True}}]),
            ({"login": gate.OWNER}, [owner] * 100),
        ):
            with (
                patch.object(gate, "approval", return_value=False),
                patch.object(gate, "api", side_effect=responses),
                self.assertRaises(gate.Hold),
            ):
                gate.check_votes(own_pr, receipt)
        with (
            patch.object(gate, "approval", return_value=False),
            self.assertRaises(gate.Hold),
        ):
            gate.check_votes(self.pr, receipt)
        with (
            patch.object(gate, "approval", side_effect=gate.Hold("requests changes")),
            self.assertRaisesRegex(gate.Hold, "requests changes"),
        ):
            gate.check_votes(own_pr, receipt)

    def test_owner_route_keeps_branch_protection_and_records_the_exact_merge(self):
        receipt = replace(self.receipt, review_needed=True, owner_authorized=True)
        with patch.object(gate, "api", return_value=self.rules):
            gate.strict_protection(receipt)
        weakened = {**self.rules, "enforce_admins": {"enabled": False}}
        with patch.object(gate, "api", return_value=weakened), self.assertRaises(gate.Hold):
            gate.strict_protection(receipt)
        with (
            patch.object(gate, "pull", return_value=self.pr),
            patch.object(gate, "verified_ci"),
            patch.object(gate, "strict_protection"),
            patch.object(gate, "check_votes") as votes,
            patch.object(gate, "verify_base"),
            patch.object(gate, "read_squash", return_value="observed") as observed,
            patch.object(gate, "run") as command,
        ):
            self.assertEqual(gate.merge(receipt), "observed")
        args = command.call_args.args
        self.assertNotIn("--admin", args)
        self.assertEqual(args[args.index("--match-head-commit") + 1], self.head)
        self.assertIn(f"PR #{receipt.number}, head {receipt.head}, base {receipt.base}", args[-1])
        votes.assert_called_once_with(self.pr, receipt)
        observed.assert_called_once_with(receipt)

    def test_required_jobs_must_belong_to_github_actions(self):
        checks = self.rules["required_status_checks"]
        self.assertTrue(gate.required_ci(checks))
        other = [{**row, "app_id": 123} for row in checks["checks"]]
        self.assertFalse(gate.required_ci({"strict": True, "checks": other}))
        self.assertFalse(gate.required_ci({"strict": True, "checks": checks["checks"][:1]}))

    def test_base_advancing_before_write_blocks_and_squash_readback_verifies_races(self):
        with (
            patch.object(gate, "pull", return_value=self.pr),
            patch.object(gate, "verified_ci"),
            patch.object(gate, "strict_protection"),
            patch.object(gate, "check_votes"),
            patch.object(gate, "git_ref", return_value=self.head),
            patch.object(gate, "run") as runner,
        ):
            with self.assertRaisesRegex(gate.Hold, "advanced"):
                gate.merge(self.receipt)
            runner.assert_not_called()

        squash = self.git("commit-tree", self.tree, "-p", self.base, "-m", "squash")
        merged_pr = {**self.pr, "state": "closed", "merged": True, "merge_commit_sha": squash}
        good = {
            "parents": [{"sha": self.git("rev-parse", f"{squash}^")}],
            "tree": {"sha": self.git("rev-parse", f"{squash}^{{tree}}")},
        }
        with (
            patch.object(gate, "pull", return_value=merged_pr),
            patch.object(gate, "git_ref", return_value=squash),
            patch.object(gate, "api", return_value=good),
        ):
            self.assertEqual(gate.read_squash(self.receipt), squash)
        for wrong in [
            {**good, "parents": [{"sha": self.head}]},
            {**good, "tree": {"sha": self.base}},
        ]:
            with (
                patch.object(gate, "pull", return_value=merged_pr),
                patch.object(gate, "api", return_value=wrong),
                self.assertRaisesRegex(gate.Hold, "parent or tree"),
            ):
                gate.read_squash(self.receipt)

    def test_merge_uses_native_exact_head_command_and_reads_result_after_transport_loss(self):
        with (
            patch.object(gate, "pull", return_value=self.pr),
            patch.object(gate, "verified_ci"),
            patch.object(gate, "strict_protection"),
            patch.object(gate, "check_votes"),
            patch.object(gate, "verify_base"),
            patch.object(gate, "read_squash", return_value="observed") as read,
            patch.object(gate, "run", side_effect=subprocess.TimeoutExpired("gh", 1)) as runner,
        ):
            self.assertEqual(gate.merge(self.receipt), "observed")
        runner.assert_called_once_with(
            "gh",
            "pr",
            "merge",
            "3",
            "--repo",
            gate.REPO,
            "--squash",
            "--match-head-commit",
            self.head,
        )
        read.assert_called_once_with(self.receipt)
