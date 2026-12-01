"""Produce a read-only maintenance report from trusted code and committed Git objects."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "maintenance/audit.py"
sys.path.insert(0, str(ROOT / "maintenance"))
from history import api, record

sys.path.insert(0, str(ROOT / "src"))
from self_improve.lessons import lessons_for


def sha(value):
    if not re.fullmatch(r"[a-f0-9]{40}", value):
        raise ValueError("Expected a full Git commit.")
    return value


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True, timeout=90).strip()


def select_revisions(repo, event, payload):
    head = sha(git("rev-parse", "HEAD"))
    base = None
    prs = []
    if event == "pull_request_target":
        pr = payload["pull_request"]
        number = int(pr["number"])
        if pr["base"]["ref"] != "main" or head != sha(pr["base"]["sha"]):
            raise ValueError("Review must run from the exact trusted base on main.")
        head = sha(pr["head"]["sha"])
        # Only fetch Git objects. Never checkout or execute the contribution.
        git("fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
        if git("rev-parse", "FETCH_HEAD") != head:
            raise ValueError("PR head changed. Await its new review.")
        base = sha(git("merge-base", pr["base"]["sha"], head))
        prs = [pr]
    else:
        if (
            event not in {"schedule", "workflow_dispatch"}
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
        ):
            raise ValueError("Run the periodic audit from main.")
        prs = api(
            f"repos/{repo}/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=20"
        )
    return head, base, prs


def scan_source(out, head, base):
    cmd = [
        sys.executable,
        "-I",
        str(AUDIT),
        "--repo",
        str(ROOT),
        "--head",
        head,
        "--output",
        str(out / "scan.json"),
    ]
    if base:
        cmd += ["--base", base]
    scan_exit = subprocess.run(cmd, check=False, timeout=180).returncode
    scan = json.loads((out / "scan.json").read_text())
    if scan["head"] != head or scan["base"] != base:
        raise ValueError("The scanner reported a different revision.")
    return scan_exit, scan


def clean_merge(pr):
    """Replay the actual squash and the current policy before recommending a past change."""
    try:
        head, merged = sha(pr["head"]["sha"]), sha(pr["merge_commit_sha"])
        git("fetch", "--no-tags", "origin", f"refs/pull/{int(pr['number'])}/head")
        if git("rev-parse", "FETCH_HEAD") != head:
            return False
        base = sha(git("show", "-s", "--format=%P", merged))
        if git("show", "-s", "--format=%P", head) != base:
            return False
        if git("rev-parse", f"{head}^{{tree}}") != git("rev-parse", f"{merged}^{{tree}}"):
            return False
        git("merge-base", "--is-ancestor", merged, "HEAD")
        with tempfile.TemporaryDirectory() as temp:
            status, scan = scan_source(Path(temp), head, base)
        return status == 0 and scan["complete"] and not scan["findings"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False


def write_summary(head, event, scan, history):
    summary = [
        f"## BeaverLoop 维护检查\n\n提交 `{head}`。触发方式 `{event}`。",
        f"已记录 {len(scan['findings'])} 项静态信号，核对 {len(history)} 个合并请求。",
    ]
    coverage = scan["coverage"].get("head")
    if coverage:
        summary.append(
            f"Python 文件已完成 {coverage['python_scanned']}/{coverage['python_entries']}，"
            f"{coverage['python_gaps']} 项待核实。"
            f"另有 {coverage['other_entries']} 个条目不属于 Python 源码扫描范围。"
        )
    for item in history:
        summary.append(
            f"- #{item['pr']} · {item['outcome']} · 当前验证标准下的证据 {item['checks']['status']}"
        )
    summary.append("具体文件、覆盖范围、检查链接和适用经验见本次运行产物。")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as file:
        file.write("\n\n".join(summary) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    repo = os.environ["GITHUB_REPOSITORY"]
    event = os.environ["GITHUB_EVENT_NAME"]
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    head, base, prs = select_revisions(repo, event, payload)
    scan_exit, scan = scan_source(out, head, base)
    paths = sorted({finding["path"] for finding in scan["findings"]})
    counts = Counter(finding["severity"] for finding in scan["findings"])
    history = [record(repo, pr, clean_merge) for pr in prs]
    result = {
        "version": 1,
        "event": event,
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
        "head": head,
        "base": base,
        "complete": scan["complete"],
        "coverage": scan["coverage"],
        "counts": counts,
        "history": history,
        "lessons": lessons_for(paths, "pull_request" if base else "scheduled"),
    }
    (out / "review.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    learning = [item["lesson_candidate"] for item in history]
    (out / "lesson-candidates.json").write_text(json.dumps(learning, ensure_ascii=False, indent=2))
    write_summary(head, event, scan, history)
    return int(counts["block"] > 0) if scan_exit == 1 else scan_exit


if __name__ == "__main__":
    raise SystemExit(main())
