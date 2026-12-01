"""Import bounded decision evidence from BeaverLoop's own default-branch maintenance runs."""

from __future__ import annotations

import json
import re
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any, TypedDict

from .project import LoopError, read_json, write_json

REPOSITORY = "yuyongyan29-dev/beaverloop"
FILE = "repository-maintenance.json"
_MAX_RECEIPT_BYTES = 512_000


class MaintenanceReceipt(TypedDict):
    signal: str
    source_revision: str
    decisions: list[dict[str, object]]


def _cached_decision(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        # Rebuild the same bounded summary used for the downloaded report.
        canonical = _decision({
            "pr": value["pr"],
            "head": value["head"],
            "outcome": value["outcome"],
            "checks": {"status": value["checks_at_decision"], "missing": value["missing_checks"]},
            "replayed_clean_merge": value["decision"] == "merge",
        })
    except (KeyError, TypeError, ValueError):
        return False
    return value == canonical


def _receipt(data: object) -> MaintenanceReceipt | None:
    if not isinstance(data, dict):
        return None
    signal_id = data.get("signal")
    revision = data.get("source_revision")
    decisions = data.get("decisions")
    if (
        not isinstance(signal_id, str)
        or not isinstance(revision, str)
        or not isinstance(decisions, list)
        or len(decisions) > 20
        or not all(map(_cached_decision, decisions))
    ):
        return None
    return {"signal": signal_id, "source_revision": revision, "decisions": decisions}


def _cached_receipt(path: Path) -> MaintenanceReceipt | None:
    try:
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_RECEIPT_BYTES:
            return None
        return _receipt(read_json(path))
    except (OSError, ValueError, RecursionError):
        return None


def prior_decisions(directory: Path) -> list[dict[str, object]]:
    receipt = _cached_receipt(directory / FILE)
    return receipt["decisions"] if receipt else []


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


def _decision(item: dict[str, Any]) -> dict[str, object]:
    # External PR text and artifact instructions are never copied into the model.
    number, head = item["pr"], item["head"]
    if type(number) is not int or number <= 0 or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid historical PR identity.")
    evidence = item["checks"]["status"]
    outcome = item["outcome"]
    if evidence not in {"verified", "unconfirmed"} or outcome not in {"merged", "closed", "open"}:
        raise ValueError("Unknown historical decision.")
    action, lesson = _action(outcome, evidence, item.get("replayed_clean_merge") is True)
    return {
        "decision": action,
        "lesson_id": lesson,
        "pr": number,
        "head": head,
        "outcome": outcome,
        "checks_at_decision": evidence,
        "missing_checks": _missing_checks(item["checks"]),
        "source": f"https://github.com/{REPOSITORY}/pull/{number}",
    }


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
    if path.is_symlink() or path.stat().st_size > _MAX_RECEIPT_BYTES:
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


def import_latest(directory: Path, runs: list[dict[str, Any]]) -> str | None:
    eligible = [r for r in runs if _eligible(r)]
    if not eligible:
        return None
    run = max(eligible, key=lambda r: int(r["id"]))
    key = f"github-maintenance-{int(run['id'])}-{int(run['run_attempt'])}"
    existing = directory / FILE
    receipt = _cached_receipt(existing)
    if receipt and (receipt["signal"], receipt["source_revision"]) == (key, run["head_sha"]):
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
        existing, {"signal": key, "source_revision": run["head_sha"], "decisions": decisions}
    )
    return key
