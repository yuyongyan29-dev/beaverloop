"""Check an immutable PR against trusted main and optionally perform its ordinary GitHub squash."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
from history import JOBS, api, checks_at_decision

REPO = "yuyongyan29-dev/beaverloop"
ROOT = f"repos/{REPO}"
OWNER = REPO.partition("/")[0].casefold()
STRUCTURE = {"complex-function", "import-cycle"}
REVIEWABLE = {
    "dynamic-execution",
    "shell-execution",
    "trusted-path",
    "network-access",
    "credential-access",
}


class Hold(Exception):
    """The requested transition has not been established."""


class NeedReview(Hold):
    pass


@dataclass(frozen=True)
class Receipt:
    number: int
    base: str
    head: str
    tree: str
    review_needed: bool
    run_url: str
    owner_authorized: bool = False


def run(*args, cwd=HERE):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=120).strip()


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def pull(number):
    return api(f"{ROOT}/pulls/{number}")


def identity(pr):
    return pr["number"], pr["base"]["repo"]["full_name"], pr["base"]["ref"], pr["head"]["sha"]


def check_open(pr, number, head):
    if identity(pr) != (number, REPO, "main", head):
        raise Hold("The PR, destination or proposed head changed.")
    if pr["state"] != "open" or pr.get("draft") is not False:
        raise Hold("An open, non-draft contribution is required.")


def check_clean(pr, receipt):
    check_open(pr, receipt.number, receipt.head)
    if pr["base"]["sha"] != receipt.base or pr.get("mergeable") is not True:
        raise Hold("The base changed or GitHub has not confirmed mergeability.")
    if pr.get("mergeable_state") != "clean":
        raise Hold("GitHub does not report a clean merge for this exact contribution.")


def git_ref():
    return api(f"{ROOT}/git/ref/heads/main")["object"]["sha"]


def object_tree(objects, base, head):
    if run("git", "rev-parse", "base", cwd=objects) != base:
        raise Hold("The fetched base changed.")
    if run("git", "rev-parse", "proposal", cwd=objects) != head:
        raise Hold("The fetched contribution changed.")
    parents = run("git", "show", "-s", "--format=%P", head, cwd=objects).split()
    if parents != [base]:
        raise Hold("The contribution must be one ordinary commit directly above the reviewed main.")
    return run("git", "rev-parse", f"{head}^{{tree}}", cwd=objects)


def check_findings(findings):
    if any(row["rule"] in STRUCTURE for row in findings):
        raise Hold("New or worsened structural debt must be corrected before merge.")
    if any((row["rule"] not in REVIEWABLE or row["severity"] != "review") for row in findings):
        raise Hold("A blocking finding must be corrected before merge.")


def scan_review(scan, status, base, head):
    if status not in {0, 1} or scan["complete"] is not True:
        raise Hold("The committed-source scan was incomplete.")
    if (scan["base"], scan["head"]) != (base, head):
        raise Hold("The scan results belong to different commits.")
    findings = scan["findings"]
    check_findings(findings)
    if bool(findings) != bool(status):
        raise Hold("The scan exit status disagrees with its findings.")
    return bool(findings)


def inspect_proposal(number, base, head):
    trusted = HERE.parent
    if run("git", "rev-parse", "HEAD", cwd=trusted) != base or run(
        "git", "status", "--porcelain", cwd=trusted
    ):
        raise Hold("Run from a clean checkout of current trusted main.")
    with tempfile.TemporaryDirectory() as directory:
        objects = Path(directory) / "objects"
        run("git", "init", "--bare", "--template=", str(objects), cwd=trusted)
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
        tree = object_tree(objects, base, head)
        output = Path(directory) / "audit.json"
        proc = subprocess.run(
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
        return tree, scan_review(json.loads(output.read_text()), proc.returncode, base, head)


def latest_votes(number):
    votes = {}
    for page in range(1, 11):
        reviews = api(f"{ROOT}/pulls/{number}/reviews?per_page=100&page={page}")
        for review in reviews:
            if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                login = review["user"]["login"].casefold()
                # GitHub returns reviews in chronological order across these pages.
                votes[login] = review
        if len(reviews) < 100:
            return votes
    raise Hold("The complete review history could not be verified.")


def approval(pr, head):
    author = pr["user"]["login"].casefold()
    approved = False
    for login, vote in latest_votes(pr["number"]).items():
        if login == author or vote["state"] == "DISMISSED" or not maintainer(login, vote):
            continue
        if vote["state"] == "CHANGES_REQUESTED":
            raise Hold("The latest effective review still requests changes.")
        if vote["commit_id"] == head:
            approved = True
    return approved


def maintainer(login, vote):
    if vote["user"].get("type") != "User":
        return False
    permission = api(f"{ROOT}/collaborators/{quote(login, safe='')}/permission")
    return permission["permission"] in {"admin", "maintain", "write"}


def check_votes(pr, receipt):
    approved = approval(pr, receipt.head)
    if receipt.owner_authorized:
        check_solo_owner(pr)
    elif receipt.review_needed and not approved:
        raise NeedReview("An independent maintainer must approve the exact proposed head.")


def check_solo_owner(pr):
    if pr["user"]["login"].casefold() != OWNER or api("user")["login"].casefold() != OWNER:
        raise Hold("Owner authorization requires both an owner-authored PR and the owner account.")
    collaborators = api(f"{ROOT}/collaborators?affiliation=all&per_page=100")
    if len(collaborators) >= 100:
        raise Hold("The complete repository collaborator list could not be verified.")
    writers = {person["login"].casefold() for person in collaborators if person["permissions"]["push"]}
    if writers != {OWNER}:
        raise Hold("Owner authorization is available only while the owner is the sole writer.")


def passed(item):
    if item.get("__typename") == "CheckRun":
        return item.get("status") == "COMPLETED" and item.get("conclusion") == "SUCCESS"
    return item.get("__typename") == "StatusContext" and item.get("state") == "SUCCESS"


def check_names(rows, expected):
    names = {row.get("name") or row.get("context") for row in rows}
    if not expected or not expected <= names:
        raise Hold("Some named tests are absent from the PR result.")
    if not all(passed(row) for row in rows):
        raise Hold("Every reported PR check must finish successfully.")


def check_rollup(number, head, expected):
    data = json.loads(
        run(
            "gh",
            "pr",
            "view",
            str(number),
            "--repo",
            REPO,
            "--json",
            "headRefOid,statusCheckRollup",
        )
    )
    rows = data["statusCheckRollup"]
    if data["headRefOid"] != head or len(rows) >= 100:
        raise Hold("The complete PR check list for this exact head was not established.")
    check_names(rows, expected)


def verified_ci(pr):
    ci = checks_at_decision(REPO, pr)
    if ci["status"] != "verified":
        raise Hold(ci["reason"])
    check_rollup(pr["number"], pr["head"]["sha"], set(ci["jobs"]))
    return ci["run"]


def assess(number, head, owner_authorized=False):
    if number < 1 or not valid_sha(head):
        raise Hold("A positive PR number and a full commit ID are required.")
    pr = pull(number)
    check_open(pr, number, head)
    base = pr["base"]["sha"]
    tree, review_needed = inspect_proposal(number, base, head)
    if owner_authorized and not review_needed:
        raise Hold("Use the ordinary gate for a change that does not require maintainer review.")
    receipt = Receipt(number, base, head, tree, review_needed, verified_ci(pr), owner_authorized)
    check_votes(pr, receipt)
    check_clean(pull(number), receipt)
    return receipt


def review_protection(protection):
    rule = protection.get("required_pull_request_reviews") or {}
    if rule.get("required_approving_review_count", 0) < 1:
        raise Hold("Server-enforced maintainer approval is required before writing this change.")
    if not (rule.get("dismiss_stale_reviews") or rule.get("require_last_push_approval")):
        raise Hold("Server-side review rules must require an approval for the latest changes.")
    bypass = rule.get("bypass_pull_request_allowances") or {}
    if any(bypass.values()):
        raise Hold("The server permits bypassing the required review.")


def required_ci(checks):
    required = {c["context"] for c in checks.get("checks", []) if c.get("app_id") == 15368}
    return checks.get("strict") is True and set(JOBS) <= required


def check_status_protection(rules):
    if not required_ci(rules.get("required_status_checks") or {}):
        raise Hold("Main must require the current GitHub Actions jobs on an up-to-date branch.")
    flags = tuple(
        (rules.get(key) or {}).get("enabled")
        for key in (
            "enforce_admins",
            "allow_force_pushes",
            "allow_deletions",
        )
    )
    if flags != (True, False, False):
        raise Hold(
            "Main must enforce its checks for administrators and disallow force pushes and deletion."
        )


def strict_protection(receipt):
    try:
        rules = api(f"{ROOT}/branches/main/protection")
    except subprocess.SubprocessError as exc:
        raise Hold(
            "Strict main protection is unverified. Only the read-only decision is available."
        ) from exc
    check_status_protection(rules)
    if receipt.review_needed and not receipt.owner_authorized:
        review_protection(rules)


def verify_base(receipt):
    if git_ref() != receipt.base:
        raise Hold("Main advanced after the reviewed scan.")
    commit = api(f"{ROOT}/git/commits/{receipt.head}")
    if [parent["sha"] for parent in commit["parents"]] != [receipt.base]:
        raise Hold("GitHub's proposal parent differs from the reviewed base.")
    if commit["tree"]["sha"] != receipt.tree:
        raise Hold("GitHub's proposal tree differs from the reviewed content.")


def on_main(merged):
    current = git_ref()
    if current != merged:
        compare = api(f"{ROOT}/compare/{merged}...{current}")
        if (compare["status"], compare["merge_base_commit"]["sha"]) != ("ahead", merged):
            raise Hold("Main no longer contains the observed squash commit.")


def read_squash(receipt):
    pr = pull(receipt.number)
    if identity(pr) != (receipt.number, REPO, "main", receipt.head) or pr.get("merged") is not True:
        raise Hold("GitHub has not confirmed a completed squash for the reviewed PR.")
    merged = pr["merge_commit_sha"]
    if not valid_sha(merged):
        raise Hold("GitHub did not return the completed squash commit ID.")
    commit = api(f"{ROOT}/git/commits/{merged}")
    parents = [parent["sha"] for parent in commit["parents"]]
    if (parents, commit["tree"]["sha"]) != ([receipt.base], receipt.tree):
        raise Hold("The completed commit's parent or tree differs from the reviewed snapshot.")
    on_main(merged)
    return merged


def merge(receipt):
    pr = pull(receipt.number)
    check_clean(pr, receipt)
    verified_ci(pr)
    strict_protection(receipt)
    check_votes(pr, receipt)
    verify_base(receipt)
    message = owner_merge_message(receipt)
    try:
        run(
            "gh",
            "pr",
            "merge",
            str(receipt.number),
            "--repo",
            REPO,
            "--squash",
            "--match-head-commit",
            receipt.head,
            *message,
        )
    except subprocess.SubprocessError:
        # A timed-out client can follow a successful server write. Never issue a second merge.
        pass
    return read_squash(receipt)


def owner_merge_message(receipt):
    if not receipt.owner_authorized:
        return ()
    body = (
        f"Repository-owner authorization for PR #{receipt.number}, head {receipt.head}, "
        f"base {receipt.base}. Required automated verification passed."
    )
    return "--body", body


def verdict(number, head, write=False, owner_authorized=False):
    try:
        receipt = assess(number, head, owner_authorized)
        return "merge", merge(receipt) if write else receipt.run_url
    except NeedReview as exc:
        return "review", str(exc)
    except Hold as exc:
        return "hold", str(exc)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return "hold", "Required GitHub or Git evidence could not be verified."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument(
        "--merge", action="store_true", help="Perform the verified ordinary squash."
    )
    parser.add_argument(
        "--owner-authorized", action="store_true",
        help="Use explicit repository-owner authorization for this exact owner-authored head.",
    )
    args = parser.parse_args()
    decision, reason = verdict(args.number, args.head, args.merge, args.owner_authorized)
    print(json.dumps({"decision": decision, "reason": reason, "head": args.head}))
    return int(decision != "merge")


if __name__ == "__main__":
    raise SystemExit(main())
