import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from self_improve.engine import Engine
from self_improve.project import git
from self_improve.updates import observe_revision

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
    def test_rejected_visual_area_survives_two_revision_changes(self):
        areas = {"topbar": "navigation", "sidebar": "navigation", "footer": "footer"}
        checks = [
            {
                "id": name,
                "argv": ["python3", "-c", "print(open('page.html').read(), end='')"],
                "stdout": f"<p>{name}</p>",
                "on": [name],
                "preview": ["cat", "page.html"],
                "area": area,
            }
            for name, area in areas.items()
        ]
        self.config.write_text(
            json.dumps({"goal": "Review layout", "allow": ["page.html"], "checks": checks})
        )
        self.engine.initialize(self.repo, self.config, "HEAD")
        calls = []

        def propose(context, _timeout):
            name = context["failed_check"]["id"]
            calls.append(name)
            return {"summary": name, "files": {"page.html": f"<p>{name}</p>"}}

        def signal(trial, name):
            trial.signal(name, name, f"Check {name}")
            while trial.step(propose):
                pass

        signal(self.engine, "topbar")
        self.engine.review(1, "Keep the existing navigation.")
        trial = self.engine
        for revision in ("first", "second"):
            (self.repo / "helper.txt").write_text(revision)
            git(
                self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qam", revision,
            )
            trial = observe_revision(trial)
            self.assertIsNotNone(trial)
        signal(trial, "sidebar")
        self.assertEqual(
            calls, ["topbar"], "A rejected area must not consume another model call after handoff."
        )
        signal(trial, "footer")
        self.assertEqual(calls, ["topbar", "footer"])
        self.assertEqual([row["area"] for row in trial.load()["rounds"]], ["footer"])

    def test_legacy_handoff_recovers_only_the_previously_rejected_area(self):
        state = {
            "rejected_checks": ["topbar"],
            "rounds": [{"status": "reviewed", "check": "footer", "area": "footer"}],
            "settings": {"checks": [{"id": "topbar", "area": "navigation"}]},
        }
        self.assertEqual(Engine.rejected_targets(state), ({"topbar"}, {"navigation"}))

        state["rejected_areas"] = ["navigation"]
        state["settings"]["checks"][0]["area"] = "sidebar"
        self.assertEqual(Engine.rejected_targets(state), ({"topbar"}, {"navigation"}))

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
