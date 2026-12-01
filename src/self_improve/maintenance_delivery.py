"""Pass the scheduling service's cleanup delivery evidence to the next trial round."""

from __future__ import annotations

import re
import stat
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .maintenance_feed import MAINTENANCE_SIGNAL, REPOSITORY, prior_run
from .project import LoopError, read_json, write_json

FILE = "repository-cleanup.json"
_PULL = re.compile(rf"https://github\.com/{REPOSITORY}/pull/([1-9][0-9]*)")
_SHA = re.compile(r"[0-9a-f]{40}")
_NO_DELIVERY = ("no-safe-fix", "no-new-cleanup", "already-proposed")
_PR_STATES = ("open", "closed", "merged")
_SUMMARY_FIELDS = {"status_at_delivery", "run", "base"}
_PR_FIELDS = {"pr", "source", "branch", "delivered_head", "current_head", "current_state"}


def _read(path: Path, limit: int) -> dict[str, Any]:
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
        raise ValueError("Unexpected cleanup receipt file.")
    data = read_json(path)
    if not isinstance(data, dict):
        raise TypeError("Expected an object for the cleanup receipt.")
    return data


def _cached(directory: Path) -> dict[str, Any]:
    try:
        return _read(directory / FILE, 8_192)
    except (OSError, TypeError, ValueError, RecursionError):
        return {}


def _run_url(signal: str) -> str:
    identifier, _, attempt = signal.removeprefix("github-maintenance-").partition("-")
    return f"https://github.com/{REPOSITORY}/actions/runs/{identifier}/attempts/{attempt}"


def _same_cleanup_branch(branch: object, base: str) -> bool:
    return isinstance(branch, str) and bool(
        re.fullmatch(rf"maintenance/cleanup-{base[:12]}-[0-9a-f]{{12}}", branch)
    )


def _cached_pr(evidence: dict[str, Any], receipt: dict[str, Any], base: str) -> bool:
    if receipt.get("status") not in _PR_STATES:
        return False
    source = _PULL.fullmatch(str(receipt.get("pr")))
    if not source:
        return False
    number = evidence.get("pr")
    delivered = evidence.get("delivered_head")
    expected = (int, int(source[1]), source[0], receipt.get("head"))
    return (
        (type(number), number, evidence.get("source"), delivered) == expected
        and all(
            isinstance(head, str) and _SHA.fullmatch(head)
            for head in (delivered, evidence.get("current_head"))
        )
        and evidence.get("current_state") in _PR_STATES
        and _same_cleanup_branch(evidence.get("branch"), base)
    )


def _matches_receipt(evidence: dict[str, Any], receipt: object, base: str) -> bool:
    fields = evidence.keys() - {"inherited"}
    status = evidence.get("status_at_delivery")
    if receipt is None:
        return (fields, status) == (_SUMMARY_FIELDS, "unconfirmed")
    if not isinstance(receipt, dict) or receipt.get("base") != base:
        return False
    if status == "delivered":
        return fields == _SUMMARY_FIELDS | _PR_FIELDS and _cached_pr(evidence, receipt, base)
    return fields == _SUMMARY_FIELDS and status in _NO_DELIVERY and receipt.get("status") == status


def _cached_evidence(
    cache: dict[str, Any], run: tuple[str, str] | None
) -> dict[str, object]:
    if run is None:
        return {}
    signal, base = run
    evidence = cache.get("evidence")
    if not isinstance(evidence, dict):
        return {}
    actual = (
        cache.get("signal"), evidence.get("run"), evidence.get("base"),
        type(evidence.get("inherited", False)),
    )
    if actual != (signal, _run_url(signal), base, bool):
        return {}
    if not _matches_receipt(evidence, cache.get("receipt"), base):
        return {}
    return evidence


def prior_cleanup(directory: Path) -> dict[str, object]:
    return _cached_evidence(_cached(directory), prior_run(directory))


def inherit_cleanup(previous: Path, current: Path) -> None:
    cache = _cached(previous)
    evidence = _cached_evidence(cache, prior_run(previous))
    if evidence and evidence["status_at_delivery"] != "unconfirmed":
        write_json(current / FILE, {**cache, "evidence": {**evidence, "inherited": True}})


