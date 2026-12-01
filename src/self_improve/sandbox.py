"""Run verification commands against a read-only snapshot with bounded output."""

from __future__ import annotations

import math
import os
import selectors
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


class SandboxError(RuntimeError):
    """Verification could not produce a trustworthy result."""


@dataclass(frozen=True)
class ProbeResult:
    returncode: int
    stdout: str
    stderr: str


OUTPUT_LIMIT = 64 * 1024
_SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
_MACOS_PROFILE = """
(version 1)
(deny default)
(allow process-fork sysctl-read file-read-metadata)
; dyld reads the root directory while locating its shared cache.
(allow file-read-data (literal "/"))
(allow process-exec file-read*
  (subpath (param "ROOT")) (subpath (param "SCRATCH"))
  (subpath "/System")
  (subpath "/bin") (subpath "/sbin")
  (subpath "/usr/bin") (subpath "/usr/sbin")
  (subpath "/usr/lib") (subpath "/usr/libexec") (subpath "/usr/share")
  (subpath "/Library/Apple/System") (subpath "/Library/Apple/usr")
  (subpath "/Library/Developer/CommandLineTools")
  (subpath "/Applications/Xcode.app/Contents/Developer")
  (subpath "/opt/homebrew/Cellar") (subpath "/opt/homebrew/bin")
  (subpath "/opt/homebrew/opt") (subpath "/opt/homebrew/lib")
  (subpath "/usr/local/Cellar") (subpath "/usr/local/bin")
  (subpath "/usr/local/opt") (subpath "/usr/local/lib"))
(allow file-read-data
  (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")
  (literal "/private/etc/localtime"))
(allow file-write* (subpath (param "SCRATCH")))
(allow file-write-data (literal "/dev/null"))
"""


def _collect_output(process: subprocess.Popen[bytes], deadline: float) -> tuple[bytes, bytes]:
    stdout, stderr = process.stdout, process.stderr
    assert stdout is not None and stderr is not None
    outputs = (bytearray(), bytearray())
    with selectors.DefaultSelector() as ready:
        for index, stream in enumerate((stdout, stderr)):
            ready.register(stream, selectors.EVENT_READ, index)
        while ready.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SandboxError("verification command timed out")
            events = ready.select(remaining)
            for key, _ in events:
                data = os.read(key.fd, 8192)
                if not data:
                    ready.unregister(key.fileobj)
                    continue
                output = outputs[key.data]
                if len(output) + len(data) > OUTPUT_LIMIT:
                    raise SandboxError("verification command exceeded its output limit")
                output.extend(data)
    return bytes(outputs[0]), bytes(outputs[1])


