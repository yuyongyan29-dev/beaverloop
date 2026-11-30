"""Prepare a narrow, reversible cleanup patch from the checked-out default branch."""

import argparse
import ast
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

# Only transformations explicitly marked safe by the pinned Ruff release.
RULES = "F541,RET505,RET506,RET507,RET508,C400,C401,C403,C405,C408,PLC0207,PTH201"


def run(*args, cwd, check=True):
    return subprocess.run(args, cwd=cwd, check=check, capture_output=True, timeout=90)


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


def candidate(repo, head, out):
    if run("git", "rev-parse", "HEAD", cwd=repo).stdout.decode().strip() != head:
        raise ValueError("Source moved before preparing the cleanup.")
    out.mkdir(parents=True, exist_ok=True)
    patch = b""
    touched = None
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve() / "candidate"
        run(
            "git", "clone", "--quiet", "--no-local", "--no-checkout", str(repo), str(root), cwd=repo
        )
        run("git", "checkout", "--quiet", "--detach", head, cwd=root)
        cmd = ["ruff", "check", "--isolated", "--no-cache", "--select", RULES]
        for file in fixable_files(root, cmd):
            if not file.resolve().is_relative_to(root / "src") or file.is_symlink():
                raise ValueError("Unexpected cleanup path.")
            name = str(file.resolve().relative_to(root))
            run(*cmd, "--fix-only", "--no-unsafe-fixes", "--", name, cwd=root)
            patch = run("git", "diff", "--no-ext-diff", "--", name, cwd=root).stdout
            if patch:
                ast.parse(file.read_bytes())
                run("git", "diff", "--check", cwd=root)
                touched = name
                break
    (out / "cleanup.patch").write_bytes(patch)
    result = {
        "base": head,
        "path": touched,
        "status": "candidate" if patch else "no-safe-fix",
        "sha256": hashlib.sha256(patch).hexdigest(),
        "rules": RULES.split(","),
    }
    (out / "cleanup.json").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(candidate(Path.cwd(), os.environ["GITHUB_SHA"], args.output)))
