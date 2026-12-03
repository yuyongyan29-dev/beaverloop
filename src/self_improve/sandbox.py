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
from collections.abc import Iterator
from contextlib import contextmanager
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
MAINTENANCE_TOKEN_KEY = "BEAVERLOOP_VERIFY_TOKEN"
MAINTENANCE_GROUP_DIR = "process-groups"
_SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
_BWRAP = Path("/usr/bin/bwrap")
_LINUX_PYTHON = Path("/usr/bin/python3")
_MAC_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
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


@contextmanager
def _cleanup_probe_group(process: subprocess.Popen[bytes]) -> Iterator[None]:
    failure: BaseException | None = None
    try:
        yield
    except BaseException as error:
        failure = error
        raise
    finally:
        # A finished leader may still have descendants in its process group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError as cleanup:
            message = f"verification process group cleanup could not be confirmed: {cleanup}"
            if failure is None:
                raise SandboxError(message) from cleanup
            original = (
                "verification command timed out"
                if isinstance(failure, subprocess.TimeoutExpired)
                else str(failure)
            )
            raise SandboxError(f"{original}. {message}") from failure


def managed_process_environment() -> dict[str, str]:
    token = os.getenv(MAINTENANCE_TOKEN_KEY, "")
    if len(token) == 32 and all(char in "0123456789abcdef" for char in token):
        return {MAINTENANCE_TOKEN_KEY: token}
    return {}


def managed_process_command(command: list[str], environment: dict[str, str]) -> list[str]:
    if sys.platform != "darwin" or MAINTENANCE_TOKEN_KEY not in environment:
        return command
    # macOS hides environments of protected binaries such as sandbox-exec.
    # Keep an identifiable session leader outside the child sandbox.
    scratch = os.environ.get("BEAVERLOOP_SCRATCH")
    registration_dir = str(Path(scratch) / MAINTENANCE_GROUP_DIR) if scratch else ""
    supervisor = """
import os, pathlib, signal, subprocess, sys, time
if sys.argv[1]:
    registration_dir = pathlib.Path(sys.argv[1])
    registration_dir.mkdir(mode=0o700, exist_ok=True)
    (registration_dir / str(os.getpgrp())).touch()

owner_read, owner_write = os.pipe()
watcher = os.fork()
if watcher == 0:
    os.close(owner_write)
    if not os.read(owner_read, 1):
        os.killpg(os.getpgrp(), signal.SIGKILL)
    os._exit(0)
os.close(owner_read)
status = subprocess.call(sys.argv[2:])
# Retain the group identity while confirming protected children have
# exited. On failure, leaving the pipe closed triggers group-wide stop.
group = os.getpgrp()
deadline = time.monotonic() + 10
had_lingering_children = False
while time.monotonic() < deadline:
    output = subprocess.check_output(
        ["/bin/ps", "-U", str(os.getuid()), "-o", "pid=", "-o", "pgid=", "-o", "stat="],
        text=True, timeout=3, start_new_session=True,
    )
    members = [
        int(pid) for pid, pgid, state in (line.split() for line in output.splitlines())
        if int(pgid) == group and int(pid) not in (os.getpid(), watcher) and not state.startswith("Z")
    ]
    if not members:
        break
    had_lingering_children = True
    for pid in members:
        try:
            if os.getpgid(pid) == group:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    time.sleep(0.05)
else:
    raise TimeoutError("macOS verification group did not stop.")
os.write(owner_write, b"1")
os.close(owner_write)
os.waitpid(watcher, 0)

if status >= 0 and had_lingering_children:
    status = -signal.SIGALRM
if status < 0:
    received = -status
    if received != signal.SIGKILL:
        signal.signal(received, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {received})
    os.kill(os.getpid(), received)
    os._exit(128 + received)
sys.exit(status)
"""
    return [sys.executable, "-I", "-c", supervisor, registration_dir, *command]


def _execute(
    command: list[str], root: Path, scratch: Path, stdin: bytes, timeout: float
) -> ProbeResult:
    home = scratch / "home"
    home.mkdir()
    environment = {
        "HOME": str(home),
        "LC_ALL": "C",
        "PATH": _MAC_PATH if sys.platform == "darwin" else "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "TMPDIR": str(scratch),
        "TZ": "UTC",
        **managed_process_environment(),
    }
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile(dir=scratch) as input_file:
        input_file.write(stdin)
        input_file.seek(0)
        with (
            subprocess.Popen(
                managed_process_command(command, environment),
                cwd=root,
                env=environment,
                stdin=input_file,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            ) as process,
            _cleanup_probe_group(process),
        ):
            stdout, stderr = _collect_output(process, deadline)
            returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
            return _interpret_probe_result(returncode, stdout, stderr)


def _reject_ambiguous_linux_status(returncode: int) -> None:
    # Bubblewrap encodes a signal as 128 + its number, which a command can also return.
    if sys.platform == "linux" and 128 < returncode < 128 + signal.NSIG:
        raise SandboxError(f"ambiguous Bubblewrap exit status {returncode}")


def _interpret_probe_result(returncode: int, stdout: bytes, stderr: bytes) -> ProbeResult:
    if returncode == -signal.SIGALRM:
        raise SandboxError("verification command timed out")
    if returncode < 0:
        raise SandboxError(f"verification command ended by signal {-returncode}")
    diagnostic_prefix = b"bwrap:" if sys.platform == "linux" else b"sandbox-exec:"
    if returncode and stderr.startswith(diagnostic_prefix):
        raise SandboxError(stderr.splitlines()[0][:240].decode("utf-8", "replace"))
    _reject_ambiguous_linux_status(returncode)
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
    detected = shutil.which(name, path=_MAC_PATH)
    if detected is None:
        raise SandboxError(f"verification command is unavailable: {name}")
    return detected


