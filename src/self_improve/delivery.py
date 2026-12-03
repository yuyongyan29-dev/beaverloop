"""Replay reviewed rounds into an independent branch and optionally deliver it to an owned fork."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from .engine import Engine, Round, State, editable, passed, token
from .maintenance_delivery import refresh_cleanup
from .maintenance_feed import REPOSITORY, import_latest
from .project import LoopError, git, materialize, snapshot, trial_content_at, write_json

_BRANCH = "beaverloop/trial"
_SLUG = r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}"


def _destination(engine: Engine, state: State, destination: Path) -> Path:
    if destination.is_symlink():
        raise LoopError("The export destination cannot be a symbolic link.")
    target = destination.resolve()
    for root in (Path(state["repo"]).resolve(), engine.directory):
        if target == root or root in target.parents:
            raise LoopError("Choose an export directory outside the source project and trial.")
    return target


def _commit_round(engine: Engine, root: Path, row: Round, base_time: int) -> str:
    # A repeat export of the same reviewed round must have the same commit ID.
    # Original signal timestamps survive replay; older trials can lack the event file.
    timestamp = base_time + row["number"]
    event = engine.round_event(row)
    if event:
        timestamp = int(datetime.fromisoformat(event["created"]).timestamp())
    identity = f"BeaverLoop <beaverloop@users.noreply.github.com> {timestamp} +0000"
    tree = git(root, "write-tree").strip()
    parent = git(root, "rev-parse", "HEAD").strip()
    body = (
        f"tree {tree}\nparent {parent}\nauthor {identity}\ncommitter {identity}\n\n"
        f"BeaverLoop round {row['number']}: {token(row['check'])}\n"
    )
    with tempfile.NamedTemporaryFile() as handle:
        handle.write(body.encode())
        handle.flush()
        commit = git(root, "hash-object", "-w", "-t", "commit", "--", handle.name).strip()
    git(root, "update-ref", f"refs/heads/{_BRANCH}", commit, parent)
    return commit


def _export(engine: Engine, state: State, target: Path) -> Path:
    rows = [r for r in state["rounds"] if r["status"] == "reviewed"]
    if not rows:
        raise LoopError("There are no reviewed rounds to export.")
    try:
        target.mkdir(mode=0o700, exist_ok=False)
    except FileExistsError as error:
        raise LoopError("Choose a new, unused export directory.") from error
    try:
        object_format = git(Path(state["repo"]), "rev-parse", "--show-object-format").strip()
        git(
            target,
            "init",
            "-q",
            "--template=",
            f"--object-format={object_format}",
            f"--initial-branch={_BRANCH}",
        )
        git(
            target,
            "-c",
            "protocol.allow=never",
            "-c",
            "protocol.file.allow=always",
            "fetch",
            "--update-shallow",
            "-q",
            "--no-tags",
            "--no-recurse-submodules",
            "--",
            state["repo"],
            state["base"],
        )
        git(target, "reset", "--hard", "FETCH_HEAD")
        base_time = int(git(target, "show", "-s", "--format=%ct", "HEAD"))
        settings = state["settings"]
        checks = {c["id"]: c for c in settings["checks"]}
        with snapshot(
            target, engine.snapshot_paths(state, set(state["tracked"]), root=target)
        ) as baseline:
            required = engine.committed_guards(state)
            required.update(engine.passing_checks(baseline, settings, set(checks) - required))
        withheld = {r["check"] for r in state["rounds"] if r["status"] != "reviewed"}
        for row in rows:
            primary = row["check"]
            if primary not in checks:
                raise LoopError(f"The frozen check for round {row['number']} is missing.")
            for change in row["changes"]:
                name = change["path"]
                if not editable(name, settings, checks[primary], root=target):
                    raise LoopError(f"Round {row['number']} touches a protected file: {name}")
                if trial_content_at(target, name) != change["before"]:
                    raise LoopError(
                        f"Round {row['number']} depends on an omitted change to {name}."
                    )
            materialize(target, row["changes"])
            git(
                target,
                "--literal-pathspecs",
                "add",
                "-f",
                "--",
                *(c["path"] for c in row["changes"]),
            )
            required.add(primary)
            required.update(set(row["verified_checks"]) - withheld)
            names = set(git(target, "ls-files", "-z").split("\0")) - {""}
            with snapshot(target, engine.snapshot_paths(state, names, root=target)) as frozen:
                for name in sorted(required):
                    if name not in checks or not passed(
                        engine.check(frozen, checks[name], settings), checks[name]
                    ):
                        raise LoopError(
                            f"Export verification failed at round {row['number']}: {name}"
                        )
            _commit_round(engine, target, row, base_time)
        return target
    except BaseException:
        shutil.rmtree(target)
        raise


def export_reviewed(engine: Engine, destination: Path) -> Path:
    """Create a new local repository without remotes, preserving each reviewed round."""
    with engine.controller():
        state = engine.load()
        return _export(engine, state, _destination(engine, state, destination))


def _slug(value: str) -> str:
    if not re.fullmatch(_SLUG, value) or value.split("/")[1] in {".", ".."}:
        raise LoopError("Use a GitHub repository name in owner/repository format.")
    return value


def _origin_name(state: State) -> str:
    origin = git(Path(state["repo"]), "config", "--get", "remote.origin.url").strip()
    match = re.fullmatch(
        rf"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)({_SLUG})/?", origin
    )
    if not match:
        raise LoopError("The trial source must have a recognizable github.com origin.")
    return _slug(match.group(1).removesuffix(".git"))


def _api(path: str, payload: dict[str, str] | None = None, *, method: str = "POST") -> Any:
    cmd = ["gh", "api", "--hostname", "github.com"]
    if payload is not None:
        cmd.extend(["--method", method, "--input", "-"])
    cmd.append(path)
    try:
        response = subprocess.run(
            cmd,
            input=json.dumps(payload) if payload is not None else None,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LoopError("GitHub CLI could not complete the request.") from error
    if response.returncode:
        raise LoopError(f"GitHub request failed: {response.stderr.strip()[:480]}")
    try:
        return json.loads(response.stdout)
    except ValueError as error:
        raise LoopError("GitHub CLI returned an unreadable response.") from error


def _owned_fork(state: State, repo: str) -> str:
    account = _api("user")["login"]
    data = _api(f"repos/{repo}")
    if not (
        data.get("fork") is True
        and data.get("full_name", "").casefold() == repo.casefold()
        and data["owner"]["login"].casefold() == account.casefold()
        and repo.split("/", maxsplit=1)[0].casefold() == account.casefold()
        and data.get("permissions", {}).get("push") is True
    ):
        raise LoopError(
            "Publishing requires a writable fork owned by the authenticated GitHub user."
        )
    related = {data["full_name"]}
    for key in ("parent", "source"):
        if data.get(key):
            related.add(data[key]["full_name"])
    if _origin_name(state).casefold() not in {item.casefold() for item in related}:
        raise LoopError("The source repository does not match this fork or its upstream.")
    default = data["default_branch"]
    if not isinstance(default, str) or default == _BRANCH:
        raise LoopError("The fork must have a separate default branch.")
    return default


def _verified_fork(state: State, repo: str) -> str:
    default = _owned_fork(state, repo)
    ref = _api(f"repos/{repo}/git/ref/heads/{quote(default, safe='')}")
    if ref["object"]["sha"] != state["base"]:
        raise LoopError("The fork's default branch has moved from the verified trial baseline.")
    return default


def _matching_pr(repo: str, base: str, head: str) -> int | None:
    owner = repo.split("/", maxsplit=1)[0]
    query = urlencode({"state": "all", "head": f"{owner}:{_BRANCH}", "base": base, "per_page": 100})
    for pr in _api(f"repos/{repo}/pulls?{query}"):
        if not all(
            pr.get(side, {}).get("repo")
            and pr[side]["repo"]["full_name"].casefold() == repo.casefold()
            for side in ("head", "base")
        ):
            continue
        if pr["head"]["ref"] != _BRANCH or pr["base"]["ref"] != base:
            continue
        if pr["state"] == "open" or pr["head"]["sha"] == head:
            if pr["state"] != "open" and not pr.get("merged_at"):
                raise LoopError("The pull request for this reviewed delivery was already closed.")
            return int(pr["number"])
    return None


def _push(root: Path, repo: str, head: str) -> None:
    # The export repository has no remote or inherited project Git configuration.
    git(
        root,
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.https.allow=always",
        "-c",
        "http.followRedirects=false",
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
        "-c",
        "push.followTags=false",
        "push",
        "--porcelain",
        "--",
        f"https://github.com/{repo}.git",
        f"{head}:refs/heads/{_BRANCH}",
    )


def _pr_body(state: State, head: str) -> str:
    lines = [f"Reviewed against `{state['base']}`.", f"Verified branch tip `{head}`.", ""]
    for row in state["rounds"]:
        if row["status"] == "reviewed":
            observed = row["before"]
            digest = hashlib.sha256(observed.encode()).hexdigest()[:16]
            exit_code = re.match(r"exit (-?\d+)", observed)
            before = f"exit {exit_code[1]}, " if exit_code else ""
            if exit_code and exit_code[1] == "0":
                before += "output differed from the frozen expectation, "
            lines.append(
                f"- Round {row['number']} · `{token(row['check'])}` · "
                f"before {before}evidence `{digest}` · verified exit 0 and expected output."
            )
    return "<!-- beaverloop:verified -->\n" + "\n".join(lines) + "\n<!-- /beaverloop:verified -->"


def _read_publication_pr(path: str, repo: str, base: str, baseline: str, head: str) -> dict[str, Any]:
    pr: dict[str, Any] = _api(path)
    for side, branch, sha in (("base", base, baseline), ("head", _BRANCH, head)):
        details = pr[side]
        if (
            details["repo"]["full_name"].casefold() != repo.casefold()
            or details["ref"] != branch
            or details["sha"] != sha
        ):
            raise LoopError("The published pull request no longer matches the verified branches.")
    if pr["state"] != "open":
        raise LoopError("The pull request is no longer open.")
    return pr


def publish_reviewed(engine: Engine, destination: Path, repo: str) -> str:
    """Explicitly export, push an ordinary fast-forward, and open one PR within the owner's fork."""
    repo = _slug(repo)
    with engine.controller():
        state = engine.load()
        target = _destination(engine, state, destination)
        base = _verified_fork(state, repo)
        with tempfile.TemporaryDirectory(prefix="beaverloop-delivery-") as temp:
            verified = _export(engine, state, Path(temp) / "export")
            head = git(verified, "rev-parse", "HEAD").strip()
            if target.exists():
                if (
                    not (target / ".git").is_dir()
                    or git(target, "rev-parse", "HEAD").strip() != head
                    or git(target, "symbolic-ref", "--short", "HEAD").strip() != _BRANCH
                ):
                    raise LoopError(
                        "The destination exists and does not match this reviewed export."
                    )
            else:
                _copy_export(verified, target)
            ref = f"refs/heads/{_BRANCH}"
            matches = _api(f"repos/{repo}/git/matching-refs/heads/{_BRANCH}")
            existing = next((r["object"]["sha"] for r in matches if r["ref"] == ref), None)
            commits = git(verified, "rev-list", f"{state['base']}..{head}").splitlines()
            if existing is not None and existing not in commits:
                raise LoopError(
                    "The target branch contains unrelated work. Its history was preserved."
                )
            current_pr = _matching_pr(repo, base, head)
            if existing != head:
                _push(verified, repo, head)
            evidence = _pr_body(state, head)
            if current_pr is None:
                payload = {
                    "base": base,
                    "head": _BRANCH,
                    "title": "Apply reviewed BeaverLoop rounds",
                    "body": evidence,
                }
                try:
                    current_pr = int(_api(f"repos/{repo}/pulls", payload)["number"])
                except LoopError:
                    current_pr = _matching_pr(repo, base, head)
                    if current_pr is None:
                        raise
            path = f"repos/{repo}/pulls/{current_pr}"
            pr = _read_publication_pr(path, repo, base, state["base"], head)
            old_body = pr.get("body") or ""
            pattern = r"<!-- beaverloop:verified -->.*?<!-- /beaverloop:verified -->"
            if re.search(pattern, old_body, flags=re.DOTALL):
                updated = re.sub(pattern, lambda _: evidence, old_body, count=1, flags=re.DOTALL)
            else:
                updated = (old_body.rstrip() + "\n\n" + evidence).lstrip()
            if updated != old_body:
                _api(path, {"body": updated}, method="PATCH")
                confirmed = _read_publication_pr(path, repo, base, state["base"], head)
                if confirmed.get("body") != updated:
                    raise LoopError("Could not confirm the updated pull request evidence on GitHub.")
            write_json(
                engine.directory / "publication.json",
                {
                    "repo": repo,
                    "pr_number": current_pr,
                    "base": base,
                    "base_sha": state["base"],
                    "topic": _BRANCH,
                    "head_sha": head,
                },
            )
            return f"https://github.com/{repo}/pull/{current_pr}"


