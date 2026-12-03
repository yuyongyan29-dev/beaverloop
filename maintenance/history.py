"""Attribute the exact workflow steps and attempt available when a PR was decided."""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from datetime import UTC, datetime
from functools import cache

INSPECTION = (
    "Run beaverloop inspect . --json",
    "Run python -m unittest discover -s tests -p test_inspection.py -v",
    "Run python -m unittest discover -s tests -p test_architecture.py -v",
)
LINUX = "inspection (ubuntu-latest)"
LINUX_TRIAL = "Run isolated Linux trials as the runner user"
JOBS = {
    "macos": (
        "Run python -m mypy src",
        "Run python -m ruff check",
        "Run python -m unittest discover -s tests -v",
    ),
    LINUX: INSPECTION,
    "inspection (windows-latest)": INSPECTION,
}


class MissingEvidence(ValueError):
    pass


def api(endpoint):
    result = subprocess.run(
        ["gh", "api", endpoint], text=True, capture_output=True, check=True, timeout=45
    )
    return json.loads(result.stdout)


def instant(value):
    if not isinstance(value, str):
        raise MissingEvidence("A required timestamp is absent.")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise MissingEvidence("A required timestamp has no time zone.")
    return stamp


def attached_runs(repo, pr):
    """Empty workflow PR links require a unique GitHub association and a PR check receipt."""
    if not pr["head"].get("repo"):
        raise MissingEvidence("No explicit PR association survives for the deleted source.")
    head = pr["head"]["sha"]
    related = api(f"repos/{repo}/commits/{head}/pulls?per_page=100")
    if len(related) != 1 or related[0]["number"] != pr["number"]:
        raise MissingEvidence("The head has no unique PR association.")
    result = subprocess.check_output(
        ["gh", "pr", "view", str(pr["number"]), "--repo", repo, "--json", "statusCheckRollup"],
        text=True,
        timeout=45,
    )
    pattern = re.compile(rf"https://github\.com/{re.escape(repo)}/actions/runs/(\d+)/job/\d+")
    receipts = (item.get("detailsUrl") or "" for item in json.loads(result)["statusCheckRollup"])
    return {int(match[1]) for url in receipts if (match := pattern.fullmatch(url))}


def same_source(run, pr):
    source = pr["head"].get("repo") or {}
    observed = run.get("head_repository") or {}
    return run["head_branch"] == pr["head"]["ref"] and (
        not source or source.get("full_name") == observed.get("full_name")
    )


def belongs(run, pr, linked):
    if run["head_sha"] != pr["head"]["sha"] or run["event"] != "pull_request":
        return False
    if not same_source(run, pr):
        return False
    if links := run["pull_requests"]:
        return any(item["number"] == pr["number"] for item in links)
    if run["id"] not in linked():
        raise MissingEvidence("The workflow has no confirmed association with this PR.")
    return True


def read_attempt(repo, run, number):
    run_id = int(run["id"])
    endpoint = f"repos/{repo}/actions/runs/{run_id}/attempts/{number}"
    attempt = api(endpoint)
    identity = ("id", "head_sha", "event")
    if attempt["run_attempt"] != number or any(attempt[k] != run[k] for k in identity):
        raise MissingEvidence("The returned attempt does not match the selected workflow.")
    start = instant(attempt.get("run_started_at") or (run["created_at"] if number == 1 else None))
    return start, run_id, number, endpoint, attempt


def decision_attempt(repo, run, cutoff):
    """Reruns share the original creation time. Read each attempt's own start and conclusion."""
    number = int(run["run_attempt"])
    if number < 1:
        raise MissingEvidence("The workflow attempt number is absent.")
    for n in range(number, max(0, number - 20), -1):
        attempt = read_attempt(repo, run, n)
        if cutoff is None or attempt[0] <= cutoff:
            return attempt
    if number > 20:
        raise MissingEvidence("The available attempt history exceeds the inspection limit.")
    return None


def latest_attempt(repo, pr, cutoff):
    head = pr["head"]["sha"]
    data = api(
        f"repos/{repo}/actions/workflows/checks.yml/runs?head_sha={head}&event=pull_request&per_page=100"
    )
    if data["total_count"] != len(data["workflow_runs"]):
        raise MissingEvidence("The workflow run list is incomplete.")

    @cache
    def linked():
        return attached_runs(repo, pr)

    attempts = []
    for run in data["workflow_runs"]:
        if cutoff and instant(run["created_at"]) > cutoff:
            continue
        if belongs(run, pr, linked):
            attempt = decision_attempt(repo, run, cutoff)
            if attempt:
                attempts.append(attempt)
    return newest_unambiguous(attempts)


def newest_unambiguous(attempts):
    if not attempts:
        raise MissingEvidence("No associated workflow attempt exists at the decision time.")
    ranked = sorted(attempts, key=lambda item: item[0], reverse=True)
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        raise MissingEvidence("The latest workflow attempts have indistinguishable start times.")
    return ranked[0]


def completed_within(row, start, end):
    if row.get("status") != "completed":
        return False
    try:
        began = instant(row.get("started_at"))
        finished = instant(row.get("completed_at"))
    except ValueError:
        return False
    return start <= began <= finished <= end


def successful_steps(job, required):
    start, end = instant(job["started_at"]), instant(job["completed_at"])
    counts = Counter(step["name"] for step in job["steps"])
    unique = {name for name in required if counts[name] == 1}
    return {
        step["name"]
        for step in job["steps"]
        if step["name"] in unique and step.get("conclusion") == "success" and completed_within(step, start, end)
    }


