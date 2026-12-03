import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.engine import Engine, editable
from self_improve.inspection import default_state
from self_improve.project import git, snapshot
from self_improve.structure import verify_structure
from self_improve.updates import observe_revision


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
class StructuralTrialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "project"
        package = self.repo / "pkg"
        tests = package / "tests"
        tests.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (tests / "__init__.py").write_text("")
        self.name = "pkg/tariff.py"
        self.source = (
            "def tariff(category):\n"
            + "".join(f"    if category == {i}:\n        return {i + 100}\n" for i in range(9))
            + "    return 0\n"
        )
        (self.repo / self.name).write_text(self.source)
        self.test = "pkg/tests/test_tariff.py"
        (self.repo / self.test).write_text(
            "import unittest\nfrom ..tariff import tariff\nclass Prices(unittest.TestCase):\n"
            " def test_prices(self):\n  self.assertEqual([tariff(i) for i in range(10)], [*range(100,109),0])\n"
        )
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Demo",
            "-c",
            "user.email=demo@invalid",
            "commit",
            "-qm",
            "fixture",
        )

    def test_a_green_suite_can_drive_and_verify_an_independent_structural_round(self):
        engine = Engine(self.root / "trial")
        engine.initialize(self.repo, None, "HEAD", focus="structure")
        state = engine.load()
        check = state["settings"]["checks"][-1]
        spec = check["platform"]
        self.assertEqual(spec["before"], 9)
        self.assertEqual(spec["function"], "tariff")
        self.assertGreater(len(spec["observed_lines"]), 3)
        self.assertFalse(editable(self.test, state["settings"], check))
        improved = (
            "def tariff(category):\n    return 100 + category if category in range(9) else 0\n"
        )
        with engine.controller():
            while engine.step(
                lambda *_: {"summary": "Simplify category pricing.", "files": {self.name: improved}}
            ):
                pass
        report = engine.status()
        self.assertEqual(report["agent_calls_today"], 1)
        self.assertEqual(len(report["rounds"]), 1)
        self.assertTrue(report["rounds"][0]["verified_checks"])
        self.assertEqual((self.repo / self.name).read_text(), self.source)
        self.assertEqual((engine.worktree / self.name).read_text(), improved)
        for replacement in (
            "def renamed(category):\n    return 0\n",
            improved.replace("100 +", "900 +"),
            "def tariff(category):\n    return _other(category)\n"
            + self.source.replace("def tariff", "def _other"),
        ):
            (engine.worktree / self.name).write_text(replacement)
            with snapshot(engine.worktree, set(state["tracked"])) as frozen:
                self.assertNotEqual(verify_structure(frozen, spec, 10).returncode, 0)

    def test_reviewed_structure_round_replays_when_committed_files_are_identical(self):
        parent = Engine(self.root / "unchanged-source")
        parent.initialize(self.repo, None, "HEAD", focus="structure")
        improved = "def tariff(category):\n    return 100 + category if category in range(9) else 0\n"
        self.assertTrue(parent.step(lambda *_: {
            "summary": "Simplify tariff.", "files": {self.name: improved},
        }))
        parent.review(1, None)
        old_round, = parent.load()["rounds"]
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "--allow-empty", "-qm", "Unchanged architecture source")
        child = observe_revision(parent)
        report = child.status()
        row, = report["rounds"]
        self.assertEqual(row["status"], "reviewed")
        self.assertEqual(row["check"], old_round["check"])
        self.assertTrue(report["check_evidence"][row["check"]]["current_code"])
        self.assertEqual((child.worktree / self.name).read_text(), improved)
        self.assertEqual((self.repo / self.name).read_text(), self.source)
        while child.step(lambda *_: self.fail("replayed structure round requested a model")):
            pass

    def test_adopted_structure_guards_allow_a_different_cleanup_in_the_same_file(self):
        shipping = (
            "\ndef shipping(zone):\n"
            + "".join(f"    if zone == {i}:\n        return {i + 200}\n" for i in range(8))
            + "    return 0\n"
        )
        (self.repo / self.name).write_text(self.source + shipping)
        witness = self.repo / self.test
        witness.write_text(
            witness.read_text().replace("import tariff", "import shipping, tariff")
            + " def test_shipping(self):\n"
            + "  self.assertEqual([shipping(i) for i in range(9)], [*range(200,208),0])\n"
        )

        def commit(message):
            git(self.repo, "add", ".")
            git(
                self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", message,
            )

        commit("Add a second witnessed behavior")
        parent = Engine(self.root / "structure")
        parent.initialize(self.repo, None, "HEAD", focus="structure")
        first_body = "def tariff(category):\n    return 100 + category if category in range(9) else 0\n"
        first = parent.load()["settings"]["checks"][-1]
        self.assertEqual(first["platform"]["function"], "tariff")
        self.assertTrue(parent.step(lambda *_: {"summary": "Simplify the tariff.", "files": {
            self.name: first_body + shipping
        }}))
        parent.review(1, None)
        (self.repo / self.name).write_text((parent.worktree / self.name).read_text())
        commit("Adopt the tariff refactor")
        child = observe_revision(parent)
        self.assertIsNotNone(child)
        state = child.load()
        structure = {
            check["platform"]["function"]: check
            for check in state["settings"]["checks"]
            if check.get("platform", {}).get("kind") == "python-structure"
        }
        old = structure["tariff"]
        self.assertEqual(old["id"], first["id"])
        self.assertEqual(old["platform"]["regression_limits"], {"tariff": 1})
        self.assertIn(old["id"], Engine.guards(state))
        self.assertNotIn("changed_or_unconfirmed_checks", child.status()["revision_notice"])

        with snapshot(child.worktree, set(state["tracked"])) as reopened:
            (reopened / self.name).write_text(self.source + shipping)
            failure = verify_structure(reopened, old["platform"], 10)
        self.assertIn("preserve the accepted limit of 1 decisions", failure.stdout)

        def next_proposal(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], structure["shipping"]["id"])
            self.assertIn(old["id"], context["protected_checks"])
            return {"summary": "Simplify shipping.", "files": {self.name: first_body + (
                "\ndef shipping(zone):\n    return 200 + zone if zone in range(8) else 0\n"
            )}}

        self.assertTrue(child.step(next_proposal))
        (round_,) = child.load()["rounds"]
        self.assertIn(old["id"], round_["verified_checks"])
        self.assertEqual(round_["check"], structure["shipping"]["id"])

    def test_first_start_with_only_omp_installed_keeps_its_host_on_later_visits(self):
        system_which = shutil.which
        hosts = {"omp": "/bin/omp"}

        def available_command(name, **options):
            if name in {"codex", "pi", "omp"}:
                return hosts.get(name)
            return system_which(name, **options)

        with (
            contextlib.chdir(self.repo),
            patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}),
            patch(
                "self_improve.engine.shutil.which",
                side_effect=available_command,
            ),
            patch("self_improve.cli.start"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["start"]), 0)
            engine = Engine(default_state(self.repo))
            self.assertEqual(engine.load()["settings"]["host"], "omp")
            hosts.clear()
            hosts["codex"] = "/bin/codex"
            self.assertEqual(main(["start"]), 0)
            self.assertEqual(engine.load()["settings"]["host"], "omp")

    def test_repeated_start_uses_the_same_project_trial_and_explicit_status_stays_json(self):
        with (
            contextlib.chdir(self.repo),
            patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}),
            patch("self_improve.cli.start") as start,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["start", "--host", "pi"]), 0)
            engine = Engine(default_state(self.repo))
            self.assertEqual(engine.load()["repo"], str(self.repo))
            self.assertEqual(engine.load()["settings"]["host"], "pi")
            self.assertEqual(main(["start", "--host", "pi"]), 0)
            self.assertEqual(start.call_count, 2)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--state", str(engine.directory), "status"]), 0)
            self.assertEqual(json.loads(output.getvalue())["worktree"], str(engine.worktree))
            self.assertEqual(
                len(git(self.repo, "worktree", "list", "--porcelain").split("worktree ")) - 1, 1
            )
            self.assertTrue((engine.worktree / ".git").is_dir())