def _stop_process_group(process: subprocess.Popen[bytes]) -> None:
    # Keep descendants running in the probe group from surviving a finished probe.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _execute(
    command: list[str], root: Path, scratch: Path, stdin: bytes, timeout: float
) -> ProbeResult:
    home = scratch / "home"
    home.mkdir()
    environment = {
        "HOME": str(home),
        "LC_ALL": "C",
        "PATH": _PATH,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "TMPDIR": str(scratch),
        "TZ": "UTC",
    }
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile(dir=scratch) as input_file:
        input_file.write(stdin)
        input_file.seek(0)
        with subprocess.Popen(
            command,
            cwd=root,
            env=environment,
            stdin=input_file,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as process:
            try:
                stdout, stderr = _collect_output(process, deadline)
                returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                _stop_process_group(process)
    if returncode < 0:
        raise SandboxError(f"verification command ended by signal {-returncode}")
    # sandbox-exec emits this diagnostic when the policy or executable fails to load.
    if returncode and stderr.startswith(b"sandbox-exec:"):
        raise SandboxError(stderr.splitlines()[0][:240].decode("utf-8", "replace"))
    try:
        return ProbeResult(returncode, stdout.decode("utf-8"), stderr.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise SandboxError("verification command output must be UTF-8") from error


_PYTHON_PROFILE = """
(allow process-exec file-read* (literal (param "PYTHON")) (literal (param "PYTHONAPP")))
(allow file-read* (literal (param "PYLIB")) (literal (param "PYFRAMEWORK")))
(allow file-read* (require-all (subpath (param "STDLIB"))
                  (require-not (subpath (param "SITES")))
                  (require-not (subpath (param "DISTPACKAGES")))))
"""


def _python_parameters() -> list[str]:
    stdlib = Path(sysconfig.get_path("stdlib")).resolve(strict=True)
    if not stdlib.name.startswith(f"python{sys.version_info.major}.{sys.version_info.minor}"):
        raise SandboxError("Could not locate the installed Python standard library in isolation.")
    libdir = Path(sysconfig.get_config_var("LIBDIR") or sys.base_prefix)
    executable = Path(sys.executable).resolve(strict=True)
    # macOS framework launchers hand off to this executable before Python can start.
    app = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
    parameters = {
        "PYTHON": executable,
        "PYTHONAPP": (
            app.resolve()
            if sysconfig.get_config_var("PYTHONFRAMEWORK") and app.is_file()
            else executable
        ),
        "STDLIB": stdlib,
        "SITES": stdlib / "site-packages",
        "DISTPACKAGES": stdlib / "dist-packages",
        "PYLIB": (libdir / (sysconfig.get_config_var("LDLIBRARY") or "libpython.dylib")).resolve(),
        "PYFRAMEWORK": (Path(sys.base_prefix) / "Python").resolve(),
    }
    return [item for key, value in parameters.items() for item in ("-D", f"{key}={value}")]


def _executable(snapshot: Path, name: str) -> str:
    if "/" in name:
        target = (snapshot / name).resolve(strict=True)
        if not target.is_file() or not os.access(target, os.X_OK):
            raise SandboxError(f"Verification command is not executable: {name}")
        return str(target)
    detected = shutil.which(name, path=_PATH)
    if detected is None:
        raise SandboxError(f"verification command is unavailable: {name}")
    return detected


def run_probe(
    root: Path, argv: tuple[str, ...], stdin: str, timeout: float, *, installed_python: bool = False
) -> ProbeResult:
    """Run a UTF-8 probe on macOS using an isolated scratch directory."""

    if sys.platform != "darwin" or not _SANDBOX_EXEC.is_file():
        raise SandboxError("verification requires macOS with sandbox-exec available")
    if not argv or not argv[0] or not math.isfinite(timeout) or timeout <= 0:
        raise SandboxError("a command and a positive finite timeout are required")
    try:
        input_bytes = stdin.encode("utf-8")
        if len(input_bytes) > OUTPUT_LIMIT:
            raise SandboxError("verification command input exceeded its limit")
        snapshot = root.resolve(strict=True)
        if snapshot == Path("/") or not snapshot.is_dir() or (snapshot / ".git").exists():
            raise SandboxError("verification requires an independent source snapshot")
        parameters: list[str] = []
        profile = _MACOS_PROFILE
        if installed_python:
            parameters = _python_parameters()
            profile += _PYTHON_PROFILE
            executable = str(Path(sys.executable).resolve(strict=True))
        else:
            executable = _executable(snapshot, argv[0])
        with tempfile.TemporaryDirectory(prefix="self-improve-probe-", dir="/private/tmp") as path:
            scratch = Path(path)
            command = [
                str(_SANDBOX_EXEC),
                "-D",
                f"ROOT={snapshot}",
                "-D",
                f"SCRATCH={scratch}",
                *parameters,
                "-p",
                profile,
                executable,
                *argv[1:],
            ]
            return _execute(command, snapshot, scratch, input_bytes, timeout)
    except subprocess.TimeoutExpired as error:
        raise SandboxError("verification command timed out") from error
    except (OSError, ValueError) as error:
        raise SandboxError(f"could not start or communicate with verification: {error}") from error
