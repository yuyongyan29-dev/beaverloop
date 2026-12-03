"""Run lightweight contributor checks before allocating work or local resources."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

MAX_TOPIC_BRANCHES = 3
TEST_TIMEOUT_SECONDS = 120
FOCUSED_TESTS = {"test_architecture.py", "test_maintenance_audit.py", "test_tool_installation.py"}


class LocalCheckError(Exception):
    """A contributor action was refused before consuming more resources."""


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, timeout=15
    )


def check_checkout(root: Path) -> list[str]:
    entries = git(root, "worktree", "list", "--porcelain", "-z").split("\0")
    if sum(entry.startswith("worktree ") for entry in entries) != 1:
        raise LocalCheckError("Use an ordinary checkout with no linked Git worktrees.")
    branches = git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    topics = [branch for branch in branches if branch != "main"]
    if len(topics) > MAX_TOPIC_BRANCHES:
        raise LocalCheckError("This checkout has more than three topic branches. Park an old topic first.")
    return topics


@contextmanager
def one_local_run(lock: Path) -> Iterator[None]:
    if os.name != "posix":
        raise LocalCheckError("Run managed local checks on macOS or Linux. Use hosted Checks for Windows.")
    import fcntl

    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise LocalCheckError("Another BeaverLoop local check is running. Wait for it to finish.") from error
        yield


def switch_topic(root: Path, name: str, topics: list[str]) -> None:
    if name == "main" or name.startswith("-"):
        raise LocalCheckError("Use a topic branch such as codex/repair-onboarding.")
    git(root, "check-ref-format", f"refs/heads/{name}")
    if git(root, "branch", "--show-current").strip() == name:
        return
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise LocalCheckError("Keep unfinished files on the current topic before switching branches.")
    if name in topics:
        git(root, "switch", name)
        return
    if len(topics) >= MAX_TOPIC_BRANCHES:
        raise LocalCheckError("Three topic branches already exist. Reuse or park one before opening another.")
    git(root, "switch", "--no-track", "-c", name, "refs/heads/main")


@contextmanager
def cancellation() -> Iterator[Callable[[], bool]]:
    cancelled = False

    def mark_cancelled(_signum, _frame):
        nonlocal cancelled
        cancelled = True

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.signal(sig, mark_cancelled) for sig in signals}
    try:
        yield lambda: cancelled
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def wait_for_test(
    process: subprocess.Popen[bytes], timeout: float, cancelled: Callable[[], bool]
) -> int:
    deadline = time.monotonic() + timeout
    while not cancelled():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LocalCheckError(f"Stopped local verification after {timeout:g} seconds.")
        try:
            return process.wait(timeout=min(remaining, 0.25))
        except subprocess.TimeoutExpired:
            continue
    raise LocalCheckError("Local verification cancelled.")


def run_focused_test(root: Path, suite: str, *, timeout: float = TEST_TIMEOUT_SECONDS) -> int:
    if suite not in FOCUSED_TESTS:
        allowed = ", ".join(sorted(FOCUSED_TESTS))
        raise LocalCheckError(f"Choose a local suite ({allowed}). Use hosted Checks for other suites.")
    if not (root / "tests" / suite).is_file():
        raise LocalCheckError(f"Missing local suite: {suite}")
    env = os.environ.copy()
    for opt_in in ("BEAVERLOOP_IOS_SMOKE", "BEAVERLOOP_UV_SMOKE"):
        env.pop(opt_in, None)
    with (
        cancellation() as cancelled,
        subprocess.Popen(
            ["nice", "-n", "10", sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", suite],
            cwd=root,
            env=env,
            start_new_session=True,
        ) as process,
    ):
        try:
            return wait_for_test(process, timeout, cancelled)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check", help="Validate the checkout before starting or resuming a change.")
    commands.add_parser("branch", help="Reuse a branch or create one within the local branch limit.").add_argument("name")
    commands.add_parser("test", help="Run one focused suite at low priority.").add_argument("suite")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    lock = Path.home() / ".local/state/beaverloop-maintenance/local-check.lock"
    try:
        if args.action == "check":
            print(f"Local checkout ready ({len(check_checkout(root))} topic branches).")
            return 0
        with one_local_run(lock):
            topics = check_checkout(root)
            if args.action == "branch":
                switch_topic(root, args.name, topics)
                return 0
            return run_focused_test(root, args.suite)
    except (LocalCheckError, OSError, subprocess.SubprocessError) as error:
        print(f"Local check: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
