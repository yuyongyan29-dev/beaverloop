"""Verify a periodic cleanup artifact against GitHub and deliver it as a normal pull request."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cleanup import previous_proposals
from cleanup_history import (
    CLEANUP_EMAIL,
    CLEANUP_NAME,
    cleanup_branch,
    cleanup_status,
    cleanup_title,
    read_history,
)

REPOSITORY = "yuyongyan29-dev/beaverloop"
API_ROOT = f"repos/{REPOSITORY}"
REPORT_FILES = ("review.json", "cleanup.json", "cleanup.patch")
EVENTS = {"schedule", "workflow_dispatch"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def output(*command, cwd=None, data=None, env=None):
    process = subprocess.run(
        command, cwd=cwd, input=data, env=env, stdout=subprocess.PIPE, check=True, timeout=180
    )
    return process.stdout


def git(repo, *args, **kwargs):
    return output("git", "-c", "core.hooksPath=/dev/null", *args, cwd=repo, **kwargs)


def api(endpoint, *, body=None):
    args = ["gh", "api", "--hostname", "github.com", f"{API_ROOT}/{endpoint}"]
    if body is not None:
        args.extend(["--method", "POST", "--input", "-"])
    return json.loads(output(*args, data=json.dumps(body).encode() if body is not None else None))


def main_sha():
    return api("git/ref/heads/main")["object"]["sha"]


def valid_identity(run, review):
    return (
        run["id"] == int(review["run_id"])
        and run["repository"]["full_name"] == REPOSITORY
        and run["head_repository"]["full_name"] == REPOSITORY
        and run["head_branch"] == "main"
        and run["head_sha"] == review["head"]
        and run["path"] == ".github/workflows/maintenance.yml"
        and run["event"] == review["event"]
    )


def check_execution(run, attempt):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        require(
            (run["status"], run["conclusion"]) == ("completed", "success"),
            "Only a completed, successful maintenance run can be replayed locally.",
        )
        return
    expected = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_EVENT_NAME": run["event"],
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": run["head_sha"],
        "GITHUB_RUN_ID": str(run["id"]),
        "GITHUB_RUN_ATTEMPT": str(attempt),
    }
    require(all(os.environ.get(k) == v for k, v in expected.items()), "Wrong deployment context.")
    require(run["status"] == "in_progress", "Delivery must belong to the active maintenance run.")


def read_files(folder):
    contents = {}
    history = folder / "cleanup-history.json"
    names = list(REPORT_FILES)
    if history.exists() or history.is_symlink():
        names.append(history.name)
    for name in names:
        path = folder / name
        require(path.is_file() and not path.is_symlink(), f"Missing regular artifact file {name}.")
        require(path.stat().st_size <= 8_000_000, f"Artifact file {name} is too large.")
        contents[name] = path.read_bytes()
    return contents


def verify_artifact(review, contents, destination):
    identifier = str(review["run_id"])
    require(re.fullmatch(r"[1-9][0-9]{0,19}", identifier), "Invalid maintenance run number.")
    run = api(f"actions/runs/{identifier}")
    require(valid_identity(run, review), "Run does not belong to the requested main revision.")
    attempt = int(review["run_attempt"])
    require(attempt == run["run_attempt"], "A newer attempt superseded this report.")
    check_execution(run, attempt)
    jobs = api(f"actions/runs/{identifier}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    require(
        any(
            (job["name"], job["status"], job["conclusion"])
            == ("Maintenance review", "completed", "success")
            for job in jobs
        ),
        "The originating maintenance review job did not succeed.",
    )
    output(
        "gh",
        "run",
        "download",
        identifier,
        "--repo",
        f"github.com/{REPOSITORY}",
        "--name",
        f"maintenance-{identifier}-{attempt}",
        "--dir",
        str(destination),
    )
    require(read_files(destination) == contents, "Input differs from the originating artifact.")


def verify_metadata(contents, repo):
    review = json.loads(contents["review.json"])
    meta = json.loads(contents["cleanup.json"])
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    require(review["complete"] is True and review["event"] in EVENTS, "Invalid periodic review.")
    require(meta["base"] == review["head"] == head == main_sha(), "Stale cleanup baseline.")
    patch = contents["cleanup.patch"]
    require(hashlib.sha256(patch).hexdigest() == meta["sha256"], "Patch digest mismatch.")
    if "skipped" in meta:
        require("cleanup-history.json" in contents, "Missing the frozen cleanup history.")
    expected = "candidate"
    if not patch:
        expected = "no-new-cleanup" if meta.get("skipped") else "no-safe-fix"
    require(meta["status"] == expected, "Cleanup status does not match the patch.")
    return review, meta


def apply_candidate(repo, meta, patch):
    name = meta["path"]
    require(isinstance(name, str), "Missing cleanup path.")
    path = PurePosixPath(name)
    require(
        path.is_relative_to("src") and ".." not in path.parts and path.suffix == ".py",
        "Cleanup must change a Python source file under src/.",
    )
    git(repo, "apply", "--index", "--whitespace=error", "-", data=patch)
    change = git(repo, "diff", "--cached", "--no-renames", "--name-status", "-z")
    require(change == b"M\0" + name.encode() + b"\0", "Expected exactly one existing Python file.")
    require(not (repo / name).is_symlink(), "A cleanup cannot modify a symlink.")
    git(repo, "diff", "--cached", "--check")


def reproduce(repo, temp, meta, patch, history=None):
    pin = (repo / "maintenance/requirements-cleanup.txt").read_text().split()[0]
    require(re.fullmatch(r"ruff==[0-9.]+", pin), "Unsupported cleanup tool pin.")
    version = output("ruff", "--version").decode().strip()
    require(version == pin.replace("==", " "), f"The cleanup requires {pin}.")
    selector = runpy.run_path(str(repo / "maintenance/cleanup.py"))
    args = (repo, meta["base"], temp)
    if history is None and "skipped" not in meta:
        fresh = selector["candidate"](*args)
    else:
        require(isinstance(history, dict), "Expected a frozen lookup for each cleanup digest.")
        fresh = selector["capture_candidate"](*args, history.__getitem__)
        replayed = json.loads((temp / "cleanup-history.json").read_bytes())
        require(replayed == history, "Recomputed cleanup history queries differ.")
    require(fresh == meta, "Recomputed cleanup metadata differs.")
    require((temp / "cleanup.patch").read_bytes() == patch, "Recomputed patch differs.")


def validate(repo, temp):
    # Candidate tests see the candidate's source, with no publisher credentials.
    user_home = temp / "validation-home"
    user_home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(user_home),
        "PYTHONPATH": str(repo / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "C.UTF-8",
    }
    commands = [[sys.executable, "-m", "mypy", "src"], ["ruff", "check", "."]]
    patterns = (
        ["test_*.py"]
        if sys.platform == "darwin"
        else [
            "test_inspection.py",
            "test_architecture.py",
            "test_maintenance*.py",
            "test_cleanup*.py",
        ]
    )
    for pattern in patterns:
        require(any((repo / "tests").glob(pattern)), f"Missing expected tests matching {pattern}.")
        commands.append(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern]
        )
    if sys.platform == "linux":
        commands.append([sys.executable, "-I", "maintenance/linux_trials.py"])
    for command in commands:
        subprocess.run(command, cwd=repo, env=env, stdout=sys.stderr, check=True, timeout=1500)
    git(repo, "diff", "--exit-code")


def make_commit(repo, base, path):
    # Repeating delivery creates exactly the same commit, even on another runner.
    date = git(repo, "show", "-s", "--format=%cI", base).decode().strip()
    env = dict(os.environ)
    for role in ("AUTHOR", "COMMITTER"):
        env.update(
            {
                f"GIT_{role}_NAME": CLEANUP_NAME,
                f"GIT_{role}_EMAIL": CLEANUP_EMAIL,
                f"GIT_{role}_DATE": date,
            }
        )
    title = cleanup_title(path)
    tree = git(repo, "write-tree").decode().strip()
    return git(repo, "commit-tree", tree, "-p", base, "-m", title, env=env).decode().strip()


def matches_cleanup_checks(run, branch, commit, number):
    identity = (run["event"], run["head_branch"], run["head_sha"])
    repository = (run.get("head_repository") or {}).get("full_name")
    return (
        identity == ("pull_request", branch, commit)
        and repository == REPOSITORY
        and any(pr["number"] == number for pr in run["pull_requests"])
    )


def platform_checks(branch, commit, number):
    endpoint = f"actions/workflows/checks.yml/runs?event=pull_request&head_sha={commit}&per_page=30"
    try:
        payload = api(endpoint)
        runs = payload["workflow_runs"]
        if payload["total_count"] != len(runs):
            return {"state": "unconfirmed"}
        matching = [run for run in runs if matches_cleanup_checks(run, branch, commit, number)]
        if not matching:
            return {"state": "not-observed"}
        latest = max(matching, key=lambda run: (run["id"], run["run_attempt"]))
        state = "approval-required" if latest["conclusion"] == "action_required" else "observed"
        return {"state": state, "run": int(latest["id"])}
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        return {"state": "unconfirmed"}


def existing_pr(branch, commit):
    owner = REPOSITORY.split("/")[0]
    records = api(f"pulls?state=all&base=main&head={owner}:{branch}&per_page=2")
    if not records:
        return None
    require(len(records) == 1, "Ambiguous cleanup PR history.")
    pr = records[0]
    require(
        cleanup_branch(REPOSITORY, pr)
        and pr["head"]["ref"] == branch
        and pr["head"]["sha"] == commit,
        "An unrelated pull request already owns the delivery branch.",
    )
    status = cleanup_status(pr)
    if status == "closed-unmerged":
        status = "closed"
    receipt = {"status": status, "pr": pr["html_url"], "head": commit}
    if status == "open":
        receipt["platform_checks"] = platform_checks(branch, commit, pr["number"])
    return receipt


def ensure_branch(repo, branch, commit):
    ref = f"refs/heads/{branch}"

    def current():
        return next(
            (
                r["object"]["sha"]
                for r in api(f"git/matching-refs/heads/{branch}")
                if r["ref"] == ref
            ),
            None,
        )

    tip = current()
    if tip is None:
        try:
            git(
                repo,
                "-c",
                "credential.helper=",
                "-c",
                "credential.helper=!gh auth git-credential",
                "-c",
                "http.followRedirects=false",
                "push",
                f"--force-with-lease={ref}:",
                "--",
                f"https://github.com/{REPOSITORY}.git",
                f"{commit}:{ref}",
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if current() != commit:
                raise
    require(current() == commit, "Cleanup branch already contains different work.")


def publish(repo, meta, review):
    base = meta["base"]
    commit = make_commit(repo, base, meta["path"])
    branch = f"maintenance/cleanup-{base[:12]}-{meta['sha256'][:12]}"
    seen = existing_pr(branch, commit)
    if seen:
        return seen
    rows = read_history(REPOSITORY, only_digest=meta["sha256"])
    previous = previous_proposals(rows, meta["path"], meta["sha256"])
    require(main_sha() == base, "Main changed before branch publication.")
    if previous:
        return {"status": "already-proposed", "skipped": previous}
    ensure_branch(repo, branch, commit)
    require(main_sha() == base, "Main changed before pull request creation.")
    body = {
        "title": cleanup_title(meta["path"]),
        "head": branch,
        "base": "main",
        "body": (
            f"清理候选已在独立副本重建并通过类型、代码规范及本机适用测试。\n\n"
            f"基础提交 `{base}`。\n\n"
            f"[维护运行](https://github.com/{REPOSITORY}/actions/runs/{int(review['run_id'])})。"
        ),
    }
    try:
        api("pulls", body=body)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        if not (seen := existing_pr(branch, commit)):
            raise
        return seen
    seen = existing_pr(branch, commit)
    require(seen, "Cannot confirm the newly created pull request.")
    return seen


def deliver(report_dir, repo, publish_changes=False):
    contents = read_files(report_dir)
    review, meta = verify_metadata(contents, repo)
    patch = contents["cleanup.patch"]
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        verify_artifact(review, contents, temp / "origin")
        clone = temp / "candidate"
        git(repo, "clone", "--quiet", "--no-local", "--no-checkout", "--", str(repo), str(clone))
        git(clone, "checkout", "--quiet", "--detach", meta["base"])
        history = contents.get("cleanup-history.json")
        frozen = json.loads(history) if history is not None else None
        reproduce(clone, temp / "recomputed", meta, patch, frozen)
        result = {"status": meta["status"]}
        if patch:
            apply_candidate(clone, meta, patch)
            validate(clone, temp)
            result = publish(clone, meta, review) if publish_changes else {"status": "verified"}
        return {
            **result,
            "base": meta["base"],
            "path": meta["path"],
            "skipped": [*meta.get("skipped", []), *result.get("skipped", [])],
        }


def platform_check_summary(receipt):
    checks = receipt.get("platform_checks")
    if not checks:
        return []
    messages = {
        "approval-required": "平台检查仍待批准。",
        "observed": "已读到平台检查的运行记录，合并仍须核对实际结果。",
        "not-observed": "暂未读到平台检查，仍待验。",
        "unconfirmed": "本次无法确认平台检查状态。",
    }
    lines = [messages[checks["state"]]]
    if run := checks.get("run"):
        lines.append(f"[查看平台检查](https://github.com/{REPOSITORY}/actions/runs/{run})")
    return lines


def delivery_summary(receipt):
    outcomes = {
        "open": "已创建或复用通过本轮验证的清理请求",
        "closed": "这份清理已经有关闭的请求",
        "merged": "这份清理的请求此前已合并",
        "already-proposed": "交付前发现相同的清理已有请求，本轮已关联原请求，下次巡检将继续选择",
        "verified": "候选清理已通过独立复验",
        "no-new-cleanup": "本轮所有可安全清理的改动都已有请求",
        "no-safe-fix": "本轮没有发现可安全清理的改动",
    }
    lines = [outcomes[receipt["status"]] + "。"]
    if receipt["path"]:
        lines.append(f"文件 <code>{escape(receipt['path'])}</code>。")
    if receipt.get("pr"):
        lines.append(f"[查看清理请求]({receipt['pr']})")
    lines.extend(platform_check_summary(receipt))
    states = {"open": "仍待处理", "closed-unmerged": "已关闭且未合并", "merged": "曾经合并"}
    for row in receipt["skipped"][:30]:
        number = row["pr"]
        state = states[row["status"]]
        if row["status"] == "open" and row["base"] != receipt["base"]:
            state += "，主线已前进"
        lines.append(
            f"- <code>{escape(row['path'])}</code> 的相同补丁见 "
            f"[#{number}](https://github.com/{REPOSITORY}/pull/{number})（{state}）。"
        )
    if len(receipt["skipped"]) > 30:
        lines.append("完整历史记录见本次运行的 delivery.json。")
    return "\n\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", required=True, type=Path)
    parser.add_argument("--repo-dir", required=True, type=Path)
    parser.add_argument("--publish", action="store_true")
    options = parser.parse_args()
    try:
        result = deliver(options.report_dir, options.repo_dir.resolve(), options.publish)
        print(json.dumps({**result, "summary": delivery_summary(result)}, ensure_ascii=False))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
