"""Audit committed Python sources and changes to the project's trusted execution paths."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

# Always use the scanner checkout's implementation, even when --repo names a different tree.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from self_improve.architecture import HOTSPOT_MIN, _functions, _parse, analyze_python

MAX_LIST = 4_000_000
MAX_FILE = 256_000
MAX_BYTES = 2_000_000
MAX_FILES = 600
TRUSTED_FILES = {
    "AGENTS.md",
    "CLAUDE.md",
    "QWEN.md",
    "src/self_improve/lessons.py",
    "setup.py",
    "setup.cfg",
    "MANIFEST.in",
    "src/self_improve/maintenance_lessons.json",
    ".github/CODEOWNERS",
    "CODEOWNERS",
    "tests/test_maintenance_audit.py",
    ".gitattributes",
    ".gitmodules",
    "pyproject.toml",
    *(
        f"src/self_improve/{name}.py"
        for name in (
            "__init__",
            "__main__",
            "cli",
            "agent",
            "architecture",
            "check_evidence",
            "delivery",
            "devices",
            "deployment",
            "discovery",
            "engine",
            "import_cycle",
            "import_witness",
            "maintenance_delivery",
            "maintenance_feed",
            "native_checks",
            "project",
            "_pytest_probe",
            "pytest_checks",
            "pytest_discovery",
            "pytest_runtime",
            "release",
            "sandbox",
            "structure",
            "structure_proof",
            "template_verification",
            "updates",
        )
    ),
}
TRUSTED_DIRS = (
    "tests/",
    "skills/",
    ".github/workflows/",
    ".github/actions/",
    ".agents/",
    ".codex-plugin/",
    "hooks/",
    "maintenance/",
)
SHELL_CALLS = {
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
}


class ScanError(Exception):
    pass


class Entry(NamedTuple):
    mode: bytes
    oid: str
    size: int


@dataclass
class Signal:
    rule: str
    path: str
    symbol: str
    detail: str
    severity: str
    score: int = 1
    fingerprint: str = ""
    members: tuple[str, ...] = ()

    def report(self) -> dict[str, str]:
        return {
            key: display(getattr(self, key))
            for key in ("rule", "path", "symbol", "detail", "severity")
        }


def display(text: str) -> str:
    # Keep symbols and filenames usable in downstream reports, including unusual Git names.
    return "".join(
        char.replace("\\", "\\\\") if char.isprintable() else f"\\u{ord(char):04x}" for char in text
    )


def git(repo: Path, *args: str, limit: int = MAX_LIST) -> bytes:
    # No external diff, filters, replacement or lazy-fetch objects are needed to read a snapshot.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_ATTR_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    cmd = [
        "git",
        "--no-pager",
        "-C",
        str(repo),
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.bare=true",
        "-c",
        f"core.attributesFile={os.devnull}",
        *args,
    ]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env) as proc:
        assert proc.stdout is not None
        data = proc.stdout.read(limit + 1)
        if len(data) > limit:
            proc.kill()
            raise ScanError(f"{args[0]} exceeded the {limit}-byte output budget.")
        if proc.wait():
            raise ScanError(f"Git could not read the requested {args[0]} objects.")
        return data


def tree(repo: Path, revision: str) -> dict[str, Entry]:
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision):
        raise ScanError("A full hexadecimal commit ID is required.")
    if git(repo, "cat-file", "-t", revision) != b"commit\n":
        raise ScanError("The supplied object is not a commit.")
    listing = git(repo, "ls-tree", "-rlz", "--full-tree", revision)
    result = {}
    for row in listing.split(b"\0")[:-1]:
        meta, path = row.split(b"\t", 1)
        mode, _, oid, size = meta.split()
        result[os.fsdecode(path)] = Entry(
            mode, oid.decode("ascii"), 0 if size == b"-" else int(size)
        )
    return result


def renames(repo: Path, base: str, head: str) -> dict[str, str]:
    raw = git(
        repo,
        "diff-tree",
        "-r",
        "-z",
        "--name-status",
        "--no-commit-id",
        "--no-ext-diff",
        "--no-textconv",
        "-M",
        "-l500",
        base,
        head,
        "--",
        "*.py",
    )
    fields = iter(raw.split(b"\0")[:-1])
    result = {}
    for status in fields:
        old = os.fsdecode(next(fields))
        if status.startswith(b"R"):
            result[old] = os.fsdecode(next(fields))
    return result


def import_aliases(body: list[ast.stmt]) -> Iterator[tuple[str, str]]:
    for node in body:
        match node:
            case ast.Import(names=names):
                for entry in names:
                    if entry.asname:
                        yield entry.asname, entry.name
                    else:
                        name = entry.name.partition(".")[0]
                        yield name, name
            case ast.ImportFrom(level=0, module=module, names=names):
                for entry in names:
                    yield entry.asname or entry.name, f"{module}.{entry.name}"


def scoped_calls(module: ast.Module) -> Iterator[tuple[ast.Call, str, dict[str, str]]]:
    aliases = {
        "eval": "builtins.eval",
        "exec": "builtins.exec",
        **dict(import_aliases(module.body)),
    }
    pending: list[tuple[ast.AST, str, dict[str, str]]] = [(module, "", aliases)]
    while pending:
        node, scope, aliases = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = f"{scope}.{node.name}" if scope else node.name
            aliases = aliases | dict(import_aliases(node.body))
        if isinstance(node, ast.Call):
            yield node, scope or "<module>", aliases
        pending.extend((child, scope, aliases) for child in ast.iter_child_nodes(node))


def call_name(target: ast.expr, aliases: dict[str, str]) -> str:
    if isinstance(target, ast.Name):
        return aliases.get(target.id, target.id)
    if isinstance(target, ast.Attribute):
        prefix = call_name(target.value, aliases)
        return f"{prefix}.{target.attr}" if prefix else ""
    return ""


def boundary_access(name: str, call: ast.Call) -> tuple[str, str] | None:
    network = {"urllib.request.urlopen", "urllib.request.urlretrieve", "socket.create_connection"}
    package, _, method = name.rpartition(".")
    if name in network or (
        package in {"requests", "httpx"}
        and method in {"request", "get", "post", "put", "patch", "delete"}
    ):
        return "network-access", "review"
    if name in {"os.getenv", "os.environ.get"} and sensitive_key(call.args):
        return "credential-access", "review"
    return None


def sensitive_key(args: list[ast.expr]) -> bool:
    if not args or not isinstance(args[0], ast.Constant) or not isinstance(args[0].value, str):
        return False
    names = ("TOKEN", "SECRET", "PASSWORD", "PRIVATE_KEY", "API_KEY")
    return any(part in args[0].value.upper() for part in names)


def call_policy(name: str, call: ast.Call) -> tuple[str, str] | None:
    if name in {"builtins.eval", "builtins.exec"}:
        return "dynamic-execution", "review"
    if name in {"os.system", "os.popen", "asyncio.create_subprocess_shell"}:
        return "shell-execution", "block"
    if name in SHELL_CALLS and any(
        kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True
        for kw in call.keywords
    ):
        return "shell-execution", "block"
    return boundary_access(name, call)


def security(path: str, module: ast.Module) -> list[Signal]:
    hits: dict[tuple[str, str, str], Signal] = {}
    for call, scope, aliases in scoped_calls(module):
        name = call_name(call.func, aliases)
        policy = call_policy(name, call)
        if policy is None:
            continue
        rule, level = policy
        digest = hashlib.sha256(ast.dump(call).encode()).hexdigest()
        key = (rule, scope, digest)
        if key in hits:
            hits[key].score += 1
        else:
            hits[key] = Signal(
                rule,
                path,
                scope,
                f"Explicit {name} call at line {call.lineno}.",
                level,
                fingerprint=digest,
            )
    return list(hits.values())


def function_debt(path: str, module: ast.Module) -> Iterator[Signal]:
    seen: Counter[str] = Counter()
    for symbol, _, score in _functions(module):
        seen[symbol] += 1
        if score >= HOTSPOT_MIN:
            yield Signal(
                "complex-function",
                path,
                symbol,
                f"{score} branch decisions.",
                "debt",
                score,
                str(seen[symbol]),
            )


def coverage_limit(entry: Entry, attempted: int, size: int) -> str:
    if entry.mode not in (b"100644", b"100755"):
        return "Not a regular committed file."
    if entry.size > MAX_FILE:
        return f"File exceeds the {MAX_FILE}-byte limit."
    if attempted >= MAX_FILES or size + entry.size > MAX_BYTES:
        return f"Snapshot exceeds its {MAX_FILES}-file or {MAX_BYTES}-byte budget."
    return ""


def python_signals(path: str, source: str, signals: list[Signal]) -> str:
    module = _parse(path, source)
    if module is None:
        return "Python syntax could not be parsed."
    signals.extend(function_debt(path, module))
    try:
        signals.extend(security(path, module))
    except RecursionError:
        return "Python expression exceeds scanner depth."
    return ""


def snapshot(
    repo: Path, files: dict[str, Entry], revision: str
) -> tuple[list[Signal], list[Signal], dict[str, int]]:
    sources = {}
    signals: list[Signal] = []
    gaps = []
    size = attempted = python_entries = 0
    for path, entry in sorted(files.items()):
        if not path.endswith(".py"):
            continue
        python_entries += 1
        reason = coverage_limit(entry, attempted, size)
        if not reason:
            attempted += 1
            size += entry.size
            data = git(repo, "cat-file", "blob", entry.oid, limit=MAX_FILE)
            try:
                sources[path] = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                reason = "Source is not UTF-8."
            else:
                reason = python_signals(path, sources[path], signals)
        if reason:
            gaps.append(Signal("scan-coverage", path, "", f"{revision[:12]}: {reason}", "block"))
    for members in analyze_python(sources)["cycles"]:
        signals.append(
            Signal(
                "import-cycle",
                members[0],
                "",
                "Modules: " + ", ".join(members),
                "debt",
                members=tuple(members),
            )
        )
    return signals, gaps, {
        "python_entries": python_entries,
        "python_scanned": python_entries - len(gaps),
        "python_gaps": len(gaps),
        "other_entries": len(files) - python_entries,
    }


def delta(old: list[Signal], new: list[Signal], moved: dict[str, str]) -> list[Signal]:
    baseline = {
        (item.rule, moved.get(item.path, item.path), item.symbol, item.fingerprint): item.score
        for item in old
    }
    old_cycles = [{moved.get(path, path) for path in item.members} for item in old if item.members]
    return regressions(new, baseline, old_cycles)


def regressions(
    new: list[Signal], baseline: dict[tuple[str, str, str, str], int], old_cycles: list[set[str]]
) -> list[Signal]:
    findings = []
    for item in new:
        if item.members:
            if any(set(item.members) <= group for group in old_cycles):
                continue
        else:
            prior = baseline.get((item.rule, item.path, item.symbol, item.fingerprint), 0)
            if item.score <= prior:
                continue
            if prior:
                item.detail += f" Previously {prior}, now {item.score}."
        if item.severity == "debt":
            item.severity = "block"
        findings.append(item)
    return findings


def trusted_input(path: str, entry: Entry | None) -> bool:
    return (
        path in TRUSTED_FILES
        or path.startswith(TRUSTED_DIRS)
        or (entry is not None and entry.mode in {b"100755", b"120000", b"160000"})
        or path.endswith(
            (".sh", ".bash", ".ps1", ".js", ".mjs", ".ts", ".m", ".pth", ".so", ".dylib", ".whl")
        )
        or Path(path).name in {"package.json", "package-lock.json", "uv.lock", "requirements.txt"}
    )


def trusted_changes(old: dict[str, Entry], new: dict[str, Entry]) -> list[Signal]:
    findings = []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before == after:
            continue
        if trusted_input(path, before) or trusted_input(path, after):
            change = "Added" if before is None else "Deleted" if after is None else "Changed"
            findings.append(
                Signal("trusted-path", path, "", f"{change} a trusted project path.", "review")
            )
    return findings


def compare_snapshots(
    repo: Path, head_id: str, base_id: str | None
) -> tuple[list[Signal], bool, dict[str, dict[str, int]]]:
    head = tree(repo, head_id)
    findings, gaps, head_coverage = snapshot(repo, head, head_id)
    coverage = {"head": head_coverage}
    if base_id is not None:
        base = tree(repo, base_id)
        previous, base_gaps, coverage["base"] = snapshot(repo, base, base_id)
        gaps.extend(base_gaps)
        if gaps:
            return trusted_changes(base, head) + gaps, False, coverage
        findings = delta(previous, findings, renames(repo, base_id, head_id))
        findings.extend(trusted_changes(base, head))
    return findings + gaps, not gaps, coverage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--head", required=True)
    parser.add_argument("--base")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    findings: list[Signal] = []
    complete = False
    coverage: dict[str, dict[str, int]] = {}
    try:
        findings, complete, coverage = compare_snapshots(args.repo, args.head, args.base)
    except (OSError, ScanError) as exc:
        findings.append(Signal("scan-coverage", "", "", str(exc), "block"))
    except (RecursionError, StopIteration, ValueError):
        findings.append(
            Signal(
                "scan-coverage",
                "",
                "",
                "Unreadable snapshot metadata or excessive source depth.",
                "block",
            )
        )
    rows = [
        item.report()
        for item in sorted(findings, key=lambda f: (f.rule, f.path, f.symbol, f.detail))
    ]
    report = {
        "head": args.head,
        "base": args.base,
        "findings": rows,
        "complete": complete,
        "coverage": coverage,
    }
    try:
        args.output.write_text(
            json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8"
        )
    except OSError:
        print("The scan report could not be written.", file=sys.stderr)
        return 2
    if not complete:
        return 2
    return int(
        args.base is not None and any(row["severity"] in {"review", "block"} for row in rows)
    )


if __name__ == "__main__":
    raise SystemExit(main())
