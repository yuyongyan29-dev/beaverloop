"""Build a conservative, read-only inventory from a committed Git tree."""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import re
import tomllib
from collections.abc import Callable, Iterator
from functools import cache
from glob import escape
from itertools import chain
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from .project import LoopError, git, require_committed_entry
from .pytest_discovery import PytestLayout, layout
from .web_entry import static_checks

_DEFAULT_PYTEST = PytestLayout()
_JS = {".js", ".mjs", ".cjs"}
_NATIVE_TS = {".ts", ".mts", ".cts"}
_NODE_SOURCE = _JS | _NATIVE_TS
_TS = _NATIVE_TS | {".tsx"}
_JS_INVENTORY = _NODE_SOURCE | {".jsx", ".tsx"}
_TS_DECLARATIONS = (".d.ts", ".d.mts", ".d.cts")
_NODE_TEST_DIRS = {"test", "tests", "__tests__"}
_EXCLUDED = {"node_modules", "vendor", "dist", "build", "coverage", "__pycache__"}
_PROTECTED = {
    "test",
    "tests",
    "spec",
    "specs",
    "fixture",
    "fixtures",
    "snapshot",
    "snapshots",
    "mock",
    "mocks",
    "probe",
    "probes",
    "check",
    "checks",
    "testing",
    "testkit",
    "conftest",
    "verification",
    "verify",
    "acceptance",
    "benchmark",
    "benchmarks",
    "e2e",
    "harness",
    "helper",
    "helpers",
    "support",
    "setup",
    "scripts",
    "tools",
    "examples",
    "golden",
    "oracle",
    "expected",
    "expectations",
}
_MAX_CHECKS = 32
_MAX_CONTEXT = 120_000
_MAP_LIMIT = 40
_MAX_SCAN_BYTES = 2_000_000
_ENTRY_IMPORT_HOPS = 3
_NODE_GRAPH_LIMIT = 32

# Kept in the frozen check argv. The project never supplies the runner or its success marker.
_PYTHON_RUNNER = """\
import contextlib
import importlib
import os
import sys
import unittest
from pathlib import Path

root = Path.cwd()
target = root / sys.argv[1]
package_root = target.parent
while package_root != root and (package_root / "__init__.py").is_file():
    package_root = package_root.parent
module_name = ".".join(target.relative_to(package_root).with_suffix("").parts)
external = []
def audit(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.bind", "subprocess.Popen",
                 "os.system", "os.exec", "os.posix_spawn"}:
        external.append(event)
        raise PermissionError("Automatic offline tests cannot access services or launch processes")

sys.addaudithook(audit)
sys.path[:0] = [str(package_root), str(root), str(root / "src")]

def run():
    result = unittest.TestResult()
    with open(os.devnull, "w") as quiet, contextlib.redirect_stdout(quiet), contextlib.redirect_stderr(quiet):
        module = importlib.import_module(module_name)
        if Path(module.__file__).resolve() != target.resolve():
            return 77, "UNCONFIRMED ambiguous test import"
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        suite.run(result)
    if external:
        return 77, "UNCONFIRMED test uses a service or child process"
    if result.errors:
        case, trace = result.errors[0]
        return 77, "UNCONFIRMED " + case.id() + " " + trace.strip().splitlines()[-1][:320]
    if not result.testsRun or result.skipped or result.expectedFailures or result.unexpectedSuccesses:
        return 77, "UNCONFIRMED empty, skipped, or expected-failure tests"
    if result.failures:
        case, trace = result.failures[0]
        return 1, "FAIL " + case.id() + " " + trace.strip().splitlines()[-1][:320]
    return 0, "PASS"

try:
    status, message = run()
except ModuleNotFoundError as exc:
    name = exc.name
    status, message = 77, "UNCONFIRMED test setup: ModuleNotFoundError"
    if isinstance(name, str) and len(name) <= 200 and all(
        part.isidentifier() for part in name.split(".")
    ):
        message = "UNCONFIRMED missing Python module: " + name
except (Exception, SystemExit) as exc:
    status, message = 77, "UNCONFIRMED test setup: " + type(exc).__name__
print(message.replace(str(root) + "/", ""))
sys.exit(status)
"""

