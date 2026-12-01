import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.engine import Engine, now
from self_improve.project import git
from self_improve.sandbox import ProbeResult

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

    def start_single_call_trial(self):
        check = {
            "id": "output",
            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
            "stdout": "yes",
            "on": ["*"],
        }
        self.config.write_text(json.dumps({
            "goal": "Complete the output",
            "allow": ["helper.txt"],
            "max_calls_per_day": 1,
            "checks": [check],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        return self.enterContext(patch.object(
            self.engine,
            "check",
            side_effect=lambda root, *_: ProbeResult(0, (root / "helper.txt").read_text(), ""),
        ))

    def test_last_model_call_still_allows_passing_signals_to_complete(self):
        self.start_single_call_trial()
        proposal = {"summary": "Complete the output", "files": {"helper.txt": "yes"}}
        self.assertTrue(self.engine.step(lambda *_: proposal))
        self.engine.signal("retry", "retry", "Check the same output on retry.")
        while self.engine.step(lambda *_: self.fail("unexpected model call")):
            pass
        self.assertEqual(self.engine.load()["processed"], ["startup", "retry"])
        self.assertEqual(self.engine.status()["agent_calls_today"], 1)
        self.assertEqual(self.engine.status()["pending_signals"], 0)

    def test_budget_wait_leaves_failed_signals_queued_but_drains_later_passing_checks(self):
        steps = [
            {
                "id": name, "argv": ["python3", "-c", "print('yes')"],
                "stdout": expected, "on": [event],
            }
            for name, expected, event in (
                ("blocked", "no", "test.failure"),
                ("healthy", "yes", "test.passed"),
            )
        ]
        self.config.write_text(json.dumps({
            "goal": "Keep later checks independently runnable",
            "allow": ["helper.txt"],
            "max_calls_per_day": 1,
            "checks": steps,
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        state = self.engine.load()
        state["budget_day"], state["calls_today"] = now()[:10], 1
        self.engine.save(state)
        self.engine.signal("urgent-failure", "test.failure", "Check the failing output.")
        self.engine.signal("later-pass", "test.passed", "Check the other output.")
        observed = []

        def verify(_baseline, check, _settings):
            observed.append(check["id"])
            return ProbeResult(0, "yes", "")

        def unexpected(*_):
            self.fail("No model call is available.")

        with patch.object(self.engine, "check", side_effect=verify):
            while self.engine.step(unexpected):
                pass
            self.assertFalse(self.engine.step(unexpected))
            self.assertEqual(observed, ["blocked", "blocked", "healthy"])
        state = self.engine.load()
        self.assertEqual(state["processed"], ["startup", "later-pass"])
        self.assertEqual([event["id"] for event in self.engine.events(state)], ["urgent-failure"])
        self.assertEqual(state["calls_today"], 1)
        self.assertIn("Confirmed failure in blocked for signal urgent-failure.", state["activity"])

    def test_waiting_for_model_budget_does_not_repeat_the_same_probe(self):
        probe = self.start_single_call_trial()
        state = self.engine.load()
        state["budget_day"] = now()[:10]
        state["calls_today"] = 1
        self.engine.save(state)
        self.assertFalse(self.engine.step(lambda *_: self.fail("unexpected model call")))
        self.assertEqual(probe.call_count, 2)
        self.assertFalse(self.engine.step(lambda *_: self.fail("unexpected model call")))
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(self.engine.status()["pending_signals"], 1)
        self.assertIn("Confirmed failure in output for signal startup.", self.engine.status()["activity"])

        self.engine.configure(None, 2, None)
        proposal = {"summary": "Complete the output", "files": {"helper.txt": "yes"}}
        self.assertTrue(self.engine.step(lambda *_: proposal))
        self.assertEqual(self.engine.status()["agent_calls_today"], 2)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox")
    def test_review_preview_and_related_entry(self):
        main = {
            "id": "summary",
            "argv": ["python3", "-c", "print('<summary>' in open('page.html').read())"],
            "stdout": "True\n",
            "on": ["startup"],
            "edit_paths": ["page.html"],
            "related": ["other"],
            "preview": ["cat", "page.html"],
            "area": "details",
        }
        other = {
            "id": "other",
            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
            "stdout": "yes",
            "on": ["other-event"],
            "edit_paths": ["helper.txt"],
        }
        self.config.write_text(
            json.dumps(
                {
                    "goal": "usable details",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [main, other],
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
                else {"helper.txt": "yes"},
            }

        while self.engine.step(propose):
            pass
        self.assertEqual(calls, ["summary", "other"])
        page = self.engine.preview(1).read_text()
        self.assertIn("改动前", page)
        self.assertIn("本轮方案", page)
        self.assertEqual(page.count("<iframe sandbox"), 2)
        self.assertEqual(self.engine.load()["rounds"][1]["verified_checks"], ["other", "summary"])
        self.engine.review(1, "Keep the layout.")
        self.assertEqual(self.engine.load()["rounds"][0]["status"], "rejected")
        self.assertIn("Keep the layout.", self.engine.status()["feedback"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
