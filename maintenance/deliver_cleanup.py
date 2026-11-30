"""Verify a periodic cleanup artifact against GitHub and deliver it as a normal pull request."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

REPOSITORY = "yuyongyan29-dev/beaverloop"
API_ROOT = f"repos/{REPOSITORY}"
REPORT_FILES = ("review.json", "cleanup.json", "cleanup.patch")
EVENTS = {"schedule", "workflow_dispatch"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def output(*command, cwd=None, data=None, env=None):
    process = subprocess.run(
        command, cwd=cwd, input=data, env=env, stdout=subprocess.PIPE, check=True, timeout=180
    )
    return process.stdout


def git(repo, *args, **kwargs):
    return output("git", "-c", "core.hooksPath=/dev/null", *args, cwd=repo, **kwargs)


def api(endpoint, *, body=None):
    args = ["gh", "api", "--hostname", "github.com", f"{API_ROOT}/{endpoint}"]
    if body is not None:
        args.extend(["--method", "POST", "--input", "-"])
    return json.loads(output(*args, data=json.dumps(body).encode() if body is not None else None))


def main_sha():
    return api("git/ref/heads/main")["object"]["sha"]


def valid_identity(run, review):
    return (
        run["id"] == int(review["run_id"])
        and run["repository"]["full_name"] == REPOSITORY
        and run["head_repository"]["full_name"] == REPOSITORY
        and run["head_branch"] == "main"
        and run["head_sha"] == review["head"]
        and run["path"] == ".github/workflows/maintenance.yml"
        and run["event"] == review["event"]
    )


def check_execution(run, attempt):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        require(
            (run["status"], run["conclusion"]) == ("completed", "success"),
            "Only a completed, successful maintenance run can be replayed locally.",
        )
        return
    expected = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_EVENT_NAME": run["event"],
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": run["head_sha"],
        "GITHUB_RUN_ID": str(run["id"]),
        "GITHUB_RUN_ATTEMPT": str(attempt),
    }
    require(all(os.environ.get(k) == v for k, v in expected.items()), "Wrong deployment context.")
    require(run["status"] == "in_progress", "Delivery must belong to the active maintenance run.")


def read_files(folder):
    contents = {}
    for name in REPORT_FILES:
        path = folder / name
        require(path.is_file() and not path.is_symlink(), f"Missing regular artifact file {name}.")
        require(path.stat().st_size <= 8_000_000, f"Artifact file {name} is too large.")
        contents[name] = path.read_bytes()
    return contents


def verify_artifact(review, contents, destination):
    identifier = str(review["run_id"])
    require(re.fullmatch(r"[1-9][0-9]{0,19}", identifier), "Invalid maintenance run number.")
    run = api(f"actions/runs/{identifier}")
    require(valid_identity(run, review), "Run does not belong to the requested main revision.")
    attempt = int(review["run_attempt"])
    require(attempt == run["run_attempt"], "A newer attempt superseded this report.")
    check_execution(run, attempt)
    jobs = api(f"actions/runs/{identifier}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    require(
        any(
            (job["name"], job["status"], job["conclusion"])
            == ("Maintenance review", "completed", "success")
            for job in jobs
        ),
        "The originating maintenance review job did not succeed.",
    )
    output(
        "gh",
        "run",
        "download",
        identifier,
        "--repo",
        f"github.com/{REPOSITORY}",
        "--name",
        f"maintenance-{identifier}-{attempt}",
        "--dir",
        str(destination),
    )
    require(read_files(destination) == contents, "Input differs from the originating artifact.")


def verify_metadata(contents, repo):
    review = json.loads(contents["review.json"])
    meta = json.loads(contents["cleanup.json"])
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    require(review["complete"] is True and review["event"] in EVENTS, "Invalid periodic review.")
    require(meta["base"] == review["head"] == head == main_sha(), "Stale cleanup baseline.")
    patch = contents["cleanup.patch"]
    require(hashlib.sha256(patch).hexdigest() == meta["sha256"], "Patch digest mismatch.")
    expected = "candidate" if patch else "no-safe-fix"
    require(meta["status"] == expected, "Cleanup status does not match the patch.")
    return review, meta


def apply_candidate(repo, meta, patch):
    name = meta["path"]
    require(isinstance(name, str), "Missing cleanup path.")
    path = PurePosixPath(name)
    require(
        path.is_relative_to("src") and ".." not in path.parts and path.suffix == ".py",
        "Cleanup must change a Python source file under src/.",
    )
    git(repo, "apply", "--index", "--whitespace=error", "-", data=patch)
    change = git(repo, "diff", "--cached", "--no-renames", "--name-status", "-z")
    require(change == b"M\0" + name.encode() + b"\0", "Expected exactly one existing Python file.")
    require(not (repo / name).is_symlink(), "A cleanup cannot modify a symlink.")
    git(repo, "diff", "--cached", "--check")


def reproduce(repo, temp, meta, patch):
    pin = (repo / "maintenance/requirements-cleanup.txt").read_text().split()[0]
    require(re.fullmatch(r"ruff==[0-9.]+", pin), "Unsupported cleanup tool pin.")
    version = output("ruff", "--version").decode().strip()
    require(version == pin.replace("==", " "), f"The cleanup requires {pin}.")
    candidate = runpy.run_path(str(repo / "maintenance/cleanup.py"))["candidate"]
    fresh = candidate(repo, meta["base"], temp)
    require(fresh == meta, "Recomputed cleanup metadata differs.")
    require((temp / "cleanup.patch").read_bytes() == patch, "Recomputed patch differs.")


def validate(repo, temp):
    # Candidate tests see the candidate's source, with no publisher credentials.
    user_home = temp / "validation-home"
    user_home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(user_home),
        "PYTHONPATH": str(repo / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "C.UTF-8",
    }
    commands = [[sys.executable, "-m", "mypy", "src"], ["ruff", "check", "."]]
    patterns = (
        ["test_*.py"]
        if sys.platform == "darwin"
        else [
            "test_inspection.py",
            "test_architecture.py",
            "test_maintenance*.py",
            "test_cleanup*.py",
        ]
    )
    for pattern in patterns:
        require(any((repo / "tests").glob(pattern)), f"Missing expected tests matching {pattern}.")
        commands.append(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern]
        )
    if sys.platform == "linux":
        commands.append([sys.executable, "-I", "maintenance/linux_trials.py"])
    for command in commands:
        subprocess.run(command, cwd=repo, env=env, stdout=sys.stderr, check=True, timeout=1500)
    git(repo, "diff", "--exit-code")


def make_commit(repo, base, path):
    # Repeating delivery creates exactly the same commit, even on another runner.
    date = git(repo, "show", "-s", "--format=%cI", base).decode().strip()
    env = dict(os.environ)
    for role in ("AUTHOR", "COMMITTER"):
        env.update(
            {
                f"GIT_{role}_NAME": "BeaverLoop",
                f"GIT_{role}_EMAIL": "beaverloop@users.noreply.github.com",
                f"GIT_{role}_DATE": date,
            }
        )
    title = f"清理 {path} 中已验证的冗余写法"
    tree = git(repo, "write-tree").decode().strip()
    return git(repo, "commit-tree", tree, "-p", base, "-m", title, env=env).decode().strip()


def existing_pr(branch, commit):
    owner = REPOSITORY.split("/")[0]
    records = api(f"pulls?state=all&base=main&head={owner}:{branch}&per_page=2")
    if not records:
        return None
    require(len(records) == 1, "Ambiguous cleanup PR history.")
    pr = records[0]
    require(
        pr["head"]["repo"]["full_name"] == REPOSITORY and pr["head"]["sha"] == commit,
        "An unrelated pull request already owns the delivery branch.",
    )
    return {"status": pr["state"], "pr": pr["html_url"], "head": commit}


def ensure_branch(repo, branch, commit):
    ref = f"refs/heads/{branch}"

    def current():
        return next(
            (
                r["object"]["sha"]
                for r in api(f"git/matching-refs/heads/{branch}")
                if r["ref"] == ref
            ),
            None,
        )

    tip = current()
    if tip is None:
        try:
            git(
                repo,
                "-c",
                "credential.helper=",
                "-c",
                "credential.helper=!gh auth git-credential",
                "-c",
                "http.followRedirects=false",
                "push",
                f"--force-with-lease={ref}:",
                "--",
                f"https://github.com/{REPOSITORY}.git",
                f"{commit}:{ref}",
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if current() != commit:
                raise
    require(current() == commit, "Cleanup branch already contains different work.")


def publish(repo, meta, review):
    base = meta["base"]
    commit = make_commit(repo, base, meta["path"])
    branch = f"maintenance/cleanup-{base[:12]}-{meta['sha256'][:12]}"
    seen = existing_pr(branch, commit)
    if seen:
        return seen
    require(main_sha() == base, "Main changed before branch publication.")
    ensure_branch(repo, branch, commit)
    require(main_sha() == base, "Main changed before pull request creation.")
    body = {
        "title": f"清理 {meta['path']} 中已验证的冗余写法",
        "head": branch,
        "base": "main",
        "body": (
            f"清理候选已在独立副本重建并通过类型、代码规范及本机适用测试。\n\n"
            f"基础提交 `{base}`。\n\n"
            f"[维护运行](https://github.com/{REPOSITORY}/actions/runs/{int(review['run_id'])})。"
        ),
    }
    try:
        api("pulls", body=body)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        if not (seen := existing_pr(branch, commit)):
            raise
        return seen
    seen = existing_pr(branch, commit)
    require(seen, "Cannot confirm the newly created pull request.")
    return seen


def deliver(report_dir, repo, publish_changes=False):
    contents = read_files(report_dir)
    review, meta = verify_metadata(contents, repo)
    patch = contents["cleanup.patch"]
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        verify_artifact(review, contents, temp / "origin")
        clone = temp / "candidate"
        git(repo, "clone", "--quiet", "--no-local", "--no-checkout", "--", str(repo), str(clone))
        git(clone, "checkout", "--quiet", "--detach", meta["base"])
        reproduce(clone, temp / "recomputed", meta, patch)
        if not patch:
            return {"status": "no-safe-fix", "base": meta["base"]}
        apply_candidate(clone, meta, patch)
        validate(clone, temp)
        if publish_changes:
            return publish(clone, meta, review)
        return {"status": "verified", "base": meta["base"], "path": meta["path"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", required=True, type=Path)
    parser.add_argument("--repo-dir", required=True, type=Path)
    parser.add_argument("--publish", action="store_true")
    options = parser.parse_args()
    try:
        print(
            json.dumps(
                deliver(options.report_dir, options.repo_dir.resolve(), options.publish),
                ensure_ascii=False,
            )
        )
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