def _copy_export(source: Path, target: Path) -> None:
    try:
        target.mkdir(mode=0o700, exist_ok=False)
    except FileExistsError as error:
        raise LoopError("Another export owns the destination.") from error
    try:
        shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
    except BaseException:
        shutil.rmtree(target)
        raise


def queue_issue(engine: Engine, repo: str, number: int) -> bool:
    """Queue a read-only snapshot of issue evidence; identical issue bodies deduplicate."""
    repo = _slug(repo)
    if type(number) is not int or number <= 0:
        raise LoopError("Choose a positive GitHub issue number.")
    state = engine.load()
    origin = _origin_name(state)
    if repo.casefold() != origin.casefold():
        source = _api(f"repos/{origin}")
        related = [source.get(k, {}).get("full_name", "").casefold() for k in ("source", "parent")]
        if repo.casefold() not in related:
            raise LoopError("The issue repository does not belong to this trial source.")
    issue = _api(f"repos/{repo}/issues/{number}")
    if "pull_request" in issue or issue["number"] != number:
        raise LoopError("Choose a GitHub issue rather than a pull request.")
    return _issue_signal(engine, repo, issue)


def _issue_signal(engine: Engine, repo: str, issue: dict[str, Any]) -> bool:
    number = issue["number"]
    msg = f"{repo}#{number}\n{issue['title']}\n{issue.get('body') or ''}"
    msg = msg[:2000]
    digest = hashlib.sha256(msg.encode()).hexdigest()[:24]
    return engine.signal(f"github-issue-{number}-{digest}", "github.issue", msg)


