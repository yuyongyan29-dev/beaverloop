"""Read prior periodic cleanups from their pull requests and immutable Git objects."""

import hashlib
import json
import re
import subprocess
from collections.abc import Callable
from functools import cache, partial
from itertools import count
from operator import itemgetter
from pathlib import Path, PurePosixPath
from time import monotonic

BRANCH = re.compile(r"maintenance/cleanup-([0-9a-f]{12})-([0-9a-f]{12})")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*/(?!\.{1,2}$)[A-Za-z0-9_.-]+")
INDEX = re.compile(rb"index [0-9a-f]{4,40}\.\.([0-9a-f]{4,40}) ([0-7]{6})")
REGULAR_MODES = {b"100644", b"100755"}
CLEANUP_NAME = "BeaverLoop"
CLEANUP_EMAIL = "beaverloop@users.noreply.github.com"


def cleanup_title(path):
    return f"清理 {path} 中已验证的冗余写法"


def _get(endpoint, media="application/vnd.github+json", *, timeout=90):
    command = ["gh", "api", "--hostname", "github.com", "--method", "GET"]
    return subprocess.check_output([*command, "-H", f"Accept: {media}", endpoint], timeout=timeout)


def _list(value):
    if not isinstance(value, list):
        raise TypeError("GitHub returned an incomplete cleanup history response.")
    return value


