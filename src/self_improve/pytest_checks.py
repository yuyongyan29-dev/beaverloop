"""Seal native pytest case identities and replay them in the verification sandbox."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import site
import sys
import sysconfig
import tempfile
import zipfile
from collections.abc import Sequence
from functools import lru_cache
from importlib.metadata import Distribution, PackagePath
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from .discovery import _MAX_CONTEXT, _module_paths, _python_modules, _source
from .project import LoopError, committed_snapshot, config_allows, content_at, safe_path
from .sandbox import _LINUX_PYTHON, ProbeResult, SandboxError, run_probe

if TYPE_CHECKING:
    from .engine import Check, Settings

# Only the pure-Python imports owned by the installed verifier distributions enter the sandbox.
_PACKAGES = {
    "pytest": {"pytest", "_pytest", "py.py"},
    "pluggy": {"pluggy"},
    "iniconfig": {"iniconfig"},
    "packaging": {"packaging"},
    "pygments": {"pygments"},
}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MISSING_INSTALLATION = "BeaverLoop's Python environment has no usable "


def missing_pytest_installation(spec: dict[str, Any]) -> bool:
    detail = spec.get("unavailable", "")
    return "runtime" not in spec and detail.startswith(
        (_MISSING_INSTALLATION, "Reinstall BeaverLoop with its pytest dependency; missing ")
    )


def _installed() -> dict[str, Distribution]:
    trusted = set(site.getsitepackages())
    if site.ENABLE_USER_SITE:
        trusted.add(site.getusersitepackages())
    installed: dict[str, Distribution] = {}
    for path in sys.path:
        if path in trusted:
            for dist in Distribution.discover(path=[path]):
                if name := dist.metadata["Name"]:
                    installed.setdefault(name.lower(), dist)
    return installed


def _module_file(file: PackagePath, modules: set[str]) -> bool:
    top = file.parts[0]
    if top in modules:
        return file.suffix == ".py" and ".." not in file.parts
    return len(file.parts) == 2 and top.endswith(".dist-info") and file.name == "METADATA"


def _pack(bundle: zipfile.ZipFile, installed: dict[str, Distribution], name: str) -> None:
    dist = installed.get(name)
    if dist is None or not dist.files:
        raise LoopError(
            f"{_MISSING_INSTALLATION}{name} installation for pytest verification. "
            "Use 'uv tool install <wheel>' or 'python -m pip install <wheel>' in a virtual environment. "
            "Run the trial again from the original project using the new installation. "
            "If a check still cannot collect cases, use a new --state directory for those checks "
            "and keep the existing trial. Start a new structure trial if its structural check was never created."
        )
    for file in sorted(dist.files):
        if _module_file(file, _PACKAGES[name]):
            entry = zipfile.ZipInfo(file.as_posix())  # fixed timestamps across fresh installs
            bundle.writestr(
                entry, Path(file.locate()).read_bytes(), compress_type=zipfile.ZIP_DEFLATED
            )


def _runtime() -> tuple[bytes, bytes, str]:
    return _pinned_runtime(_python_identity())


@lru_cache(maxsize=1)
def _pinned_runtime(identity: bytes) -> tuple[bytes, bytes, str]:
    installed = _installed()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in sorted(_PACKAGES):
            _pack(bundle, installed, name)
    runner = Path(__file__).with_name("_pytest_probe.py").read_bytes()
    data = archive.getvalue()
    return runner, data, hashlib.sha256(identity + runner + data).hexdigest()


def _python_identity() -> bytes:
    identity = f"{sys.implementation.name} {sys.version} {sysconfig.get_platform()}".encode()
    if sys.platform == "linux":
        try:
            with _LINUX_PYTHON.open("rb") as executable:
                identity += hashlib.file_digest(executable, "sha256").digest()
        except OSError as error:
            raise LoopError("Linux pytest verification requires /usr/bin/python3.") from error
    return identity


def _inventory(data: dict[str, Any], digest: str = "inventory") -> bool:
    return (
        isinstance(data.get(digest), str)
        and bool(_DIGEST.fullmatch(data[digest]))
        and type(data.get("count")) is int
        and data["count"] > 0
    )


def _test_path(path: object) -> bool:
    if not isinstance(path, str) or not path.endswith(".py"):
        return False
    parts = PurePosixPath(path)
    return not (
        parts.is_absolute()
        or path != parts.as_posix()
        or set(parts.parts) & {"..", ".git"}
        or "\\" in path
        or "\x00" in path
    )


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _frozen_inputs(spec: dict[str, Any]) -> bool:
    inputs = spec["inputs"]
    return (
        _strings(spec["implementation"])
        and isinstance(inputs, dict)
        and all(
            isinstance(k, str) and isinstance(v, str) and _DIGEST.fullmatch(v)
            for k, v in inputs.items()
        )
    )


def _sealed(spec: dict[str, Any]) -> bool:
    return _inventory(spec) and _inventory(spec, "runtime") and _frozen_inputs(spec)


def validate_pytest(spec: dict[str, Any]) -> dict[str, Any]:
    if not _test_path(spec.get("test")):
        raise LoopError("A pytest check requires a relative Python test file.")
    fields = set(spec) - {"kind", "test"}
    if not fields or (fields == {"unavailable"} and isinstance(spec["unavailable"], str)):
        return spec
    if fields == {"runtime", "inventory", "count", "inputs", "implementation"} and _sealed(spec):
        return spec
    raise LoopError("Invalid frozen pytest case inventory. Initialize a fresh trial.")


def _valid_trace(data: dict[str, Any]) -> bool:
    return (
        all(_strings(data[key]) for key in ("sources", "inputs", "data_inputs"))
        and type(data["calls"]) is int
        and isinstance(data["lines"], list)
        and all(type(line) is int and line > 0 for line in data["lines"])
    )


def _case_scopes(data: dict[str, Any]) -> bool:
    scopes = data["failure_scopes"]
    return (
        type(data["count"]) is int and isinstance(scopes, list) and all(_strings(s) for s in scopes)
    )


def _fixture_record(value: Any) -> bool:
    return isinstance(value, dict) and all(
        isinstance(p, str) and _strings(names) for p, names in value.items()
    )


def _read_json(result: ProbeResult) -> Any:
    if result.returncode:
        return None
    try:
        return json.loads(result.stdout)
    except (ValueError, RecursionError):
        return None


def _decode(result: ProbeResult) -> dict[str, Any]:
    data = _read_json(result)
    if not isinstance(data, dict) or data.keys() != {
        "status",
        "message",
        "inventory",
        "count",
        "sources",
        "fixtures",
        "failure_scopes",
        "data_inputs",
        "inputs",
        "calls",
        "lines",
    }:
        raise LoopError("Pytest did not finish with a complete verification report.")
    if data["status"] not in ("pass", "fail", "unknown") or not isinstance(data["message"], str):
        raise LoopError("Invalid pytest verification outcome.")
    if not all((_valid_trace(data), _case_scopes(data), _fixture_record(data["fixtures"]))):
        raise LoopError("Invalid pytest execution trace.")
    return data


def _receipt(root: Path, test: str, timeout: int, witness: tuple[str, ...] = ()) -> dict[str, Any]:
    if not safe_path(root, test).is_file():
        raise LoopError("The frozen pytest file is missing.")
    runner, archive, _ = _runtime()
    with tempfile.TemporaryDirectory(dir=root, prefix=".beaverloop-pytest-") as directory:
        stage = Path(directory)
        (stage / "runtime.zip").write_bytes(archive)
        script = stage / "probe.py"
        script.write_bytes(runner)
        result = run_probe(
            root,
            ("python3", "-I", "-S", "-B", script.relative_to(root).as_posix(), test, *witness),
            "",
            timeout,
            installed_python=True,
        )
    return _decode(result)


def _package(path: str) -> str:
    relative = path.removeprefix("src/").split("/", 1)
    return relative[0]


def _implementation_size(root: Path, path: str) -> int:
    if not _source(path):
        return 0
    source = content_at(root, path)
    if source and _python_modules(source, path)[2]:
        return len(source.encode())
    return 0


def _observed_scope(
    root: Path, files: set[str], paths: list[str], case: Check, settings: Settings, automatic: bool
) -> list[str]:
    observed = files.intersection(paths)
    requested = case.get("edit_paths", settings["allow"])
    if automatic:
        packages = {_package(path) for path in requested}
        observed = {p for p in observed if _package(p) in packages}
    else:
        observed = {
            p
            for p in observed
            if config_allows(p, requested) and config_allows(p, settings["allow"])
        }
    return _bounded_sources(root, observed)


def _bounded_sources(root: Path, observed: set[str]) -> list[str]:
    sizes = {path: size for path in sorted(observed) if (size := _implementation_size(root, path))}
    if not sizes or sum(sizes.values()) > _MAX_CONTEXT:
        raise LoopError(
            "No bounded implementation scope was exercised by this pytest case. Supply --config."
        )
    return list(sizes)


def _input_hash(root: Path, path: str) -> str:
    with safe_path(root, path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _case_sources(
    root: Path,
    files: set[str],
    data: dict[str, Any],
    check: Check,
    settings: Settings,
    automatic: bool,
) -> list[str]:
    if data["status"] != "fail":
        return _observed_scope(root, files, data["sources"], check, settings, automatic)
    sources: set[str] = set()
    for case in data["failure_scopes"]:
        sources.update(_observed_scope(root, files, case, check, settings, automatic))
    return _bounded_sources(root, sources)


def _approved_observed(files: set[str], observed: list[str], allow: list[str]) -> list[str]:
    return sorted(p for p in files.intersection(observed) if _source(p) and config_allows(p, allow))


def _seal(
    root: Path, files: set[str], check: Check, settings: Settings, automatic: bool,
    observed: set[str],
) -> dict[str, Any]:
    test = check["platform"]["test"]
    spec = check["platform"] = {"kind": "pytest", "test": test}
    report: dict[str, Any] = {"outcome": "unknown", "collected_cases": 0}
    try:
        data = _receipt(root, test, settings["check_timeout"])
        report["collected_cases"] = data["count"]
        if data["status"] == "unknown" or not _inventory(data):
            raise LoopError(data["message"] or "No confirmed pytest cases.")
        sources = _case_sources(root, files, data, check, settings, automatic)
        if automatic:
            check["edit_paths"] = sources
        inputs = {p: _input_hash(root, p) for p in files.intersection(data["inputs"])}
        spec.update(
            runtime=_runtime()[2],
            inventory=data["inventory"],
            count=data["count"],
            implementation=sources,
            inputs=inputs,
            data_reads=data["data_inputs"],
            fixtures=data["fixtures"],
        )
        observed.update(
            sources if automatic else _approved_observed(files, data["sources"], settings["allow"])
        )
        report.update(outcome=data["status"], detail=data["message"][:500])
    except (LoopError, SandboxError, OSError, UnicodeError) as error:
        report["detail"] = spec["unavailable"] = str(error)[:500]
    return report


def _fixture_imports(path: str, source: str, fixtures: list[str]) -> set[str]:
    if PurePosixPath(path).name == "conftest.py":
        return _python_modules(source, path)[0]
    tree = ast.parse(source)
    return _fixture_bindings(tree, fixtures, path)


def _referenced_names(body: ast.AST) -> set[str]:
    return {node.id for node in ast.walk(body) if isinstance(node, ast.Name)}


def _fixture_bindings(tree: ast.Module, fixtures: list[str], path: str) -> set[str]:
    used: set[str] = set()
    statements: list[ast.stmt] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in fixtures:
            used.update(_referenced_names(node))
            statements.append(node)
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)) and _uses_import(node, used):
            statements.append(node)
    return _python_modules(ast.unparse(ast.Module(body=statements, type_ignores=[])), path)[0]


def _uses_import(node: ast.Import | ast.ImportFrom, used: set[str]) -> bool:
    return any((alias.asname or alias.name.partition(".")[0]) in used for alias in node.names)


def _dependencies(modules: set[str], inputs: set[str]) -> set[str]:
    return {path for module in modules for path in _module_paths(module) if path in inputs}


def _fixture_dependencies(root: Path, inputs: set[str], fixtures: dict[str, list[str]]) -> set[str]:
    pending = set(fixtures).intersection(inputs)
    files = pending | {p for p in inputs if PurePosixPath(p).name == "conftest.py"}
    for path in files:
        modules = _fixture_imports(path, content_at(root, path) or "", fixtures.get(path, []))
        pending.update(_dependencies(modules, inputs))
    # Fixture source itself is protected, but unrelated imports elsewhere in the same test file aren't fixtures.
    found = set(files)
    pending.difference_update(found)
    while pending:
        path = pending.pop()
        found.add(path)
        modules = _python_modules(content_at(root, path) or "", path)[0]
        pending.update(_dependencies(modules, inputs) - found)
    return found


def _freeze_inputs(
    root: Path, candidates: list[Check], previous: list[Check], observed: set[str]
) -> None:
    # Authorization covers the trial; observed implementation for a proposal is narrower.
    # An observed source can still supply expected values through a fixture or a data read.
    sources = observed | {p for check in previous for p in check["platform"].get("implementation", [])}
    for check in candidates:
        spec = check["platform"]
        definitions = spec.pop("fixtures", {})
        text_reads = spec.pop("data_reads", [])
        if inputs := spec.get("inputs"):
            try:
                fixtures = _fixture_dependencies(root, set(inputs), definitions)
            except (SyntaxError, UnicodeError, ValueError, RecursionError, LoopError):
                fixtures = set(inputs)
            fixtures.update(text_reads)
            spec["inputs"] = {p: v for p, v in inputs.items() if p not in sources - fixtures}


def _protected_paths(checks: list[Check]) -> set[str]:
    return {path for check in checks for path in check["platform"].get("inputs", {})}


def _protect_shared_inputs(
    checks: list[Check], reports: dict[str, dict[str, Any]], previous: list[Check]
) -> None:
    frozen = _protected_paths([*checks, *previous])
    for check in checks:
        spec = check["platform"]
        if "runtime" in spec:
            spec["implementation"] = [p for p in spec["implementation"] if p not in frozen]
            report = reports[spec["test"]]
            if not spec["implementation"] and report["outcome"] == "fail":
                report.update(
                    outcome="unknown",
                    detail="This implementation is also a frozen verification input.",
                )


def _pytest_checks(checks: Sequence[Check]) -> list[Check]:
    return [check for check in checks if check.get("platform", {}).get("kind") == "pytest"]


def freeze_pytest(
    repo: Path,
    base: str,
    names: list[str],
    settings: Settings,
    *,
    automatic: bool,
    previous_checks: Sequence[Check] = (),
) -> dict[str, dict[str, Any]]:
    candidates = _pytest_checks(settings["checks"])
    if not candidates:
        return {}
    previous = _pytest_checks(previous_checks)
    files = set(names)
    observed: set[str] = set()
    with committed_snapshot(repo, base) as root:
        reports = {
            c["platform"]["test"]: _seal(root, files, c, settings, automatic, observed)
            for c in candidates
        }
        _freeze_inputs(root, candidates, previous, observed)
    _protect_shared_inputs(candidates, reports, previous)
    if automatic:
        settings["allow"] = sorted({p for check in settings["checks"] for p in check["edit_paths"]})
    return reports


def _verify_inputs(root: Path, spec: dict[str, Any]) -> None:
    if "runtime" not in spec:
        raise LoopError(spec.get("unavailable") or "Initialize the pytest check in a fresh trial.")
    if _runtime()[2] != spec["runtime"]:
        raise LoopError(
            "The installed Python or pytest verifier changed. Run the active trial to reverify it."
        )
    for path, expected in spec["inputs"].items():
        if _input_hash(root, path) != expected:
            raise LoopError(f"The frozen pytest verification input changed: {path}")


def _observation(data: dict[str, Any]) -> ProbeResult:
    if data["calls"] < 1 or not data["lines"]:
        return ProbeResult(77, "UNCONFIRMED test did not exercise the target function\n", "")
    return ProbeResult(0, json.dumps({"calls": data["calls"], "lines": data["lines"]}) + "\n", "")


class PytestInventoryMismatch(ProbeResult):
    """The verifier receipt differs from the frozen case inventory."""


def _verified_result(
    data: dict[str, Any],
    spec: dict[str, Any],
    witness: tuple[str, ...] = (),
    *,
    mismatch_result: type[ProbeResult] = ProbeResult,
) -> ProbeResult:
    if data["status"] == "unknown":
        return ProbeResult(77, "UNCONFIRMED " + data["message"] + "\n", "")
    if (data["inventory"], data["count"]) != (spec["inventory"], spec["count"]):
        return mismatch_result(77, "UNCONFIRMED collected pytest cases changed\n", "")
    if data["status"] == "fail":
        if not spec["implementation"]:
            return ProbeResult(
                77, "UNCONFIRMED the implementation also supplies frozen test inputs\n", ""
            )
        return ProbeResult(1, "FAIL " + data["message"] + "\n", "")
    if witness:
        return _observation(data)
    return ProbeResult(0, "PASS\n", "")


def verify_pytest(
    root: Path, spec: dict[str, Any], timeout: int, witness: tuple[str, ...] = ()
) -> ProbeResult:
    _verify_inputs(root, spec)
    return _verified_result(_receipt(root, spec["test"], timeout, witness), spec, witness)


def verify_runtime_change(
    root: Path, spec: dict[str, Any], timeout: int, implementation: set[str]
) -> ProbeResult:
    _verify_inputs(root, spec)
    data = _receipt(root, spec["test"], timeout)
    result = _verified_result(data, spec, mismatch_result=PytestInventoryMismatch)
    if result.returncode not in {0, 1}:
        return result
    seen = set(data["inputs"])
    fixtures = _fixture_dependencies(root, seen, data["fixtures"]) | set(data["data_inputs"])
    observed = implementation.intersection(data["sources"]) - fixtures
    extra = seen - set(spec["inputs"]) - observed
    if extra:
        return ProbeResult(77, "UNCONFIRMED the installed verifier read new test inputs\n", "")
    return result