def check_signal_repo(engine: Engine, repo: str) -> None:
    if _slug(repo).casefold() != _origin_name(engine.load()).casefold():
        raise LoopError("Choose the exact origin of this trial for automatic GitHub signals.")


def poll_github(engine: Engine, repo: str) -> None:
    """Read the latest labeled issues and failed workflow runs for this committed baseline."""
    check_signal_repo(engine, repo)
    base = engine.load()["base"]
    issues = _api(
        f"repos/{repo}/issues?state=open&labels=beaverloop&sort=updated&direction=desc&per_page=30"
    )
    for issue in issues:
        if "pull_request" not in issue and isinstance(issue.get("number"), int):
            _issue_signal(engine, repo, issue)
    runs = _api(f"repos/{repo}/actions/runs?head_sha={base}&status=failure&per_page=30")
    for run in runs["workflow_runs"]:
        if run.get("head_sha") == base and run.get("conclusion") == "failure":
            identifier, attempt = run["id"], run["run_attempt"]
            engine.signal(
                f"github-ci-{identifier}-{attempt}",
                "github.ci",
                f"Workflow {run['name']} failed on {base}, run {identifier}, attempt {attempt}. Reproduce with local checks.",
            )

    _import_project_maintenance(engine, repo)


def _import_project_maintenance(engine: Engine, repo: str) -> None:
    if repo.casefold() == REPOSITORY:
        completed = _api(
            f"repos/{repo}/actions/workflows/maintenance.yml/runs?branch=main&status=success&per_page=5"
        )
        runs = completed["workflow_runs"]
        maintenance = import_latest(engine.directory, runs)
        if maintenance:
            base = next(
                run["head_sha"]
                for run in runs
                if f"github-maintenance-{run['id']}-{run['run_attempt']}" == maintenance
            )
            refresh_cleanup(engine.directory, maintenance, base, _api)
            engine.signal(
                maintenance, "maintenance", "Consult the verified repository maintenance history."
            )