# A native node:test reporter receives events in the parent process. Timing, console
# output and temporary filenames never take part in the pass/fail comparison.
_NODE_REPORTER = """\
import path from 'node:path';
export default async function* report(events) {
    let cases = 0;
    let failed = '';
    let unknown = '';
    for await (const {type, data} of events) {
        if (type !== 'test:pass' && type !== 'test:fail') continue;
        const error = data.details?.error;
        if (data.skip || data.todo) unknown = 'skipped or pending test';
        if (error?.failureType === 'subtestsFailed') continue;
        if (type === 'test:fail') {
            if (error?.cause?.code === 'ERR_ASSERTION') {
                failed ||= data.name + ' ' + String(error.cause.message).slice(0, 320);
            } else {
                unknown ||= error?.cause?.code || error?.failureType || 'test setup';
            }
        }
        if (data.details?.type !== 'suite' && data.file && path.resolve(data.name) !== data.file) {
            cases++;
        }
    }
    if (unknown || !cases) {
        process.exitCode = 77;
        yield 'UNCONFIRMED ' + (unknown || 'no confirmed test cases') + '\\n';
    } else if (failed) {
        process.exitCode = 1;
        yield 'FAIL ' + failed.replaceAll(process.cwd() + '/', '') + '\\n';
    } else {
        yield 'PASS\\n';
    }
}
"""

# A committed standalone QA script can use strict assertions without a test framework.
# Report only assertion evidence so console noise does not change reproduction.
_NODE_ASSERTION_SCRIPT = """\
import assert from 'node:assert/strict';
import {Console} from 'node:console';
import {syncBuiltinESMExports} from 'node:module';
import {Writable} from 'node:stream';
import {pathToFileURL} from 'node:url';

let attempted = false;
let passed = false;
for (const name of [
    'ok', 'equal', 'notEqual', 'strictEqual', 'notStrictEqual', 'deepEqual', 'notDeepEqual',
    'deepStrictEqual', 'notDeepStrictEqual', 'match', 'doesNotMatch', 'throws', 'doesNotThrow', 'ifError',
]) {
    const original = assert[name];
    assert[name] = (...args) => {
        attempted = true;
        const result = original(...args);
        passed = true;
        return result;
    };
}
syncBuiltinESMExports();
globalThis.console = new Console(new Writable({write(_data, _encoding, done) { done(); }}));
try {
    await import(pathToFileURL(process.argv[1]).href);
    if (passed) {
        process.stdout.write('PASS\\n');
    } else {
        process.exitCode = 77;
        process.stdout.write('UNCONFIRMED no completed strict assertion methods\\n');
    }
} catch (error) {
    if (attempted && error instanceof assert.AssertionError) {
        process.exitCode = 1;
        const message = error.message.slice(0, 320).replaceAll(process.cwd() + '/', '');
        process.stdout.write('FAIL ' + message + '\\n');
    } else {
        process.exitCode = 77;
        process.stdout.write('UNCONFIRMED ' + (error?.code || error?.name || 'test setup') + '\\n');
    }
}
"""

_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*|\brequire\s*\(\s*)["']([^"'\n]+)["']""")
_TS_TYPE_DECLARATION = re.compile(
    r"""(?m)^[ \t]*(?:import|export)[ \t]+type[ \t]+"""
    r"""(?:\{[\w$\s,]*\}|\*(?:\s+as\s+[\w$]+)?|[\w$]+)\s+from\s+"""
    r"""(?:"[^"\\\r\n]*"|'[^'\\\r\n]*')(?=[ \t]*(?:;|//|\r?$))"""
)
_JS_PURE = {
    "test",
    "assert",
    "assert/strict",
    "path",
    "path/posix",
    "path/win32",
    "url",
    "util",
    "buffer",
    "string_decoder",
    "querystring",
    "events",
    "constants",
}
_JS_IMPLEMENTATION_BUILTINS = _JS_PURE - {"test", "assert", "assert/strict"}
_JS_TEST_HELPER_BUILTINS = _JS_PURE - {"test"}
_JS_ENVIRONMENT = re.compile(
    r"\b(?:fetch|WebSocket|EventSource|XMLHttpRequest|process|globalThis|Deno|Bun)\b"
    r"""|\b(?:import|eval|Function)\s*\(|\brequire\s*\(\s*(?![\s'"])"""
)


