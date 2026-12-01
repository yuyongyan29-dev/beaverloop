"""Prepare a narrow, reversible cleanup patch from the checked-out default branch."""

import argparse
import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Only transformations explicitly marked safe by the pinned Ruff release.
RULES = "F541,RET505,RET506,RET507,RET508,C400,C401,C403,C405,C408,PLC0207,PTH201"


def run(*args, cwd, check=True):
    env = os.environ.copy()
    for key in (
        "GH_TOKEN", "GITHUB_TOKEN", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_DIFF_OPTS",
    ):
        env.pop(key, None)
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1",
        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.attributesFile", GIT_CONFIG_VALUE_0=os.devnull,
    )
    return subprocess.run(args, cwd=cwd, env=env, check=check, capture_output=True, timeout=90)


def fixable_files(root, cmd):
    result = run(*cmd, "--output-format", "json", "src", cwd=root, check=False)
    if result.returncode not in (0, 1):
        raise RuntimeError("Ruff could not inspect the source.")
    return sorted(
        {
            Path(d["filename"])
            for d in json.loads(result.stdout)
            if (d.get("fix") or {}).get("applicability") == "safe"
        }
    )


def verified_diff(root, cmd, file):
    if not file.resolve().is_relative_to(root / "src") or file.is_symlink():
        raise ValueError("Unexpected cleanup path.")
    name = str(file.resolve().relative_to(root))
    run(*cmd, "--fix-only", "--no-unsafe-fixes", "--", name, cwd=root)
    # Keep the same patch representation as the published cleanup branches and GitHub.
    diff = run(
        "git", "diff", "--abbrev=7", "--no-ext-diff", "--no-textconv", "--", name, cwd=root
    ).stdout
    if diff:
        ast.parse(file.read_bytes())
        run("git", "diff", "--check", cwd=root)
    return name, diff


def previous_proposals(history, path, digest):
    rows = history(digest) if callable(history) else history
    return [row for row in rows if row["path"] == path and row["sha256"] == digest]


def candidate(repo, head, out, history=()):
    if run("git", "rev-parse", "HEAD", cwd=repo).stdout.decode().strip() != head:
        raise ValueError("Source moved before preparing the cleanup.")
    out.mkdir(parents=True, exist_ok=True)
    skipped = []
    patch = b""
    touched = None
    status = "no-safe-fix"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve() / "candidate"
        run(
            "git", "clone", "--quiet", "--no-local", "--no-checkout", str(repo), str(root), cwd=repo
        )
        run("git", "checkout", "--quiet", "--detach", head, cwd=root)
        cmd = ["ruff", "check", "--isolated", "--no-cache", "--select", RULES]
        for file in fixable_files(root, cmd):
            name, diff = verified_diff(root, cmd, file)
            if not diff:
                continue
            digest = hashlib.sha256(diff).hexdigest()
            matches = previous_proposals(history, name, digest)
            if matches:
                skipped.extend(matches)
                status = "no-new-cleanup"
                run("git", "restore", "--", name, cwd=root)
                continue
            patch = diff
            touched = name
            status = "candidate"
            break
    (out / "cleanup.patch").write_bytes(patch)
    result = {
        "base": head,
        "path": touched,
        "status": status,
        "skipped": skipped,
        "sha256": hashlib.sha256(patch).hexdigest(),
        "rules": RULES.split(","),
    }
    (out / "cleanup.json").write_text(json.dumps(result, indent=2))
    return result


def capture_candidate(repo, head, out, lookup):
    queries = {}

    def record(digest):
        if digest not in queries:
            queries[digest] = lookup(digest)
        return queries[digest]

    result = candidate(repo, head, out, record)
    (out / "cleanup-history.json").write_text(json.dumps(queries, indent=2))
    return result


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from cleanup_history import cleanup_lookup

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    lookup = cleanup_lookup(os.environ["GITHUB_REPOSITORY"])
    print(json.dumps(capture_candidate(Path.cwd(), os.environ["GITHUB_SHA"], args.output, lookup)))
