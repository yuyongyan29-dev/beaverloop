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
from self_improve.engine import Engine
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

    @unittest.skipIf(os.name == "nt", "trials require macOS or Linux")
    def test_default_controls_reenter_an_existing_trial_from_its_worktree(self):
        entry = self.repo / "app.py"
        before = git(self.repo, "worktree", "list", "--porcelain")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["init", str(entry), "--goal", "Keep the selected entry"]), 0)
        trial = default_state(self.repo).resolve()
        worktree = trial / "worktree"
        nested = worktree / "subdirectory"
        nested.mkdir()
        self.assertTrue((worktree / ".git").is_dir())
        self.assertEqual(git(worktree, "rev-parse", "--is-shallow-repository").strip(), "true")
        self.assertEqual(git(worktree, "for-each-ref").strip(), "")
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

        with patch("self_improve.cli.Path.cwd", return_value=nested):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["status"]), 0)
            info = json.loads(output.getvalue())
            self.assertEqual(info["state_directory"], str(trial))
            self.assertEqual(info["selected_entry"], "app.py")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["signal", "followup", "feedback", "Keep the entry"]), 0)
            with (
                patch("self_improve.cli.start") as start,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main(["start"]), 0)
                self.assertEqual(main(["start", str(entry)]), 0)
                self.assertEqual(main(["start", str(worktree)]), 0)
                self.assertEqual([call.args[0].directory for call in start.call_args_list], [trial] * 3)
            with contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(main(["start", str(worktree / "other.py")]), 1)
            self.assertIn("This trial uses a different entry", error.getvalue())

        self.assertTrue((trial / "signals/followup.json").is_file())
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    @unittest.skipIf(os.name == "nt", "trials require macOS or Linux")
    def test_named_worktree_reentry_and_legacy_registration(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                trial = self.repo.parent.resolve() / f"named-{legacy}"
                registration = (
                    patch("self_improve.engine.register_trial_worktree")
                    if legacy else contextlib.nullcontext()
                )
                with registration, contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["--state", str(trial), "init", str(self.repo)]), 0)
                worktree = trial / "worktree"
                with patch("self_improve.cli.Path.cwd", return_value=worktree):
                    if legacy:
                        with contextlib.redirect_stderr(io.StringIO()):
                            self.assertEqual(main(["status"]), 1)
                        with patch("self_improve.cli.start"), contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(main(["--state", str(trial), "start"]), 0)
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(main(["status"]), 0)
                    self.assertEqual(json.loads(output.getvalue())["state_directory"], str(trial))

    @unittest.skipIf(os.name == "nt", "trials require macOS or Linux")
    def test_existing_linked_trial_can_still_reenter_from_its_checkout(self):
        def checkout(engine, repo, base, _budget):
            git(repo, "worktree", "add", "--detach", str(engine.worktree), base)

        trial = self.repo.parent.resolve() / "linked-trial"
        with patch.object(Engine, "_checkout_trial", checkout), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--state", str(trial), "init", str(self.repo)]), 0)
        self.assertTrue((trial / "worktree" / ".git").is_file())
        with (
            patch("self_improve.cli.Path.cwd", return_value=trial / "worktree"),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["status"]), 0)
        self.assertEqual(json.loads(output.getvalue())["state_directory"], str(trial))

    @unittest.skipIf(os.name == "nt", "trials require macOS or Linux")
    def test_start_does_not_fork_a_trial_with_missing_registered_state(self):
        trial = self.repo.parent.resolve() / "named"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--state", str(trial), "init", str(self.repo)]), 0)
        original = git(self.repo, "worktree", "list", "--porcelain")
        (trial / "state.json").rename(trial / "state.backup")
        with (
            patch("self_improve.cli.Path.cwd", return_value=trial / "worktree"),
            patch("self_improve.cli.start") as start,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(["start"]), 1)
        start.assert_not_called()
        self.assertIn("registered BeaverLoop trial state is missing", error.getvalue())
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), original)

    @unittest.skipIf(os.name == "nt", "trials require macOS or Linux")
    def test_failed_worktree_registration_removes_the_incomplete_trial(self):
        before = git(self.repo, "worktree", "list", "--porcelain")
        with (
            patch("self_improve.engine.register_trial_worktree", side_effect=PermissionError("test marker")),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(["init", str(self.repo)]), 1)
        self.assertIn("test marker", error.getvalue())
        self.assertFalse(default_state(self.repo).exists())
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    @unittest.skipIf(os.name == "nt", "trials require macOS or Linux")
    def test_an_ordinary_linked_checkout_does_not_acquire_adjacent_trial_state(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["init", str(self.repo)]), 0)
        genuine = default_state(self.repo)
        host = self.repo.parent / "ordinary"
        host.mkdir(mode=0o700)
        worktree = host / "worktree"
        git(self.repo, "worktree", "add", "--detach", str(worktree))
        shadow = host / "state.json"
        shadow.write_bytes((genuine / "state.json").read_bytes())
        shadow.chmod(0o600)
        (host / "signals").mkdir(mode=0o700)
        with (
            patch("self_improve.cli.Path.cwd", return_value=worktree),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(["status"]), 1)
        self.assertIn("Trial has not been initialized", error.getvalue())
        self.assertFalse(default_state(worktree).exists())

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

    def test_inspect_batches_architecture_reads_and_skips_non_utf8_blobs(self):
        (self.repo / "other.py").write_text("def helper():\n    return 1\n")
        (self.repo / "invalid.py").write_bytes(b"\xff")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "more source")
        with (
            patch("self_improve.project.subprocess.run", wraps=subprocess.run) as run,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["inspect", str(self.repo), "--json"]), 0)
        report = json.loads(output.getvalue())["python"]
        self.assertEqual(report["modules_analyzed"], 2)
        self.assertEqual(report["omitted_files"], 1)
        reads = [call.args[0] for call in run.call_args_list if "cat-file" in call.args[0]]
        self.assertEqual([args[-1] for args in reads], ["--batch"])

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