def _get_until(endpoint, *, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Open cleanup listing exceeded its deadline.")
    return _get(endpoint, timeout=min(remaining, 90))


def _pulls(repository, state, fetch):
    if not REPOSITORY.fullmatch(repository):
        raise ValueError("Expected a GitHub owner/repository name.")
    order = f"state={state}&base=main&sort=created&direction=asc&per_page=100"
    seen = set()
    for page in count(1):
        endpoint = f"repos/{repository}/pulls?{order}&page={page}"
        rows = _list(json.loads(fetch(endpoint)))
        for pr in rows:
            number = pr["number"]
            if type(number) is not int or number < 1 or number in seen:
                raise ValueError("GitHub returned an invalid or repeated pull request number.")
            seen.add(number)
            yield pr
        if len(rows) < 100:
            return


def _repository_bot(repository, pr):
    head, base, author = pr["head"], pr["base"], pr["user"]
    source = head["repo"]
    if author is None or source is None:
        return False
    return (
        (author["id"], author["type"]) == (41898282, "Bot")
        and base["ref"] == "main"
        and base["repo"]["full_name"].casefold() == repository.casefold()
        and source["full_name"].casefold() == repository.casefold()
        and head["label"] == f"{source['full_name'].partition('/')[0]}:{head['ref']}"
    )


def cleanup_branch(repository, pr):
    if _repository_bot(repository, pr):
        return BRANCH.fullmatch(pr["head"]["ref"])
    return None


def _candidates(repository):
    for pr in _pulls(repository, "all", _get):
        hints = cleanup_branch(repository, pr)
        if hints:
            yield pr["number"], cleanup_status(pr), pr["head"]["sha"], *hints.groups()


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("Expected a full GitHub object ID for the cleanup.")
    return value


def _target(commit, base_hint):
    parents, files = _list(commit["parents"]), _list(commit["files"])
    if len(parents) != 1 or len(files) != 1:
        return None
    base, file = _sha(parents[0]["sha"]), files[0]
    path = PurePosixPath(file["filename"])
    if not base.startswith(base_hint) or file["status"] != "modified":
        return None
    if not path.is_relative_to("src") or ".." in path.parts or path.suffix != ".py":
        return None
    return base, file


def _regular_change(patch, blob):
    if not patch.startswith(b"diff --git ") or not patch.endswith(b"\n"):
        raise ValueError("GitHub returned an incomplete commit diff.")
    body = patch.partition(b"\n")[2]
    if body.startswith(b"old mode "):
        return False
    index = INDEX.fullmatch(body.partition(b"\n")[0])
    if not index:
        raise ValueError("The commit diff has no verifiable blob modes.")
    if not blob.startswith(index[1].decode("ascii")):
        raise ValueError("The diff belongs to a different blob than the commit file.")
    return index[2] in REGULAR_MODES


def _digest(endpoint, file):
    patch = _get(endpoint, "application/vnd.github.diff")
    if not _regular_change(patch, _sha(file["sha"])):
        return None
    # Git parses the complete hunks and returns NUL-terminated paths without applying the diff.
    stats = subprocess.run(
        ["git", "apply", "--numstat", "-z", "-"],
        input=patch,
        capture_output=True,
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        timeout=90,
    ).stdout
    if stats.startswith(b"-\t-\t"):
        return None
    expected = f"{file['additions']}\t{file['deletions']}\t{file['filename']}\0".encode()
    if stats != expected:
        raise ValueError("The commit diff does not contain the complete reported file change.")
    return hashlib.sha256(patch).hexdigest()


def _commit(repository, sha):
    commit = json.loads(_get(f"repos/{repository}/commits/{_sha(sha)}"))
    if commit["sha"] != sha:
        raise ValueError("GitHub returned a different commit than the requested cleanup head.")
    return commit


def _generated_commit(repository, detail, base, path):
    parent_date = _commit(repository, base)["commit"]["committer"]["date"]
    identity = (CLEANUP_NAME, CLEANUP_EMAIL, parent_date)
    return detail["message"] == cleanup_title(path) and all(
        (party["name"], party["email"], party["date"]) == identity
        for party in (detail["author"], detail["committer"])
    )


def _evidence(repository, head, base_hint, digest_hint):
    commit = _commit(repository, head)
    target = _target(commit, base_hint)
    if target is None:
        return None
    base, file = target
    if not _generated_commit(repository, commit["commit"], base, file["filename"]):
        return None
    digest = _digest(f"repos/{repository}/commits/{head}", file)
    if digest is None or not digest.startswith(digest_hint):
        return None
    return {"base": base, "head": head, "path": file["filename"], "sha256": digest}


def cleanup_status(pr):
    state, merged = pr["state"], pr["merged_at"] is not None
    if state == "closed":
        return "merged" if merged else "closed-unmerged"
    if state == "open" and not merged:
        return "open"
    raise ValueError("GitHub returned an inconsistent cleanup pull request state.")


def _matching(candidates, evidence, only_digest):
    if only_digest is not None and not re.fullmatch(r"[0-9a-f]{64}", only_digest):
        raise ValueError("Expected the full SHA-256 of the cleanup patch.")
    records = []
    for number, status, head, base_hint, digest_hint in candidates:
        if only_digest is not None and not only_digest.startswith(digest_hint):
            continue
        item = evidence(head, base_hint, digest_hint)
        if item and only_digest in (None, item["sha256"]):
            records.append({"pr": number, "status": status, **item})
    return sorted(records, key=itemgetter("pr"))


def open_cleanup_requests(repository, *, deadline):
    """Identify currently open requests created by this repository's cleanup workflow."""
    return [
        {
            "pr": pr["number"],
            "branch": pr["head"]["ref"],
            "head": _sha(pr["head"]["sha"]),
            "base": _sha(pr["base"]["sha"]),
        }
        for pr in _pulls(repository, "open", partial(_get_until, deadline=deadline))
        if cleanup_branch(repository, pr) and cleanup_status(pr) == "open"
    ]


def cleanup_lookup(repository: str) -> Callable[[str], list[dict]]:
    """Snapshot PR heads and states once. Fetch only evidence matching each candidate's prefix."""
    candidates = tuple(_candidates(repository))
    evidence = cache(partial(_evidence, repository))
    return partial(_matching, candidates, evidence)


def read_history(repository: str, *, only_digest: str | None = None) -> list[dict]:
    """Read fresh cleanup history in PR order, optionally matching one full patch digest."""
    return _matching(_candidates(repository), partial(_evidence, repository), only_digest)
