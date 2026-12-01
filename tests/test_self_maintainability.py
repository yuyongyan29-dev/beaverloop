import sys
import tempfile
import unittest
from pathlib import Path

from examples.self_host.complexity_check import freeze_check
from self_improve.project import git, snapshot, tracked
from self_improve.sandbox import run_probe


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires an isolated verification sandbox")
class FrozenComplexityTests(unittest.TestCase):
    def test_frozen_audit_uses_committed_baseline_and_refuses_worsened_debt(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        project = work / "project"
        project.mkdir()
        git(project, "init", "-q")
        implementation = project / "app.py"
        first = "def calculate(value):\n" + "    if value: value -= 1\n" * 8 + "    return value\n"
        implementation.write_text(first)
        git(project, "add", "app.py")
        git(
            project, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "fixture",
        )
        implementation.write_text(first.replace("    return value", "    if value: return value"))
        guard = freeze_check(project, "HEAD", "app.py")
        with snapshot(project, set(tracked(project, "HEAD"))) as tree:
            target = tree / "app.py"
            candidate_audit = tree / "maintenance/audit.py"
            candidate_audit.parent.mkdir()
            candidate_audit.write_text("raise AssertionError('candidate scanner was imported')\n")
            growth = run_probe(tree, tuple(guard["argv"]), guard["stdin"], 10)
            self.assertEqual(growth.returncode, 1, growth)
            self.assertIn("FAIL app.py calculate: 9 branch decisions.", growth.stdout)
            self.assertIn("Previously 8, now 9.", growth.stdout)

            target.write_text(first)
            original = run_probe(tree, tuple(guard["argv"]), guard["stdin"], 10)
            self.assertEqual((original.returncode, original.stdout), (0, "PASS\n"))
            target.write_text(first.replace("    if value: value -= 1\n", "", 1))
            reduced = run_probe(tree, tuple(guard["argv"]), guard["stdin"], 10)
            self.assertEqual((reduced.returncode, reduced.stdout), (0, "PASS\n"))
            target.write_text("def invalid(")
            broken = run_probe(tree, tuple(guard["argv"]), guard["stdin"], 10)
            self.assertEqual(broken.returncode, 77)

    def test_freeze_does_not_take_an_uncommitted_file(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        git(project, "init", "-q")
        git(
            project, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "fixture",
        )
        (project / "new.py").write_text("def value(): return 2\n")
        with self.assertRaisesRegex(ValueError, "must be a regular file"):
            freeze_check(project, "HEAD", "new.py")