def _tree(
    repo: Path, revision: str
) -> tuple[str, dict[str, tuple[str, int]], dict[str, str]]:
    base = git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").strip()
    try:
        rows = git(repo, "ls-tree", "--full-tree", "-rlz", base)
    except UnicodeDecodeError as error:
        raise LoopError("Automatic discovery requires UTF-8 Git paths.") from error
    files: dict[str, tuple[str, int]] = {}
    objects: dict[str, str] = {}
    for row in rows.split("\0"):
        if row:
            header, name = row.split("\t", 1)
            mode, _, oid, size = header.split()
            objects[name] = oid
            files[name] = (mode, int(size) if size != "-" else 0)
    return base, files, objects


def _ordinary(mode: str) -> bool:
    return mode in {"100644", "100755"}


def _visible(name: str) -> bool:
    return not any(p.startswith(".") or p in _EXCLUDED for p in PurePosixPath(name).parts)


def _node_suite_filename(path: PurePosixPath) -> bool:
    return path.stem.endswith((".test", ".spec")) or path.stem in {"test", "spec"}


def _node_qa_script(path: PurePosixPath) -> bool:
    return path.parent.name == "qa" and path.stem.startswith("verify-")


def _test_file(name: str, *, js_suffixes: set[str] = _JS) -> bool:
    path = PurePosixPath(name)
    if path.suffix == ".py":
        return path.stem.startswith("test_") or path.stem.endswith("_test") or path.stem == "test"
    return path.suffix in js_suffixes and (
        _node_suite_filename(path)
        or _node_qa_script(path)
        or bool(_NODE_TEST_DIRS.intersection(path.parts[:-1]))
    )


def _type_test_file(path: PurePosixPath) -> bool:
    return path.suffix in _TS and (
        path.stem.endswith((".test-d", ".spec-d")) or "test-d" in path.parts[:-1]
    )


def _inventory_test_file(name: str) -> bool:
    if name.endswith(_TS_DECLARATIONS):
        return False
    return _type_test_file(PurePosixPath(name)) or _test_file(name, js_suffixes=_JS_INVENTORY)


def _source(name: str) -> bool:
    # Literal allow-list entries are evaluated by fnmatch in the engine.
    if not _visible(name) or not re.fullmatch(r"[\w./-]+", name) or _inventory_test_file(name):
        return False
    path = PurePosixPath(name)
    words = set(re.split(r"[._/\-]+", name.casefold()))
    return (
        not words.intersection(_PROTECTED)
        and path.suffix in {".py", *_NODE_SOURCE}
        and not name.endswith(_TS_DECLARATIONS)
    )


def _entrypoints(names: set[str]) -> set[str]:
    stems = {"main", "__main__", "app", "cli", "server", "index"}
    return {n for n in names if _source(n) and PurePosixPath(n).stem in stems}


def _module_paths(module: str) -> list[str]:
    path = module.replace(".", "/")
    return [
        f"{prefix}{path}{suffix}" for prefix in ("", "src/") for suffix in (".py", "/__init__.py")
    ]


def _config_at(repo: Path, base: str, files: dict[str, tuple[str, int]], path: str) -> str:
    if files[path][1] > _MAX_CONTEXT:
        raise LoopError("Pytest configuration exceeds the discovery reading budget.")
    try:
        return git(repo, "cat-file", "blob", f"{base}:{path}")
    except UnicodeDecodeError as error:
        raise LoopError(f"Could not read {path} as UTF-8.") from error


def _mapped_tests(
    repo: Path, base: str, files: dict[str, tuple[str, int]], names: set[str]
) -> list[str]:
    try:
        selection = layout(names, lambda path: _config_at(repo, base, files, path))
    except LoopError:
        selection = PytestLayout()
    return sorted(n for n in names if _inventory_test_file(n) or selection.selected(n))


def _package_exports(value: object) -> set[str]:
    paths: set[str] = set()
    pending = [value]
    while pending:
        target = pending.pop()
        if isinstance(target, dict):
            pending.extend(target.values())
        elif isinstance(target, list):
            pending.extend(target)
        elif isinstance(target, str) and target.startswith("./") and "*" not in target:
            paths.add(target)
    return paths


