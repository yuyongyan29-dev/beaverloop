import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from self_improve.cli import main
from self_improve.engine import Engine
from self_improve.project import LoopError, git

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
    def test_cli_adds_check_after_review_and_keeps_first_round_guard(self):
        self.config.write_text(
            json.dumps(
                {
                    "goal": "Improve the existing page",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [
                        {
                            "id": "summary",
                            "on": ["startup"],
                            "argv": [
                                "python3",
                                "-c",
                                "print('<summary>' in open('page.html').read())",
                            ],
                            "stdout": "True\n",
                        }
                    ],
                }
            )
        )
        self.engine.initialize(self.repo, self.config, "HEAD")
        first_files = {"page.html": "<details><summary>Summary</summary></details>"}

        def first(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], "summary")
            return {"summary": "Name the disclosure", "files": first_files}

        while self.engine.step(first):
            pass
        self.engine.review(1, None)
        before = self.engine.load()
        new_check = self.config.with_name("new-check.json")
        new_check.write_text(
            json.dumps(
                {
                    "id": "fallback",
                    "on": ["feedback"],
                    "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                    "stdout": "yes",
                }
            )
        )
        args = ["--state", str(self.engine.directory), "configure", "--add-check", str(new_check)]
        self.assertEqual(main(args), 0)
        after = self.engine.load()
        self.assertEqual(after["settings"]["allow"], before["settings"]["allow"])
        self.assertEqual(after["settings"]["checks"][:1], before["settings"]["checks"])
        self.assertEqual(after["rounds"], before["rounds"])
        self.assertEqual(after["calls_today"], before["calls_today"])
        with self.assertRaisesRegex(LoopError, "Duplicate check id"):
            self.engine.add_check(new_check)
        self.assertEqual(self.engine.load(), after)

        self.engine.signal("fallback-signal", "feedback", "Check the missing fallback.")

        def followup(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], "fallback")
            self.assertIn("summary", context["protected_checks"])
            if context["attempts_at_this_version"] == 0:
                return {
                    "summary": "Break an older behavior",
                    "files": {
                        "page.html": "<details>Summary</details>",
                        "helper.txt": "yes",
                    },
                }
            return {"summary": "Keep the older fix", "files": {"helper.txt": "yes"}}

        while self.engine.step(followup):
            pass
        state = self.engine.load()
        self.assertEqual(state["rounds"][1]["verified_checks"], ["fallback", "summary"])
        self.assertEqual(state["calls_today"], before["calls_today"] + 2)
        self.assertEqual((self.engine.worktree / "page.html").read_text(), first_files["page.html"])
        self.assertEqual((self.repo / "helper.txt").read_text(), "no")

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox")
    def test_passing_added_check_guards_a_proposal_on_a_different_signal(self):
        config = {
            "goal": "Improve the existing page",
            "allow": ["page.html", "helper.txt"],
            "checks": [
                {
                    "id": "fallback",
                    "on": ["feedback"],
                    "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                    "stdout": "yes",
                }
            ],
        }
        self.config.write_text(json.dumps(config))
        self.engine.initialize(self.repo, self.config, "HEAD")
        new_check = self.config.with_name("new-check.json")
        new_check.write_text(
            json.dumps(
                {
                    "id": "visible-summary",
                    "on": ["visibility-review"],
                    "argv": ["python3", "-c", "print('Summary' in open('page.html').read())"],
                    "stdout": "True\n",
                }
            )
        )
        self.engine.add_check(new_check)
        self.engine.signal("visibility", "visibility-review", "Verify visible summary.")
        while self.engine.step(lambda *_: self.fail("A green check must not call the model.")):
            pass
        self.assertEqual(self.engine.load()["rounds"], [])
        self.engine.signal("fallback-request", "feedback", "Fix the fallback.")

        def propose(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], "fallback")
            self.assertIn("visible-summary", context["protected_checks"])
            if context["attempts_at_this_version"] == 0:
                return {
                    "summary": "Accidentally remove the visible summary",
                    "files": {"helper.txt": "yes", "page.html": "<details>Details</details>"},
                }
            return {"summary": "Fix the fallback", "files": {"helper.txt": "yes"}}

        while self.engine.step(propose):
            pass
        state = self.engine.load()
        self.assertEqual(state["rounds"][0]["verified_checks"], ["fallback", "visible-summary"])
        self.assertEqual(state["calls_today"], 2)
        self.assertIn("Summary", (self.engine.worktree / "page.html").read_text())

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox")
    def test_rejecting_a_round_replays_the_next_round_against_a_new_passing_check(self):
        def check(name, event, code):
            return {
                "id": name, "on": [event], "argv": ["python3", "-c", code], "stdout": "True\n",
            }

        self.config.write_text(json.dumps({
            "goal": "Improve one page.",
            "allow": ["helper.txt", "page.html"],
            "checks": [
                check("first", "startup", "print(open('helper.txt').read() == 'yes')"),
                check("navigation", "page.feedback", "print('Ready' in open('page.html').read())"),
            ],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        while self.engine.step(lambda *_: {"summary": "Change the helper", "files": {"helper.txt": "yes"}}):
            pass
        self.engine.signal("navigation", "page.feedback", "Make the ready state visible.")
        while self.engine.step(lambda *_: {
            "summary": "Show ready", "files": {"page.html": "<details><summary>Ready</summary></details>"},
        }):
            pass
        additional = self.config.with_name("retain.json")
        additional.write_text(json.dumps(check(
            "retained-summary", "display.confirmation", "print('Summary' in open('page.html').read())"
        )))
        self.engine.add_check(additional)
        self.engine.review(1, "Keep the original helper.")
        state = self.engine.load()
        self.assertEqual([row["status"] for row in state["rounds"]], ["rejected", "blocked"])
        self.assertEqual((self.engine.worktree / "page.html").read_text(), "<details>Summary</details>")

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
