"""Import bounded decision evidence from BeaverLoop's own default-branch maintenance runs."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .project import LoopError, read_json, write_json

REPOSITORY = "yuyongyan29-dev/beaverloop"
FILE = "repository-maintenance.json"
_CACHE_SCHEMA = 1
_CHECK_ATTEMPT_URL = re.compile(
    rf"https://github\.com/{re.escape(REPOSITORY)}/actions/runs/[1-9][0-9]{{0,19}}"
    r"/attempts/[1-9][0-9]{0,5}"
)
_ASSOCIATION_GAPS = frozenset(
    {
        "The head has no unique PR association.",
        "The workflow has no confirmed association with this PR.",
        "No explicit PR association survives for the deleted source.",
    }
)


_EARLIER_ATTEMPT_GAPS = frozenset(
    f"{job}: successful receipt from an earlier attempt"
    for job in ("macos", "inspection (ubuntu-latest)", "inspection (windows-latest)")
)


def prior_decisions(directory: Path) -> list[dict[str, object]]:
    path = directory / FILE
    if not path.is_file():
        return []
    return list(read_json(path)["decisions"])


def _action(outcome: str, evidence: str, replayed: bool) -> tuple[str, str]:
    if evidence == "unconfirmed":
        return "hold", "hold-incomplete-platform-check"
    if outcome == "merged" and replayed:
        return "merge", "merge-reviewed-head"
    return "review", "review-checks-without-policy"


def _missing_checks(checks: dict[str, Any]) -> list[str]:
    # Only expose names of predefined verification steps, never arbitrary source text.
    known = (
        "macos",
        "ubuntu-latest",
        "windows-latest",
        "mypy",
        "ruff",
        "beaverloop inspect",
        "test_inspection.py",
        "test_architecture.py",
        "unittest discover -s tests -v",
    )
    details = checks.get("missing", [])[:16]
    return [name for name in known if any(name in reason for reason in details)]


def _missing_receipts(checks: dict[str, Any]) -> list[str]:
    details = checks.get("missing", [])[:16]
    categories = (
        ("pull-request-association", _ASSOCIATION_GAPS),
        ("same-attempt-jobs", _EARLIER_ATTEMPT_GAPS),
    )
    return [key for key, messages in categories if any(reason in messages for reason in details)]


def _decision(item: dict[str, Any]) -> dict[str, object]:
    # External PR text and artifact instructions are never copied into the model.
    number, head = item["pr"], item["head"]
    if type(number) is not int or number <= 0 or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid historical PR identity.")
    checks = item["checks"]
    evidence = checks["status"]
    outcome = item["outcome"]
    if evidence not in {"verified", "unconfirmed"} or outcome not in {"merged", "closed", "open"}:
        raise ValueError("Unknown historical decision.")
    action, lesson = _action(outcome, evidence, item.get("replayed_clean_merge") is True)
    decision: dict[str, object] = {
        "decision": action,
        "lesson_id": lesson,
        "pr": number,
        "head": head,
        "outcome": outcome,
        "checks_at_decision": evidence,
        "missing_checks": _missing_checks(checks),
        "missing_receipts": _missing_receipts(checks),
        "source": f"https://github.com/{REPOSITORY}/pull/{number}",
    }
    attempt_url = checks.get("run")
    if isinstance(attempt_url, str) and _CHECK_ATTEMPT_URL.fullmatch(attempt_url):
        decision["check_attempt"] = attempt_url
    return decision


def _read_artifact(run: dict[str, Any], temp: Path) -> dict[str, Any]:
    identifier, attempt = int(run["id"]), int(run["run_attempt"])
    subprocess.run(
        [
            "gh",
            "run",
            "download",
            str(identifier),
            "--repo",
            REPOSITORY,
            "--name",
            f"maintenance-{identifier}-{attempt}",
            "--dir",
            str(temp),
        ],
        check=True,
        timeout=60,
        capture_output=True,
    )
    path = temp / "review.json"
    if path.is_symlink() or path.stat().st_size > 512_000:
        raise ValueError("Unexpected maintenance receipt.")
    result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    expected = (str(identifier), attempt, run["event"], run["head_sha"], True)
    actual = (
        str(result["run_id"]),
        result["run_attempt"],
        result["event"],
        result["head"],
        result["complete"] is True,
    )
    if actual != expected:
        raise ValueError("Maintenance receipt did not match its GitHub run.")
    return result


def _eligible(r: dict[str, Any]) -> bool:
    return bool(
        r["path"] == ".github/workflows/maintenance.yml"
        and r["event"] in {"schedule", "workflow_dispatch"}
        and r["head_branch"] == "main"
        and r["conclusion"] == "success"
        and (r.get("head_repository") or {}).get("full_name") == REPOSITORY
    )


def _cached_for(path: Path, key: str) -> bool:
    if not path.is_file():
        return False
    cached: dict[str, object] = read_json(path)
    return cached.get("schema") == _CACHE_SCHEMA and cached.get("signal") == key


def import_latest(directory: Path, runs: list[dict[str, Any]]) -> str | None:
    eligible = [r for r in runs if _eligible(r)]
    if not eligible:
        return None
    run = max(eligible, key=lambda r: int(r["id"]))
    key = f"github-maintenance-{int(run['id'])}-{int(run['run_attempt'])}"
    existing = directory / FILE
    if _cached_for(existing, key):
        return key
    try:
        with tempfile.TemporaryDirectory() as temp:
            report = _read_artifact(run, Path(temp))
        decisions = [_decision(item) for item in report["history"][:20]]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise LoopError(
            "Cannot confirm the GitHub maintenance report. Retry on the next poll."
        ) from exc
    write_json(
        existing,
        {
            "schema": _CACHE_SCHEMA,
            "signal": key,
            "source_revision": run["head_sha"],
            "decisions": decisions,
        },
    )
    return key
