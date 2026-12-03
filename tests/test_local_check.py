from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from maintenance.local_check import (
    LocalCheckError,
    check_checkout,
    git,
    one_local_run,
    run_focused_test,
    switch_topic,
)


class LocalCheckoutTests(unittest.TestCase):
    def setUp(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = parent / "dev"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "base")

    def test_reuses_a_topic_and_refuses_the_fourth_before_creating_it(self):
        base = git(self.repo, "rev-parse", "main").strip()
        switch_topic(self.repo, "codex/first", check_checkout(self.repo))
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "unrelated task")
        first = git(self.repo, "rev-parse", "HEAD").strip()
        for name in ("codex/second", "codex/third"):
            switch_topic(self.repo, name, check_checkout(self.repo))
            self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), base)
        switch_topic(self.repo, "codex/first", check_checkout(self.repo))
        self.assertEqual(git(self.repo, "branch", "--show-current").strip(), "codex/first")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), first)
        with self.assertRaisesRegex(LocalCheckError, "Three topic branches"):
            switch_topic(self.repo, "codex/fourth", check_checkout(self.repo))
        self.assertCountEqual(check_checkout(self.repo), ["codex/first", "codex/second", "codex/third"])

    def test_preserves_dirty_files_instead_of_carrying_them_to_another_topic(self):
        for name in ("codex/other", "codex/current"):
            switch_topic(self.repo, name, check_checkout(self.repo))
        draft = self.repo / "draft.txt"
        draft.write_text("unfinished")
        before = git(self.repo, "status", "--porcelain")
        switch_topic(self.repo, "codex/current", check_checkout(self.repo))
        for target in ("codex/other", "codex/new"):
            with self.assertRaisesRegex(LocalCheckError, "unfinished files"):
                switch_topic(self.repo, target, check_checkout(self.repo))
        self.assertEqual(git(self.repo, "branch", "--show-current").strip(), "codex/current")
        self.assertEqual(git(self.repo, "status", "--porcelain"), before)
        self.assertEqual(draft.read_text(), "unfinished")
        self.assertCountEqual(check_checkout(self.repo), ["codex/other", "codex/current"])

    def test_checks_linked_worktrees_before_switching_or_running_tests(self):
        linked = self.repo.parent / "linked"
        git(self.repo, "worktree", "add", "--detach", str(linked), "HEAD")
        for path in (self.repo, linked):
            with self.assertRaisesRegex(LocalCheckError, "no linked Git worktrees"):
                check_checkout(path)

    @unittest.skipUnless(os.name == "posix", "requires an advisory host lock")
    def test_overlapping_local_action_is_refused_and_lock_is_reusable(self):
        lock = self.repo.parent / "shared-local-check.lock"
        with (
            one_local_run(lock),
            self.assertRaisesRegex(LocalCheckError, "Another BeaverLoop"),
            one_local_run(lock),
        ):
            self.fail("a second local action acquired the lock")
        with one_local_run(lock):
            self.assertTrue(lock.exists())

    def test_focused_test_denies_suites_that_can_detach_before_launching(self):
        tests = self.repo / "tests"
        tests.mkdir()
        (tests / "test_sandbox.py").touch()
        with patch("maintenance.local_check.subprocess.Popen") as start:
            with self.assertRaisesRegex(LocalCheckError, "hosted Checks"):
                run_focused_test(self.repo, "test_sandbox.py")
            start.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "requires a Unix process group")
    def test_timeout_kills_the_local_verification_process_group(self):
        tests = self.repo / "tests"
        tests.mkdir()
        (tests / "test_architecture.py").touch()
        process = MagicMock(pid=12345)
        process.wait.side_effect = subprocess.TimeoutExpired("python", 1)
        with (
            patch("maintenance.local_check.subprocess.Popen") as start,
            patch("maintenance.local_check.os.killpg") as kill,
            patch("maintenance.local_check.time.monotonic", side_effect=(0, 0, 2)),
            patch.dict(os.environ, {"BEAVERLOOP_IOS_SMOKE": "1", "BEAVERLOOP_UV_SMOKE": "1"}),
        ):
            start.return_value.__enter__.return_value = process
            with self.assertRaisesRegex(LocalCheckError, "after 1 seconds"):
                run_focused_test(self.repo, "test_architecture.py", timeout=1)
        kill.assert_called_once_with(process.pid, signal.SIGKILL)
        self.assertTrue(start.call_args.kwargs["start_new_session"])
        self.assertNotIn("BEAVERLOOP_IOS_SMOKE", start.call_args.kwargs["env"])
        self.assertNotIn("BEAVERLOOP_UV_SMOKE", start.call_args.kwargs["env"])

    @unittest.skipUnless(os.name == "posix", "requires Unix signals")
    def test_termination_cleans_the_group_before_releasing_the_lock(self):
        tests = self.repo / "tests"
        tests.mkdir()
        (tests / "test_architecture.py").touch()
        lock = self.repo.parent / "cancel.lock"
        process = MagicMock(pid=12345)

        def cancel_check(**_kwargs):
            signal.raise_signal(signal.SIGTERM)
            raise subprocess.TimeoutExpired("python", 1)

        def check_lock(_pid, _signal):
            with self.assertRaises(LocalCheckError), one_local_run(lock):
                self.fail("the lock was released before cleanup")

        process.wait.side_effect = cancel_check
        with (
            patch("maintenance.local_check.subprocess.Popen") as start,
            patch("maintenance.local_check.os.killpg", side_effect=check_lock) as kill,
            one_local_run(lock),
        ):
            start.return_value.__enter__.return_value = process
            with self.assertRaisesRegex(LocalCheckError, "cancelled"):
                run_focused_test(self.repo, "test_architecture.py")
        kill.assert_called_once_with(process.pid, signal.SIGKILL)
        with one_local_run(lock):
            self.assertTrue(lock.exists())
