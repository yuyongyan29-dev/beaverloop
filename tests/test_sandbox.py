import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from self_improve.local_budget import LocalAdmissionError, LocalBudgetError, local_budget
from self_improve.sandbox import OUTPUT_LIMIT, ProbeResult, SandboxError, _wait_for_probe, run_probe


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
class ProbeSandboxTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.snapshot = Path(workspace) / "snapshot"
        self.snapshot.mkdir()
        (self.snapshot / "input.txt").write_text("frozen", encoding="utf-8")
        self.outside = Path(workspace) / "outside.txt"
        self.outside.write_text("private content", encoding="utf-8")

    def probe(self, source: str, *args: str, stdin: str = "", timeout: float = 5) -> ProbeResult:
        return run_probe(
            self.snapshot,
            ("python3", "-c", textwrap.dedent(source), *args),
            stdin,
            timeout,
        )

    def test_snapshot_and_temp_are_available_with_clean_environment(self) -> None:
        with patch.dict("os.environ", {"SAMPLE_AUTH_TOKEN": "synthetic-token"}):
            result = self.probe(
                """
                import os, subprocess, sys, tempfile
                from pathlib import Path

                assert "SAMPLE_AUTH_TOKEN" not in os.environ
                assert not list(Path.home().iterdir())
                assert Path("input.txt").read_text() == "frozen"
                path = Path(tempfile.gettempdir()) / "output.txt"
                path.write_text(sys.stdin.read())
                child = subprocess.run(
                    ["python3", "-c", "print('child')"],
                    check=True, capture_output=True, text=True
                )
                print(child.stdout.strip(), path.read_text())
                print("trace", file=sys.stderr)
                sys.exit(3)
                """,
                stdin="sample",
            )
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (3, "child sample\n", "trace\n"),
        )

    def test_source_and_neighbor_writes_are_denied_and_neighbor_cannot_be_read(self) -> None:
        result = self.probe(
            """
            import errno, sys
            from pathlib import Path

            outside = Path(sys.argv[1])
            operations = (
                outside.read_text,
                lambda: outside.write_text("unexpected"),
                lambda: Path("input.txt").write_text("unexpected"),
                lambda: Path("new.txt").write_text("unexpected"),
            )
            for operation in operations:
                try:
                    operation()
                except OSError as error:
                    if error.errno not in {errno.ENOENT, errno.EACCES, errno.EPERM, errno.EROFS}:
                        raise
                    print("denied")
                else:
                    sys.exit(1)
            """,
            str(self.outside),
        )
        self.assertEqual((result.returncode, result.stdout), (0, "denied\n" * 4))
        self.assertEqual(self.outside.read_text(), "private content")
        self.assertEqual((self.snapshot / "input.txt").read_text(), "frozen")
        self.assertFalse((self.snapshot / "new.txt").exists())

    def test_loopback_connection_is_denied(self) -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            result = self.probe(
                """
                import errno, socket, sys

                try:
                    socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=1)
                except OSError as error:
                    if error.errno not in {errno.EPERM, errno.EACCES, errno.ECONNREFUSED, errno.ENETUNREACH}:
                        raise
                    print("denied")
                """,
                str(listener.getsockname()[1]),
            )
            listener.settimeout(0.1)
            with self.assertRaises(TimeoutError):
                listener.accept()
        self.assertEqual((result.returncode, result.stdout), (0, "denied\n"))

    def test_declared_loopback_uses_the_sandbox_network_and_never_the_host_listener(self) -> None:
        command = ("python3", "-c", "raise AssertionError('unsupported verifier must not run')")
        if sys.platform == "darwin":
            with self.assertRaisesRegex(SandboxError, "needs isolated loopback.*Linux"):
                run_probe(self.snapshot, command, "", 5, requires_loopback=True)
            return

        with socket.socket() as host_listener:
            host_listener.bind(("127.0.0.1", 0))
            host_listener.listen()
            port = str(host_listener.getsockname()[1])
            source = textwrap.dedent("""
                import errno, http.client, socket, sys, threading
                from http.server import BaseHTTPRequestHandler, HTTPServer

                host_port = int(sys.argv[1])
                assert {name for _, name in socket.if_nameindex()} == {"lo"}
                try:
                    with socket.create_connection(("127.0.0.1", host_port), timeout=1):
                        raise AssertionError("host listener reached")
                except OSError as error:
                    assert error.errno == errno.ECONNREFUSED, error

                class Handler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b"isolated mock")
                    def log_message(self, *_):
                        pass

                with HTTPServer(("127.0.0.1", host_port), Handler) as local:
                    thread = threading.Thread(target=local.handle_request, daemon=True)
                    thread.start()
                    client = http.client.HTTPConnection("127.0.0.1", host_port, timeout=2)
                    try:
                        client.request("GET", "/probe")
                        result = client.getresponse()
                        assert result.status == 200 and result.read() == b"isolated mock"
                    finally:
                        client.close()
                    thread.join(2)
                    assert not thread.is_alive()
                print("PASS")
            """)
            result = run_probe(
                self.snapshot, ("python3", "-c", source, port), "", 5, requires_loopback=True
            )
            host_listener.settimeout(0.1)
            with self.assertRaises(TimeoutError):
                host_listener.accept()
        self.assertEqual(result, ProbeResult(0, "PASS\n", ""))

    def test_low_disk_is_reported_before_launching_a_probe(self) -> None:
        with (
            patch("self_improve.local_budget.Path.home", return_value=self.snapshot.parent),
            patch("self_improve.local_budget.shutil.disk_usage", return_value=SimpleNamespace(free=1)),
            patch("self_improve.sandbox.subprocess.Popen") as launch,
            self.assertRaisesRegex(LocalAdmissionError, "at least 5 GiB"),
        ):
            self.probe("print('unexpected')")
        launch.assert_not_called()

    def test_local_budget_refuses_overlap_and_watches_disk_growth(self) -> None:
        with (
            patch("self_improve.local_budget.Path.home", return_value=self.snapshot.parent),
            patch("self_improve.local_budget.shutil.disk_usage", return_value=SimpleNamespace(free=20 * 1024**3)),
        ):
            with local_budget(self.snapshot) as budget:
                with (
                    self.assertRaisesRegex(LocalAdmissionError, "Another BeaverLoop"),
                    local_budget(self.snapshot),
                ):
                    self.fail("second check acquired the same host slot")
                # Simulate crossing the growth budget without filling the real disk.
                with patch(
                    "self_improve.local_budget.shutil.disk_usage",
                    return_value=SimpleNamespace(free=budget.initial_free - 2 * 1024**3),
                ), self.assertRaisesRegex(LocalBudgetError, "stopped after free space"):
                    budget.check()
            with local_budget(self.snapshot):
                pass

    def test_last_probe_wait_cannot_turn_a_disk_abort_into_success(self) -> None:
        process = Mock()
        process.wait.return_value = 0
        budget = Mock()
        budget.check.side_effect = [None, LocalBudgetError("disk limit")]
        with self.assertRaisesRegex(LocalBudgetError, "disk limit"):
            _wait_for_probe(process, time.monotonic() + 5, budget)
        process.wait.assert_called_once()

    def test_termination_is_reported_by_the_active_budget_and_releases_the_slot(self) -> None:
        with patch("self_improve.local_budget.Path.home", return_value=self.snapshot.parent):
            with local_budget(self.snapshot) as budget:
                signal.raise_signal(signal.SIGTERM)
                with self.assertRaisesRegex(LocalBudgetError, "cancelled"):
                    budget.check()
            with local_budget(self.snapshot) as recovered:
                recovered.check()

    def test_timeout_and_output_overflow_are_reported_as_sandbox_errors(self) -> None:
        with self.assertRaisesRegex(SandboxError, "timed out"):
            self.probe("import time; time.sleep(60)", timeout=0.1)
        with self.assertRaisesRegex(SandboxError, "output limit"):
            self.probe(
                "import sys; sys.stderr.write('a' * int(sys.argv[1]))",
                str(OUTPUT_LIMIT + 1),
            )

    def test_signal_termination_is_inconclusive_and_regular_exits_remain_observable(self) -> None:
        with self.assertRaises(SandboxError):
            self.probe("import os, signal; os.kill(os.getpid(), signal.SIGTERM)")
        self.assertEqual(self.probe("raise SystemExit(3)").returncode, 3)
        self.assertEqual(self.probe("raise SystemExit(128)").returncode, 128)
        if sys.platform == "linux":
            # Bubblewrap reports SIGTERM and an explicit exit(143) with the same status.
            for code in (143, 128 + signal.NSIG - 1):
                with self.subTest(code=code), self.assertRaises(SandboxError):
                    self.probe(f"raise SystemExit({code})")
        else:
            self.assertEqual(self.probe("raise SystemExit(143)").returncode, 143)

    def test_descendants_are_gone_after_their_parent_exits(self) -> None:
        marker = "beaverloop-probe-" + uuid4().hex
        source = """
            import subprocess, sys
            child = subprocess.Popen(
                ["python3", "-c", "import time; print('ready', flush=True); time.sleep(60)", sys.argv[1]],
                stdout=subprocess.PIPE, text=True,
            )
            print(child.stdout.readline(), end="", flush=True)
        """
        if sys.platform == "linux":
            # Ending the PID namespace also closes the child's inherited stderr.
            result = self.probe(source, marker, timeout=2)
            self.assertEqual((result.returncode, result.stdout), (0, "ready\n"))
        else:
            with self.assertRaisesRegex(SandboxError, "timed out"):
                self.probe(source, marker, timeout=2)
        processes = subprocess.check_output(["ps", "-A", "-o", "args="])
        self.assertFalse(marker.encode() in processes, "a verification child is still running")

    def test_cleanup_permission_error_keeps_the_output_limit_failure(self) -> None:
        with (
            patch("self_improve.sandbox.os.killpg", side_effect=PermissionError("denied")),
            self.assertRaisesRegex(SandboxError, "output limit.*cleanup"),
        ):
            self.probe(
                "import sys; sys.stderr.write('a' * int(sys.argv[1]))",
                str(OUTPUT_LIMIT + 1),
            )

    def test_cleanup_permission_error_cannot_pass_a_successful_probe(self) -> None:
        with (
            patch("self_improve.sandbox.os.killpg", side_effect=PermissionError("denied")),
            self.assertRaisesRegex(SandboxError, "process group cleanup"),
        ):
            self.probe("print('OK')")

    def test_missing_command_or_mutable_repository_never_runs(self) -> None:
        with self.assertRaisesRegex(SandboxError, "unknown-verification-command"):
            run_probe(self.snapshot, ("unknown-verification-command",), "", 2)
        (self.snapshot / ".git").touch()
        with self.assertRaisesRegex(SandboxError, "independent source snapshot"):
            run_probe(self.snapshot, ("python3", "-V"), "", 2)