def _manifest_entry_paths(data: dict[str, object], directory: PurePosixPath) -> set[str]:
    bins = data.get("bin")
    legacy = list(bins.values()) if isinstance(bins, dict) else [bins]
    legacy.append(data.get("main"))
    targets = _package_exports(data.get("exports"))
    targets.update(path for path in legacy if isinstance(path, str))
    return {
        path.as_posix()
        for path in map(directory.joinpath, targets)
        if not path.is_absolute() and ".." not in path.parts and path.name != "package.json"
    }


def _package_entries(
    repo: Path, base: str, names: set[str], files: dict[str, tuple[str, int]]
) -> tuple[set[str], int]:
    manifests = sorted(
        (name for name in names if PurePosixPath(name).name == "package.json"),
        key=lambda name: (name != "package.json", name),
    )
    entries: set[str] = set()
    omitted = max(0, len(manifests) - _MAP_LIMIT)
    total = 0
    for manifest in manifests[:_MAP_LIMIT]:
        size = files[manifest][1]
        if size > _MAX_CONTEXT or total + size > _MAX_SCAN_BYTES:
            omitted += 1
            continue
        total += size
        try:
            data = json.loads(git(repo, "cat-file", "blob", f"{base}:{manifest}"))
        except (ValueError, RecursionError):
            omitted += 1
            continue
        if not isinstance(data, dict):
            omitted += 1
            continue
        directory = PurePosixPath(manifest).parent
        entries.update(names.intersection(_manifest_entry_paths(data, directory)))
    return entries, omitted


def project_map(repo: Path, revision: str) -> dict[str, object]:
    base, files, _ = _tree(repo, revision)
    return _project_map(repo, base, files)


def _pyproject_entries(
    repo: Path, base: str, files: dict[str, tuple[str, int]], names: set[str]
) -> set[str]:
    if "pyproject.toml" not in names or files["pyproject.toml"][1] > _MAX_CONTEXT:
        return set()
    try:
        project = tomllib.loads(git(repo, "cat-file", "blob", f"{base}:pyproject.toml")).get("project")
    except ValueError:
        return set()
    scripts = project.get("scripts") if isinstance(project, dict) else None
    targets = scripts.values() if isinstance(scripts, dict) else ()
    return names.intersection(chain.from_iterable(
        _module_paths(target.partition(":")[0]) for target in targets if isinstance(target, str)
    ))


def _project_map(
    repo: Path, base: str, files: dict[str, tuple[str, int]]
) -> dict[str, object]:
    names = {n for n, (mode, _) in files.items() if _ordinary(mode) and _visible(n)}
    entries = _entrypoints(names)
    entries.update(
        n
        for n in names
        if PurePosixPath(n).name in {"index.html", "index.htm"} and len(PurePosixPath(n).parts) <= 2
    )
    package_entries, omitted_manifests = _package_entries(repo, base, names, files)
    entries.update(package_entries)
    entries.update(_pyproject_entries(repo, base, files, names))
    tests = _mapped_tests(repo, base, files, names)
    return {
        "revision": base,
        "entrypoints": sorted(entries)[:_MAP_LIMIT],
        "test_files": tests[:_MAP_LIMIT],
        "entrypoint_count": len(entries),
        "test_file_count": len(tests),
        "omitted_package_manifests": omitted_manifests,
        "truncated": max(len(entries), len(tests)) > _MAP_LIMIT,
    }


def _python_modules(source: str, path: str = "") -> tuple[set[str], bool, bool]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return set(), False, False
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                package = list(PurePosixPath(path).parent.parts)
                if package[:1] == ["src"]:
                    package = package[1:]
                if node.level > len(package):
                    continue
                module = ".".join(
                    [*package[: len(package) - node.level + 1], *([module] if module else [])]
                )
            if module:
                imports.add(module)
                imports.update(f"{module}.{alias.name}" for alias in node.names)
    roots = {name.partition(".")[0] for name in imports}
    environment = {"os.getenv", "os.environ", "os.environb"}.intersection(imports) or re.search(
        r"\bos\.(?:environb?|getenv)\b", source
    )
    test_code = roots.intersection({"unittest", "pytest", "nose", "hypothesis"}) or any(
        isinstance(node, ast.Assert) for node in ast.walk(tree)
    )
    wrapped_unittest = any(name.endswith(".unittest") for name in imports) and any(
        isinstance(node, ast.ClassDef)
        and any(
            isinstance(base, ast.Attribute)
            and base.attr == "TestCase"
            and isinstance(base.value, ast.Name)
            and base.value.id == "unittest"
            for base in node.bases
        )
        for node in ast.walk(tree)
    )
    return (
        imports,
        ("unittest" in roots or wrapped_unittest) and not environment,
        not test_code and not environment,
    )


