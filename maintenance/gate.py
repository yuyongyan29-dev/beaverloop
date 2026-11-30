"""Check an exact proposed head against main's trusted rules before a maintainer merges it."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from history import api, checks_at_decision

REPO = "yuyongyan29-dev/beaverloop"


def run(*args, cwd):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=120).strip()


def current_approval(root, pr):
    reviews = api(f"{root}/pulls/{pr['number']}/reviews?per_page=100")
    if len(reviews) >= 100:
        return False, True
    votes = {}
    for review in reviews:
        if review["state"] not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        login = review["user"]["login"]
        if login != pr["user"]["login"] and review["author_association"] in {
            "OWNER",
            "MEMBER",
            "COLLABORATOR",
        }:
            votes[login] = review
    if any(r["state"] == "CHANGES_REQUESTED" for r in votes.values()):
        return False, True
    return any(
        r["state"] == "APPROVED"
        and r["commit_id"] == pr["head"]["sha"]
        and api(f"{root}/collaborators/{login}/permission")["permission"]
        in {"admin", "maintain", "write"}
        for login, r in votes.items()
    ), False


def verdict(number, head):
    root = f"repos/{REPO}"
    pr = api(f"{root}/pulls/{number}")
    if (
        pr["state"] != "open"
        or pr["draft"]
        or pr["base"]["repo"]["full_name"] != REPO
        or pr["base"]["ref"] != "main"
        or pr["head"]["sha"] != head
        or not re.fullmatch("[0-9a-f]{40}", head)
    ):
        return "hold", "PR, main branch or proposed head does not match."
    base = pr["base"]["sha"]
    trusted = HERE.parent
    if run("git", "rev-parse", "HEAD", cwd=trusted) != base or run(
        "git", "status", "--porcelain", cwd=trusted
    ):
        return "hold", "Run this check from a clean checkout of the current trusted main."
    with tempfile.TemporaryDirectory() as tmp:
        objects = Path(tmp) / "objects"
        run("git", "init", "--bare", str(objects), cwd=trusted)
        run(
            "git",
            "fetch",
            "--quiet",
            "--no-tags",
            f"https://github.com/{REPO}.git",
            "refs/heads/main:refs/heads/base",
            f"refs/pull/{number}/head:refs/heads/proposal",
            cwd=objects,
        )
        if (
            run("git", "rev-parse", "base", cwd=objects) != base
            or run("git", "rev-parse", "proposal", cwd=objects) != head
        ):
            return "hold", "The base or contribution changed during review."
        if run("git", "merge-base", head, base, cwd=objects) != base:
            return "hold", "Update the contribution onto current main and rerun its checks."
        output = Path(tmp) / "scan.json"
        check = subprocess.run(
            [
                sys.executable,
                "-I",
                str(HERE / "audit.py"),
                "--repo",
                str(objects),
                "--base",
                base,
                "--head",
                head,
                "--output",
                str(output),
            ],
            check=False,
            timeout=180,
        )
        scan = json.loads(output.read_text())
    if (
        check.returncode not in {0, 1}
        or not scan["complete"]
        or any(f["severity"] == "block" for f in scan["findings"])
    ):
        return "hold", "Scan incomplete or a blocking change requires correction."
    ci = checks_at_decision(REPO, pr)
    if ci["status"] != "verified":
        return "hold", ci["reason"]
    approved, unresolved = current_approval(root, pr)
    if unresolved:
        return "hold", "Resolve outstanding review decisions on the contribution."
    if scan["findings"] and not approved:
        return (
            "review",
            "The current head contains new maintenance debt or changes a trusted path. Independent maintainer review is required.",
        )
    latest = api(f"{root}/pulls/{number}")
    if (
        latest["head"]["sha"] != head
        or latest["base"]["sha"] != base
        or latest["state"] != "open"
        or latest.get("mergeable") is not True
        or latest.get("mergeable_state") != "clean"
    ):
        return "hold", "The reviewed state has changed or GitHub does not report a clean merge."
    return "merge", ci["run"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument(
        "--merge",
        action="store_true",
        help="Merge this exact head only after the check returns merge.",
    )
    args = parser.parse_args()
    decision, reason = verdict(args.number, args.head)
    print(
        json.dumps({"decision": decision, "reason": reason, "head": args.head}, ensure_ascii=False)
    )
    if decision != "merge":
        raise SystemExit(1)
    if args.merge:
        subprocess.run(
            [
                "gh",
                "pr",
                "merge",
                str(args.number),
                "--repo",
                REPO,
                "--squash",
                "--match-head-commit",
                args.head,
            ],
            check=True,
            timeout=90,
        )
        final = api(f"repos/{REPO}/pulls/{args.number}")
        if not final["merged_at"] or final["head"]["sha"] != args.head:
            raise SystemExit("GitHub has not confirmed the reviewed head was merged.")
        print(final["merge_commit_sha"])
