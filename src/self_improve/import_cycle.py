"""Select an existing re-export cycle and constrain its repair to one import statement."""

from __future__ import annotations

import ast
import hashlib
import json
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TypeGuard

from .architecture import PythonImports, _cycles, import_base
from .discovery import _MAX_CONTEXT, _MAX_SCAN_BYTES, _source
from .import_witness import observe_route, python_witness
from .project import LoopError, config_allows, safe_path
from .sandbox import ProbeResult, SandboxError


@dataclass(frozen=True)
class ImportRoute:
    file: str
    consumer: str
    facade: str
    origin: str
    public: str
    symbol: str
    local: str


def source_graph(root: Path) -> PythonImports:
    files: dict[str, str] = {}
    total = 0
    for path in root.rglob("*.py"):
        name = path.relative_to(root).as_posix()
        if not all(p.isidentifier() for p in path.relative_to(root).with_suffix("").parts):
            continue
        size = path.stat().st_size
        total += size
        if len(files) >= 350 or size > _MAX_CONTEXT or total > _MAX_SCAN_BYTES:
            raise ValueError("The module graph exceeds the structural scan budget.")
        files[name] = safe_path(root, name).read_text(encoding="utf-8")
    return _complete_graph(files)


def _complete_graph(files: dict[str, str]) -> PythonImports:
    graph = PythonImports(files)
    if graph.trees.keys() != files.keys():
        raise ValueError("The structural check needs a completely parsed module graph.")
    if (graph.known - {""}) != graph.index.keys():
        raise ValueError("The structural check cannot resolve ambiguous module paths.")
    return graph


def _binds(node: ast.AST, name: str) -> bool:
    if isinstance(node, ast.alias):
        return node.name == "*" or (node.asname or node.name.partition(".")[0]) == name
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
        return node.name == name
    return (
        isinstance(node, ast.Name)
        and node.id == name
        and isinstance(node.ctx, (ast.Store, ast.Del))
    )


def _declares_global(tree: ast.Module, name: str) -> bool:
    return any(isinstance(node, ast.Global) and name in node.names for node in ast.walk(tree))


def _binding(tree: ast.Module, name: str) -> ast.stmt | None:
    if _declares_global(tree, name):
        return None
    matches = []
    for stmt in tree.body:
        # A nested scope cannot replace the module binding by assigning a local variable.
        nodes = (
            [stmt]
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            else ast.walk(stmt)
        )
        if any(_binds(node, name) for node in nodes):
            matches.append(stmt)
    return matches[0] if len(matches) == 1 else None


def _package(graph: PythonImports, path: str) -> str:
    name = graph.names[path]
    return name if path.endswith("/__init__.py") else name.rpartition(".")[0]


def _definition(graph: PythonImports, facade: str, public: str) -> tuple[str, str] | None:
    path = graph.index[facade]
    tree = graph.trees[path]
    export = _binding(tree, public)
    if not isinstance(export, ast.ImportFrom) or _binding(tree, "__getattr__") is not None:
        return None
    aliases = [a for a in export.names if (a.asname or a.name) == public]
    origin = import_base(export, _package(graph, path))
    if len(aliases) != 1:
        return None
    symbol = aliases[0].name
    return _defined_in(graph, origin, symbol)


def _defined_in(graph: PythonImports, origin: str, symbol: str) -> tuple[str, str] | None:
    if origin not in graph.index:
        return None
    node = _binding(graph.trees[graph.index[origin]], symbol)
    return (
        (origin, symbol)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        else None
    )


def _single_from(node: ast.AST | None) -> TypeGuard[ast.ImportFrom]:
    return isinstance(node, ast.ImportFrom) and len(node.names) == 1


def _external_definition(
    graph: PythonImports, group: list[str], facade: str, origin: tuple[str, str] | None
) -> bool:
    # Both import paths initialize the same parent package. Bypassing an unrelated module
    # could suppress its observable initialization even when it re-exports the same object.
    return (
        origin is not None
        and origin[0].startswith(facade + ".")
        and graph.index[origin[0]] not in group
    )