_UNITTEST_CASE_NAMES = {"TestCase", "IsolatedAsyncioTestCase", "FunctionTestCase"}


def _unittest_module_aliases(node: ast.Import) -> set[str]:
    modules = {
        alias.asname or alias.name
        for alias in node.names
        if alias.name == "unittest" or alias.name.endswith(".unittest")
    }
    if any(alias.name.startswith("unittest.") and alias.asname is None for alias in node.names):
        modules.add("unittest")
    return modules


def _unittest_from_aliases(node: ast.ImportFrom) -> tuple[set[str], set[str]]:
    imported = {alias.name: alias.asname or alias.name for alias in node.names}
    modules = {imported["unittest"]} if "unittest" in imported else set()
    cases: set[str] = set()
    if node.module in {"unittest", "unittest.case", "unittest.async_case"}:
        cases.update(imported[name] for name in _UNITTEST_CASE_NAMES.intersection(imported))
    return modules, cases


def _unittest_bases(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    cases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(_unittest_module_aliases(node))
        elif isinstance(node, ast.ImportFrom):
            module_aliases, case_aliases = _unittest_from_aliases(node)
            modules.update(module_aliases)
            cases.update(case_aliases)
    return cases | {f"{module}.{name}" for module in modules for name in _UNITTEST_CASE_NAMES}


def _base_name(node: ast.expr) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _is_test_function(node: ast.stmt) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
        "test"
    )


def _is_pytest_class(node: ast.ClassDef, test_classes: set[str]) -> bool:
    return node.name.startswith("Test") and (not node.bases or node.name in test_classes)


def _has_pytest_class(tree: ast.Module) -> bool:
    unittest_bases = _unittest_bases(tree)
    test_classes: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = {_base_name(base) for base in node.bases}
        if bases & unittest_bases:
            unittest_bases.add(node.name)
            continue
        if bases & test_classes or any(map(_is_test_function, node.body)):
            test_classes.add(node.name)
        if _is_pytest_class(node, test_classes):
            return True
    return False


def _pytest_cases(source: str) -> bool:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return False
    return any(map(_is_test_function, tree.body)) or _has_pytest_class(tree)


def _test_sources(
    imports: set[str], files: dict[str, tuple[str, int]], read: Callable[[str], str]
) -> set[str]:
    return {
        path
        for module in imports
        for path in _module_paths(module)
        if path in files and _source(path) and _python_modules(read(path))[2]
    }


def _python_trial(
    name: str,
    source: str,
    files: dict[str, tuple[str, int]],
    read: Callable[[str], str],
    selection: PytestLayout = _DEFAULT_PYTEST,
) -> tuple[str, set[str], dict[str, object]] | None:
    imports, is_unittest, _ = _python_modules(source, name)
    if selection.applies(name, files) or "pytest" in imports:
        if not selection.selected(name):
            return None
        return (
            "pytest",
            _test_sources(imports, files, read),
            {"platform": {"kind": "pytest", "test": name}},
        )
    pytest_cases = _pytest_cases(source)
    if not is_unittest and not pytest_cases:
        return None
    sources = _test_sources(imports, files, read)
    if is_unittest and not pytest_cases:
        return (
            "unittest",
            sources,
            {"argv": ["python3", "-I", "-S", "-B", "-c", _PYTHON_RUNNER, name]},
        )
    return "pytest", sources, {"platform": {"kind": "pytest", "test": name}}


def _js_paths(name: str, module: str) -> list[str]:
    stem = posixpath.normpath(posixpath.join(posixpath.dirname(name), module))
    if PurePosixPath(name).suffix in _NATIVE_TS:
        return [stem] if PurePosixPath(module).suffix in _NODE_SOURCE else []
    return [stem, *(stem + ext for ext in sorted(_JS)), *(f"{stem}/index{e}" for e in sorted(_JS))]