@cache
def linux_trials_at_base(repo, sha):
    """Linux trial receipts became mandatory with the versioned test runner on the base branch."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise MissingEvidence("The historical base commit is unknown.")
    tree = api(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if tree["truncated"]:
        raise MissingEvidence("The historical base tree for the Linux trial policy is incomplete.")
    return any(
        entry["path"] == "maintenance/linux_trials.py" and entry["type"] == "blob"
        for entry in tree["tree"]
    )


def _required_steps(name, job, linux_required):
    required = JOBS[name]
    if name == LINUX and (linux_required or any(s["name"] == LINUX_TRIAL for s in job["steps"])):
        return (*required, LINUX_TRIAL)
    return required


def missing_job_receipt(job, start, end):
    if not job.get("runner_id"):
        return "completed job on a runner"
    if completed_within(job, start, end):
        return None
    if job.get("conclusion") == "success" and completed_within(
        job, datetime.min.replace(tzinfo=UTC), start
    ):
        return "successful receipt from an earlier attempt"
    return "completed job on a runner"


def missing_steps(name, jobs, start, end, linux_required):
    matches = [job for job in jobs if job["name"] == name]
    if len(matches) != 1:
        return [f"{name}: unique job receipt"]
    job = matches[0]
    if gap := missing_job_receipt(job, start, end):
        return [f"{name}: {gap}"]
    required = _required_steps(name, job, linux_required)
    successes = successful_steps(job, required)
    return [f"{name}: {step}" for step in required if step not in successes]


def missing_jobs(endpoint, start, end, linux_required):
    data = api(f"{endpoint}/jobs?per_page=100")
    jobs = data["jobs"]
    if data["total_count"] != len(jobs):
        return ["A complete set of jobs from the selected attempt."]
    missing = [item for name in JOBS for item in missing_steps(name, jobs, start, end, linux_required)]
    failed = {job["name"] for job in jobs if job["conclusion"] != "success"}
    missing.extend(f"{name}: job did not succeed" for name in sorted(failed.intersection(JOBS)))
    if failed.difference(JOBS):
        missing.append("Another job from this attempt did not succeed.")
    return missing


def attempt_receipt(repo, selection, cutoff, base):
    start, run_id, n, endpoint, attempt = selection
    url = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{n}"
    if attempt["status"] != "completed":
        pending = {
            "queued": "The latest applicable attempt is still queued.",
            "in_progress": "The latest applicable attempt is still running.",
        }
        return unconfirmed(
            [pending.get(attempt["status"], "Completion of the latest applicable attempt is unconfirmed.")],
            url,
        )
    end = instant(attempt["updated_at"])
    if end < start or (cutoff is not None and end > cutoff):
        return unconfirmed(["The attempt had no successful conclusion by the decision time."], url)
    linux_required = cutoff is None or linux_trials_at_base(repo, base)
    missing = missing_jobs(endpoint, start, end, linux_required)
    if attempt["conclusion"] != "success":
        missing.append("The latest applicable attempt did not complete successfully.")
    if missing:
        return unconfirmed(missing, url)
    return {"status": "verified", "run": url, "jobs": sorted(JOBS), "missing": []}


def unconfirmed(missing, run=None):
    result = {
        "status": "unconfirmed",
        "reason": "Missing evidence: " + ", ".join(missing),
        "missing": missing,
    }
    if run:
        result["run"] = run
    return result


def checks_at_decision(repo, pr):
    try:
        when = pr.get("merged_at") or pr.get("closed_at")
        if pr.get("state") == "closed" and not when:
            raise MissingEvidence("The decision timestamp for this closed PR is absent.")
        cutoff = instant(when) if when else None
        return attempt_receipt(repo, latest_attempt(repo, pr, cutoff), cutoff, pr["base"]["sha"])
    except MissingEvidence as error:
        return unconfirmed([str(error)])
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return unconfirmed(["Complete GitHub workflow, association and timestamp records."])


def lesson_decision(checks, merged, replayed):
    if checks["status"] != "verified":
        return "hold", "hold-incomplete-platform-check", "missing-check-evidence-at-decision"
    if merged and replayed:
        return "merge", "merge-reviewed-head", "verified-checks-and-replayed-clean-merge"
    return "review", "review-checks-without-policy", "verified-checks-without-clean-merge-proof"


def record(repo, pr, replay=None, *, checks=None):
    number = int(pr["number"])
    source = f"https://github.com/{repo}/pull/{number}"
    head = pr["head"]["sha"]
    merged = bool(pr.get("merged_at"))
    if checks is None:
        checks = checks_at_decision(repo, pr)
    replayed = bool(merged and checks["status"] == "verified" and replay and replay(pr))
    decision, lesson, condition = lesson_decision(checks, merged, replayed)
    return {
        "pr": number,
        "head": head,
        "base": pr["base"]["sha"],
        "outcome": "merged" if merged else pr["state"],
        "merged_at": pr.get("merged_at"),
        "merge_commit": pr["merge_commit_sha"] if merged else None,
        "source": source,
        "checks": checks,
        "replayed_clean_merge": replayed,
        "lesson_candidate": {
            "lesson_id": lesson,
            "decision": decision,
            "condition": condition,
            "missing_evidence": checks["missing"],
            "pr": number,
            "head": head,
            "sources": [source, checks["run"]] if "run" in checks else [source],
        },
    }
