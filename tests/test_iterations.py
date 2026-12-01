import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from self_improve.engine import Engine
from self_improve.project import git

ROOT = Path(__file__).resolve().parents[1]


class IterationContracts(unittest.TestCase):
    def test_real_self_maintenance_contracts(self):
        for name in ("probe.py", "priority.py"):
            with self.subTest(name=name):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "examples" / "self_host" / name)],
                    cwd=ROOT,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "OK")

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = base / "repo"
        self.repo.mkdir()
        self.config = base / "config.json"
        self.engine = Engine(base / "state")
        git(self.repo, "init", "-q")
        (self.repo / "page.html").write_text("<details>Summary</details>")
        (self.repo / "helper.txt").write_text("no")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "baseline",
        )

    def test_unsupported_repository_enters_inspection_only(self):
        self.engine.initialize(self.repo, None, "HEAD")
        self.assertFalse(self.engine.step(lambda *_: self.fail("unexpected call")))
        self.assertTrue(self.engine.status()["inspection_only"])
        self.assertEqual(self.engine.status()["agent_calls_today"], 0)

    def test_limit_updates_preserve_spent_calls_and_frozen_scope(self):
        self.engine.initialize(self.repo, None, "HEAD")
        original = self.engine.load()
        self.engine.configure("Review exports", 4, 2)
        updated = self.engine.load()
        self.assertEqual(updated["settings"]["goal"], "Review exports")
        self.assertEqual(updated["settings"]["max_calls_per_day"], 4)
        self.assertEqual(updated["settings"]["max_pending"], 2)
        self.assertEqual(updated["calls_today"], original["calls_today"])
        self.assertEqual(updated["contract_sha256"], original["contract_sha256"])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox")
    def test_review_preview_and_related_entry(self):
        main = {
            "id": "summary",
            "argv": ["python3", "-c", "print('<summary>' in open('page.html').read())"],
            "stdout": "True\n",
            "on": ["startup"],
            "edit_paths": ["page.html"],
            "related": ["other", "preserved"],
            "preview": ["cat", "page.html"],
            "area": "details",
        }
        other = {
            "id": "other",
            "argv": ["python3", "-c", "print('yes' in open('helper.txt').read().splitlines())"],
            "stdout": "True\n",
            "on": ["other-event"],
            "edit_paths": ["helper.txt"],
        }
        preserved = {
            **other,
            "id": "preserved",
            "argv": ["python3", "-c", "print('no' in open('helper.txt').read().splitlines())"],
        }
        self.config.write_text(
            json.dumps(
                {
                    "goal": "usable details",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [main, other, preserved],
                }
            )
        )
        self.engine.initialize(self.repo, self.config, "HEAD")
        calls = []

        def propose(c, _timeout):
            name = c["failed_check"]["id"]
            calls.append(name)
            return {
                "summary": name,
                "files": {"page.html": "<details><summary>Summary</summary>Detail</details>"}
                if name == "summary"
                else {"helper.txt": "no\nyes"},
            }

        self.assertTrue(self.engine.step(propose))

        def regress(context, _timeout):
            self.assertEqual(context["signal"]["kind"], "related")
            self.assertEqual(context["failed_check"]["id"], "other")
            self.assertEqual(context["protected_checks"], ["preserved", "summary"])
            return {"summary": "Repair the missing line", "files": {"helper.txt": "yes"}}

        self.assertTrue(self.engine.step(regress))
        self.assertEqual((self.engine.worktree / "helper.txt").read_text(), "no")
        self.assertIn(
            "Independent check failed: preserved", self.engine.status()["latest_attempts"][0]
        )
        while self.engine.step(propose):
            pass
        self.assertEqual(calls, ["summary", "other"])
        page = self.engine.preview(1).read_text()
        self.assertIn("改动前", page)
        self.assertIn("本轮方案", page)
        self.assertEqual(page.count("<iframe sandbox"), 2)
        self.assertEqual(
            self.engine.load()["rounds"][1]["verified_checks"], ["other", "preserved", "summary"]
        )
        self.engine.review(1, "Keep the layout.")
        self.assertEqual(self.engine.load()["rounds"][0]["status"], "rejected")
        self.assertIn("Keep the layout.", self.engine.status()["feedback"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