def _node_test_helper(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        path.suffix in _NODE_SOURCE
        and _visible(name)
        and not name.endswith(_TS_DECLARATIONS)
        and not _type_test_file(path)
        and not _node_suite_filename(path)
        and not _node_qa_script(path)
        and bool(_NODE_TEST_DIRS.intersection(path.parts[:-1]))
    )


def _local_node_import(
    importer: str, module: str, files: dict[str, tuple[str, int]]
) -> str | None:
    if not module.startswith("."):
        return None
    matches = files.keys() & set(_js_paths(importer, module))
    if len(matches) != 1:
        return None
    path = matches.pop()
    if PurePosixPath(path).suffix not in _NODE_SOURCE:
        return None
    return path if _source(path) or _node_test_helper(path) else None


def _runtime_module_source(name: str, source: str) -> str:
    if PurePosixPath(name).suffix not in _NATIVE_TS:
        return source
    # Node erases whole type declarations. Mixed imports still load their module.
    return _TS_TYPE_DECLARATION.sub("", source)


class _NodeDiscoveryExclusion(LoopError):
    """A recognized Node check is outside the automatic discovery rules."""


def _node_dependencies(
    name: str, source: str, files: dict[str, tuple[str, int]], builtins: set[str]
) -> set[str]:
    if match := _JS_ENVIRONMENT.search(source):
        construct = match[0].split(maxsplit=1)[0].removesuffix("(")
        raise _NodeDiscoveryExclusion(
            f"{name!r} matches the automatic discovery exclusion for {construct!r}"
        )
    dependencies = set()
    for module in _JS_IMPORT.findall(source):
        if module.removeprefix("node:") in builtins:
            continue
        path = _local_node_import(name, module, files)
        if path is None:
            raise _NodeDiscoveryExclusion(f"{name!r} has an unsupported import {module[:120]!r}")
        dependencies.add(path)
    return dependencies


def _node_graph(
    direct: set[str], files: dict[str, tuple[str, int]], read: Callable[[str], str]
) -> set[str]:
    seen: set[str] = set()
    pending = sorted(direct)
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        if len(seen) >= _NODE_GRAPH_LIMIT:
            raise _NodeDiscoveryExclusion("the local import graph exceeds the discovery limit")
        seen.add(path)
        builtins = _JS_TEST_HELPER_BUILTINS if _node_test_helper(path) else _JS_IMPLEMENTATION_BUILTINS
        dependencies = _node_dependencies(path, _runtime_module_source(path, read(path)), files, builtins)
        pending.extend(sorted(dependencies - seen))
    return seen


def _node_runner(name: str, test_source: str) -> tuple[str, list[str]] | None:
    imports = _JS_IMPORT.findall(test_source)
    if "node:test" in imports:
        reporter = "--test-reporter=data:text/javascript," + quote(_NODE_REPORTER, safe="")
        return "node-test", ["node", "--test", reporter, "./" + name]
    if _node_qa_script(PurePosixPath(name)) and "node:assert/strict" in imports:
        return "node-qa", [
            "node", "--no-warnings", "--input-type=module", "--eval", _NODE_ASSERTION_SCRIPT, "--", "./" + name,
        ]
    return None


def _node_trial(
    name: str, test_source: str, files: dict[str, tuple[str, int]], read: Callable[[str], str],
    *, entry: str | None,
) -> tuple[str, set[str], dict[str, object]] | None:
    test_source = _runtime_module_source(name, test_source)
    runner = _node_runner(name, test_source)
    if runner is None:
        return None
    direct = _node_dependencies(name, test_source, files, _JS_PURE)
    if not direct:
        return None
    graph = _node_graph(direct, files, read)
    # The repository-wide trial keeps its direct scope. Selecting a file explicitly permits
    # that one file across a local import chain while keeping test helpers read-only.
    sources = {path for path in (direct if entry is None else graph) if _source(path)}
    framework, argv = runner
    return framework, sources, {"argv": argv}


def _candidate_file(name: str, files: dict[str, tuple[str, int]], selection: PytestLayout) -> bool:
    if not _visible(name):
        return False
    if name.endswith(".py") and selection.applies(name, files):
        return selection.selected(name)
    if name.endswith(_TS_DECLARATIONS) or _type_test_file(PurePosixPath(name)):
        return False
    return _test_file(name, js_suffixes=_NODE_SOURCE)


