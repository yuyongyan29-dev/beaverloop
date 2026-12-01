import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from self_improve.cli import main
from self_improve.engine import FOCUS_EVIDENCE, Engine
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
        (self.repo / "DESIGN.md").write_text("Keep existing toolbar spacing.")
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
    def test_named_focus_prioritizes_matching_check_without_expanding_edit_scope(self):
        choices = ("frontend", "backend", "database", "architecture")
        self.config.write_text(
            json.dumps(
                {
                    "goal": "Keep the workflow running",
                    "allow": ["helper.txt", "DESIGN.md"],
                    "frontend_references": ["DESIGN.md", "LOCAL_ONLY.md"],
                    "checks": [
                        {
                            "id": name,
                            "focus": name,
                            "edit_paths": ["*"],
                            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                            "stdout": "yes",
                        }
                        for name in choices
                    ],
                }
            )
        )

        def replay(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], context["focus"])
            self.assertEqual(context["project_edit_limit"], ["helper.txt", "DESIGN.md"])
            self.assertTrue(context["focus_evidence"])
            self.assertEqual(list(context["sources"]), ["helper.txt"])
            if context["focus"] == "frontend":
                design = context["frontend_design"]
                self.assertEqual(design["status"], "unconfirmed")
                self.assertEqual(design["unavailable"], ["LOCAL_ONLY.md"])
                self.assertEqual(
                    design["references"],
                    [
                        {
                            "path": "DESIGN.md",
                            "excerpt": "Keep existing toolbar spacing.",
                            "truncated": False,
                        }
                    ],
                )
            else:
                self.assertNotIn("frontend_design", context)
            return {"summary": "Work through chosen priority", "files": {"helper.txt": "yes"}}

        for direction in choices:
            with self.subTest(focus=direction):
                trial = Engine(self.config.parent / direction)
                self.assertEqual(
                    main(
                        [
                            "--state",
                            str(trial.directory),
                            "init",
                            str(self.repo),
                            "--config",
                            str(self.config),
                            "--focus",
                            direction,
                        ]
                    ),
                    0,
                )
                while trial.step(replay):
                    pass
                state = trial.load()
                self.assertEqual(len(state["settings"]["checks"]), len(choices))
                self.assertEqual(state["rounds"][0]["check"], direction)
                self.assertEqual(state["calls_today"], 1)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox")
    def test_fallback_proposal_uses_the_failed_checks_evidence_direction(self):
        self.config.write_text(json.dumps({
            "goal": "Keep one workflow working",
            "allow": ["helper.txt"],
            "frontend_references": ["DESIGN.md"],
            "checks": [
                {"id": "page", "focus": "frontend", "argv": ["python3", "-c", "print('OK')"],
                 "stdout": "OK\n"},
                {"id": "request", "focus": "backend",
                 "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                 "stdout": "yes"},
            ],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD", focus="frontend")

        def propose(context, _timeout):
            self.assertEqual(context["focus"], "frontend")
            self.assertEqual(context["failed_check"]["id"], "request")
            self.assertEqual(context["focus_evidence"], FOCUS_EVIDENCE["backend"])
            self.assertEqual(context["check_focus"], "backend")
            self.assertNotIn("frontend_design", context)
            return {"summary": "Repair the request", "files": {"helper.txt": "yes"}}

        self.assertTrue(self.engine.step(propose))
        self.assertEqual(self.engine.load()["rounds"][0]["verified_checks"], ["page", "request"])

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox")
    def test_switching_focus_keeps_reviewed_round_and_frozen_scope(self):
        self.config.write_text(
            json.dumps(
                {
                    "goal": "Improve one business flow",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [
                        {
                            "id": "data",
                            "focus": "database",
                            "on": ["startup"],
                            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                            "stdout": "yes",
                        },
                        {
                            "id": "structure",
                            "focus": "architecture",
                            "on": ["feedback"],
                            "argv": [
                                "python3",
                                "-c",
                                "print('<summary>' in open('page.html').read())",
                            ],
                            "stdout": "True\n",
                        },
                    ],
                }
            )
        )
        self.engine.initialize(self.repo, self.config, "HEAD", focus="database")

        def first(context, _timeout):
            self.assertEqual(context["focus"], "database")
            return {"summary": "Preserve saved data", "files": {"helper.txt": "yes"}}

        while self.engine.step(first):
            pass
        self.engine.review(1, None)
        before = self.engine.load()
        cli = ["--state", str(self.engine.directory), "configure", "--focus", "architecture"]
        self.assertEqual(main(cli), 0)
        after = self.engine.load()
        for key in ("settings", "rounds", "base", "contract_sha256", "calls_today"):
            self.assertEqual(after[key], before[key])
        self.engine.signal("structure-signal", "feedback", "Keep the same worktree.")

        def second(context, _timeout):
            self.assertEqual(context["focus"], "architecture")
            self.assertEqual(context["protected_checks"], ["data"])
            return {
                "summary": "Make the summary explicit",
                "files": {"page.html": "<details><summary>Summary</summary></details>"},
            }

        while self.engine.step(second):
            pass
        rounds = self.engine.load()["rounds"]
        self.assertEqual(rounds[0], before["rounds"][0])
        self.assertEqual(rounds[1]["verified_checks"], ["data", "structure"])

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
