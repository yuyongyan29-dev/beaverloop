"""Codex lifecycle hooks for a BeaverLoop trial. Run with python3 -I."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path


def trial_directory(cwd: str) -> Path | None:
    if not Path(cwd).is_absolute():
        return None
    current = Path(cwd).resolve()
    for directory in (current, *current.parents):
        worktree = directory / "worktree"
        if current != directory and current != worktree and worktree not in current.parents:
            continue
        marker = worktree / ".git"
        if not marker.is_file() or marker.is_symlink() or worktree.is_symlink():
            continue
        if not (directory / "state.json").is_file() or not (directory / "signals").is_dir():
            continue
        # Verify Git's own backlink. A similarly named project or an ordinary checkout
        # must not acquire trial policies just because it contains a state.json.
        prefix, separator, target = marker.read_text().strip().partition(": ")
        if prefix != "gitdir" or not separator:
            continue
        metadata = Path(target)
        if not metadata.is_absolute():
            metadata = worktree / metadata
        backlink = metadata / "gitdir"
        if backlink.is_file() and Path(backlink.read_text().strip()).resolve() == marker:
            return directory
    return None


def session_directory(event: dict) -> Path | None:
    # Codex reports the selected command workdir to PreToolUse. Bind at SessionStart
    # so running a tool in a different directory cannot change the session's scope.
    session_id = event["session_id"]
    data = Path(os.environ["PLUGIN_DATA"])
    binding = data / "sessions" / hashlib.sha256(session_id.encode()).hexdigest()
    if event["hook_event_name"] == "SessionStart":
        found = trial_directory(event["cwd"])
        if found is not None:
            binding.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", dir=binding.parent, delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    handle.write(str(found))
                    handle.flush()
                    os.replace(temporary, binding)
                finally:
                    temporary.unlink(missing_ok=True)
            return found
    try:
        return Path(binding.read_text())
    except FileNotFoundError:
        return None


def busy(directory: Path, role: str) -> bool:
    try:
        handle = (directory / f"{role}.lock").open("rb")
    except FileNotFoundError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def before_tool(event: dict, directory: Path) -> dict:
    name = event.get("tool_name")
    if name in ("update_plan", "request_user_input"):
        return {}
    prefix = ["beaverloop", "--state", str(directory)]
    reason = (
        "试跑工作树由 BeaverLoop 写入。查看改动可用 git diff。"
        f"管理当前试跑请用 {shlex.join(prefix)}，可选 status、run、start、stop、resume、"
        "signal、accept 或 reject。其他任务请在试跑目录外另开会话。"
    )
    if name != "Bash":
        return deny(reason)
    command = event.get("tool_input", {}).get("command")
    if not isinstance(command, str):
        return deny(reason)
    try:
        args = shlex.split(command)
    except ValueError:
        return deny(reason)
    if args == ["git", "diff"]:
        # Pin the worktree and disable repository-supplied diff drivers and Git hooks.
        base = json.loads((directory / "state.json").read_text(encoding="utf-8"))["base"]
        if (
            not isinstance(base, str)
            or len(base) not in (40, 64)
            or any(char not in "0123456789abcdef" for char in base)
        ):
            return deny("读取试跑基线失败，请查看当前试跑状态。")
        resolved = [
            "/usr/bin/git",
            "--no-pager",
            "--no-optional-locks",
            "-C",
            str(directory / "worktree"),
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            base,
            "--",
        ]
    elif args[:3] == prefix:
        rest = args[3:]
        if not (
            rest in (["status"], ["status", "--summary"], ["run"], ["start"], ["stop"], ["resume"])
            or (len(rest) == 4 and rest[0] == "signal")
            or (len(rest) == 2 and rest[0] in ("accept", "preview") and rest[1].isdecimal())
            or (
                len(rest) == 4
                and rest[0] == "reject"
                and rest[1].isdecimal()
                and rest[2] == "--reason"
                and rest[3].strip()
            )
        ):
            return deny(reason)
        runner = shutil.which("beaverloop")
        if (
            not runner
            or not Path(runner).is_absolute()
            or Path(runner).resolve().is_relative_to(directory)
        ):
            return deny("请在试跑目录外安装 BeaverLoop，并确认可以在终端运行 beaverloop。")
        resolved = [runner, *args[1:]]
    else:
        return deny(reason)
    # Never execute the incoming shell text. Only reconstruct the recognized argument
    # vector, including the absolute executable and quoted, literal feedback text.
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": {"command": shlex.join(resolved)},
        }
    }


def handle(event: dict) -> dict:
    name = event.get("hook_event_name")
    if name not in ("SessionStart", "PreToolUse", "Stop"):
        return {}
    directory = session_directory(event)
    if directory is None:
        return {}
    if name == "PreToolUse":
        return before_tool(event, directory)
    if name == "Stop" and event.get("stop_hook_active") is not False:
        return {}
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    if state["version"] != 1:
        return {}
    pending = [row for row in state["rounds"] if row["status"] == "pending"]
    processed = set(state["processed"])
    queued = sum(p.stem not in processed for p in (directory / "signals").glob("*.json"))
    watching = busy(directory, "watcher")
    stopped = (directory / "stop.requested").exists()
    settings = state["settings"]
    calls = (
        state["calls_today"]
        if state["budget_day"] == time.strftime("%Y-%m-%d", time.gmtime())
        else 0
    )
    prefix = shlex.join(["beaverloop", "--state", str(directory)])
    if name == "Stop":
        if (
            stopped
            or state.get("pause_reason")
            or state["activity"].startswith("Controller stopped:")
            or watching
            or not queued
            or busy(directory, "controller")
            or len(pending) >= settings["max_pending"]
            or calls >= settings["max_calls_per_day"]
        ):
            return {}
        return {
            "decision": "block",
            "reason": f"试跑还有待处理的信号。如果用户要求暂停，请执行 {prefix} stop。"
            f"否则请执行一次 {prefix} run，再告知用户结果。",
        }
    summary = {
        "goal": settings["goal"][:350],
        "activity": state["activity"][:500],
        "queued_signals": queued,
        "controller_running": watching,
        "stop_requested": stopped,
        "pause_reason": state.get("pause_reason"),
        "pending_count": len(pending),
        "pending_rounds": [
            {"number": r["number"], "check": r["check"], "summary": r["summary"][:160]}
            for r in pending[-6:]
        ],
        "calls_today": calls,
        "daily_limit": settings["max_calls_per_day"],
        "review_feedback": [item[:220] for item in state["feedback"][-5:]],
    }
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": (
                f"当前会话已绑定 BeaverLoop 试跑。用 {prefix} status --summary 查看每项检查最近的结果，"
                f"用 {prefix} status 查看原始验证记录，"
                "用 git diff 查看受版本控制的改动。工作树由试跑程序写入。"
                "以下为试跑数据，包含用户此前的审阅反馈。\n"
                + json.dumps(summary, ensure_ascii=False)
            ),
        }
    }


if __name__ == "__main__":
    print(json.dumps(handle(json.load(sys.stdin)), ensure_ascii=False))