def _cycle_facade(graph: PythonImports, group: list[str], path: str, facade: str) -> bool:
    return facade == _package(graph, path) and graph.index.get(facade) in group


def _routes(graph: PythonImports, group: list[str], path: str) -> Iterator[ImportRoute]:
    tree = graph.trees[path]
    for node in tree.body:
        if not _single_from(node):
            continue
        facade = import_base(node, _package(graph, path))
        if not _cycle_facade(graph, group, path, facade):
            continue
        alias = node.names[0]
        local = alias.asname or alias.name
        if _binding(tree, local) is not node:
            continue
        origin = _definition(graph, facade, alias.name)
        if _external_definition(graph, group, facade, origin):
            assert origin is not None
            yield ImportRoute(
                path, graph.names[path], facade, origin[0], alias.name, origin[1], local
            )


def _statement(tree: ast.Module, route: ImportRoute, direct: bool) -> ast.ImportFrom | None:
    node = _binding(tree, route.local)
    if not _single_from(node):
        return None
    module, symbol = (route.origin, route.symbol) if direct else (route.facade, route.public)
    if (
        import_base(node, route.consumer.rpartition(".")[0]) == module
        and node.names[0].name == symbol
    ):
        return node
    return None


def _rest(source: str, node: ast.ImportFrom) -> tuple[bytes, bytes] | None:
    # AST column offsets count UTF-8 bytes. Preserve comments and all text around the import.
    if node.lineno != node.end_lineno or node.end_col_offset is None:
        return None
    lines = source.encode().splitlines(keepends=True)
    i = node.lineno - 1
    return (
        b"".join(lines[:i]) + lines[i][: node.col_offset],
        lines[i][node.end_col_offset :] + b"".join(lines[i + 1 :]),
    )


def _can_redirect(node: ast.ImportFrom | None, route: ImportRoute) -> TypeGuard[ast.ImportFrom]:
    if node is None or node.lineno != node.end_lineno:
        return False
    alias = node.names[0]
    # "import f as f" is a public re-export to strict Python type checkers.
    return alias.asname != alias.name or alias.name == route.symbol


def _required_alias(route: ImportRoute, original: ast.ImportFrom | None) -> str | None:
    if route.symbol != route.local:
        return route.local
    # Retain an explicitly public same-name import. A renamed facade export that maps
    # back to its original name needs no alias in the direct import.
    if original and original.names[0].name == original.names[0].asname:
        return route.local
    return None


def check_import_edit(before: str, after: str, route: ImportRoute) -> None:
    try:
        original = _statement(ast.parse(before), route, False)
        direct = _statement(ast.parse(after), route, True)
    except (SyntaxError, ValueError, RecursionError):
        original = direct = None
    if _can_redirect(original, route) and direct:
        surrounding = _rest(before, original)
        expected_alias = _required_alias(route, original)
        if (
            direct.names[0].asname == expected_alias
            and surrounding == _rest(after, direct)
            and surrounding is not None
        ):
            return
    raise LoopError(
        "Change only the single re-export import to its defining module and preserve its local name."
    )


def _connected(edges: dict[str, set[str]], a: str, b: str) -> bool:
    return any(a in group and b in group for group in _cycles(edges))


def _splits(graph: PythonImports, edges: dict[str, set[str]], route: ImportRoute) -> bool:
    # Only the consumer is editable. The added dependency was already reachable through the facade.
    tree = graph.trees[route.file]
    old = _statement(tree, route, False)
    if not _can_redirect(old, route):
        return False
    direct = ast.ImportFrom(route.origin, [ast.alias(route.symbol, route.local)], 0)
    changed = ast.Module([direct if node is old else node for node in tree.body], [])
    after = edges | {route.file: graph.dependencies(route.file, changed, True)}
    return not _connected(after, route.file, graph.index[route.facade])


