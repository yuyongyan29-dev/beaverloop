"""Publish a GitHub release for the exact reviewed export in the authenticated user's fork."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .delivery import _api, _export, _owned_fork, _slug
from .engine import Engine
from .project import LoopError, git, read_json


def _lookup(path: str) -> Any:
    try:
        return _api(path)
    except LoopError as error:
        if str(error).rstrip().endswith("(HTTP 404)"):
            return None
        raise


def _green_ci(root: str, head: str) -> None:
    checks = _api(f"{root}/commits/{head}/check-runs?filter=latest&per_page=100")
    statuses = _api(f"{root}/commits/{head}/status?per_page=100")
    jobs = checks["check_runs"]
    # Refuse incomplete pages rather than treating invisible pending/failing checks as passed.
    if checks["total_count"] != len(jobs) or statuses["total_count"] != len(statuses["statuses"]):
        raise LoopError("检查结果超出当前可核对范围，无法确认所有检查通过。")
    if any(
        job["head_sha"] != head or job["status"] != "completed" or job["conclusion"] != "success"
        for job in jobs
    ) or any(s["state"] != "success" for s in statuses["statuses"]):
        raise LoopError("这次提交还有未成功的检查。")
    runs = _api(f"{root}/actions/runs?head_sha={head}&status=success&per_page=1")["workflow_runs"]
    if runs and runs[0]["head_sha"] == head and runs[0]["conclusion"] == "success":
        jobs_run = _api(f"{root}/actions/runs/{int(runs[0]['id'])}/jobs?filter=latest&per_page=100")
        if any(
            job.get("runner_id")
            and job["status"] == "completed"
            and job["conclusion"] == "success"
            and any(
                step["conclusion"] == "success"
                and step.get("started_at")
                and step.get("completed_at")
                for step in job["steps"]
            )
            for job in jobs_run["jobs"]
        ):
            return
    raise LoopError("这次提交缺少已分配执行机并实际完成检查步骤的 GitHub Actions 记录。")


def _tag_commit(root: str, tag: str) -> str | None:
    ref = _lookup(f"{root}/git/ref/tags/{quote(tag, safe='')}")
    if ref is None:
        return None
    if ref["ref"] != f"refs/tags/{tag}":
        raise LoopError("GitHub 返回的标签与所选标签不一致。")
    obj = ref["object"]
    seen: set[str] = set()
    while obj["type"] == "tag":
        oid = obj["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", oid) or oid in seen:
            raise LoopError("无法确定标签引用的提交。")
        seen.add(oid)
        obj = _api(f"{root}/git/tags/{oid}")["object"]
    if obj["type"] != "commit" or not re.fullmatch(r"[0-9a-f]{40}", obj["sha"]):
        raise LoopError("所选标签没有指向 Git 提交。")
    return str(obj["sha"])


def _verify_pr(pr: dict[str, Any], repo: str, number: int, base: str, head: str) -> None:
    if (
        pr["number"] != number
        or pr["base"]["ref"] != base
        or pr["head"]["ref"] != "beaverloop/trial"
        or pr["head"]["sha"] != head
        or pr.get("draft") is not False
        or any(
            (pr[side].get("repo") or {}).get("full_name", "").casefold() != repo.casefold()
            for side in ("base", "head")
        )
    ):
        raise LoopError("该合并请求与已审阅的 BeaverLoop 交付凭据不一致。")


def _merge_if_open(
    root: str, pr: dict[str, Any], repo: str, base: str, base_sha: str, head: str, tag: str
) -> str:
    number = pr["number"]
    endpoint = f"{root}/pulls/{number}"
    if not pr.get("merged"):
        if (
            pr["state"] != "open"
            or pr["base"]["sha"] != base_sha
            or _api(f"{root}/git/ref/heads/{quote(base, safe='')}")["object"]["sha"] != base_sha
        ):
            raise LoopError("目标分支已经移动，或合并请求已经关闭。")
        if pr.get("mergeable") is not True or pr.get("mergeable_state") != "clean":
            raise LoopError("GitHub 尚未确认该合并请求满足正常合并条件。")
        if _tag_commit(root, tag) is not None:
            raise LoopError("标签已经存在，保留原标签及合并请求。")
        # GitHub's merge API can atomically compare HEAD only. Strict server-side
        # checks close the base race for a single non-merge commit above the receipt.
        parent = _api(f"{root}/git/commits/{head}")["parents"]
        rules = _lookup(f"{root}/branches/{quote(base, safe='')}/protection") or {}
        checks = rules.get("required_status_checks") or {}
        if (
            [p["sha"] for p in parent] != [base_sha]
            or checks.get("strict") is not True
            or not (checks.get("checks") or checks.get("contexts"))
            or (rules.get("enforce_admins") or {}).get("enabled") is not True
            or (rules.get("allow_force_pushes") or {}).get("enabled") is not False
            or (rules.get("allow_deletions") or {}).get("enabled") is not False
        ):
            raise LoopError(
                "已完成只读核对。此合并请求无法由 GitHub 在合并时同时锁定两个已审提交。"
                "正常合并后可用同一命令核对合并提交并创建 GitHub 版本。"
            )
        try:
            _api(f"{endpoint}/merge", {"sha": head, "merge_method": "merge"}, method="PUT")
        except LoopError:
            if not _api(endpoint).get("merged"):
                raise
        pr = _api(endpoint)
        _verify_pr(pr, repo, number, base, head)
    merged = pr.get("merge_commit_sha")
    if (
        not pr.get("merged")
        or not isinstance(merged, str)
        or not re.fullmatch(r"[0-9a-f]{40}", merged)
    ):
        raise LoopError("GitHub 尚未确认合并完成。")
    parents = _api(f"{root}/git/commits/{merged}")["parents"]
    if [p["sha"] for p in parents] != [base_sha, head]:
        raise LoopError("合并提交的父提交与已审阅的基线和分支头不一致，已停止发布。")
    current = _api(f"{root}/git/ref/heads/{quote(base, safe='')}")["object"]["sha"]
    if current != merged:
        comparison = _api(f"{root}/compare/{merged}...{current}")
        if comparison["status"] != "ahead" or comparison["merge_base_commit"]["sha"] != merged:
            raise LoopError("默认分支已不包含该合并提交，已停止发布。")
    return merged


def _release(root: str, repo: str, tag: str, merged: str) -> str:
    existing = _tag_commit(root, tag)
    if existing is None:
        try:
            _api(f"{root}/git/refs", {"ref": f"refs/tags/{tag}", "sha": merged})
        except LoopError:
            if _tag_commit(root, tag) != merged:
                raise
    if _tag_commit(root, tag) != merged:
        raise LoopError("GitHub 标签指向其他提交，已保留原标签。")
    endpoint = f"{root}/releases/tags/{quote(tag, safe='')}"
    if _lookup(endpoint) is None:
        try:
            _api(f"{root}/releases", {"tag_name": tag, "name": tag, "target_commitish": merged})
        except LoopError:
            if _lookup(endpoint) is None:
                raise
    release = _api(endpoint)
    if (
        release["tag_name"] != tag
        or release["draft"] is not False
        or release["prerelease"] is not False
        or _tag_commit(root, tag) != merged
    ):
        raise LoopError("版本或标签尚未核对成功，已有 GitHub 版本已保留。")
    return f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}"


def release_reviewed(
    engine: Engine, repo: str, pr_number: int, tag: str, expected_head: str
) -> str:
    """Explicit release of a reviewed PR. GitHub publication does not deploy the application."""
    repo = _slug(repo)
    if (
        type(pr_number) is not int
        or pr_number < 1
        or not re.fullmatch(r"[0-9a-f]{40}", expected_head)
    ):
        raise LoopError("请提供合并请求的正整数编号和已审阅的完整提交编号。")
    if not tag or tag.startswith("-") or not re.fullmatch(r"[a-zA-Z0-9_./-]+", tag):
        raise LoopError("请使用有效的 Git 版本标签。")
    with engine.controller():
        state = engine.load()
        git(Path(state["repo"]), "check-ref-format", f"refs/tags/{tag}")
        receipt_path = engine.directory / "publication.json"
        if not receipt_path.is_file():
            raise LoopError("尚无这个试跑向 GitHub 交付的凭据。")
        receipt = read_json(receipt_path)
        if not isinstance(receipt, dict) or not (
            receipt.get("repo", "").casefold() == repo.casefold()
            and receipt.get("pr_number") == pr_number
            and receipt.get("topic") == "beaverloop/trial"
            and receipt.get("base_sha") == state["base"]
            and receipt.get("head_sha") == expected_head
        ):
            raise LoopError("仓库、合并请求或提交编号与本地交付凭据不一致。")
        with tempfile.TemporaryDirectory(prefix="beaverloop-release-") as tmp:
            export = _export(engine, state, Path(tmp) / "export")
            if git(export, "rev-parse", "HEAD").strip() != expected_head:
                raise LoopError("当前已审轮次与交付时不同，请重新导出并审阅。")
        base = _owned_fork(state, repo)
        if receipt.get("base") != base:
            raise LoopError("目标分支与交付时不同。")
        root = f"repos/{repo}"
        pr = _api(f"{root}/pulls/{pr_number}")
        _verify_pr(pr, repo, pr_number, base, expected_head)
        _green_ci(root, expected_head)
        merge = _merge_if_open(root, pr, repo, base, state["base"], expected_head, tag)
        return _release(root, repo, tag, merge)