def _candidates(files: dict[str, tuple[str, int]], selection: PytestLayout) -> list[str]:
    return sorted(n for n in files if _candidate_file(n, files, selection))


def _discovery_files(tree: dict[str, tuple[str, int]]) -> dict[str, tuple[str, int]]:
    if any(mode == "160000" for mode, _ in tree.values()):
        raise LoopError("Automatic discovery requires a snapshot without submodules.")
    return {name: item for name, item in tree.items() if _ordinary(item[0])}


def _covers_entry(sources: set[str], entry: str | None) -> bool:
    return bool(sources) if entry is None else entry in sources


def _edit_scope(sources: set[str], entry: str | None) -> list[str]:
    return sorted(sources) if entry is None else [escape(entry)]


def _entry_pytest_candidates(
    entry: str,
    suites: list[tuple[str, set[str], dict[str, object]]],
    files: dict[str, tuple[str, int]],
    read: Callable[[str], str],
) -> list[dict[str, object]]:
    if not entry.endswith(".py") or not _source(entry):
        return []

    @cache
    def dependencies(path: str) -> set[str]:
        imports, _, _ = _python_modules(read(path), path)
        return _test_sources(imports, files, read)

    @cache
    def reaches_entry(path: str, hops: int) -> bool:
        return path == entry or (
            hops > 0 and any(reaches_entry(child, hops - 1) for child in sorted(dependencies(path)))
        )

    # An import path only nominates pytest suites. The trusted runtime must observe the
    # chosen entry being called from a test (from a failing test for a repair proposal).
    return [
        _test_contract(name, "pytest", contract, [escape(entry)])
        for name, sources, contract in suites
        if any(reaches_entry(path, _ENTRY_IMPORT_HOPS) for path in sorted(sources))
    ]


def _test_contract(
    name: str, framework: str, runner: dict[str, object], edit_paths: list[str]
) -> dict[str, object]:
    digest = hashlib.sha256(name.encode()).hexdigest()[:12]
    label = re.sub(r"[^a-zA-Z0-9_-]+", "-", PurePosixPath(name).stem)[:44]
    return {
        "id": f"auto-{framework}-{label}-{digest}",
        **runner,
        "stdout": "PASS\n",
        "edit_paths": edit_paths,
        "inconclusive_exit": 77,
    }


def _require_check_limit(checks: list[dict[str, object]]) -> None:
    if len(checks) > _MAX_CHECKS:
        raise LoopError(
            f"Found more than {_MAX_CHECKS} supported automatic test checks. "
            "Select the checks for this trial with beaverloop init <project> --config <file>."
        )


def discover_entry(repo: Path, base: str, entry: str) -> dict[str, object]:
    require_committed_entry(repo, base, entry)
    if not _html_entry(entry):
        return discover_config(repo, base, entry=entry)
    return _discover_page(repo, base, entry)


def _html_entry(entry: str) -> bool:
    return PurePosixPath(entry).suffix.lower() in {".html", ".htm"}


def _discover_page(repo: Path, base: str, entry: str) -> dict[str, object]:
    checks = static_checks(repo, base, {entry}, entry=entry)
    if not checks:
        raise LoopError("No automatic static check for this page. Verify its behavior from the project entry.")
    return {
        "goal": f"Verify and improve observable behavior at {entry}.",
        "allow": [entry],
        "checks": checks,
    }


def _offline_test_candidates(
    files: dict[str, tuple[str, int]],
    read: Callable[[str], str],
    entry: str | None,
    node_exclusions: list[str],
) -> Iterator[tuple[str, str, set[str], dict[str, object]]]:
    selection = layout(files, read)
    for name in _candidates(files, selection):
        test_source = read(name)
        try:
            if name.endswith(".py"):
                candidate = _python_trial(name, test_source, files, read, selection)
            else:
                candidate = _node_trial(name, test_source, files, read, entry=entry)
        except _NodeDiscoveryExclusion as error:
            if len(node_exclusions) < 3:
                reason = str(error).removeprefix(f"{name!r} ")
                node_exclusions.append(f"{name!r}: {reason}")
            continue
        if candidate is not None:
            yield name, *candidate


