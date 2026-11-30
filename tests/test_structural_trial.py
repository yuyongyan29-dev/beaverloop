import contextlib
import io
import json
import os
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


@unittest.skipUnless(sys.platform == "darwin", "requires the real local read-only sandbox")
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

    def test_first_start_with_only_omp_installed_keeps_its_host_on_later_visits(self):
        with (
            contextlib.chdir(self.repo),
            patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}),
            patch(
                "self_improve.engine.shutil.which",
                side_effect=lambda name: "/bin/omp" if name == "omp" else None,
            ),
            patch("self_improve.cli.start"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["start"]), 0)
            engine = Engine(default_state(self.repo))
            self.assertEqual(engine.load()["settings"]["host"], "omp")
            with patch("self_improve.engine.shutil.which", return_value="/bin/codex"):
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
                len(git(self.repo, "worktree", "list", "--porcelain").split("worktree ")) - 1, 2
            )
