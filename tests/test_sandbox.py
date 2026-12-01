import socket
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.sandbox import OUTPUT_LIMIT, ProbeResult, SandboxError, run_probe


@unittest.skipUnless(sys.platform == "darwin", "requires macOS Seatbelt")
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
            import sys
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
                except PermissionError:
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
                import socket, sys

                try:
                    socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=1)
                except PermissionError:
                    print("denied")
                """,
                str(listener.getsockname()[1]),
            )
        self.assertEqual((result.returncode, result.stdout), (0, "denied\n"))

    def test_timeout_and_output_overflow_are_reported_as_sandbox_errors(self) -> None:
        with self.assertRaisesRegex(SandboxError, "timed out"):
            self.probe("import time; time.sleep(60)", timeout=0.1)
        with self.assertRaisesRegex(SandboxError, "timed out"):
            self.probe(
                """
                import subprocess
                subprocess.Popen(["python3", "-c", "import time; time.sleep(60)"])
                """,
                timeout=0.5,
            )
        with self.assertRaisesRegex(SandboxError, "output limit"):
            self.probe(
                "import sys; sys.stderr.write('a' * int(sys.argv[1]))",
                str(OUTPUT_LIMIT + 1),
            )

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
        with self.assertRaisesRegex(SandboxError, "unavailable"):
            run_probe(self.snapshot, ("unknown-verification-command",), "", 2)
        (self.snapshot / ".git").touch()
        with self.assertRaisesRegex(SandboxError, "independent source snapshot"):
            run_probe(self.snapshot, ("python3", "-V"), "", 2)
