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
_COVERAGE_KEYS = ("python_entries", "python_scanned", "python_gaps", "other_entries")
_CACHE_SCHEMA = 1
MAINTENANCE_SIGNAL = re.compile(r"github-maintenance-([1-9][0-9]{0,19})-([1-9][0-9]{0,5})")
_REVISION = re.compile(r"[0-9a-f]{40}")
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

_MAX_RECEIPT_BYTES = 512_000


class MaintenanceReceipt(TypedDict):
    signal: str
    source_revision: str
    decisions: list[dict[str, object]]
    scan_coverage: dict[str, int] | None


def _cached_decision(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        missing_checks, missing_receipts = value["missing_checks"], value["missing_receipts"]
        if not isinstance(missing_checks, list) or not isinstance(missing_receipts, list):
            return False
        if any(not isinstance(check, str) for check in missing_checks):
            return False
        reasons = list(missing_checks)
        for category in missing_receipts:
            reasons.append({
                "pull-request-association": min(_ASSOCIATION_GAPS),
                "same-attempt-jobs": min(_EARLIER_ATTEMPT_GAPS),
            }[category])
        canonical = _decision({
            "pr": value["pr"],
            "head": value["head"],
            "outcome": value["outcome"],
            "checks": {
                "status": value["checks_at_decision"],
                "missing": reasons,
                "run": value.get("check_attempt"),
            },
            "replayed_clean_merge": value["decision"] == "merge",
        })
    except (KeyError, TypeError, ValueError):
        return False
    canonical["missing_checks"] = _missing_checks({"missing": missing_checks})
    return value == canonical


def _receipt_identity(signal: object, revision: object) -> tuple[str, str] | None:
    if not isinstance(signal, str) or not MAINTENANCE_SIGNAL.fullmatch(signal):
        return None
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        return None
    return signal, revision


def _receipt(data: object) -> MaintenanceReceipt | None:
    if not isinstance(data, dict) or data.get("schema") != _CACHE_SCHEMA:
        return None
    run = _receipt_identity(data.get("signal"), data.get("source_revision"))
    if run is None:
        return None
    decisions = data.get("decisions")
    if not isinstance(decisions, list) or len(decisions) > 20 or not all(map(_cached_decision, decisions)):
        return None
    return {
        "signal": run[0],
        "source_revision": run[1],
        "decisions": decisions,
        "scan_coverage": _checked_coverage(data.get("scan_coverage")),
    }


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


def prior_run(directory: Path) -> tuple[str, str] | None:
    if receipt := _cached_receipt(directory / FILE):
        return receipt["signal"], receipt["source_revision"]
    return None


def inherit_decisions(previous: Path, current: Path) -> None:
    """Retain the last verified report before the successor can process its first event."""
    if receipt := _cached_receipt(previous / FILE):
        write_json(current / FILE, {"schema": _CACHE_SCHEMA, **receipt})


def _checked_coverage(value: object) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    counts: dict[str, int] = {}
    for name in _COVERAGE_KEYS:
        count = value.get(name)
        if type(count) is not int or count < 0:
            return None
        counts[name] = count
    if counts["python_scanned"] + counts["python_gaps"] != counts["python_entries"]:
        return None
    return counts


def prior_scan_coverage(directory: Path) -> dict[str, object] | None:
    receipt = _cached_receipt(directory / FILE)
    if not receipt or receipt["scan_coverage"] is None:
        return None
    return {"source_revision": receipt["source_revision"], **receipt["scan_coverage"]}


def _head_coverage(report: dict[str, Any]) -> dict[str, int] | None:
    coverage = report.get("coverage")
    if not isinstance(coverage, dict):
        return None
    return _checked_coverage(coverage.get("head"))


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
        "Run isolated Linux trials as the runner user",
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


def _read_run_evidence(run: dict[str, Any]) -> dict[str, object]:
    try:
        with tempfile.TemporaryDirectory() as temp:
            report = _read_artifact(run, Path(temp))
        return {
            "decisions": [_decision(item) for item in report["history"][:20]],
            "scan_coverage": _head_coverage(report),
        }
    except (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError) as exc:
        raise LoopError(
            "Cannot confirm the GitHub maintenance report. Retry on the next poll."
        ) from exc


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
    identity = {"schema": _CACHE_SCHEMA, "signal": key, "source_revision": run["head_sha"]}
    if receipt:
        write_json(existing, {**identity, "status": "unconfirmed"})
    write_json(existing, {**identity, **_read_run_evidence(run)})
    return key