def _allowed(path: str, allow: list[str] | None) -> bool:
    return (
        _source(path)
        and not path.endswith("/__init__.py")
        and (allow is None or config_allows(path, allow))
    )


def _candidates(graph: PythonImports, allow: list[str] | None) -> Iterator[ImportRoute]:
    edges = graph.edges(nested=True)
    for group in _cycles(graph.edges()):
        for path in sorted(set(group).intersection(graph.index.values())):
            if not _allowed(path, allow):
                continue
            for route in _routes(graph, group, path):
                if _splits(graph, edges, route):
                    yield route


def select_import_cycle(
    root: Path, checks: list[Any], allow: list[str] | None
) -> tuple[dict[str, Any], str] | None:
    witnesses = [check for check in checks if python_witness(check)]
    if not witnesses:
        return None
    graph = source_graph(root)
    deadline = time.monotonic() + 30
    for route in _candidates(graph, allow):
        for witness in witnesses:
            remaining = int(deadline - time.monotonic())
            if remaining < 1:
                return None
            match = _witnessed(root, graph.index, route, witness, min(remaining, 8))
            if match:
                return match
    return None


def _witnessed(
    root: Path, index: dict[str, str], route: ImportRoute, witness: dict[str, Any], timeout: int
) -> tuple[dict[str, Any], str] | None:
    spec = {
        "kind": "python-import-cycle",
        "route": asdict(route),
        "witness": {key: witness[key] for key in ("id", "argv", "stdin", "stdout")},
    }
    try:
        receipt = observe_route(root, index, spec, timeout)
    except (SandboxError, OSError):
        return None
    if receipt.returncode:
        return None
    key = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]
    return (
        {
            "id": "decouple-" + key,
            "platform": spec,
            "edit_paths": [route.file],
            "related": [witness["id"]],
        },
        f"{witness['id']} exercised {route.consumer} calling {route.origin}.{route.symbol} through {route.facade}.",
    )


def validate_cycle(spec: dict[str, Any]) -> dict[str, Any]:
    route = spec.get("route")
    witness = spec.get("witness")
    if not isinstance(route, dict) or set(route) != set(ImportRoute.__annotations__):
        raise LoopError("Invalid frozen import route.")
    if not all(isinstance(v, str) and v for v in route.values()):
        raise LoopError("Invalid frozen import names.")
    if set(spec) != {"kind", "route", "witness"} or not python_witness(witness):
        raise LoopError("The import cycle requires a frozen isolated Python behavior check.")
    return spec


def verify_cycle(root: Path, spec: dict[str, Any], timeout: int) -> ProbeResult:
    route = ImportRoute(**spec["route"])
    graph = source_graph(root)
    if (
        graph.index.get(route.consumer) != route.file
        or not {route.facade, route.origin} <= graph.index.keys()
    ):
        return ProbeResult(77, "", "Cannot resolve all three original modules.")
    if _definition(graph, route.facade, route.public) != (route.origin, route.symbol):
        return ProbeResult(77, "", "The original package re-export is no longer unambiguous.")
    proof = observe_route(root, graph.index, spec, timeout)
    if proof.returncode:
        return proof
    if _statement(graph.trees[route.file], route, True) and not _connected(
        graph.edges(nested=True), route.file, graph.index[route.facade]
    ):
        return ProbeResult(0, "PASS\n", "")
    alias_name = _required_alias(route, _statement(graph.trees[route.file], route, False))
    alias = f" as {alias_name}" if alias_name else ""
    return ProbeResult(
        1,
        f"FAIL in {route.file} use 'from {route.origin} import {route.symbol}{alias}' or its relative equivalent. Preserve the original alias, comments and every other line. Remove the dependency on {route.facade}.\n",
        "",
    )
