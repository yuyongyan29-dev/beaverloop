"""Publish the locally checked and independently reviewed BeaverLoop commit."""

from __future__ import annotations

import argparse
import re
import secrets
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))

from gate import REPO, Hold, git_ref, pull, run, valid_sha
from local_check import LocalCheckError, check_checkout

HOSTED_REPO = f"github.com/{REPO}"
REMOTE = f"https://{HOSTED_REPO}.git"
PR_URL = re.compile(rf"https://github[.]com/{re.escape(REPO)}/pull/([1-9][0-9]*)")


def git(repo: Path, *args: str) -> str:
    return run("git", "-c", "core.hooksPath=/dev/null", *args, cwd=repo)


def verify_checkouts(trusted: Path, topic: Path) -> None:
    if topic.is_relative_to(trusted) or trusted.is_relative_to(topic):
        raise Hold("Use separate trusted and candidate checkouts outside one another.")
    for repo in (trusted, topic):
        check_checkout(repo)
        if git(repo, "status", "--porcelain", "--untracked-files=all"):
            raise Hold(f"Commit or preserve pending changes in {repo} before submission.")
    if git(trusted, "branch", "--show-current") != "main":
        raise Hold("Run from a clean checkout of the reviewed upstream main.")
    branch = git(topic, "branch", "--show-current")
    if not branch or branch == "main":
        raise Hold("Put the candidate commit on a named topic branch before submitting.")


def verify_candidate(trusted: Path, topic: Path, base: str, head: str) -> None:
    if not valid_sha(base) or not valid_sha(head):
        raise Hold("Supply the full base and head from the independent review.")
    verify_checkouts(trusted, topic)
    if git(trusted, "rev-parse", "HEAD") != base:
        raise Hold("Run from a clean checkout of the reviewed upstream main.")
    if git(topic, "rev-parse", "HEAD") != head or git(topic, "show", "-s", "--format=%P", head) != base:
        raise Hold("The topic must have exactly the reviewed commit directly above its base.")
    if git_ref() != base:
        raise Hold("Upstream main moved. Rebase, run checks and review the new commit.")


def verify_push_url(topic: Path) -> None:
    if REMOTE in git(topic, "remote").splitlines():
        raise Hold("The canonical GitHub URL is configured as a remote name. Rename that remote.")
    pattern = r"^url[.].*[.](insteadof|pushinsteadof)$"
    try:
        rules = git(topic, "config", "--includes", "--null", "--get-regexp", pattern)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        return
    for rule in rules.rstrip("\0").split("\0"):
        _, _, prefix = rule.partition("\n")
        if REMOTE.startswith(prefix):
            raise Hold("Git rewrites the push destination. Remove the URL rewrite before submitting.")


def create_branch(topic: Path, head: str, branch: str) -> None:
    ref = f"refs/heads/{branch}"
    verify_push_url(topic)
    result = git(topic, "-c", f"http.{REMOTE}.followRedirects=false", "push", "--porcelain",
                 "--no-follow-tags", "--recurse-submodules=no", f"--force-with-lease={ref}:",
                 "--", REMOTE, f"{head}:{ref}")
    if not any(line.startswith(f"*\t{head}:{ref}\t") for line in result.splitlines()):
        raise Hold("Git did not confirm creation of a fresh branch. Run again with a fresh ref.")


def matches(pr: dict, number: int, url: str, base: str, head: str, branch: str) -> bool:
    destination = pr["base"]
    source = pr["head"]
    return (
        (pr["number"], pr["html_url"], pr["state"], pr["draft"]) == (number, url, "open", False)
        and (destination["repo"]["full_name"], destination["ref"], destination["sha"])
        == (REPO, "main", base)
        and ((source.get("repo") or {}).get("full_name"), source["ref"], source["sha"])
        == (REPO, branch, head)
    )


def submit(trusted: Path, topic: Path, base: str, head: str, title: str, body: Path) -> str:
    verify_candidate(trusted, topic, base, head)
    branch = f"codex/reviewed-{head[:12]}-{secrets.token_hex(6)}"
    create_branch(topic, head, branch)
    if git_ref() != base:
        raise Hold(f"Main moved after creating {branch}. Review again before creating a PR.")
    try:
        url = run("gh", "pr", "create", "--repo", HOSTED_REPO, "--base", "main", "--head", branch,
                  "--title", title, "--body-file", str(body), cwd=trusted)
    except (OSError, subprocess.SubprocessError) as error:
        raise Hold(f"Check GitHub for a request from {branch} before retrying.") from error
    match = PR_URL.fullmatch(url)
    if not match:
        raise Hold(f"Cannot identify the PR created from {branch}. Check GitHub before retrying.")
    number = int(match[1])
    try:
        verified = matches(pull(number), number, url, base, head, branch) and git_ref() == base
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        raise Hold(f"Cannot verify {url}. Check that PR before retrying.") from error
    if not verified:
        run("gh", "pr", "close", str(number), "--repo", HOSTED_REPO, cwd=trusted)
        raise Hold(f"Closed {url} after a readback mismatch. Recheck the base and review.")
    return url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topic", type=Path, required=True)
    parser.add_argument("--base", required=True, help="Full base commit covered by local checks and review")
    parser.add_argument("--reviewed-head", required=True, help="Full candidate with passing checks and a clean verdict")
    parser.add_argument("--title", required=True)
    parser.add_argument("--body-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        body = args.body_file.resolve(strict=True)
        if not body.is_file() or not args.title.strip():
            raise Hold("Provide a title and a file containing the public PR body.")
        url = submit(HERE.parent, args.topic.resolve(), args.base, args.reviewed_head,
                     args.title, body)
    except (Hold, LocalCheckError, OSError, subprocess.SubprocessError) as error:
        print(f"Submission held: {error}", file=sys.stderr)
        return 1
    print(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
