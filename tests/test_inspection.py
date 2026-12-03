import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.inspection import default_state
from self_improve.project import git


class FirstVisitTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "app.py").write_text("raise RuntimeError('project code ran')\n")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}))

    def test_inspect_reads_the_commit_from_a_subdirectory_without_running_or_initializing(self):
        (self.repo / "app.py").write_text("def dirty(:")
        (self.repo / "child").mkdir()
        before = git(self.repo, "worktree", "list", "--porcelain")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(self.repo / "child"), "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["entrypoints"], ["app.py"])
        self.assertEqual(report["python"]["modules_analyzed"], 1)
        self.assertEqual(report["python"]["unparsed"], [])
        self.assertTrue(report["discovery_note"])
        self.assertEqual(default_state(self.repo), default_state(self.repo / "child"))
        self.assertFalse(default_state(self.repo).exists())
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    def test_inspect_accepts_a_committed_entry_file_and_keeps_the_checkout_unchanged(self):
        entry = self.repo / "app.py"
        entry.write_text("def dirty(:")
        worktrees = git(self.repo, "worktree", "list", "--porcelain")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["selected_entry"], "app.py")
        self.assertEqual(report["revision"], git(self.repo, "rev-parse", "HEAD").strip())
        self.assertEqual(report["python"]["unparsed"], [])
        self.assertFalse(default_state(self.repo).exists())
        self.assertEqual(entry.read_text(), "def dirty(:")
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), worktrees)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry)]), 0)
        self.assertIn("Selected entry: app.py", output.getvalue())

    def test_a_parent_directory_operand_selects_the_checkout_without_a_file_scope(self):
        child = self.repo / "subdir"
        child.mkdir()
        operand = str(child / "..")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", operand, "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["repository"], str(self.repo.resolve()))
        self.assertIsNone(report["selected_entry"])
        if os.name != "nt":
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", operand]), 0)
            state = json.loads((default_state(self.repo) / "state.json").read_text())
            self.assertIsNone(state["selected_entry"])

    def test_inspect_uses_the_selected_commit_when_the_live_entry_is_a_directory(self):
        entry = self.repo / "app.py"
        file_revision = git(self.repo, "rev-parse", "HEAD").strip()
        entry.unlink()
        entry.mkdir()
        (entry / "nested.py").write_text("value = 1", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Replace the entry with a directory")

        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        self.assertIsNone(json.loads(output.getvalue())["selected_entry"])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--revision", file_revision, "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")

    def test_a_directory_below_a_committed_file_cannot_open_the_whole_checkout(self):
        entry = self.repo / "app.py"
        entry.unlink()
        directory = entry / "nested"
        directory.mkdir(parents=True)
        commands = ("inspect",) if os.name == "nt" else ("inspect", "init")
        for command in commands:
            with self.subTest(command), contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(main([command, str(directory)]), 1)
                self.assertIn("below a file in the specified commit", error.getvalue())
        self.assertFalse(default_state(self.repo).exists())

    def _assert_entry_stays_in_original_checkout(self, entry: Path, selected: str) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["repository"], str(self.repo.resolve()))
        self.assertEqual(report["selected_entry"], selected)
        self.assertEqual(report["revision"], git(self.repo, "rev-parse", "HEAD").strip())

    def test_a_nested_git_checkout_cannot_replace_a_committed_entry(self):
        entry = self.repo / "app.py"
        entry.unlink()
        entry.mkdir()
        git(entry, "init", "-q")
        (entry / "task.py").write_text("print('other project')\n")
        git(entry, "add", "--", "task.py")
        git(
            entry, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Create an unrelated nested checkout",
        )
        self._assert_entry_stays_in_original_checkout(entry, "app.py")
        if os.name == "nt":
            return  # Windows supports read-only inspection.
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["init", str(entry)]), 0)
        state = json.loads((default_state(self.repo) / "state.json").read_text())
        self.assertEqual(state["selected_entry"], "app.py")
        self.assertEqual(state["repo"], str(self.repo.resolve()))

    def test_a_nested_git_checkout_cannot_replace_the_entries_in_a_committed_directory(self):
        package = self.repo / "pkg"
        package.mkdir()
        entry = package / "task.py"
        entry.write_text("value = 'original'\n", encoding="utf-8")
        git(self.repo, "add", "--", "pkg/task.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Commit a package entry",
        )
        git(package, "init", "-q")
        entry.write_text("value = 'nested'\n", encoding="utf-8")
        independent = package / "independent.py"
        independent.write_text("value = 'nested only'\n", encoding="utf-8")
        git(package, "add", "--", "task.py", "independent.py")
        git(
            package, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Start a nested project",
        )
        self._assert_entry_stays_in_original_checkout(entry, "pkg/task.py")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(independent), "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["repository"], str(package.resolve()))
        if os.name != "nt":
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", str(entry)]), 0)
            state = json.loads((default_state(self.repo) / "state.json").read_text())
            self.assertEqual(state["selected_entry"], "pkg/task.py")
            self.assertFalse(default_state(independent).exists())

    @unittest.skipIf(os.name == "nt", "Windows supports read-only inspection")
    def test_init_and_status_use_the_outer_checkout_for_a_historical_entry(self):
        entry = self.repo / "app.py"
        revision = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "rm", "app.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Retire the entry",
        )
        entry.mkdir()
        git(entry, "init", "-q")
        (entry / "task.py").write_text("value = 1\n", encoding="utf-8")
        git(entry, "add", "--", "task.py")
        git(
            entry, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Start an unrelated nested project",
        )
        outer_state = default_state(self.repo)
        inner_state = default_state(entry)
        self.assertNotEqual(outer_state, inner_state)

        with (
            patch("self_improve.cli.Path.cwd", return_value=self.repo),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(["init", str(entry), "--revision", revision]), 0, error.getvalue())
            output.seek(0)
            output.truncate()
            self.assertEqual(main(["status"]), 0, error.getvalue())
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")
        state = json.loads((outer_state / "state.json").read_text())
        self.assertEqual(state["base"], revision)
        self.assertEqual(state["repo"], str(self.repo.resolve()))
        self.assertFalse(inner_state.exists())

    def _make_directory_link(self, link: Path, target: Path) -> None:
        if os.name != "nt":
            try:
                link.symlink_to(target, target_is_directory=True)
            except OSError as error:
                self.skipTest(f"Directory links are unavailable: {error}")
            return
        created = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/j", str(link), str(target)],
            check=False, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        self.addCleanup(link.rmdir)

    def test_a_directory_link_cannot_replace_a_committed_entry_or_parent(self):
        unrelated = self.repo.parent / "unrelated"
        unrelated.mkdir()
        git(unrelated, "init", "-q")
        (unrelated / "task.py").write_text("print('other project')\n")
        git(unrelated, "add", "--", "task.py")
        git(
            unrelated, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "unrelated project",
        )
        package = self.repo / "pkg"
        package.mkdir()
        (package / "task.py").write_text("print('original project')\n")
        git(self.repo, "add", "--", "pkg/task.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "-qm", "Add a nested entry",
        )
        entry = self.repo / "app.py"
        entry.unlink()
        (package / "task.py").unlink()
        package.rmdir()
        self._make_directory_link(entry, unrelated)
        self._make_directory_link(package, unrelated)
        self._assert_entry_stays_in_original_checkout(entry, "app.py")
        self._assert_entry_stays_in_original_checkout(package / "task.py", "pkg/task.py")
        alias = self.repo / "untracked"
        self._make_directory_link(alias, unrelated)
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(["inspect", str(alias), "--json"]), 1)
        self.assertIn("not a regular file in the selected commit", error.getvalue())

    def test_inspect_checks_the_entry_against_the_selected_commit(self):
        entry = self.repo / "app.py"
        baseline = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "rm", "app.py")
        git(
            self.repo,
            "-c", "user.name=Trial",
            "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false",
            "commit", "-qm", "retire entry",
        )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--revision", baseline, "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")
        entry.write_text("raise RuntimeError('an untracked file must stay unread')")
        with (
            contextlib.redirect_stderr(io.StringIO()) as error,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["inspect", str(entry), "--json"]), 1)
        self.assertIn("app.py is not a regular file in the selected commit", error.getvalue())
        self.assertEqual(output.getvalue(), "")