def _download(identifier: str, attempt: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(
            [
                "gh", "run", "download", identifier, "--repo", REPOSITORY,
                "--name", f"cleanup-delivery-{identifier}-{attempt}", "--dir", folder,
            ],
            check=True,
            timeout=45,
            capture_output=True,
        )
        return _read(Path(folder) / "delivery.json", 512_000)


def _pr_details(
    delivered: dict[str, Any], base: str, read_pr: Callable[[str], Any]
) -> dict[str, object]:
    url = _PULL.fullmatch(delivered["pr"])
    head = delivered["head"]
    if not url or not _SHA.fullmatch(head):
        raise ValueError("Invalid cleanup PR or commit.")
    number = url[1]
    pr = read_pr(f"repos/{REPOSITORY}/pulls/{number}")
    branch = pr["head"]["ref"]
    return _pr_evidence(pr, int(number), branch, base, head)


def _pr_evidence(pr: dict[str, Any], number: int, branch: str, base: str, head: str) -> dict[str, object]:
    expected = (number, "main", REPOSITORY)
    actual = (pr["number"], pr["base"]["ref"], pr["head"]["repo"]["full_name"])
    current = pr["head"]["sha"]
    if actual != expected or not _same_cleanup_branch(branch, base):
        raise ValueError("Cleanup PR does not match the originating run.")
    if not _SHA.fullmatch(current) or pr["state"] not in {"open", "closed"}:
        raise ValueError("Unexpected cleanup PR state or head.")
    return {
        "status_at_delivery": "delivered",
        "pr": number,
        "branch": branch,
        "delivered_head": head,
        "current_head": current,
        "current_state": "merged" if pr["merged_at"] else pr["state"],
        "source": f"https://github.com/{REPOSITORY}/pull/{number}",
    }


def _verify_cleanup_parent(head: str, base: str, read_api: Callable[[str], Any]) -> None:
    if not _SHA.fullmatch(head):
        raise ValueError("Invalid cleanup commit.")
    commit = read_api(f"repos/{REPOSITORY}/commits/{head}")
    if commit["sha"] != head or [parent["sha"] for parent in commit["parents"]] != [base]:
        raise ValueError("Cleanup commit does not have the run's baseline as its parent.")


def _receipt_fields(
    receipt: dict[str, Any], base: str, read_api: Callable[[str], Any]
) -> dict[str, Any]:
    status = receipt["status"]
    if status in _PR_STATES and "base" not in receipt:
        # The first delivery format carried the commit but omitted its full baseline.
        _verify_cleanup_parent(receipt["head"], base, read_api)
    elif receipt.get("base") != base:
        raise ValueError("Cleanup delivery did not match the originating run.")
    if status in _PR_STATES:
        return {"status": status, "base": base, "pr": receipt["pr"], "head": receipt["head"]}
    if status in _NO_DELIVERY:
        return {"status": status, "base": base}
    raise ValueError("Unexpected cleanup delivery status.")


def _delivery_evidence(
    delivered: dict[str, Any], base: str, read_pr: Callable[[str], Any]
) -> dict[str, object]:
    if delivered["status"] in _PR_STATES:
        return _pr_details(delivered, base, read_pr)
    return {"status_at_delivery": delivered["status"]}


def refresh_cleanup(
    directory: Path, signal: str, base: str, read_api: Callable[[str], Any]
) -> None:
    identity = MAINTENANCE_SIGNAL.fullmatch(signal)
    if not identity or not _SHA.fullmatch(base):
        return
    identifier, attempt = identity.groups()
    cache = _cached(directory)
    delivered: dict[str, Any] | None
    try:
        cached_receipt = cache.get("receipt") if _cached_evidence(cache, (signal, base)) else None
        delivered = _receipt_fields(cached_receipt or _download(identifier, attempt), base, read_api)
        evidence = _delivery_evidence(delivered, base, read_api)
    except (OSError, ValueError, TypeError, KeyError, LoopError, RecursionError, subprocess.SubprocessError):
        evidence = {"status_at_delivery": "unconfirmed"}
        delivered = None
    evidence["run"] = _run_url(signal)
    evidence["base"] = base
    result = {"signal": signal, "receipt": delivered, "evidence": evidence}
    if result != cache:
        write_json(directory / FILE, result)
