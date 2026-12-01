"""Read-only architecture signals from the supplied Python source, without importing it."""

from __future__ import annotations

import ast
import warnings
from collections import defaultdict
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath
from typing import Any

# Count decisions in the function body, with no base point for defining the function.
HOTSPOT_MIN = 8
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def _parse(path: str, source: str) -> ast.Module | None:
    try:
        # Parsing unfamiliar source can otherwise emit warnings and read its path via linecache.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(source, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return None


def _functions(tree: ast.Module) -> Iterator[tuple[str, int, int]]:
    # Each node belongs to one lexical scope, including functions nested under control flow.
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, prefix = stack.pop()
        if isinstance(node, _FUNCTION):
            qualname = prefix + node.name
            yield qualname, node.lineno, _decisions(node.body)
            prefix = qualname + ".<locals>."
        elif isinstance(node, ast.ClassDef):
            prefix += node.name + "."
        stack.extend((child, prefix) for child in ast.iter_child_nodes(node))


def _decisions(body: list[ast.stmt]) -> int:
    """Count tests, loops, exception handlers, short circuits and comprehension choices."""
    count = 0
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(
            node, (ast.If, ast.IfExp, ast.While, ast.For, ast.AsyncFor, ast.ExceptHandler)
        ):
            count += 1
        elif isinstance(node, ast.BoolOp):
            count += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            count += 1 + len(node.ifs)
        elif isinstance(node, ast.match_case):
            # A bare capture or wildcard is unconditional. Its guard is a separate test.
            count += int(
                not isinstance(node.pattern, ast.MatchAs) or node.pattern.pattern is not None
            )
            count += int(node.guard is not None)
        pending.extend(ast.iter_child_nodes(node))
    return count


def function_decisions(path: str, source: str) -> dict[str, int]:
    """Return measurements for uniquely named functions, omitting ambiguous redefinitions."""
    tree = _parse(path, source)
    if tree is None:
        return {}
    scores = {}
    repeated = set()
    for qualname, _, decisions in _functions(tree):
        if qualname in scores:
            repeated.add(qualname)
        scores[qualname] = decisions
    return {name: scores[name] for name in sorted(scores) if name not in repeated}


def _module_name(path: str, src_layout: bool) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if path.startswith("src/") and src_layout:
        parts = parts[1:]
    if parts[-1:] == ["__init__"]:
        parts.pop()
    return ".".join(parts) if all(part.isidentifier() for part in parts) else ""


def _module_index(names: dict[str, str]) -> dict[str, str]:
    candidates: dict[str, list[str]] = defaultdict(list)
    for path, name in names.items():
        if name:
            candidates[name].append(path)
    index = {}
    for name, paths in candidates.items():
        if len(paths) != 1:
            continue
        module_path = PurePosixPath(paths[0])
        parent = name.rpartition(".")[0]
        while parent:
            if parent in candidates:
                parents = candidates[parent]
                if len(parents) != 1 or PurePosixPath(parents[0]).name != "__init__.py":
                    break
                if not module_path.is_relative_to(PurePosixPath(parents[0]).parent):
                    break
            parent = parent.rpartition(".")[0]
        else:
            index[name] = paths[0]
    return index


def _package_bindings(tree: ast.Module) -> set[str] | None:
    # "from pkg import item" may return a package attribute even if pkg/item.py exists.
    bound = set()
    for node in tree.body:
        if isinstance(node, ast.Pass) or (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        ):
            continue
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            for alias in node.names:
                if alias.name == "*":
                    return None
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.level == 1
                    and not node.module
                    and alias.asname in (None, alias.name)
                ):
                    continue  # A same-name child re-export introduces no competing binding.
                bound.add(alias.asname or alias.name.partition(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            bound.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.value is not None:
                bound.add(node.target.id)
        else:
            return None
    return None if "__getattr__" in bound else bound


def _imports(
    path: str,
    tree: ast.Module,
    module: str,
    index: dict[str, str],
    known_names: set[str],
    bindings: dict[str, set[str] | None],
) -> Iterator[str]:
    package = module if PurePosixPath(path).name == "__init__.py" else module.rpartition(".")[0]
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in index:
                    yield index[alias.name]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                if node.level > len(parts):
                    continue
                prefix = parts[: len(parts) + 1 - node.level]
                base = ".".join([*prefix, base] if base else prefix)
            yield from _from_import_targets(path, node, base, index, known_names, bindings)


def _from_import_targets(
    path: str,
    node: ast.ImportFrom,
    base: str,
    index: dict[str, str],
    known_names: set[str],
    bindings: dict[str, set[str] | None],
) -> Iterator[str]:
    parent = index.get(base)
    if parent == path:
        parent = None
    exports = bindings.get(base, set())
    for alias in node.names:
        child = f"{base}.{alias.name}"
        if child in known_names:
            if exports is None:
                continue
            if alias.name not in exports:
                if child in index:
                    yield index[child]
                continue
        if parent is not None:
            yield parent


def _finishing_order(edges: dict[str, set[str]]) -> list[str]:
    seen: set[str] = set()
    finished = []
    for start in edges:
        if start in seen:
            continue
        visits = [(start, False)]
        while visits:
            path, returning = visits.pop()
            if returning:
                finished.append(path)
            elif path not in seen:
                seen.add(path)
                visits.append((path, True))
                visits.extend((target, False) for target in edges[path] if target not in seen)
    return finished


def _cycles(edges: dict[str, set[str]]) -> list[list[str]]:
    """Kosaraju's two passes, using explicit stacks even for long chains of modules."""
    reverse: dict[str, set[str]] = {path: set() for path in edges}
    for path, dependencies in edges.items():
        for dependency in dependencies:
            reverse[dependency].add(path)

    finished = _finishing_order(edges)
    seen: set[str] = set()
    cycles = []
    for start in reversed(finished):
        if start in seen:
            continue
        component = []
        pending = [start]
        seen.add(start)
        while pending:
            path = pending.pop()
            component.append(path)
            for target in reverse[path] - seen:
                seen.add(target)
                pending.append(target)
        if len(component) > 1 or start in edges[start]:
            cycles.append(sorted(component))
    return sorted(cycles)


def analyze_python(files: Mapping[str, str]) -> dict[str, Any]:
    """Report successful parses, skipped syntax, direct import components and review hotspots."""
    trees = {}
    unparsed = []
    hotspots: list[dict[str, Any]] = []
    paths = sorted(path for path in files if path.endswith(".py"))
    names = {path: _module_name(path, "src/__init__.py" not in files) for path in paths}
    index = _module_index(names)
    bindings: dict[str, set[str] | None] = {
        names[path]: None for path in paths if PurePosixPath(path).name == "__init__.py"
    }
    for path in paths:
        tree = _parse(path, files[path])
        if tree is None:
            unparsed.append(path)
            continue
        trees[path] = tree
        for qualname, line, decisions in _functions(tree):
            if decisions >= HOTSPOT_MIN:
                hotspots.append(
                    {"path": path, "qualname": qualname, "line": line, "decisions": decisions}
                )
        if PurePosixPath(path).name == "__init__.py":
            bindings[names[path]] = _package_bindings(tree)
    known_names = set(names.values())
    edges = {
        path: {
            target
            for target in _imports(path, tree, names[path], index, known_names, bindings)
            if target in trees
        }
        for path, tree in trees.items()
    }
    hotspots.sort(key=lambda h: (-h["decisions"], h["path"], h["line"], h["qualname"]))
    return {
        "modules_analyzed": len(trees),
        "unparsed": unparsed,
        "cycles": _cycles(edges),
        "hotspots": hotspots[:10],
    }