def _macos_command(
    root: Path, scratch: Path, argv: tuple[str, ...], installed_python: bool
) -> list[str]:
    if not _SANDBOX_EXEC.is_file():
        raise SandboxError("macOS verification requires sandbox-exec.")
    profile = _MACOS_PROFILE
    parameters: list[str] = []
    if installed_python:
        parameters = _python_parameters()
        profile += _PYTHON_PROFILE
        executable = str(Path(sys.executable).resolve(strict=True))
    else:
        executable = _executable(root, argv[0])
    return [
        str(_SANDBOX_EXEC), "-D", f"ROOT={root}", "-D", f"SCRATCH={scratch}",
        *parameters, "-p", profile, executable, *argv[1:],
    ]


def _linux_command(root: Path, argv: tuple[str, ...]) -> list[str]:
    if not _BWRAP.is_file():
        raise SandboxError("Linux verification requires the distribution's /usr/bin/bwrap.")
    command = [
        str(_BWRAP),
        "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-net", "--unshare-uts",
        "--disable-userns", "--cap-drop", "ALL", "--die-with-parent", "--new-session",
    ]
    # Expose the distribution toolchain only. User installs, configuration, runtime sockets
    # and the controller's checkout do not belong to the verification filesystem.
    for directory in ("/bin", "/lib", "/lib64", "/usr/bin", "/usr/lib", "/usr/lib64", "/usr/share"):
        command.extend(("--ro-bind-try", directory, directory))
    command.extend((
        "--proc", "/proc", "--dev", "/dev",
        "--size", "67108864", "--tmpfs", "/tmp", "--dir", "/tmp/home",
        "--setenv", "HOME", "/tmp/home", "--setenv", "TMPDIR", "/tmp",
        "--ro-bind", str(root), "/workspace", "--remount-ro", "/", "--chdir", "/workspace",
        "--", *argv,
    ))
    return command


def require_trial_platform(command: str) -> None:
    if sys.platform not in {"darwin", "linux"}:
        raise SandboxError("Local trials require macOS or Linux. Use 'beaverloop inspect' here.")
    if command not in {"init", "start", "run", "watch", "refresh", "export", "publish-pr"}:
        return
    # The executable can exist while the caller is forbidden to open another sandbox.
    with tempfile.TemporaryDirectory(prefix="beaverloop-readiness-") as root:
        try:
            result = run_probe(Path(root), ("true",), "", 5)
            if result.returncode:
                raise SandboxError(f"readiness check exited {result.returncode}")
        except SandboxError as error:
            if sys.platform == "darwin":
                raise SandboxError(
                    f"Cannot start an isolated macOS trial: {error} "
                    "Run BeaverLoop from a regular terminal in the source project, where it can "
                    "open its verification sandbox. Use 'beaverloop inspect' for read-only diagnosis."
                ) from error
            raise SandboxError(
                f"Cannot start an isolated Linux trial: {error} "
                "Use a Linux environment where distribution Bubblewrap can run as your user, "
                "or use 'beaverloop inspect' for read-only diagnosis."
            ) from error


def _probe_command(
    snapshot: Path, scratch: Path, argv: tuple[str, ...], installed_python: bool
) -> list[str]:
    if sys.platform == "linux":
        if installed_python:
            argv = (str(_LINUX_PYTHON), *argv[1:])
        return _linux_command(snapshot, argv)
    return _macos_command(snapshot, scratch, argv, installed_python)


def _require_probe_platform(requires_loopback: bool) -> None:
    if sys.platform not in {"darwin", "linux"}:
        raise SandboxError("Isolated command verification requires macOS or Linux.")
    if requires_loopback and sys.platform != "linux":
        raise SandboxError("This check needs isolated loopback. Run it in a Linux BeaverLoop trial.")


def _probe_temp_parent() -> str | None:
    system_parent = "/private/tmp" if sys.platform == "darwin" else None
    if managed_process_environment():
        return os.environ.get("BEAVERLOOP_SCRATCH") or system_parent
    return system_parent


def run_probe(
    root: Path, argv: tuple[str, ...], stdin: str, timeout: float, *,
    installed_python: bool = False, requires_loopback: bool = False,
) -> ProbeResult:
    """Run a bounded command in a read-only snapshot and private temporary storage."""
    _require_probe_platform(requires_loopback)
    if not argv or not argv[0] or not math.isfinite(timeout) or timeout <= 0:
        raise SandboxError("a command and a positive finite timeout are required")
    try:
        input_bytes = stdin.encode("utf-8")
        if len(input_bytes) > OUTPUT_LIMIT:
            raise SandboxError("verification command input exceeded its limit")
        snapshot = root.resolve(strict=True)
        if snapshot == Path("/") or not snapshot.is_dir() or (snapshot / ".git").exists():
            raise SandboxError("verification requires an independent source snapshot")
        with tempfile.TemporaryDirectory(prefix="self-improve-probe-", dir=_probe_temp_parent()) as path:
            scratch = Path(path)
            command = _probe_command(snapshot, scratch, argv, installed_python)
            return _execute(command, snapshot, scratch, input_bytes, timeout)
    except subprocess.TimeoutExpired as error:
        raise SandboxError("verification command timed out") from error
    except (OSError, ValueError) as error:
        raise SandboxError(f"could not start or communicate with verification: {error}") from error
