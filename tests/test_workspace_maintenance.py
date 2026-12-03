import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from self_improve.sandbox import (
    MAINTENANCE_GROUP_DIR,
    MAINTENANCE_TOKEN_KEY,
    SandboxError,
    managed_process_command,
    run_probe,
)

MAINTENANCE = Path(__file__).resolve().parents[1] / "maintenance"
sys.path.insert(0, str(MAINTENANCE))
try:
    import workspaces
finally:
    sys.path.pop(0)


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "local resource guard uses POSIX")
class WorkspaceResourceTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.state = self.root / "verification"
        capacity = patch.object(workspaces, "MIN_FREE", 0)
        capacity.start()
        self.addCleanup(capacity.stop)

    @unittest.skipUnless(sys.platform == "darwin", "checks the macOS maintenance supervisor")
    def test_managed_probe_reports_sigpipe_as_a_signal(self) -> None:
        with (
            patch.dict("os.environ", {MAINTENANCE_TOKEN_KEY: "a" * 32}),
            self.assertRaisesRegex(SandboxError, f"ended by signal {signal.SIGPIPE}"),
        ):
            source = dedent("""
                import os, signal
                signal.signal(signal.SIGPIPE, signal.SIG_DFL)
                os.kill(os.getpid(), signal.SIGPIPE)
            """)
            run_probe(self.root, ("python3", "-c", source), "", timeout=5)

    @unittest.skipUnless(sys.platform == "darwin", "checks the macOS maintenance probe supervisor")
    def test_managed_probe_with_stderr_warning_rejects_lingering_child(self) -> None:
        marker = "beaverloop-managed-probe-" + uuid4().hex
        source = """
            import subprocess, sys
            subprocess.Popen(
                ["python3", "-c", "import time; time.sleep(30)", sys.argv[1]],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            print("command warning", file=sys.stderr, flush=True)
        """
        with (
            patch.dict("os.environ", {MAINTENANCE_TOKEN_KEY: "a" * 32}),
            self.assertRaisesRegex(SandboxError, "timed out"),
        ):
            run_probe(self.root, ("python3", "-c", dedent(source), marker), "", timeout=5)
        processes = subprocess.check_output(["ps", "-A", "-o", "args="])
        self.assertNotIn(marker.encode(), processes)

    def wait_for_pids(self, path, count):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            parts = path.read_text().split() if path.exists() else []
            if len(parts) == count:
                return list(map(int, parts))
            time.sleep(0.05)
        self.fail(f"Process receipt did not appear: {path.name}")

    def wait_for_file(self, path):
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(path.exists())

    def pid_stopped(self, pid):
        result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], check=False,
                                capture_output=True, text=True).stdout.strip()
        return not result or result.startswith("Z")

    def wait_for_fixture_exit(self, pending):
        deadline = time.monotonic() + 6
        while pending and time.monotonic() < deadline:
            for pid in tuple(pending):
                if self.pid_stopped(pid):
                    pending.remove(pid)
            time.sleep(0.05)
        self.assertFalse(pending)

    def stop_fixture(self, wrapper, pending):
        if wrapper.poll() is None:
            wrapper.kill()
        for pid in pending:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_removes_its_scratch_on_success_and_failure(self):
        for code in (0, 7):
            with self.subTest(code=code):
                command = [sys.executable, "-c", (
                    "import os, pathlib, sys; "
                    "pathlib.Path(os.environ['BEAVERLOOP_SCRATCH'], 'owned').touch(); "
                    f"sys.exit({code})"
                )]
                self.assertEqual(workspaces.run_verification(command, 10, state=self.state), code)
                self.assertEqual(list(self.state.glob("run-*")), [])

    def test_account_home_is_independent_of_the_launch_environment(self):
        actual = workspaces.account_home()
        with patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertEqual(workspaces.account_home(), actual)

    def test_command_line_reports_the_shell_status_for_a_signalled_command(self):
        with (
            patch.object(sys, "argv", ["workspaces.py", "run", "--", "true"]),
            patch.object(workspaces, "run_verification", return_value=-signal.SIGTERM),
        ):
            self.assertEqual(workspaces.main(), 128 + signal.SIGTERM)

    def test_a_completed_command_retains_its_status_through_slow_cleanup(self):
        command = [sys.executable, "-c", "import time; time.sleep(0.7); raise SystemExit(7)"]
        with patch.object(workspaces, "drain_detached_groups", side_effect=lambda *_args: time.sleep(1.1)):
            self.assertEqual(workspaces.run_verification(command, 1, state=self.state), 7)
        self.assertFalse((self.state / "active-token").exists())

    def test_refuses_overlapping_managed_verification(self):
        with (
            workspaces.verification_slot(self.state),
            self.assertRaisesRegex(workspaces.ResourceLimit, "owns the local slot"),
        ):
            workspaces.run_verification([sys.executable, "-c", "pass"], 10, state=self.state)
        self.assertEqual(list(self.state.glob("run-*")), [])

    def test_timeout_stops_the_process_and_reclaims_scratch(self):
        command = [sys.executable, "-c", "import time; time.sleep(15)"]
        with self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"):
            workspaces.run_verification(command, 1, state=self.state)
        self.assertEqual(list(self.state.glob("run-*")), [])

    def test_slow_cpu_observation_does_not_hide_a_timeout(self):
        marker = self.root / "exited"
        command = [sys.executable, "-c", (
            f"import time, pathlib; time.sleep(1.4); pathlib.Path({str(marker)!r}).touch()"
        )]
        with (
            patch.object(workspaces, "cpu_sample", side_effect=lambda *_args: time.sleep(2)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"),
        ):
            workspaces.run_verification(command, 1, state=self.state)
        self.assertFalse(marker.exists())

    def test_monitoring_has_a_deadline_even_when_the_command_exits_quickly(self):
        with (
            patch.object(workspaces, "cpu_sample", side_effect=lambda *_args: time.sleep(2)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"),
        ):
            workspaces.run_verification([sys.executable, "-c", "pass"], 1, state=self.state)

    def test_waiting_to_open_the_slot_is_covered_by_the_command_deadline(self):
        @contextmanager
        def slow_slot(_state):
            time.sleep(2)
            yield

        with (
            patch.object(workspaces, "verification_slot", slow_slot),
            patch.object(workspaces, "start_process") as launch,
            self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"),
        ):
            workspaces.run_verification([sys.executable, "-c", "pass"], 1, state=self.state)
        launch.assert_not_called()

    def test_termination_during_launch_reaps_the_already_created_child(self):
        start = workspaces.start_process
        children = []

        def interrupt_after_fork(*args):
            process = start(*args)
            children.append(process)
            os.kill(os.getpid(), signal.SIGTERM)
            return process

        with (
            patch.object(workspaces, "start_process", side_effect=interrupt_after_fork),
            self.assertRaisesRegex(workspaces.ResourceLimit, "interrupted by signal"),
        ):
            workspaces.run_verification([sys.executable, "-c", "import time; time.sleep(15)"], 5, state=self.state)
        self.assertEqual(len(children), 1)
        with self.assertRaises(ChildProcessError):
            os.waitpid(children[0].pid, os.WNOHANG)
        self.assertFalse((self.state / "active-token").exists())

    def test_deadline_stops_a_child_blocked_before_exec(self):
        with (
            patch.object(workspaces.os, "execve", side_effect=lambda *_args: time.sleep(10)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"),
        ):
            start = time.monotonic()
            workspaces.run_verification([sys.executable, "-c", "pass"], 1, state=self.state)
        self.assertLess(time.monotonic() - start, 8)
        self.assertFalse((self.state / "active-token").exists())
        self.assertFalse(list(self.state.glob("run-*")))

    def test_an_already_closed_owner_pipe_takes_priority_over_worker_exit(self):
        with (
            patch.object(workspaces.os, "waitpid") as collect_status,
            patch.object(workspaces, "readable", return_value=[10, 11]),
        ):
            result = workspaces.await_command(123, 10, 11, time.monotonic() + 5)
        self.assertIsNone(result)
        collect_status.assert_not_called()

    def test_worker_exit_notification_reports_result_without_polling(self):
        with (
            patch.object(workspaces.os, "waitpid", return_value=(123, 7 << 8)) as collect_status,
            patch.object(workspaces.os, "read", return_value=b"c"),
            patch.object(workspaces, "readable", return_value=[11]) as wait,
        ):
            result = workspaces.await_command(123, 10, 11, time.monotonic() + 5)
        self.assertEqual(result, 7)
        self.assertEqual(wait.call_args.args[0], [10, 11])
        collect_status.assert_called_once_with(123, os.WNOHANG)

    def test_failed_supervisor_wait_still_stops_its_running_worker(self):
        receipt = self.root / "wait-failure-worker.pid"
        worker_code = (
            f"import os, pathlib, time; pathlib.Path({str(receipt)!r}).write_text(str(os.getpid())); "
            "time.sleep(6)"
        )

        def fail_when_worker_started(*_args):
            deadline = time.monotonic() + 3
            while not receipt.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            raise OSError("synthetic supervisor wait error")

        with (
            patch.object(workspaces, "await_command", side_effect=fail_when_worker_started),
            self.assertRaisesRegex(workspaces.ResourceLimit, "without a command result"),
        ):
            workspaces.run_verification([sys.executable, "-c", worker_code], 8, state=self.state)
        pid = receipt.read_text()
        result = subprocess.run(["ps", "-o", "stat=", "-p", pid], check=False,
                                capture_output=True, text=True)
        self.assertTrue(not result.stdout.strip() or result.stdout.strip().startswith("Z"))
        self.assertFalse((self.state / "active-token").exists())

    def test_sigkill_of_guard_retries_and_stops_foreground_and_detached_workers(self):
        self.exercise_guard_force_kill(trigger="owner")

    def test_sigkill_of_guard_during_timeout_cleanup_leaves_reaper_running(self):
        self.exercise_guard_force_kill(trigger="timeout")

    def test_sigkill_of_worker_then_guard_still_cleans_detached_work(self):
        self.exercise_guard_force_kill(trigger="worker")

    def exercise_guard_force_kill(self, *, trigger):
        receipt = self.root / "worker.pids"
        scan_failed = self.root / "scan-failed"
        stopped_before_scan = self.root / "stopped-before-scan"
        worker_code = (
            "import os, pathlib, subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], "
            "start_new_session=True); "
            f"pathlib.Path({str(receipt)!r}).write_text(f'{{os.getpid()}} {{child.pid}}'); child.wait()"
        )
        task_timeout = 3 if trigger == "timeout" else 12
        guard_code = (
            "import pathlib, subprocess, sys\n"
            f"sys.path.insert(0, {str(MAINTENANCE)!r})\n"
            "import workspaces\n"
            "real_stop = workspaces.stop_nested_groups\n"
            f"scan_failed = pathlib.Path({str(scan_failed)!r})\n"
            f"stopped_before_scan = pathlib.Path({str(stopped_before_scan)!r})\n"
            f"worker_receipt = pathlib.Path({str(receipt)!r})\n"
            "def stop(leader, token, members, registered_groups):\n"
            "    if not scan_failed.exists():\n"
            "        worker_pid = worker_receipt.read_text().split()[0]\n"
            "        result = subprocess.run(['ps', '-o', 'stat=', '-p', worker_pid], text=True, "
            "capture_output=True, check=False).stdout.strip()\n"
            "        if not result or result.startswith('Z'):\n"
            "            stopped_before_scan.touch()\n"
            "        scan_failed.touch()\n"
            + ("        import time; time.sleep(1)\n" if trigger != "owner" else "")
            + "        raise subprocess.TimeoutExpired('ps', 5)\n"
            "    real_stop(leader, token, members, registered_groups)\n"
            "workspaces.stop_nested_groups = stop\n"
            f"workspaces.run_verification([sys.executable, '-c', {worker_code!r}], {task_timeout}, "
            f"state=workspaces.Path({str(self.state)!r}))\n"
        )
        pending = set()
        with subprocess.Popen([sys.executable, "-c", guard_code]) as guard:
            try:
                worker, detached = self.wait_for_pids(receipt, 2)
                pending.update((worker, detached))
                if trigger == "worker":
                    os.kill(worker, signal.SIGKILL)
                if trigger != "owner":
                    self.wait_for_file(scan_failed)
                guard.kill()
                guard.wait(timeout=3)
                self.wait_for_fixture_exit(pending)
                self.assertTrue(scan_failed.exists())
                self.assertTrue(stopped_before_scan.exists())
            finally:
                self.stop_fixture(guard, pending)

    def test_supervisor_honors_deadline_while_outer_guard_is_paused(self):
        started = self.root / "worker-started"
        overflow = self.root / "past-deadline"
        worker_code = (
            "import pathlib, time; "
            f"pathlib.Path({str(started)!r}).touch(); time.sleep(2); "
            f"pathlib.Path({str(overflow)!r}).touch()"
        )
        guard_code = (
            f"import sys; sys.path.insert(0, {str(MAINTENANCE)!r}); import workspaces; "
            f"workspaces.run_verification([sys.executable, '-c', {worker_code!r}], 1, "
            f"state=workspaces.Path({str(self.state)!r}))"
        )
        with subprocess.Popen([sys.executable, "-c", guard_code], stderr=subprocess.DEVNULL) as guard:
            try:
                deadline = time.monotonic() + 3
                while not started.exists() and time.monotonic() < deadline:
                    time.sleep(0.025)
                self.assertTrue(started.exists())
                os.kill(guard.pid, signal.SIGSTOP)
                time.sleep(2.2)
                self.assertFalse(overflow.exists())
                os.kill(guard.pid, signal.SIGCONT)
                guard.wait(timeout=4)
            finally:
                if guard.poll() is None:
                    guard.kill()

    def test_worker_cannot_start_before_its_group_record_is_ready(self):
        receipt = self.root / "unregistered-worker-ran"
        original = workspaces.save_verification_record

        def slow_worker_record(marker, token, groups, scratch=None):
            if groups:
                time.sleep(2)
            return original(marker, token, groups, scratch)

        command = [sys.executable, "-c", f"import pathlib; pathlib.Path({str(receipt)!r}).touch()"]
        with (
            patch.object(workspaces, "save_verification_record", side_effect=slow_worker_record),
            self.assertRaises(workspaces.ResourceLimit),
        ):
            workspaces.run_verification(command, 1, state=self.state)
        self.assertFalse(receipt.exists())
        self.assertFalse((self.state / "active-token").exists())

    def test_preflight_is_covered_by_the_command_deadline(self):
        with (
            patch.object(workspaces, "disk_baselines", side_effect=lambda *_args: time.sleep(2)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"),
        ):
            workspaces.run_verification([sys.executable, "-c", "pass"], 1, state=self.state)
        self.assertEqual(list(self.state.glob("run-*")), [])

    def test_removing_scratch_has_a_bounded_cleanup_deadline(self):
        with (
            patch.object(workspaces, "CLEANUP_SECONDS", 0.5),
            patch.object(workspaces.shutil, "rmtree", side_effect=lambda *_args: time.sleep(2)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "cleanup exceeded"),
        ):
            workspaces.run_verification([sys.executable, "-c", "pass"], 5, state=self.state)
        self.assertEqual(len(list(self.state.glob("run-*"))), 1)
        self.assertFalse((self.state / "active-token").exists())

    def test_post_exit_cleanup_retries_a_timed_out_scan(self):
        stop_result = [subprocess.TimeoutExpired("ps", 3), None]
        with (
            patch.object(workspaces, "stop_nested_groups", side_effect=stop_result) as stop,
            patch.object(workspaces, "job_members", return_value={}),
        ):
            workspaces.drain_detached_groups(123, "test", (), self.root / "token")
        self.assertEqual(stop.call_count, 2)

    def test_cleanup_does_not_confirm_an_untagged_original_group_member(self):
        with (
            patch.object(workspaces, "stop_nested_groups"),
            patch.object(workspaces, "job_members", return_value={75: (74, False)}) as members,
            self.assertRaisesRegex(workspaces.ResourceLimit, "could not be confirmed stopped"),
        ):
            workspaces.drain_detached_groups(123, "test", {74}, self.root / "token")
        members.assert_called_with(123, "test", {74})

    @unittest.skipUnless(sys.platform == "darwin", "uses a protected macOS binary")
    def test_protected_probe_stops_when_its_registered_supervisor_is_killed(self):
        receipt = self.root / "protected-probe.pid"
        pending = set()
        environment = {"PATH": "/usr/bin:/bin", MAINTENANCE_TOKEN_KEY: "a" * 32}
        command = ["/bin/sh", "-c", 'echo "$$" > "$1"; exec /bin/sleep 15', "probe", str(receipt)]
        with patch.dict(os.environ, {"BEAVERLOOP_SCRATCH": str(self.root)}):
            managed = managed_process_command(command, environment)
        with subprocess.Popen(managed, env=environment, start_new_session=True) as supervisor:
            try:
                pending.update(self.wait_for_pids(receipt, 1))
                self.assertTrue((self.root / MAINTENANCE_GROUP_DIR / str(supervisor.pid)).is_file())
                supervisor.kill()
                supervisor.wait(timeout=3)
                self.wait_for_fixture_exit(pending)
            finally:
                self.stop_fixture(supervisor, pending)

    @unittest.skipUnless(sys.platform == "darwin", "uses a protected macOS binary")
    def test_probe_supervisor_cleans_protected_child_after_command_is_killed(self):
        self.exercise_protected_probe_command(kill_command=True)

    @unittest.skipUnless(sys.platform == "darwin", "uses a protected macOS binary")
    def test_probe_supervisor_rejects_normal_exit_with_a_lingering_protected_child(self):
        self.exercise_protected_probe_command(kill_command=False)

    def exercise_protected_probe_command(self, *, kill_command):
        receipt = self.root / "command-and-child.pid"
        code = (
            "import os, pathlib, subprocess; "
            "child = subprocess.Popen(['/bin/sleep', '15']); "
            f"pathlib.Path({str(receipt)!r}).write_text(f'{{os.getpid()}} {{child.pid}}'); "
            + ("child.wait()" if kill_command else "")
        )
        environment = {"PATH": "/usr/bin:/bin", MAINTENANCE_TOKEN_KEY: "a" * 32}
        with patch.dict(os.environ, {"BEAVERLOOP_SCRATCH": str(self.root)}):
            command = managed_process_command([sys.executable, "-c", code], environment)
        pending = set()
        with subprocess.Popen(command, env=environment, start_new_session=True) as supervisor:
            try:
                launched, child_pid = self.wait_for_pids(receipt, 2)
                pending.add(child_pid)
                if kill_command:
                    os.kill(launched, signal.SIGKILL)
                expected = -signal.SIGKILL if kill_command else -signal.SIGALRM
                self.assertEqual(supervisor.wait(timeout=6), expected)
                self.wait_for_fixture_exit(pending)
            finally:
                self.stop_fixture(supervisor, pending)

    def test_cleanup_remembers_detached_groups_after_their_tagged_leader_exits(self):
        marker = self.root / "token"
        snapshots = [{78: (78, True)}] + [{79: (78, False)}] * 5
        with (
            patch.object(workspaces, "stop_nested_groups"),
            patch.object(workspaces, "job_members", side_effect=snapshots),
            self.assertRaisesRegex(workspaces.ResourceLimit, "could not be confirmed stopped"),
        ):
            workspaces.drain_detached_groups(123, "test", {74}, marker)
        self.assertEqual(json.loads(marker.read_text())["groups"], [74, 78])
        with (
            patch.object(workspaces, "process_table", return_value=({}, {79: (78, False)})),
            self.assertRaisesRegex(workspaces.ResourceLimit, "previous verification"),
        ):
            workspaces.verification_token(marker)

    def test_recovery_checks_registered_group_when_the_first_scan_cannot_see_a_tag(self):
        marker = self.root / "token"
        registration = self.root / MAINTENANCE_GROUP_DIR
        registration.mkdir()
        (registration / "78").touch()
        members = {79: (78, False)}
        with (
            patch.object(workspaces, "stop_nested_groups"),
            patch.object(workspaces, "job_members", return_value=members) as scan,
            self.assertRaisesRegex(workspaces.ResourceLimit, "could not be confirmed stopped"),
        ):
            workspaces.drain_detached_groups(123, "test", {74}, marker, self.root)
        self.assertEqual(scan.call_args_list[0].args, (123, "test", {74, 78}))
        self.assertEqual(json.loads(marker.read_text())["groups"], [74, 78])
        with (
            patch.object(workspaces, "process_table", return_value=({}, members)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "previous verification"),
        ):
            workspaces.verification_token(marker)

    def test_detached_probe_is_signalled_before_cleanup_record_can_block(self):
        receipt = self.root / "blocked-record-probe.pid"
        code = (
            "import os, pathlib, subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], "
            "start_new_session=True); "
            f"registry = pathlib.Path(os.environ['BEAVERLOOP_SCRATCH']) / {MAINTENANCE_GROUP_DIR!r}; "
            "registry.mkdir(exist_ok=True); (registry / str(child.pid)).touch(); "
            f"pathlib.Path({str(receipt)!r}).write_text(str(child.pid)); child.wait()"
        )
        save = workspaces.save_verification_record

        def slow_only_during_cleanup(marker, token, groups, scratch=None):
            if len(groups) > 1:
                time.sleep(2)
            return save(marker, token, groups, scratch)

        with (
            patch.object(workspaces, "CLEANUP_SECONDS", 0.5),
            patch.object(workspaces, "save_verification_record", side_effect=slow_only_during_cleanup),
            self.assertRaisesRegex(workspaces.ResourceLimit, "cleanup"),
        ):
            workspaces.run_verification([sys.executable, "-c", code], 2, state=self.state)
        pid = receipt.read_text()
        result = subprocess.run(["ps", "-o", "stat=", "-p", pid], check=False,
                                capture_output=True, text=True).stdout.strip()
        self.assertTrue(not result or result.startswith("Z"))
        self.assertTrue((self.state / "active-token").exists())

    def test_keeps_scratch_when_process_cleanup_cannot_be_confirmed(self):
        with (
            patch.object(workspaces, "drain_detached_groups", side_effect=RuntimeError("scan failed")),
            self.assertRaisesRegex(workspaces.ResourceLimit, "could not confirm cleanup"),
        ):
            workspaces.run_verification([sys.executable, "-c", "pass"], 5, state=self.state)
        self.assertEqual(len(list(self.state.glob("run-*"))), 1)
        self.assertTrue((self.state / "active-token").exists())

    def test_a_vanished_probe_group_does_not_skip_the_next_group(self):
        groups = {74, 78}
        snapshots = [{74: (74, True), 78: (78, True)}, {}]
        with (
            patch.object(workspaces, "job_members", side_effect=snapshots),
            patch.object(os, "killpg", side_effect=[PermissionError("group exited"), None]) as stop,
        ):
            workspaces.drain_detached_groups(123, "test", groups, self.root / "marker")
        self.assertEqual([call.args for call in stop.call_args_list], [(74, signal.SIGKILL), (78, signal.SIGKILL)])

    def test_registered_group_is_signalled_while_only_its_watchdog_is_tagged(self):
        members = {75: (74, True), 76: (74, False)}
        with (
            patch.object(workspaces.os, "killpg") as stop_group,
            patch.object(workspaces, "stop_tagged_processes") as stop_individuals,
        ):
            workspaces.stop_nested_groups(123, "test", members, {74})
        stop_group.assert_called_once_with(74, signal.SIGKILL)
        stop_individuals.assert_called_once_with(set(), "test")

    def test_checks_detached_pids_in_one_batch_and_rechecks_their_tokens(self):
        processes = {72: (74, True), 73: (74, True), 76: (74, True)}
        rows = [
            ("72", "1", "74", "unrelated reused PID"),
            ("73", "1", "74", f"sleep 15 {MAINTENANCE_TOKEN_KEY}=test"),
            ("76", "1", "74", f"sleep 15 {MAINTENANCE_TOKEN_KEY}=test"),
        ]
        with (
            patch.object(workspaces, "job_members", return_value=processes),
            patch.object(workspaces, "process_rows", return_value=rows) as scan,
            patch.object(workspaces.os, "kill") as terminate,
        ):
            workspaces.stop_nested_groups(123, "test", processes)
        scan.assert_called_once_with("-p", "72,73,76")
        self.assertEqual([call.args[0] for call in terminate.call_args_list], [73, 76])

    def test_timeout_also_stops_a_live_nested_process_group(self):
        pid_file = self.root / "child.pid"
        code = (
            "import pathlib, subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], "
            "start_new_session=True); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
            "child.wait()"
        )
        with self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"):
            workspaces.run_verification([sys.executable, "-c", code], 2, state=self.state)
        pid = pid_file.read_text()
        observed = subprocess.run(["ps", "-o", "stat=", "-p", pid], check=False,
                                  capture_output=True, text=True)
        self.assertTrue(not observed.stdout.strip() or observed.stdout.strip().startswith("Z"))
        self.assertEqual(list(self.state.glob("run-*")), [])

    @unittest.skipUnless(sys.platform == "darwin", "uses the macOS system sandbox executable")
    def test_timeout_stops_a_protected_child_in_the_original_group(self):
        pid_file = self.root / "protected.pid"
        command = ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default)", "/bin/sleep", "15"]
        code = (
            "import pathlib, subprocess; "
            f"child = subprocess.Popen({command!r}); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); child.wait()"
        )
        with self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"):
            workspaces.run_verification([sys.executable, "-c", code], 2, state=self.state)
        pid = pid_file.read_text()
        result = subprocess.run(["ps", "-o", "stat=", "-p", pid], check=False,
                                capture_output=True, text=True)
        self.assertTrue(not result.stdout.strip() or result.stdout.strip().startswith("Z"))

    @unittest.skipUnless(sys.platform == "darwin", "checks a live macOS sandbox after supervisor exit")
    def test_timeout_stops_an_actual_sandbox_command(self):
        code = (
            "from pathlib import Path; from self_improve.sandbox import run_probe; "
            f"run_probe(Path({str(self.root)!r}), ('/bin/sleep', '30'), '', 25)"
        )
        receipt = self.root / "sandbox-cleanup.jsonl"
        stop = workspaces.stop_nested_groups

        def observe(leader, token, members, registered_groups):
            if not receipt.exists():
                receipt.write_text("{}\n")
                raise subprocess.CalledProcessError(1, "ps")
            observed = [pid for pid, (group, tagged) in workspaces.job_members(leader, token).items()
                        if tagged and group != leader]
            scratch_paths = list(map(str, self.state.glob("run-*/self-improve-probe-*")))
            registered = [path.name for path in self.state.glob(f"run-*/{MAINTENANCE_GROUP_DIR}/*")]
            with receipt.open("a") as output:
                output.write(json.dumps({"pids": observed, "scratch": scratch_paths, "registered": registered}) + "\n")
            stop(leader, token, members, registered_groups)

        with (
            patch.object(workspaces, "stop_nested_groups", side_effect=observe),
            self.assertRaisesRegex(workspaces.ResourceLimit, "time limit"),
        ):
            workspaces.run_verification([sys.executable, "-c", code], 2, state=self.state)
        self.assert_sandbox_cleanup_receipt(receipt)

    def assert_sandbox_cleanup_receipt(self, receipt):
        scans = [json.loads(line) for line in receipt.read_text().splitlines()]
        self.assertGreaterEqual(len(scans), 2)
        observed = {pid for scan in scans for pid in scan.get("pids", [])}
        scratch_paths = {Path(path) for scan in scans for path in scan.get("scratch", [])}
        self.assertTrue(observed)
        self.assertTrue(scratch_paths)
        self.assertTrue(any(scan.get("registered") for scan in scans))
        self.assertFalse(any(path.exists() for path in scratch_paths))
        self.assertTrue(all(map(self.pid_stopped, observed)))

    def test_reparented_tagged_child_is_stopped_after_leader_exits(self):
        pid_file = self.root / "reparented.pid"
        code = (
            "import pathlib, subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], "
            "start_new_session=True); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))"
        )
        self.assertEqual(workspaces.run_verification(
            [sys.executable, "-c", code], 5, state=self.state,
        ), 0)
        observed = subprocess.run(["ps", "-o", "stat=", "-p", pid_file.read_text()], check=False,
                                  capture_output=True, text=True)
        self.assertTrue(not observed.stdout.strip() or observed.stdout.strip().startswith("Z"))

    def test_cannot_start_while_a_previous_tagged_process_is_alive(self):
        self.state.mkdir()
        token = "owned-previous-run"
        (self.state / "active-token").write_text(token)
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(15)"],
            env={**os.environ, MAINTENANCE_TOKEN_KEY: token},
            start_new_session=True,
        )
        try:
            with self.assertRaisesRegex(workspaces.ResourceLimit, "previous verification"):
                workspaces.run_verification([sys.executable, "-c", "pass"], 5, state=self.state)
        finally:
            process.kill()
            process.wait()

    def test_dependency_caches_are_scoped_to_the_run_directory(self):
        env = workspaces.job_environment(self.root, heavy=False, token="fixture")
        for name in ("PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache", "XDG_CACHE_HOME"):
            self.assertIn(self.root, Path(env[name]).parents)

    def test_exit_during_cpu_observation_window_returns_command_status(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("test", 3)] * 3 + [7]
        with patch.object(workspaces, "cpu_sample", side_effect=[
            (index * workspaces.INTERVAL, index) for index in range(4)
        ]) as observe:
            self.assertEqual(workspaces.monitor(process, [(self.root, 0)], "test"), 7)
        self.assertEqual(observe.call_count, 4)

    def test_exit_during_over_budget_sample_preserves_command_status(self):
        process = Mock(pid=123)
        process.poll.side_effect = [None] * 5 + [7]
        process.wait.side_effect = [subprocess.TimeoutExpired("test", 3)] * 4 + [7]
        with patch.object(workspaces, "cpu_sample", side_effect=[
            (index * workspaces.INTERVAL, 6.75 * index) for index in range(5)
        ]):
            self.assertEqual(workspaces.monitor(process, [(self.root, 0)], "test"), 7)

    def test_exit_during_second_failed_sample_preserves_command_status(self):
        process = Mock(pid=123)
        process.poll.side_effect = [None, None, 7]
        process.wait.side_effect = [subprocess.TimeoutExpired("test", 3), 7]
        with patch.object(workspaces, "cpu_sample", side_effect=subprocess.TimeoutExpired("ps", 5)):
            self.assertEqual(workspaces.monitor(process, [(self.root, 0)], "test"), 7)

    def test_a_failed_cpu_observation_restarts_the_window(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("test", 3)] * 7 + [0]
        with patch.object(workspaces, "cpu_sample", side_effect=[
            (0, 0), (3, 12), (6, 24),
            subprocess.TimeoutExpired("ps", 5),
            (12, 39), (15, 39.5), (18, 40), (21, 40.5),
        ]):
            self.assertEqual(workspaces.monitor(process, [(self.root, 0)], "test"), 0)

    def test_repeated_cpu_probe_failure_stops_a_live_job(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired("test", 3)
        with (
            patch.object(workspaces, "cpu_sample", side_effect=subprocess.TimeoutExpired("ps", 5)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "CPU sampling was unavailable"),
        ):
            workspaces.monitor(process, [(self.root, 0)], "test")

    def test_disk_and_persistent_cpu_limits(self):
        process = Mock(pid=123, returncode=None)
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired("test", 1)
        with (
            patch.object(workspaces, "cpu_sample", side_effect=[
                subprocess.TimeoutExpired("ps", 5),
                *((index * workspaces.INTERVAL, 6.75 * index) for index in range(5)),
            ]),
            self.assertRaisesRegex(workspaces.ResourceLimit, "CPU use"),
        ):
            workspaces.monitor(process, [(self.root, 0)], "test")
        with (
            patch.object(workspaces, "MAX_GROWTH", 1),
            patch.object(workspaces.shutil, "disk_usage", return_value=SimpleNamespace(free=1000)),
            self.assertRaisesRegex(workspaces.ResourceLimit, "disk space"),
        ):
            workspaces.check_disk(self.root, 2000)

    def test_reads_parent_before_child_that_may_exit_during_the_sample(self):
        process_tree = defaultdict(list, {1: [842], 842: [72]})
        entries = {72: (842, True), 842: (842, True)}
        expected = iter([(842, 5.25), (72, 0.0)])

        def read_cpu(pid):
            expected_pid, seconds = next(expected)
            self.assertEqual(pid, expected_pid)
            return seconds

        cpu_reader = "darwin_cpu_seconds" if sys.platform == "darwin" else "linux_cpu_seconds"
        with (
            patch.object(workspaces, "process_table", return_value=(process_tree, entries)),
            patch.object(workspaces, cpu_reader, side_effect=read_cpu),
        ):
            self.assertEqual(workspaces.cpu_sample(842, "test")[1], 5.25)

    def test_linux_cpu_usage_preserves_ticks_for_live_and_reaped_processes(self):
        stat = Mock()
        stat.read_text.return_value = "42 (command with ) and spaces) S " + "0 " * 10 + "100 75 300 200 0"
        with (
            patch.object(workspaces, "Path", return_value=stat),
            patch.object(workspaces.os, "sysconf", return_value=100),
        ):
            self.assertEqual(workspaces.linux_cpu_seconds(42), 6.75)

    def test_samples_cpu_spent_by_a_child_reaped_between_observations(self):
        burn = (
            "import time; deadline = time.process_time() + 1.2; "
            "exec('while time.process_time() < deadline: pass')"
        )
        parent = (
            "import subprocess, sys, time; sys.stdin.read(1); "
            f"subprocess.run([sys.executable, '-c', {burn!r}], check=True); "
            "print('reaped', flush=True); time.sleep(8)"
        )
        with subprocess.Popen(
            [sys.executable, "-c", parent], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, start_new_session=True,
        ) as process:
            try:
                before = workspaces.cpu_sample(process.pid, "")
                process.stdin.write("1")
                process.stdin.flush()
                self.assertEqual(process.stdout.readline().strip(), "reaped")
                after = workspaces.cpu_sample(process.pid, "")
                self.assertGreaterEqual(after[1] - before[1], 1.0)
            finally:
                process.kill()

    def test_tracks_candidate_volume_in_addition_to_scratch_volume(self):
        scratch, candidate = Mock(), Mock()
        scratch.stat.return_value.st_dev = 10
        candidate.stat.return_value.st_dev = 20
        free = {scratch: 100, candidate: 100}
        with (
            patch.object(workspaces.shutil, "disk_usage", side_effect=lambda p: SimpleNamespace(free=free[p])),
            patch.object(workspaces, "MAX_GROWTH", 10),
        ):
            baselines = workspaces.disk_baselines((scratch, candidate))
            free[candidate] -= 11
            with self.assertRaisesRegex(workspaces.ResourceLimit, "disk space"):
                workspaces.check_disks(baselines)

    def test_scratch_report_keeps_measured_paths_when_another_one_disappears(self):
        paths = [self.root / "alive", self.root / "gone"]
        measurement = subprocess.CompletedProcess(["du"], 1, stdout=f"32\t{paths[0]}\n")
        with (
            patch.object(workspaces, "scratch_paths", return_value=paths),
            patch.object(workspaces.subprocess, "run", return_value=measurement),
        ):
            report = workspaces.inspect_scratch()
        self.assertEqual(report["scratch_bytes_by_path"], [(32 * 1024, str(paths[0]))])
        self.assertFalse(report["scratch_measurement_complete"])

    def test_reads_git_registration_without_creating_worktrees(self):
        subprocess.run(["git", "init", "-b", "main", str(self.root)], check=True,
                       capture_output=True)
        report = workspaces.inventory(self.root)
        self.assertEqual(len(report["worktrees"]), 1)
        self.assertGreater(report["free_bytes"], 0)
        self.assertEqual(report["worktrees"][0]["branch"], "refs/heads/main")
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
