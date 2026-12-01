import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from self_improve import maintenance_delivery as delivery
from self_improve import maintenance_feed as feed


class MaintenanceDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.signal = "github-maintenance-42-2"
        self.base = "a" * 40
        self.head = "b" * 40
        self.url = f"https://github.com/{delivery.REPOSITORY}/pull/43"
        self.receipt = {"status": "open", "base": self.base, "pr": self.url, "head": self.head}
        self.write_report(self.signal)
        self.pr = {
            "number": 43,
            "base": {"ref": "main"},
            "head": {
                "ref": f"maintenance/cleanup-{self.base[:12]}-0123456789ab",
                "repo": {"full_name": delivery.REPOSITORY},
                "sha": self.head,
            },
            "state": "open",
            "merged_at": None,
            "body": "external text",
        }

    def write_report(self, signal):
        (self.directory / feed.FILE).write_text(json.dumps({
            "schema": 1, "signal": signal, "source_revision": self.base, "decisions": [],
        }))

    def test_current_pr_head_is_refreshed_without_replacing_the_delivered_head(self):
        api = Mock(return_value=self.pr)
        with patch.object(delivery, "_download", return_value=self.receipt) as download:
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
            self.pr["head"]["sha"] = "c" * 40
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        download.assert_called_once_with("42", "2")
        self.assertEqual(api.call_count, 2)
        self.assertEqual(delivery.prior_cleanup(self.directory), {
            "status_at_delivery": "delivered",
            "pr": 43,
            "branch": self.pr["head"]["ref"],
            "base": self.base,
            "delivered_head": self.head,
            "current_head": "c" * 40,
            "current_state": "open",
            "source": self.url,
            "run": f"https://github.com/{delivery.REPOSITORY}/actions/runs/42/attempts/2",
        })

    def test_inconsistent_cleanup_summary_is_ignored_and_not_inherited(self):
        api = Mock(return_value=self.pr)
        path = self.directory / delivery.FILE
        successor = self.directory / "successor"
        successor.mkdir()
        with patch.object(delivery, "_download", return_value=self.receipt) as download:
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
            verified = json.loads(path.read_text())
            evidence = verified["evidence"]
            changes = (
                {"run": "unexpected run"},
                {"base": self.base[:12] + "c" * 28},
                {"branch": "unexpected branch"},
                {"source": "unexpected source"},
                {"pr": True},
                {"delivered_head": "c" * 40},
                {"current_head": "invalid"},
                {"current_head": 10**39},
                {"current_state": "unknown"},
                {"status_at_delivery": "no-safe-fix"},
                {"extra": "unexpected field"},
            )
            for change in changes:
                with self.subTest(change=change):
                    path.write_text(json.dumps({**verified, "evidence": {**evidence, **change}}))
                    self.assertEqual(delivery.prior_cleanup(self.directory), {})
                    delivery.inherit_cleanup(self.directory, successor)
                    self.assertFalse((successor / delivery.FILE).exists())
                    delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
                    self.assertEqual(delivery.prior_cleanup(self.directory), evidence)
            self.assertEqual(download.call_count, 1 + len(changes))

    def test_prior_delivery_is_omitted_after_a_new_report_is_selected(self):
        api = Mock(return_value=self.pr)
        with patch.object(delivery, "_download", return_value=self.receipt):
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        self.assertEqual(delivery.prior_cleanup(self.directory)["pr"], 43)
        self.write_report("github-maintenance-43-1")
        self.assertEqual(delivery.prior_cleanup(self.directory), {})

    def test_reused_merged_delivery_uses_the_original_head_and_current_pr(self):
        self.pr["state"] = "closed"
        self.pr["merged_at"] = "2026-12-01T12:00:00Z"
        api = Mock(return_value=self.pr)
        with patch.object(delivery, "_download", return_value={**self.receipt, "status": "merged"}) as download:
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        evidence = delivery.prior_cleanup(self.directory)
        self.assertEqual((evidence["current_state"], evidence["delivered_head"]), ("merged", self.head))
        download.assert_called_once()

    def test_a_matching_branch_prefix_does_not_substitute_for_the_full_receipt_base(self):
        api = Mock()
        wrong_base = self.base[:12] + "c" * 28
        with patch.object(delivery, "_download", return_value={**self.receipt, "base": wrong_base}):
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        self.assertEqual(delivery.prior_cleanup(self.directory)["status_at_delivery"], "unconfirmed")
        api.assert_not_called()

    def test_old_receipt_without_a_base_requires_the_exact_verified_parent(self):
        old_receipt = {key: value for key, value in self.receipt.items() if key != "base"}
        wrong_base = self.base[:12] + "c" * 28
        original = {"sha": self.head, "parents": [{"sha": wrong_base}]}
        verified = {"sha": self.head, "parents": [{"sha": self.base}]}
        api = Mock(side_effect=[original, verified, self.pr, self.pr])
        with patch.object(delivery, "_download", return_value=old_receipt) as download:
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
            self.assertEqual(delivery.prior_cleanup(self.directory)["status_at_delivery"], "unconfirmed")
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        evidence = delivery.prior_cleanup(self.directory)
        self.assertEqual((evidence["status_at_delivery"], evidence["base"]), ("delivered", self.base))
        self.assertEqual(download.call_count, 2)
        head_path = f"repos/{delivery.REPOSITORY}/commits/{self.head}"
        pr_path = f"repos/{delivery.REPOSITORY}/pulls/43"
        self.assertEqual([call.args for call in api.call_args_list], [
            (head_path,), (head_path,), (pr_path,), (pr_path,),
        ])

    def test_missing_receipt_is_unconfirmed_and_can_be_retried(self):
        api = Mock()
        failure = subprocess.CalledProcessError(1, ["gh"])
        empty = {"status": "no-safe-fix", "base": self.base}
        with patch.object(delivery, "_download", side_effect=[failure, empty]):
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
            self.assertEqual(delivery.prior_cleanup(self.directory)["status_at_delivery"], "unconfirmed")
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        self.assertEqual(delivery.prior_cleanup(self.directory)["status_at_delivery"], "no-safe-fix")
        api.assert_not_called()

    def test_other_repositories_and_wrong_branch_do_not_become_delivery_evidence(self):
        api = Mock(return_value=self.pr)
        self.pr["head"]["ref"] = "unrelated"
        with patch.object(delivery, "_download", return_value=self.receipt):
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        self.assertEqual(delivery.prior_cleanup(self.directory)["status_at_delivery"], "unconfirmed")
        with patch.object(delivery, "_download", return_value={
            **self.receipt, "pr": "https://github.com/other/repo/pull/43",
        }):
            delivery.refresh_cleanup(self.directory, self.signal, self.base, api)
        self.assertEqual(api.call_count, 1)
        self.assertEqual(delivery.prior_cleanup(self.directory)["status_at_delivery"], "unconfirmed")

    def test_previously_proposed_cleanup_is_distinct_from_empty_cleanup(self):
        api = Mock()
        for identifier, status in enumerate(("no-new-cleanup", "already-proposed"), start=50):
            signal = f"github-maintenance-{identifier}-1"
            self.write_report(signal)

            def download(argv, status=status, **kwargs):
                raw = {
                    "status": status, "base": self.base,
                    "skipped": [{"updated": "2026-11-30", "pr": self.url}] * 200,
                    "summary": "Previously proposed cleanup",
                }
                (Path(argv[-1]) / "delivery.json").write_text(json.dumps(raw))

            with self.subTest(status=status), patch.object(delivery.subprocess, "run", side_effect=download):
                delivery.refresh_cleanup(self.directory, signal, self.base, api)
                evidence = delivery.prior_cleanup(self.directory)
                self.assertEqual(evidence["status_at_delivery"], status)
                self.assertNotIn("skipped", evidence)
                self.assertLess((self.directory / delivery.FILE).stat().st_size, 500)
        api.assert_not_called()
