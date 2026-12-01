"""Reproduce two user-visible behaviors on a pinned public Agent Town checkout."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from config import configuration

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from self_improve.agent import SUPPORTED_HOSTS
from self_improve.project import LoopError, git, snapshot, tracked
from self_improve.sandbox import SandboxError, run_probe

UPSTREAM = "https://github.com/yuyongyan29-dev/agent-town.git"
REVISION = "b2f685a9bdbc32ba70f3405b249ef8e268497d34"


def checkout(root, source):
    project = root / "project"
    project.mkdir()
    git(project, "init", "--quiet")
    git(project, "fetch", "--quiet", "--depth=1", "--no-tags", source, REVISION)
    git(project, "checkout", "--quiet", "--detach", REVISION)
    info = json.loads(subprocess.check_output(["beaverloop", "inspect", project, "--json"]))
    if info["revision"] != REVISION:
        raise ValueError("诊断版本与固定的样例提交不一致。")
    print(
        f"发现 {info['entrypoint_count']} 个入口、{info['test_file_count']} 个测试文件、"
        f"{len(info['candidate_checks'])} 项自动候选检查。",
        flush=True,
    )
    return project


def reproduce(project, checks):
    names = {name for name in tracked(project, REVISION) if name.startswith("server/")}
    with snapshot(project, names | {"package.json"}) as baseline:
        for check in checks:
            result = run_probe(baseline, tuple(check["argv"]), check["stdin"], 30)
            if result.returncode != 1 or not result.stdout.startswith("FAIL "):
                raise ValueError(f"{check['id']} 未复现预期问题。\n{result.stdout}{result.stderr}")
            print(f"{check['id']} 已复现\n{result.stdout.rstrip()}", flush=True)


def wait_for_rounds(cli, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = json.loads(subprocess.check_output([*cli, "status"]))
        if not status["background_running"]:
            raise ValueError(f"后台试跑已停止。{status['activity']}")
        if status["pending_signals"] == 0 or status["pause_reason"]:
            return status
        time.sleep(1)
    raise TimeoutError("等待结果超时，可用已打印的状态目录继续查看后台进展。")


def improve(root, project, config, host):
    state = root / "trial"
    config_path = root / "checks.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    cli = ["beaverloop", "--state", state]
    subprocess.run(
        [*cli, "init", project, "--revision", REVISION, "--config", config_path, "--host", host],
        check=True,
    )
    subprocess.run([*cli, "start"], check=True)
    print(f"后台已启动，可以关闭终端。查看或暂停时请使用状态目录 {state}", flush=True)
    report = wait_for_rounds(cli, config["max_calls_per_day"] * config["agent_timeout"] + 60)
    verify_handoff(report["rounds"])
    for row in report["rounds"]:
        print(
            f"第 {row['number']} 轮由 {row['event']} 触发，状态 {row['status']}，"
            f"当轮通过 {', '.join(row.get('verification', {}))}。"
        )
    print(f"本次试跑当日模型调用 {report['agent_calls_today']} 次，状态目录 {state}")


def verify_handoff(rounds):
    by_check = {row["check"]: row for row in rounds if row["status"] in {"reviewed", "pending"}}
    expected = {"pending-tool", "completed-turn"}
    if not expected.issubset(by_check):
        raise ValueError("本次没有分别记录两轮修复，可用 status 查看已取得的结果。")
    first, second = by_check["pending-tool"], by_check["completed-turn"]
    if first["event"] != "startup" or second["event"] != f"_related-{first['number']}":
        raise ValueError("缺少由首轮触发第二轮的证据。")
    if not checks_passed(first, {"pending-tool"}) or not checks_passed(second, expected):
        raise ValueError("请核对首轮的实际通过输出，以及第二轮同时通过两项检查的输出。")


def checks_passed(row, names):
    evidence = row.get("verification", {})
    return all(
        evidence.get(name, "").startswith("exit 0\nstdout: PASS\n\nstderr:") for name in names
    )


def proposal_host(selected):
    if sys.platform != "darwin":
        raise ValueError("本地试改需要 macOS。移除 --improve 可复现原版的行为。")
    candidates = (selected,) if selected else SUPPORTED_HOSTS
    for host in candidates:
        if shutil.which(host):
            return host
    raise ValueError(f"请安装并登录试改使用的助手（{'、'.join(candidates)}）。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="已有 Agent Town 仓库，可离线读取固定提交")
    parser.add_argument("--improve", action="store_true", help="调用已登录的助手试改，保留本地结果")
    parser.add_argument("--host", choices=SUPPORTED_HOSTS, help="试改使用的助手")
    args = parser.parse_args()
    if args.host and not args.improve:
        parser.error("--host 需要同时指定 --improve")
    source = str(args.source.resolve(strict=True)) if args.source else UPSTREAM
    config = configuration()
    if not args.improve:
        with tempfile.TemporaryDirectory(prefix="beaverloop-town-") as temp:
            project = checkout(Path(temp), source)
            if sys.platform == "darwin":
                reproduce(project, config["checks"])
            else:
                print("已完成只读诊断。两项行为检查需要 macOS 的本地隔离环境，本次尚未运行。")
        return
    host = proposal_host(args.host)
    examples = Path.home() / ".local" / "state" / "beaverloop" / "examples"
    examples.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="agent-town-", dir=examples))
    print(f"本地试跑保存在 {root}", flush=True)
    project = checkout(root, source)
    reproduce(project, config["checks"])
    improve(root, project, config, host)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, LoopError, SandboxError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
