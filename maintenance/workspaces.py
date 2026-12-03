"""Inspect BeaverLoop maintenance workspaces and bound an explicitly started verification."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import defaultdict, deque
from contextlib import ExitStack, contextmanager
from functools import cache
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3
MIN_FREE = 50 * GIB
MAX_GROWTH = 12 * GIB
MAX_SECONDS = 30 * 60
CPU_PERCENT = 220
INTERVAL = 3
CPU_INTERVALS = 4
CLEANUP_SECONDS = 20


class ResourceLimit(RuntimeError):
    pass


def account_home():
    if sys.platform not in {"darwin", "linux"}:
        return Path.home()
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


STATE = account_home() / ".local" / "state" / "beaverloop-maintenance" / "verification"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True, timeout=8)


def inventory(repo):
    entries = git(repo, "worktree", "list", "--porcelain", "-z").strip("\0")
    branches = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    return {
        "free_bytes": shutil.disk_usage(repo).free,
        "branches": branches.splitlines(),
        "worktrees": [
            dict(field.split(" ", 1) if " " in field else (field, True)
                 for field in record.split("\0"))
            for record in entries.split("\0\0") if record
        ],
    }


def scratch_paths():
    roots = {Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()}
    for root in roots:
        for item in root.iterdir():
            if item.name.startswith(("beaverloop-", "self-improve-")) and not item.is_symlink():
                yield item
    if STATE.is_dir():
        yield from (item for item in STATE.glob("run-*") if not item.is_symlink())


def inspect_scratch():
    directories = sorted(scratch_paths())
    if not directories:
        return {"scratch_bytes_by_path": [], "scratch_measurement_complete": True}
    try:
        measured = subprocess.run(["du", "-sk", *map(str, directories)], text=True,
                                  capture_output=True, timeout=30, check=False)
    except subprocess.TimeoutExpired as error:
        raise ResourceLimit("Scratch measurement exceeded 30 seconds. Try again when the workspace is idle.") from error
    sizes = (line.split("\t", 1) for line in measured.stdout.splitlines())
    return {
        "scratch_bytes_by_path": sorted(((int(kib) * 1024, path) for kib, path in sizes), reverse=True),
        "scratch_measurement_complete": measured.returncode == 0,
    }


@contextmanager
def verification_slot(state):
    if sys.platform not in {"darwin", "linux"}:
        raise ResourceLimit("Local managed verification requires macOS or Linux.")
    import fcntl

    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "verification.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ResourceLimit("Another BeaverLoop verification already owns the local slot.") from error
        yield


def check_disk(path, initial_free):
    free = shutil.disk_usage(path).free
    if free < MIN_FREE or initial_free - free > MAX_GROWTH:
        raise ResourceLimit("Verification stopped because available disk space crossed its budget.")


def disk_baselines(paths):
    volumes = {}
    for path in paths:
        volumes.setdefault(path.stat().st_dev, (path, shutil.disk_usage(path).free))
    return volumes.values()


def check_disks(baselines):
    for path, initial_free in baselines:
        check_disk(path, initial_free)


def job_environment(scratch, heavy, token):
    from self_improve.sandbox import MAINTENANCE_TOKEN_KEY

    env = {**os.environ, **dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(scratch))}
    env[MAINTENANCE_TOKEN_KEY] = token
    env.update(BEAVERLOOP_SCRATCH=str(scratch), MAKEFLAGS="-j2", CMAKE_BUILD_PARALLEL_LEVEL="2",
               CARGO_BUILD_JOBS="2", OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2",
               PYTHONPYCACHEPREFIX=str(scratch / "pycache"), MYPY_CACHE_DIR=str(scratch / "mypy"),
               RUFF_CACHE_DIR=str(scratch / "ruff"), XDG_CACHE_HOME=str(scratch / "cache"),
               UV_CACHE_DIR=str(scratch / "uv"), PIP_CACHE_DIR=str(scratch / "pip"),
               npm_config_cache=str(scratch / "npm"))
    if not heavy:
        env.update(CUDA_VISIBLE_DEVICES="", HIP_VISIBLE_DEVICES="", ROCR_VISIBLE_DEVICES="")
    return env


def has_token(command, token):
    from self_improve.sandbox import MAINTENANCE_TOKEN_KEY

    return f"{MAINTENANCE_TOKEN_KEY}={token}" in command.split()


def process_rows(*selection):
    # ps shows inherited environment fields; the raw output is never logged.
    rows = subprocess.check_output(
        ["ps", "eww", *selection, "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat=", "-o", "command="],
        text=True, errors="replace", env={**os.environ, "LC_ALL": "C"}, timeout=5,
    )
    for line in rows.splitlines():
        fields = line.split(None, 4)
        if (
            len(fields) == 5
            and all(value.isdecimal() for value in fields[:3])
            and not fields[3].startswith("Z")
        ):
            yield fields[0], fields[1], fields[2], fields[4]


def process_table(token):
    children = defaultdict(list)
    processes = {}
    for pid, parent, group, command in process_rows("-U", str(os.getuid())):
        processes[int(pid)] = int(group), has_token(command, token)
        children[int(parent)].append(int(pid))
    return children, processes


def parent_first(members, children):
    internal_children = {child for parent in members for child in children[parent]}
    ordered = list(members - internal_children)
    for pid in ordered:
        ordered.extend(child for child in children[pid] if child in members)
    return ordered


def job_members(leader, token, retained_groups=()):
    children, processes = process_table(token)
    pending = [leader]
    observed_groups = {leader, *retained_groups}
    members = {pid for pid, (group, tagged) in processes.items() if group in observed_groups or tagged}
    while pending:
        pid = pending.pop()
        pending.extend(children[pid])
        members.add(pid)
    return {pid: processes[pid] for pid in parent_first(members & processes.keys(), children)}


class DarwinRusageV1(ctypes.Structure):
    # Layout of rusage_info_v1 in Apple's sys/resource.h.
    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        ("user_time", ctypes.c_uint64),
        ("system_time", ctypes.c_uint64),
        ("unused_process_counters", ctypes.c_uint64 * 8),
        ("child_user_time", ctypes.c_uint64),
        ("child_system_time", ctypes.c_uint64),
        ("unused_child_counters", ctypes.c_uint64 * 4),
    ]


@cache
def darwin_pid_rusage():
    library = ctypes.CDLL("/usr/lib/libproc.dylib")
    function = library.proc_pid_rusage
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(DarwinRusageV1)]
    function.restype = ctypes.c_int
    timebase = ctypes.c_uint32 * 2
    ratio = timebase()
    mach_timebase_info = library.mach_timebase_info
    mach_timebase_info.argtypes = [ctypes.POINTER(timebase)]
    mach_timebase_info.restype = ctypes.c_int
    if mach_timebase_info(ctypes.byref(ratio)) != 0 or not ratio[1]:
        raise ResourceLimit("Cannot read the macOS CPU clock timebase.")
    return function, ratio[0] / ratio[1] / 1e9


def darwin_cpu_seconds(pid):
    usage = DarwinRusageV1()
    query, ticks_to_seconds = darwin_pid_rusage()
    if query(pid, 1, ctypes.byref(usage)) != 0:
        return 0.0
    ticks = usage.user_time + usage.system_time + usage.child_user_time + usage.child_system_time
    return ticks * ticks_to_seconds


def linux_cpu_seconds(pid):
    try:
        stat = Path("/proc", str(pid), "stat").read_text(errors="replace")
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return 0.0
    # Fields 14–17 are process and reaped-child user/system CPU ticks.
    fields = stat.rsplit(")", 1)[1].split()
    return sum(int(value) for value in fields[11:15]) / os.sysconf("SC_CLK_TCK")


def cpu_sample(leader, token):
    read_cpu = darwin_cpu_seconds if sys.platform == "darwin" else linux_cpu_seconds
    # A parent can account for a newly reaped child. Read the parent before its
    # child, and contribute zero for a process that has disappeared.
    usage = sum(read_cpu(pid) for pid in job_members(leader, token))
    return time.monotonic(), usage


def cpu_percent(previous, current):
    before, used_before = previous
    after, used_after = current
    elapsed = after - before
    if elapsed <= 0:
        return 0.0
    return 100 * max(0, used_after - used_before) / elapsed


def stop_tagged_processes(pids, token):
    if not pids:
        return
    try:
        rows = list(process_rows("-p", ",".join(map(str, sorted(pids)))))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return
    for pid, _, _, command in rows:
        if int(pid) in pids and has_token(command, token):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def signal_group(group):
    try:
        os.killpg(group, signal.SIGKILL)
    except ProcessLookupError:
        return False
    return True


def owned_nested_groups(leader, members, registered_groups):
    return {
        group for pid, (group, tagged) in members.items()
        if tagged and group != leader and (pid == group or group in registered_groups)
    }


def stop_nested_groups(leader, token, members, registered_groups=()):
    groups = owned_nested_groups(leader, members, registered_groups)
    for group in sorted(groups):
        try:
            signal_group(group)
        except PermissionError:
            # A process group can become a zombie between observation and signal.
            # The final liveness check still verifies all discovered groups.
            pass
    detached = {pid for pid, (group, tagged) in members.items() if tagged and group not in groups and group != leader}
    stop_tagged_processes(detached, token)


def tagged_processes(token):
    return any(has_token(row[-1], token) for row in process_rows("-U", str(os.getuid())))


def registered_process_groups(scratch):
    from self_improve.sandbox import MAINTENANCE_GROUP_DIR

    if not scratch:
        return set()
    directory = Path(scratch) / MAINTENANCE_GROUP_DIR
    if not directory.is_dir():
        return set()
    return {int(entry.name) for entry in directory.iterdir() if entry.name.isdecimal()}


def save_verification_record(marker, token, groups, scratch=None):
    pending = marker.with_suffix(".pending")
    pending.write_text(json.dumps({"token": token, "groups": sorted(groups), "scratch": str(scratch) if scratch else None}))
    pending.replace(marker)


def stop_discovered_groups(leader, token, retained, marker, scratch):
    registered = registered_process_groups(scratch)
    members = job_members(leader, token, retained | registered)
    discovered = {group for group, tagged in members.values() if tagged and group != leader}
    newly_seen = (discovered | registered) - retained
    retained.update(newly_seen)
    stop_nested_groups(leader, token, members, registered)
    if newly_seen:
        save_verification_record(marker, token, retained, scratch)


def owned_members_remain(leader, token, retained):
    members = job_members(leader, token, retained)
    return any(group != leader and (group in retained or tagged) for group, tagged in members.values())


def drain_detached_groups(leader, token, groups, marker, scratch=None):
    retained = set(groups)
    for _ in range(3):
        try:
            stop_discovered_groups(leader, token, retained, marker, scratch)
            if not owned_members_remain(leader, token, retained):
                return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.05)
    raise ResourceLimit("Verification descendants could not be confirmed stopped.")


@contextmanager
def stop_on_signal():
    def interrupted(signum, _frame):
        raise ResourceLimit(f"Verification interrupted by signal {signum}.")

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextmanager
def defer_termination():
    received = None

    def remember(signum, _frame):
        nonlocal received
        received = signum

    previous = {sig: signal.signal(sig, remember) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if received is not None:
            raise ResourceLimit(f"Verification interrupted by signal {received}.")


@contextmanager
def wall_time_limit(timeout, message="Verification exceeded its time limit."):
    def timed_out(_signum, _frame):
        raise ResourceLimit(message)

    previous = signal.signal(signal.SIGALRM, timed_out)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def check_cpu(samples, process, token):
    current = cpu_sample(process.pid, token)
    if not samples or current[0] - samples[-1][0] >= INTERVAL / 2:
        samples.append(current)
    if (
        len(samples) == samples.maxlen
        and cpu_percent(samples[0], samples[-1]) > CPU_PERCENT
        and process.poll() is None
    ):
        raise ResourceLimit("Verification stopped because CPU use stayed above its budget.")


def monitor(process, baselines, token):
    samples = deque(maxlen=CPU_INTERVALS + 1)
    missed = 0
    while process.poll() is None:
        check_disks(baselines)
        try:
            check_cpu(samples, process, token)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            samples.clear()
            missed += 1
            if missed >= 2 and process.poll() is None:
                raise ResourceLimit("Verification stopped because CPU sampling was unavailable.") from error
        else:
            missed = 0
        try:
            return process.wait(timeout=INTERVAL)
        except subprocess.TimeoutExpired:
            continue
    return process.returncode


def time_remaining(deadline, message):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ResourceLimit(message)
    return remaining


def readable(descriptors, timeout):
    with selectors.DefaultSelector() as selector:
        for fd in descriptors:
            selector.register(fd, selectors.EVENT_READ)
        return [key.fd for key, _ in selector.select(timeout)]


class VerificationProcess:
    def __init__(self, pid, owner_fd, cleanup_fd, result_fd):
        self.pid = pid
        self.owner_fd = owner_fd
        self.cleanup_fd = cleanup_fd
        self.result_fd = result_fd
        self.returncode = None
        os.set_blocking(result_fd, False)

    def poll(self):
        if self.returncode is None:
            try:
                result = os.read(self.result_fd, 2)
            except BlockingIOError:
                return None
            if not result:
                raise ResourceLimit("Verification supervisor exited without a command result.")
            self.returncode = int.from_bytes(result, "big", signed=True)
        return self.returncode

    def wait(self, timeout):
        if self.returncode is None and not readable([self.result_fd], timeout):
            raise subprocess.TimeoutExpired("verification process", timeout)
        return self.poll()


def exec_verification(command, environment):
    try:
        launcher = "/usr/bin/nice"
        os.execve(launcher, [launcher, "-n", "10", *command], environment)
    except OSError as error:
        os.write(2, f"Cannot launch verification: {error}\n".encode(errors="replace"))
    finally:
        os._exit(126)


def propagate_exit(status):
    if status < 0:
        received = -status
        if received != signal.SIGKILL:
            signal.signal(received, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {received})
        os.kill(os.getpid(), received)
        os._exit(128 + received)
    os._exit(status)


def signal_worker(worker, running):
    try:
        signalled = signal_group(worker)
    except PermissionError:
        signalled = False
    if running and not signalled:
        # A child blocked before setpgid has no separate group yet.
        try:
            os.kill(worker, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def finish_worker(worker, status, token, cleanup_fd, marker, scratch):
    with wall_time_limit(CLEANUP_SECONDS, "Verification process cleanup timed out."):
        running = status is None and os.waitpid(worker, os.WNOHANG)[0] == 0
        signal_worker(worker, running)
        drain_detached_groups(os.getpid(), token, {worker}, marker, scratch)
        if running:
            os.waitpid(worker, 0)
        try:
            os.write(cleanup_fd, b"1")
        except BrokenPipeError:
            pass


@contextmanager
def worker_exit_pipe():
    reader, writer = os.pipe()
    os.set_blocking(writer, False)
    previous_fd = signal.set_wakeup_fd(writer)
    previous_handler = signal.signal(signal.SIGCHLD, lambda *_args: None)
    try:
        yield reader, writer
    finally:
        signal.signal(signal.SIGCHLD, previous_handler)
        signal.set_wakeup_fd(previous_fd)
        os.close(reader)
        os.close(writer)


def await_command(worker, owner_fd, exit_fd, deadline):
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        ready = readable([owner_fd, exit_fd], remaining)
        if not ready or owner_fd in ready:
            return None
        os.read(exit_fd, 4096)
        completed, raw_status = os.waitpid(worker, os.WNOHANG)
        if completed:
            return os.waitstatus_to_exitcode(raw_status)


def watch_owner(owner_fd, cleanup_fd, result_fd, deadline, command, environment, token, marker):
    os.setsid()
    with worker_exit_pipe() as (exit_read, exit_write):
        launch_read, launch_write = os.pipe()
        worker = os.fork()
        if worker == 0:
            os.close(launch_write)
            signal.set_wakeup_fd(-1)
            os.close(exit_read)
            os.close(exit_write)
            os.close(owner_fd)
            os.close(cleanup_fd)
            os.close(result_fd)
            os.setpgid(0, 0)
            if os.read(launch_read, 1) != b"1":
                os._exit(125)
            os.close(launch_read)
            exec_verification(command, environment)
        os.close(launch_read)
        status = None
        scratch = environment["BEAVERLOOP_SCRATCH"]
        try:
            message = "Verification exceeded its time limit."
            with wall_time_limit(time_remaining(deadline, message), message):
                save_verification_record(marker, token, {worker}, scratch)
                os.write(launch_write, b"1")
            status = await_command(worker, owner_fd, exit_read, deadline)
            if status is not None:
                try:
                    os.write(result_fd, status.to_bytes(2, "big", signed=True))
                except BrokenPipeError:
                    pass
        finally:
            os.close(launch_write)
            # The supervisor owns teardown even after the command, caller,
            # or a wait operation fails.
            finish_worker(worker, status, token, cleanup_fd, marker, scratch)
    propagate_exit(0 if status is None else status)


def start_process(command, environment, deadline, token, marker):
    # Keep the child session tied to a pipe whose owner is the running guard.
    owner_read, owner_write = os.pipe()
    opened = [owner_read, owner_write]
    try:
        cleanup_read, cleanup_write = os.pipe()
        opened.extend((cleanup_read, cleanup_write))
        result_read, result_write = os.pipe()
        opened.extend((result_read, result_write))
        pid = os.fork()
    except OSError:
        for fd in opened:
            os.close(fd)
        raise
    if pid != 0:
        os.close(owner_read)
        os.close(cleanup_write)
        os.close(result_write)
        return VerificationProcess(pid, owner_write, cleanup_read, result_read)
    os.close(owner_write)
    os.close(cleanup_read)
    os.close(result_read)
    try:
        watch_owner(owner_read, cleanup_write, result_write, deadline, command, environment,
                    token, marker)
    except (OSError, ResourceLimit, subprocess.SubprocessError) as error:
        os.write(2, f"Verification supervisor: {error}\n".encode(errors="replace"))
    finally:
        os._exit(126)


def finish_process(process, marker):
    os.close(process.owner_fd)
    try:
        confirmed = os.read(process.cleanup_fd, 1) == b"1"
        os.waitpid(process.pid, 0)
        if not confirmed:
            raise ResourceLimit("Verification supervisor could not confirm cleanup.")
        marker.unlink(missing_ok=True)
    finally:
        os.close(process.cleanup_fd)
        os.close(process.result_fd)


def finish_verification(process, marker, scratch):
    deadline = time.monotonic() + CLEANUP_SECONDS
    message = "Verification cleanup exceeded its time limit."
    if process is not None:
        with wall_time_limit(time_remaining(deadline, message), message):
            finish_process(process, marker)
    if scratch is not None:
        with wall_time_limit(time_remaining(deadline, message), message):
            shutil.rmtree(scratch)


def verification_token(marker, scratch=None):
    if marker.is_file():
        previous = marker.read_text().strip()
        if previous.startswith("{"):
            try:
                record = json.loads(previous)
                groups = set(record["groups"]) | registered_process_groups(record.get("scratch"))
                previous_token = record["token"]
            except (ValueError, TypeError, KeyError) as error:
                raise ResourceLimit("Previous verification record is unreadable.") from error
            _, processes = process_table(previous_token)
            active = any(group in groups or tagged for group, tagged in processes.values())
        else:
            active = previous and tagged_processes(previous)
        if active:
            raise ResourceLimit("A previous verification still has active processes.")
    token = uuid4().hex
    save_verification_record(marker, token, (), scratch)
    return token


def run_verification(command, timeout, *, heavy=False, state=STATE):
    message = "Verification exceeded its time limit."
    deadline = time.monotonic() + timeout
    with stop_on_signal(), ExitStack() as slot:
        scratch = process = token = None
        marker = state / "active-token"
        try:
            with wall_time_limit(time_remaining(deadline, message), message):
                slot.enter_context(verification_slot(state))
                scratch = Path(tempfile.mkdtemp(prefix="run-", dir=state))
                baselines = disk_baselines((scratch, Path.cwd()))
                check_disks(baselines)
                token = verification_token(marker, scratch)
                environment = job_environment(scratch, heavy, token)
            time_remaining(deadline, message)
            with defer_termination():
                process = start_process(command, environment, deadline, token, marker)
            with wall_time_limit(time_remaining(deadline, message), message):
                status = monitor(process, baselines, token)
                check_disks(baselines)
                return status
        finally:
            with defer_termination():
                finish_verification(process, marker, scratch)


def print_audit_report(include_scratch):
    report = inventory(ROOT)
    if include_scratch:
        report.update(inspect_scratch())
    print(json.dumps(report, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="operation")
    audit = commands.add_parser("audit")
    audit.add_argument("--scratch", action="store_true", help="Measure matching temp directories.")
    run = commands.add_parser("run")
    run.add_argument("--timeout", type=int, default=MAX_SECONDS)
    run.add_argument("--heavy", help="Reason for this foreground GPU or other heavy in-process verification.")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "src"))
    from self_improve.sandbox import SandboxError

    try:
        if args.operation == "audit":
            return print_audit_report(args.scratch)
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command or not 1 <= args.timeout <= MAX_SECONDS:
            parser.error(f"pass a command and a timeout between 1 and {MAX_SECONDS} seconds")
        if args.heavy:
            print(f"Heavy verification: {args.heavy}", file=sys.stderr)
        status = run_verification(command, args.timeout, heavy=bool(args.heavy))
        return status if status >= 0 else 128 - status
    except (ResourceLimit, SandboxError, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
