"""Observe an existing offline Python check and the identity of a re-export in fresh processes."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .discovery import _PYTHON_RUNNER
from .sandbox import ProbeResult, run_probe


def python_witness(check: object) -> bool:
    if not isinstance(check, dict):
        return False
    argv = check.get("argv")
    return (
        isinstance(argv, list)
        and len(argv) >= 6
        and argv[:5] == ["python3", "-I", "-S", "-B", "-c"]
        and all(isinstance(arg, str) for arg in argv)
        and all(isinstance(check.get(key), str) for key in ("id", "stdin", "stdout"))
    )


_IDENTITY = """\
import importlib, json, sys
from pathlib import Path
root = Path.cwd()
sys.path[:0] = [str(root), str(root / "src")]
modules, names, first = json.loads(sys.argv[1])
importlib.import_module(first)
refs = []
for (module, path), name in zip(modules, names):
    obj = importlib.import_module(module)
    if Path(obj.__file__).resolve() != root / path:
        sys.exit(77)
    refs.append(vars(obj)[name])
if refs[0] is refs[1] is refs[2] and refs[2].__module__ == modules[2][0]:
    print("PASS")
"""


_TRACE = """\
import ast, dis, functools, sys, unittest
from pathlib import Path
root = Path.cwd()
consumer, origin, symbol, local, suite, runner = sys.argv[1:7]
consumer, origin = str(root / consumer), str(root / origin)
del sys.argv[1:7]
seen = False
def called_definition(frame, caller):
    bound = caller.f_globals.get(local)
    if isinstance(bound, type):
        module = sys.modules.get(bound.__module__)
        if getattr(module, "__file__", "") != origin or bound.__name__ != symbol:
            return False
        return any(getattr(method, "__code__", None) is frame.f_code
                   for method in (bound.__init__, bound.__new__))
    return frame.f_code.co_filename == origin and frame.f_code.co_qualname == symbol
tree = ast.parse(Path(consumer).read_text(encoding="utf-8"))
sites = {(n.lineno, n.end_lineno, n.col_offset, n.end_col_offset) for n in ast.walk(tree)
         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == local}

@functools.lru_cache(maxsize=128)
def call_offsets(code):
    instructions = list(dis.get_instructions(code))
    offsets = set()
    for n, following in zip(instructions, instructions[1:]):
        if n.opname.startswith("CALL") and tuple(n.positions) in sites:
            offsets.update(range(n.offset, following.offset))
    return offsets

def calls_binding(frame):
    code = frame.f_code
    return (code.co_filename == consumer and code.co_name != "<module>"
            and local not in (*code.co_varnames, *code.co_cellvars, *code.co_freevars)
            and frame.f_lasti in call_offsets(code))

case_run = unittest.TestCase.run.__code__
def during_check(frame):
    while frame:
        if frame.f_code.co_filename in ("<frozen importlib._bootstrap>", "<frozen importlib._bootstrap_external>"):
            return False
        if frame.f_code is case_run:
            return True
        frame = frame.f_back
    return suite == "command"

def observe(frame, event, arg):
    global seen
    if event != "call":
        return
    caller = frame.f_back
    if caller and calls_binding(caller) and called_definition(frame, caller) and during_check(caller):
        seen = True
sys.setprofile(observe)
try:
    exec(runner, {"__name__": "__main__"})
finally:
    sys.setprofile(None)
    if seen:
        print("BEAVERLOOP-CONSUMER-CALL", file=sys.stderr)
"""


def observe_route(
    root: Path, index: dict[str, str], spec: dict[str, Any], timeout: int
) -> ProbeResult:
    route, check = spec["route"], spec["witness"]
    deadline = time.monotonic() + timeout
    identity = _identity(root, index, route, deadline)
    if identity.returncode:
        return identity
    argv = (
        *_PREFIX,
        _TRACE,
        route["file"],
        index[route["origin"]],
        route["symbol"],
        route["local"],
        "unittest" if check["argv"][5] == _PYTHON_RUNNER else "command",
        *check["argv"][5:],
    )
    proof = run_probe(root, argv, check["stdin"], deadline - time.monotonic())
    if (
        proof.returncode
        or proof.stdout != check["stdout"]
        or not proof.stderr.endswith("BEAVERLOOP-CONSUMER-CALL\n")
    ):
        return ProbeResult(
            77,
            "",
            "The frozen behavior check must pass and call the definition from the consumer. "
            + proof.stderr[:250],
        )
    return ProbeResult(0, "PASS\n", "")


_PREFIX = ("python3", "-I", "-S", "-B", "-c")


def _identity(
    root: Path, index: dict[str, str], route: dict[str, str], deadline: float
) -> ProbeResult:
    modules = [(route[k], index[route[k]]) for k in ("consumer", "facade", "origin")]
    names = [route[k] for k in ("local", "public", "symbol")]
    for first in (route["consumer"], route["origin"]):
        payload = json.dumps([modules, names, first])
        proof = run_probe(root, (*_PREFIX, _IDENTITY, payload), "", deadline - time.monotonic())
        if proof.returncode or proof.stdout != "PASS\n":
            return ProbeResult(
                77,
                "",
                "Could not confirm the same original object in both import orders. "
                + proof.stderr[:250],
            )
    return ProbeResult(0, "PASS\n", "")
