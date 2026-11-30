"""Attribute GitHub Checks evidence to the reviewed PR head and its decision time."""

from __future__ import annotations

import json
import subprocess

JOBS = {"macos", "inspection (ubuntu-latest)", "inspection (windows-latest)"}


def api(endpoint):
    result = subprocess.run(
        ["gh", "api", endpoint], text=True, capture_output=True, check=True, timeout=45
    )
    return json.loads(result.stdout)


def checks_at_decision(repo, pr):
    number = int(pr["number"])
    head = pr["head"]["sha"]
    cutoff = pr.get("merged_at") or pr.get("closed_at")
    runs = api(
        f"repos/{repo}/actions/workflows/checks.yml/runs?head_sha={head}&event=pull_request&per_page=100"
    )
    # Earlier versions required macOS only. Today's matrix is deliberately not inferred
    # retroactively as historical proof when there is no matching complete run.
    linked_jobs = None
    for run in sorted(
        runs["workflow_runs"], key=lambda item: (item["created_at"], item["id"]), reverse=True
    ):
        if (
            run["head_sha"] != head
            or run["event"] != "pull_request"
            or (cutoff and run["updated_at"] > cutoff)
            or (run["head_repository"] or {}).get("full_name") != pr["head"]["repo"]["full_name"]
            or run["head_branch"] != pr["head"]["ref"]
            or (
                run["pull_requests"]
                and not any(link["number"] == number for link in run["pull_requests"])
            )
        ):
            continue
        jobs = api(f"repos/{repo}/actions/runs/{int(run['id'])}/jobs?filter=latest&per_page=100")
        if not run["pull_requests"]:
            if linked_jobs is None:
                check_data = subprocess.check_output(
                    [
                        "gh",
                        "pr",
                        "view",
                        str(number),
                        "--repo",
                        repo,
                        "--json",
                        "statusCheckRollup",
                    ],
                    text=True,
                    timeout=45,
                )
                linked_jobs = {
                    item.get("detailsUrl") for item in json.loads(check_data)["statusCheckRollup"]
                }
            if not any(job.get("html_url") in linked_jobs for job in jobs["jobs"]):
                continue
        if run["conclusion"] != "success":
            break
        completed = set()
        for job in jobs["jobs"]:
            if (
                job.get("runner_id")
                and job["conclusion"] == "success"
                and job.get("completed_at")
                and (not cutoff or job["completed_at"] <= cutoff)
                and any(
                    step.get("conclusion") == "success"
                    and step["name"].startswith(
                        ("Run python -m unittest", "Run beaverloop inspect")
                    )
                    for step in job.get("steps", [])
                )
            ):
                completed.add(job["name"])
        if (
            jobs["total_count"] == len(jobs["jobs"])
            and JOBS <= completed
            and all(job["conclusion"] == "success" for job in jobs["jobs"])
        ):
            return {"status": "verified", "run": run["html_url"], "jobs": sorted(completed)}
        break
    return {
        "status": "unconfirmed",
        "reason": "No complete run of the current required matrix before the decision on this exact head.",
    }


def record(repo, pr):
    result = {
        "pr": int(pr["number"]),
        "head": pr["head"]["sha"],
        "base": pr["base"]["sha"],
        "outcome": "merged" if pr.get("merged_at") else pr["state"],
        "merged_at": pr.get("merged_at"),
        "merge_commit": pr["merge_commit_sha"] if pr.get("merged_at") else None,
        "source": pr["html_url"],
    }
    if not pr["head"].get("repo"):
        result["checks"] = {
            "status": "unconfirmed",
            "reason": "Source repository no longer available.",
        }
    else:
        result["checks"] = checks_at_decision(repo, pr)
    return result
