"""Admission and disk checks for local proposal and verification processes."""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from types import FrameType
from typing import BinaryIO

_GIB = 1024**3
_MIN_FREE = 5 * _GIB
_MAX_FREE_DROP = 2 * _GIB
LOW_PRIORITY = ("/usr/bin/nice", "-n", "10")
RESOURCE_PAUSE_PREFIX = "Local resource limit: "


class LocalAdmissionError(RuntimeError):
    """Local capacity is unavailable before the requested work starts."""


class LocalBudgetError(RuntimeError):
    pass


@dataclass(frozen=True)
class LocalBudget:
    scratch: Path
    initial_free: int
    cancelled: Callable[[], bool]
    max_free_drop: int = _MAX_FREE_DROP

    def check(self, upcoming_bytes: int = 0) -> None:
        if self.cancelled():
            raise LocalBudgetError("Local work was cancelled.")
        free = shutil.disk_usage(self.scratch).free - upcoming_bytes
        if free < _MIN_FREE:
            raise LocalBudgetError("Local work requires at least 5 GiB free on the temporary volume.")
        drop = self.initial_free - free
        if drop >= self.max_free_drop:
            raise LocalBudgetError(
                f"Local work stopped after free space fell by {drop / _GIB:.2f} GiB "
                f"(limit: {self.max_free_drop / _GIB:g} GiB)."
            )


@contextmanager
def _termination_notice() -> Iterator[Callable[[], bool]]:
    cancelled = False

    def record(_signal: int, _frame: FrameType | None) -> None:
        nonlocal cancelled
        cancelled = True

    if threading.current_thread() is not threading.main_thread():
        yield lambda: False
        return
    previous = signal.signal(signal.SIGTERM, record)
    try:
        yield lambda: cancelled
    finally:
        signal.signal(signal.SIGTERM, previous)


def storage_budget(
    scratch: Path, cancelled: Callable[[], bool] = lambda: False, *, max_free_drop: int = _MAX_FREE_DROP
) -> LocalBudget:
    initial_free = shutil.disk_usage(scratch).free
    if initial_free < _MIN_FREE:
        raise LocalAdmissionError("Local work requires at least 5 GiB free on the temporary volume.")
    return LocalBudget(scratch, initial_free, cancelled, max_free_drop)


def budgeted_run(
    command: list[str],
    budget: LocalBudget,
    *,
    timeout: float,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_data: bytes | None = None,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | int | None = subprocess.PIPE,
    stderr: BinaryIO | int | None = subprocess.PIPE,
) -> subprocess.CompletedProcess[bytes]:
    budget.check()
    deadline = monotonic() + timeout
    with subprocess.Popen(
        [*LOW_PRIORITY, *command], cwd=cwd, env=env,
        stdin=subprocess.PIPE if input_data is not None else stdin,
        stdout=stdout, stderr=stderr, start_new_session=True,
    ) as process:
        try:
            while True:
                budget.check()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    output, errors = process.communicate(input_data, timeout=min(remaining, 1))
                except subprocess.TimeoutExpired:
                    input_data = None
                    continue
                budget.check()
                return subprocess.CompletedProcess(command, process.returncode, output, errors)
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@contextmanager
def local_budget(scratch: Path, *, max_free_drop: int = _MAX_FREE_DROP) -> Iterator[LocalBudget]:
    import fcntl

    lock = Path.home() / ".local/state/beaverloop/local-execution.lock"
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise LocalBudgetError("The local execution lock is not private.")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise LocalAdmissionError("Another BeaverLoop proposal or verification is using this computer.") from error
        with _termination_notice() as cancelled:
            yield storage_budget(scratch, cancelled, max_free_drop=max_free_drop)
