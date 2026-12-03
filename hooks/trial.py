"""Codex lifecycle hooks for a BeaverLoop trial. Run with python3 -I."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple


class SessionController(NamedTuple):
    runner: str
    directory: Path
    state: dict
    readiness: dict | None

    def read_readiness(self) -> dict:
        if self.readiness is not None:
            return self.readiness
        return _controller_trial_info(self.directory, self.runner)


def _standalone_trial_marker(directory: Path, metadata: Path) -> bool:
    registration = metadata / "beaverloop-state.json"
    try:
        info = registration.lstat()
        return (
            not (metadata / "commondir").exists()
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
            and json.loads(registration.read_text()) == str(directory)
        )
    except (OSError, ValueError):
        return False


def _linked_trial_marker(worktree: Path, marker: Path) -> bool:
    prefix, separator, target = marker.read_text().strip().partition(": ")
    if prefix != "gitdir" or not separator:
        return False
    metadata = worktree / target
    backlink = metadata / "gitdir"
    return backlink.is_file() and Path(backlink.read_text().strip()).resolve() == marker


def _trial_checkout(directory: Path, worktree: Path) -> bool:
    marker = worktree / ".git"
    if marker.is_symlink() or worktree.is_symlink():
        return False
    if not (directory / "state.json").is_file() or not (directory / "signals").is_dir():
        return False
    if marker.is_dir():
        return _standalone_trial_marker(directory, marker)
    # Git's backlink distinguishes an older registered checkout from an ordinary directory.
    return marker.is_file() and _linked_trial_marker(worktree, marker)


def trial_directory(cwd: str) -> Path | None:
    if not Path(cwd).is_absolute():
        return None
    current = Path(cwd).resolve()
    for directory in (current, *current.parents):
        worktree = directory / "worktree"
        if current != directory and current != worktree and worktree not in current.parents:
            continue
        if _trial_checkout(directory, worktree):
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


def _recorded_launcher_paths() -> list[str]:
    data = os.environ.get("XDG_DATA_HOME")
    directories = [
        *os.get_exec_path(),
        os.environ.get("UV_TOOL_BIN_DIR", ""),
        os.environ.get("XDG_BIN_HOME", ""),
        str(Path(data) / ".." / "bin") if data else "",
        str(Path.home() / ".local" / "bin"),
    ]
    return [str(Path(entry) / "beaverloop") for entry in directories if Path(entry).is_absolute()]


def controller_launcher(directory: Path, installation: str | None) -> str | None:
    # The session environment supplies executable paths. State only supplies an identity.
    search = ["beaverloop"] if installation is None else _recorded_launcher_paths()
    for launcher in search:
        command = shutil.which(launcher)
        if not command or not Path(command).is_absolute():
            continue
        path = Path(command).resolve()
        if path.is_relative_to(directory):
            continue
        if installation is None or hashlib.sha256(os.fsencode(path)).hexdigest() == installation:
            return str(path)
    return None


def resume_from_project(directory: Path) -> str:
    state = shlex.join(["--state", str(directory)])
    return (
        "当前会话找不到与试跑匹配的 BeaverLoop。"
        f"请在原项目用准备继续使用的 BeaverLoop 运行 {state} start，待处理信号会保留。"
    )


def stored_trial(directory: Path) -> dict | None:
    try:
        state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return state if isinstance(state, dict) and state.get("version") == 1 else None


def is_commit_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) in (40, 64)
        and all(char in "0123456789abcdef" for char in value)
    )


def _diff_command(directory: Path) -> list[str] | None:
    state = stored_trial(directory)
    base = state.get("base") if state else None
    if not is_commit_id(base):
        return None
    # Pin this worktree and disable repository-supplied diff drivers and hooks.
    return [
        "/usr/bin/git", "--no-pager", "--no-optional-locks", "-C", str(directory / "worktree"),
        "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
        "diff", "--no-ext-diff", "--no-textconv", base, "--",
    ]


def _round_command(rest: list[str]) -> bool:
    if len(rest) < 2 or not rest[1].isdecimal():
        return False
    command, _, *options = rest
    if not options:
        return command in ("accept", "preview", "review")
    if command == "preview":
        return options in (["--language", "en"], ["--language", "zh-CN"])
    return (
        command in ("accept", "reject") and len(options) == 2
        and options[0] == "--reason" and bool(options[1].strip())
    )


def _command_scope(rest: list[str]) -> str | None:
    if _round_command(rest):
        return "review"
    if rest in (["status"], ["status", "--summary"], ["run"], ["start"], ["stop"], ["resume"]) or (
        len(rest) == 4 and rest[0] == "signal"
    ):
        return "bound"
    return None


def _handoff_directory(directory: Path, repo: object, link: object) -> Path | None:
    if not isinstance(repo, str) or not isinstance(link, str):
        return None
    target = Path(link)
    if not target.is_absolute() or target.is_relative_to(directory) or target.is_relative_to(Path(repo)):
        return None
    try:
        return target if trial_directory(str(target / "worktree")) == target else None
    except (OSError, RuntimeError):
        return None


def _linked_session_trial(directory: Path, state: dict) -> tuple[Path, dict] | None:
    target = _handoff_directory(directory, state.get("repo"), state.get("successor"))
    notice = state.get("revision_notice")
    if target is None or not isinstance(notice, dict):
        return None
    selected = stored_trial(target)
    if selected is None or not is_commit_id(notice.get("sha")):
        return None
    expected = str(directory), state.get("repo"), notice["sha"]
    actual = selected.get("predecessor"), selected.get("repo"), selected.get("base")
    return (target, selected) if actual == expected else None


def _active_session_trial(directory: Path, state: dict) -> tuple[Path, dict] | None:
    seen: set[Path] = set()
    while state.get("successor"):
        if directory in seen:
            return None
        seen.add(directory)
        successor = _linked_session_trial(directory, state)
        if successor is None:
            return None
        directory, state = successor
    return directory, state


def _session_controller(directory: Path, state: dict) -> SessionController | None:
    link = _active_session_trial(directory, state)
    if link is None:
        return None
    active, selected = link
    installation = selected.get("controller_installation")
    if active != directory and not installation:
        return None
    runner = controller_launcher(directory, installation)
    if runner is None:
        return None
    readiness = None
    if active != directory:
        if Path(runner).is_relative_to(active):
            return None
        readiness = _controller_trial_info(directory, runner)
        if readiness.get("active_state") != str(active):
            return None
    return SessionController(runner, active, selected, readiness)


def _active_diff_command(directory: Path, worktree: Path) -> list[str] | None:
    state = stored_trial(directory)
    if state is None or worktree.name != "worktree":
        return None
    controller = _session_controller(directory, state)
    if controller is None or worktree.parent == directory or worktree.parent != controller.directory:
        return None
    return _diff_command(worktree.parent)


def _controller_command(args: list[str], directory: Path, reason: str) -> list[str] | dict:
    rest = args[3:]
    scope = _command_scope(rest)
    if scope is None:
        return deny(reason)
    state = stored_trial(directory)
    if state is None:
        return deny("无法读取当前试跑状态。请在原项目打开该试跑。")
    controller = _session_controller(directory, state)
    if controller is None:
        return deny(resume_from_project(directory))
    target = Path(args[2])
    if target == directory or (scope == "review" and target == controller.directory):
        return [controller.runner, "--state", str(target), *rest]
    return deny(reason)


def before_tool(event: dict, directory: Path) -> dict:
    name = event.get("tool_name")
    if name in ("update_plan", "request_user_input"):
        return {}
    prefix = ["beaverloop", "--state", str(directory)]
    reason = (
        "试跑工作树由 BeaverLoop 写入。用 review <轮次> 查看该轮改动和验证结果。"
        f"管理当前试跑请用 {shlex.join(prefix)}，可选 status、run、start、stop、resume、"
        "signal、review、preview、accept 或 reject。其他任务请在试跑目录外另开会话。"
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
        resolved = _diff_command(directory)
        if resolved is None:
            return deny("读取试跑基线失败，请查看当前试跑状态。")
    elif len(args) == 4 and args[:2] == ["git", "-C"] and args[-1] == "diff":
        resolved = _active_diff_command(directory, Path(args[2]))
        if resolved is None:
            return deny(reason)
    elif len(args) >= 4 and args[:2] == prefix[:2]:
        resolved = _controller_command(args, directory, reason)
        if isinstance(resolved, dict):
            return resolved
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


def _controller_trial_info(directory: Path, runner: str) -> dict:
    # Only the recorded controller can confirm the revision and linked trial.
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    env["PYTHONNOUSERSITE"] = "1"
    try:
        result = subprocess.run(
            [runner, "--state", str(directory), "status", "--hook-readiness"],
            cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            # Leave time for the sandbox probe's five-second deadline and for the hook to reply.
            stderr=subprocess.DEVNULL, timeout=6, check=True, text=True,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _turn_work(directory: Path, state: dict, readiness: dict, legacy_ready: bool, pending: int) -> str:
    if readiness.get("active_state") != str(directory):
        return ""
    if readiness.get("ready_signals", legacy_ready) is True:
        return "试跑还有待处理的信号。"
    if not state.get("controller_installation"):
        return ""
    revision = readiness.get("ready_revision")
    if not pending and state.get("follow_head") and is_commit_id(revision):
        return f"项目已提交新版本 {revision[:12]}，可以在新试跑中复验。"
    if readiness.get("ready_pytest_runtime") is True:
        return "已安装的 pytest 验证器变更，可以复验原试跑。"
    return ""


def finish_turn(bound: Path, controller: SessionController) -> dict:
    runner, directory, state, _ = controller
    settings = state["settings"]
    rounds, queued, calls = _trial_progress(directory, state)
    pending = len(rounds)
    waiting = (
        (directory / "stop.requested").exists(),
        state.get("pause_reason"),
        state["activity"].startswith("Controller stopped:"),
    )
    if any(waiting) or busy(directory, "watcher") or busy(directory, "controller"):
        return {}
    legacy_ready = bool(
        queued and not state.get("inspection_only")
        and pending < settings["max_pending"] and calls < settings["max_calls_per_day"]
    )
    reason = _turn_work(directory, state, controller.read_readiness(), legacy_ready, pending)
    if not reason:
        return {}
    prefix = shlex.join(["beaverloop", "--state", str(bound)])
    terminal_run = shlex.join([runner, "--state", str(bound), "run"])
    return {
        "decision": "block",
        "reason": f"{reason}如果用户要求暂停，请执行 {prefix} stop。"
        f"否则请执行一次 {prefix} run，再告知用户结果。"
        "若宿主沙箱拒绝启动验收，请停止在本会话重试，并告知用户在原项目的普通终端接续同一试跑："
        f"\n{terminal_run}",
    }


def control_hint(directory: Path, available: bool, archived: bool) -> str:
    command = shlex.join(["beaverloop", "--state", str(directory)])
    controls = (
        f"用 {command} status --summary 查看检查结果。"
        if available else resume_from_project(directory)
    )
    if archived:
        return (
            controls + "当前工作树已经归档。git diff 查看历史改动。"
            "先用状态摘要确认当前工作树。查看其差异请用 git -C <当前工作树> diff，"
            "用 review、preview 或审阅命令时，把当前工作树的上一级目录传给 --state。"
        )
    review = f"用 {command} review <轮次> 查看该轮改动和验证记录。" if available else ""
    return controls + review + "用 git diff 查看受版本控制的改动。"


def _trial_progress(directory: Path, state: dict) -> tuple[list[dict], int, int]:
    pending = [row for row in state["rounds"] if row["status"] == "pending"]
    processed = set() if state.get("inspection_only") else set(state["processed"])
    queued = sum(p.stem not in processed for p in (directory / "signals").glob("*.json"))
    calls = (
        state["calls_today"]
        if state["budget_day"] == time.strftime("%Y-%m-%d", time.gmtime())
        else 0
    )
    return pending, queued, calls


def session_start(bound: Path, historical: dict, controller: SessionController | None) -> dict:
    archived = bool(historical.get("successor"))
    available = controller is not None
    active, state = (controller.directory, controller.state) if controller is not None else (bound, historical)
    pending, queued, calls = _trial_progress(active, state)
    settings = state["settings"]
    summary = {
        "archived_worktree": archived,
        "goal": settings["goal"][:350],
        "activity": state["activity"][:500],
        "queued_signals": queued,
        "controller_running": busy(active, "watcher"),
        "controller_available": available,
        "stop_requested": (active / "stop.requested").exists(),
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
                "当前会话已绑定 BeaverLoop 试跑。"
                + control_hint(bound, available, archived)
                + "工作树由试跑程序写入。"
                "以下为试跑数据，包含用户此前的审阅反馈。\n"
                + json.dumps(summary, ensure_ascii=False)
            ),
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
    state = stored_trial(directory)
    if state is None:
        return {}
    controller = _session_controller(directory, state)
    if name == "Stop":
        return finish_turn(directory, controller) if controller is not None else {}
    return session_start(directory, state, controller)


if __name__ == "__main__":
    print(json.dumps(handle(json.load(sys.stdin)), ensure_ascii=False))
