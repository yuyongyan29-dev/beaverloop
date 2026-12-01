"""Select and verify one behavior-tested extraction from a committed Python implementation."""

from __future__ import annotations

import ast
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .architecture import HOTSPOT_MIN, function_decisions
from .project import LoopError, content_at, safe_path
from .sandbox import ProbeResult, SandboxError
from .structure_proof import observe_test


def shape(source: str, target: str, original: set[str]) -> str:
    tree = ast.parse(source)
    matches = 0
    definitions = sum(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) for node in ast.walk(tree)
    )
    if definitions != len(function_decisions("<shape>", source)):
        raise ValueError("Ambiguous duplicate function names prevent an independent comparison.")

    def scope(body: list[ast.stmt], prefix: str) -> list[ast.stmt]:
        nonlocal matches
        kept = []
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                stmt.body = scope(stmt.body, prefix + stmt.name + ".")
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + stmt.name
                if name == target:
                    matches += 1
                    stmt.body = [ast.Pass()]
                elif (
                    name not in original
                    and stmt.name.startswith("_")
                    and not stmt.name.startswith("__")
                ):
                    continue
            kept.append(stmt)
        return kept

    tree.body = scope(tree.body, "")
    if matches != 1:
        raise ValueError("The original function must remain present exactly once.")
    return hashlib.sha256(ast.dump(tree).encode()).hexdigest()


def select_structural_change(
    root: Path, checks: list[Any], allow: list[str] | None = None
) -> tuple[dict[str, Any] | None, str]:
    from .import_cycle import select_import_cycle

    note = ""
    try:
        cycle = select_import_cycle(root, checks, allow)
    except (LoopError, OSError, ValueError, RecursionError) as error:
        cycle = None
        note = f" Module import scan: {error}"
    if cycle is not None:
        return cycle
    contract, reason = select_structure(root, checks)
    return contract, reason + note


def _observe(
    root: Path, test: str, path: str, name: str, timeout: int, pytest: dict[str, Any] | None
) -> ProbeResult:
    if pytest is not None:
        from .pytest_checks import verify_pytest

        return verify_pytest(root, pytest, timeout, (path, name))
    return observe_test(root, test, path, name, timeout)


def _witness_path(check: Any, pytest_witnesses: dict[str, Any]) -> str | None:
    spec = check.get("platform", {})
    if spec.get("kind") == "pytest" and "inventory" in spec:
        test = str(spec["test"])
        pytest_witnesses[test] = spec
        return test
    if check["id"].startswith("auto-unittest-"):
        return str(check["argv"][-1])
    return None


def _witness_files(checks: list[Any]) -> tuple[dict[str, list[str]], dict[str, Any]]:
    by_file: dict[str, list[str]] = {}
    pytest_witnesses: dict[str, Any] = {}
    for check in checks:
        test = _witness_path(check, pytest_witnesses)
        if test is None:
            continue
        for name in check.get("edit_paths", []):
            if name.endswith(".py"):
                by_file.setdefault(name, []).append(test)
    return by_file, pytest_witnesses