def _discover_test_checks(
    files: dict[str, tuple[str, int]],
    read: Callable[[str], str],
    entry: str | None,
    node_exclusions: list[str],
) -> tuple[list[dict[str, object]], set[str], list[tuple[str, set[str], dict[str, object]]], str]:
    checks: list[dict[str, object]] = []
    allowed: set[str] = set()
    indirect: list[tuple[str, set[str], dict[str, object]]] = []
    budget_exclusions: list[str] = []
    for name, framework, sources, contract in _offline_test_candidates(files, read, entry, node_exclusions):
        if not _covers_entry(sources, entry):
            if framework == "pytest" and sources:
                indirect.append((name, sources, contract))
            continue
        if sum(files[p][1] for p in sources) > _MAX_CONTEXT:
            budget_exclusions.append(name)
            continue
        edit_scope = _edit_scope(sources, entry)
        checks.append(_test_contract(name, framework, contract, edit_scope))
        _require_check_limit(checks)
        allowed.update(edit_scope)
    return checks, allowed, indirect, _budget_note(budget_exclusions)


def _budget_note(exclusions: list[str]) -> str:
    if not exclusions:
        return ""
    examples = ", ".join(repr(name) for name in exclusions[:3])
    return (
        f"Skipped {len(exclusions)} test check(s) whose sources exceed the proposal budget "
        f"(first matches: {examples}). Supply --config to select a narrower scope."
    )


def discover_config(repo: Path, revision: str, *, entry: str | None = None) -> dict[str, object]:
    base, tree, _ = _tree(repo, revision)
    return _discover_config(repo, base, tree, {}, entry=entry)


def _source_reader(
    repo: Path, base: str, files: dict[str, tuple[str, int]], source_cache: dict[str, str]
) -> Callable[[str], str]:
    visited: set[str] = set()
    total = 0

    def read(name: str) -> str:
        nonlocal total
        if name not in visited:
            size = files[name][1]
            total += size
            if size > _MAX_CONTEXT or total > _MAX_SCAN_BYTES:
                raise LoopError(
                    "Discovery source exceeds the reading budget. Supply a narrower --config."
                )
            visited.add(name)
        if name not in source_cache:
            try:
                source_cache[name] = git(repo, "cat-file", "blob", f"{base}:{name}")
            except UnicodeDecodeError as error:
                raise LoopError(
                    f"Automatic discovery requires UTF-8 source in {name}. Supply --config."
                ) from error
        return source_cache[name]

    return read


def _no_automatic_checks(node_exclusions: list[str], budget_note: str) -> LoopError:
    node_note = ""
    if node_exclusions:
        node_note = (
            " Some Node.js tests were excluded. " + ". ".join(node_exclusions) + ". "
            "If a listed test is relevant, check the project's documented command "
            "(for example node --test for a native suite) in an isolated copy before configuring it."
        )
    return LoopError(
        "No supported offline test linked to implementation source was found. "
        "Automatic discovery supports Python unittest and pytest, self-contained Node.js checks, "
        "and static HTML entries with forms or links. "
        "Supply --config for other runners, layouts or service dependencies." + node_note
        + (" " + budget_note if budget_note else "")
    )


def _discover_config(
    repo: Path,
    base: str,
    tree: dict[str, tuple[str, int]],
    source_cache: dict[str, str],
    *,
    entry: str | None = None,
) -> dict[str, object]:
    files = _discovery_files(tree)
    read = _source_reader(repo, base, files, source_cache)
    node_exclusions: list[str] = []
    checks, allowed, indirect, budget_note = _discover_test_checks(files, read, entry, node_exclusions)
    if not checks and entry is not None:
        checks = _entry_pytest_candidates(entry, indirect, files, read)
        _require_check_limit(checks)
        if checks:
            allowed.add(escape(entry))
    for page in static_checks(repo, base, set(files), entry=entry):
        if len(checks) >= _MAX_CHECKS:
            break
        checks.append(page)
        paths = page["edit_paths"]
        if isinstance(paths, list):
            allowed.update(paths)
    if not checks:
        raise _no_automatic_checks(node_exclusions, budget_note)
    return {
        "goal": "Fix reproducible failures in the project's existing offline tests.",
        "allow": sorted(allowed),
        "checks": checks,
        "discovery_note": budget_note,
    }
