"""Verify declared WeChat template states directly from a single Git commit."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from .devices import template_matches, template_observation
from .engine import Settings, validate_settings
from .project import LoopError, committed_blobs, git
from .sandbox import SandboxError


def _committed_template(repo: Path, revision: str, name: str) -> str:
    oid, size = committed_blobs(repo, revision, {name})[name]
    if size > 128_000:
        raise LoopError(f"模板超过单文件 128000 字节的验证范围：{name}")
    return git(repo, "cat-file", "blob", oid)


def _observe(
    repo: Path, revision: str, identifier: str, spec: dict[str, Any], timeout: int
) -> dict[str, object]:
    result: dict[str, object] = {"id": identifier, "file": spec["file"], "element": spec["id"]}
    expected = spec.get("expect")
    result["expected"] = expected
    try:
        source = _committed_template(repo, revision, spec["file"])
        result["source_sha256"] = hashlib.sha256(source.encode()).hexdigest()
        observation = template_observation(source, spec["id"], spec["data"], timeout)
        result["observed"] = observation
        result["status"] = "passed" if template_matches(observation, expected) else "failed"
    except (LoopError, SandboxError, OSError, ValueError, subprocess.SubprocessError) as error:
        result.update(status="unconfirmed", reason=str(error)[:600])
    return result


def _template_settings(content: bytes) -> Settings:
    raw = json.loads(content)
    settings = validate_settings(raw)
    if any(
        check.get("platform", {}).get("kind") != "wechat-template"
        or "preview" in check
        or "argv" in original
        for original, check in zip(raw["checks"], settings["checks"], strict=True)
    ):
        raise LoopError(
            "逐项模板验收要求每项都是独立的微信模板检查。请移出命令、预览和其他平台检查。"
        )
    return settings


def verify_templates(repo: Path, revision: str, config: Path) -> tuple[int, dict[str, object]]:
    content = config.read_bytes()
    settings = _template_settings(content)
    commit = git(
        repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
    ).strip()
    rows = [
        _observe(repo, commit, check["id"], check["platform"], settings["check_timeout"])
        for check in settings["checks"]
    ]
    statuses = {row["status"] for row in rows}
    code = 77 if "unconfirmed" in statuses else 1 if "failed" in statuses else 0
    return code, {
        "revision": commit,
        "config_sha256": hashlib.sha256(content).hexdigest(),
        "checks": rows,
    }