def select_structure(root: Path, checks: list[Any]) -> tuple[dict[str, Any] | None, str]:
    observations = []
    by_file, pytest_witnesses = _witness_files(checks)
    test_texts: dict[str, str] = {}
    for path, tests in by_file.items():
        source = content_at(root, path)
        if source is None:
            continue
        counts = function_decisions(path, source)
        for test in tests:
            if test not in test_texts:
                test_texts[test] = content_at(root, test) or ""
            for name, count in counts.items():
                if count >= HOTSPOT_MIN and "<locals>" not in name:
                    direct = name.rpartition(".")[-1] in test_texts[test]
                    observations.append((not direct, -count, path, name, test))
    deadline = time.monotonic() + 30
    for _, negative, path, name, test in sorted(observations)[:32]:
        remaining = int(deadline - time.monotonic())
        if remaining < 1:
            break
        try:
            result = _observe(root, test, path, name, min(remaining, 4), pytest_witnesses.get(test))
        except (SandboxError, LoopError, OSError):
            continue
        if result.returncode:
            continue
        receipt = json.loads(result.stdout)
        if len(receipt["lines"]) < 3:
            continue
        source = content_at(root, path)
        assert source is not None
        counts = function_decisions(path, source)
        try:
            fingerprint = shape(source, name, set(counts))
        except (ValueError, RecursionError):
            continue
        spec = {
            "kind": "python-structure",
            "file": path,
            "function": name,
            "test": test,
            "before": -negative,
            "limit": -negative - max(2, (-negative + 4) // 5),
            "shape": fingerprint,
            "original": sorted(counts),
            "total": sum(counts.values()),
            "observed_calls": receipt["calls"],
            "observed_lines": receipt["lines"],
        }
        if test in pytest_witnesses:
            spec["pytest"] = pytest_witnesses[test]
        key = hashlib.sha256(f"{path}:{name}".encode()).hexdigest()[:16]
        return {"id": "structure-" + key, "edit_paths": [path], "platform": spec, "on": ["*"]}, (
            f"{test} exercised {name} in {path} on {len(receipt['lines'])} lines."
        )
    return (
        None,
        "No import cycle or complex function with a passing, observed offline behavior check was selected within the scan budget.",
    )


def structure_regression(spec: dict[str, Any], source: str) -> dict[str, Any] | None:
    """Freeze the accepted target and extracted helpers for later regression checks."""
    counts = function_decisions(spec["file"], source)
    if spec["function"] not in counts:
        return None
    names = {spec["function"], *(counts.keys() - set(spec["original"]))}
    return {**spec, "regression_limits": {name: counts[name] for name in sorted(names)}}


def _check_structure_regression(
    root: Path, spec: dict[str, Any], source: str, timeout: int
) -> ProbeResult:
    counts = function_decisions(spec["file"], source)
    for name, limit in spec["regression_limits"].items():
        if name not in counts or counts[name] > limit:
            return ProbeResult(
                1, f"FAIL {spec['file']} {name}: preserve the accepted limit of {limit} decisions.\n", ""
            )
    result = _observe(root, spec["test"], spec["file"], spec["function"], timeout, spec.get("pytest"))
    return result if result.returncode else ProbeResult(0, "PASS\n", "")


def verify_structure(root: Path, spec: dict[str, Any], timeout: int) -> ProbeResult:
    if not safe_path(root, spec["test"]).is_file():
        return ProbeResult(77, "", "The frozen behavioral test is missing.")
    source = content_at(root, spec["file"])
    if source is None:
        return ProbeResult(1, "FAIL the original implementation file must remain\n", "")
    if "regression_limits" in spec:
        return _check_structure_regression(root, spec, source, timeout)
    return _check_extraction(root, spec, source, timeout)


def _fits_extraction_limit(counts: dict[str, int], spec: dict[str, Any]) -> bool:
    name, limit = spec["function"], spec["limit"]
    new_counts = [count for key, count in counts.items() if key not in spec["original"]]
    return (
        name in counts
        and max([counts[name], *new_counts]) <= limit
        and sum(counts.values()) <= spec["total"] + 1
    )


def _check_extraction(root: Path, spec: dict[str, Any], source: str, timeout: int) -> ProbeResult:
    path, name, test = spec["file"], spec["function"], spec["test"]
    try:
        fingerprint = shape(source, name, set(spec["original"]))
    except (SyntaxError, ValueError, RecursionError):
        fingerprint = ""
    if fingerprint != spec["shape"]:
        return ProbeResult(
            1,
            "FAIL preserve the target signature and all surrounding definitions; extract private helpers only\n",
            "",
        )
    counts = function_decisions(path, source)
    behavior = _observe(root, test, path, name, timeout, spec.get("pytest"))
    if behavior.returncode:
        return behavior
    if not _fits_extraction_limit(counts, spec):
        return ProbeResult(
            1,
            f"FAIL {path} {name}: {counts.get(name)} decisions, target at most {spec['limit']}; "
            "reduce the most complex function, preserve behavior, and keep helpers below the same limit.\n",
            "",
        )
    return ProbeResult(0, "PASS\n", "")


def _validate_witness(spec: dict[str, Any]) -> None:
    if "pytest" in spec:
        from .pytest_checks import validate_pytest

        witness = spec["pytest"]
        if (
            not isinstance(witness, dict)
            or witness.get("kind") != "pytest"
            or witness.get("test") != spec.get("test")
            or "inventory" not in validate_pytest(witness)
        ):
            raise LoopError("Invalid frozen pytest structure witness.")


def _validate_regression_limits(spec: dict[str, Any]) -> None:
    if "regression_limits" not in spec:
        return
    limits = spec["regression_limits"]
    if (
        not isinstance(limits, dict)
        or spec.get("function") not in limits
        or not all(isinstance(name, str) and type(limit) is int and limit >= 0 for name, limit in limits.items())
    ):
        raise LoopError("Invalid accepted structure regression limits.")


def validate_structure(spec: dict[str, Any]) -> dict[str, Any]:
    strings = ("file", "function", "test", "shape")
    numbers = ("before", "limit", "total", "observed_calls")
    _validate_witness(spec)
    if (
        set(spec) - {"pytest", "regression_limits"} != {"kind", *strings, *numbers, "original", "observed_lines"}
        or not all(isinstance(spec[k], str) and spec[k] for k in strings)
        or not all(type(spec[k]) is int and spec[k] > 0 for k in numbers)
        or not isinstance(spec["original"], list)
        or not all(isinstance(f, str) for f in spec["original"])
        or not isinstance(spec["observed_lines"], list)
        or not all(type(n) is int and n > 0 for n in spec["observed_lines"])
    ):
        raise LoopError(
            "Invalid frozen Python structure contract. Initialize a new structure trial."
        )
    _validate_regression_limits(spec)
    return spec
