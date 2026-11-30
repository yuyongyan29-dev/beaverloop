import unittest
from textwrap import dedent

from self_improve.architecture import HOTSPOT_MIN, analyze_python, function_decisions


class ArchitectureTests(unittest.TestCase):
    def test_relative_reexports_and_explicit_imports_form_one_component(self):
        files = {
            "src/pkg/__init__.py": "from . import helper",
            "src/pkg/helper.py": "from .nested.worker import run",
            "src/pkg/nested/__init__.py": "",
            "src/pkg/nested/worker.py": "from .. import helper\nimport tail\ndef run(): pass",
            "src/tail.py": "import pkg.helper as helper",
            "unrelated.py": "from pkg import helper",
            "z.py": "def bad(:",
            "a.py": "if:",
            "README.md": "not Python",
        }
        result = analyze_python(files)
        self.assertEqual(result["modules_analyzed"], 6)
        self.assertEqual(result["unparsed"], ["a.py", "z.py"])
        self.assertEqual(
            result["cycles"],
            [
                [
                    "src/pkg/helper.py",
                    "src/pkg/nested/worker.py",
                    "src/tail.py",
                ]
            ],
        )
        self.assertEqual(analyze_python(dict(reversed(files.items()))), result)

    def test_uncertain_and_local_imports_do_not_establish_cycles(self):
        files = {
            "a.py": dedent("""\
                from typing import TYPE_CHECKING
                if TYPE_CHECKING:
                    import b
                def later():
                    import b
                try:
                    import b
                except ImportError:
                    pass
                if __name__ == '__main__':
                    import b
                """),
            "b.py": "import a",
            "pkg/__init__.py": "child = 1",
            "pkg/child.py": "import client",
            "client.py": "from pkg import child",
            "other.py": "import ambiguous",
            "src/ambiguous.py": "import other",
            "ambiguous.py": "import other",
            "nested.py": "import shadow.sub",
            "shadow.py": "",
            "shadow/sub.py": "import nested",
            "out_of_bounds.py": "from . import somewhere",
            "somewhere.py": "import out_of_bounds",
        }
        self.assertEqual(analyze_python(files)["cycles"], [])

    def test_nested_scopes_and_branch_counts(self):
        files = {
            "scope.py": dedent("""\
                class Runner:
                    async def outer(self, xs):
                        def inner(x):
                            if x and x.a and x.b:
                                return [v for v in x if v.a if v.b]
                            try:
                                return 0 if x else 1
                            except ValueError:
                                return 2
                        class Local:
                            def run(self, x):
                                match x:
                                    case 1 | 2 if x: pass
                                    case 3: pass
                                    case _: pass
                                while x and x.a and x.b and x.c:
                                    if x: break
                        return lambda: 0 if xs else 1
                """)
        }
        hotspots = analyze_python(files)["hotspots"]
        self.assertEqual(
            hotspots,
            [
                {
                    "path": "scope.py",
                    "qualname": "Runner.outer.<locals>.inner",
                    "line": 3,
                    "decisions": 8,
                },
                {
                    "path": "scope.py",
                    "qualname": "Runner.outer.<locals>.Local.run",
                    "line": 11,
                    "decisions": 8,
                },
            ],
        )

    def test_per_function_contract_excludes_ambiguous_names_and_failed_parses(self):
        source = dedent("""\
            def overloaded(x): return x
            def overloaded(x): return x > 0 and x < 4
            class One:
                def compute(self, values):
                    return [item for item in values if item]
            def empty(): pass
            """)
        self.assertEqual(function_decisions("src.py", source), {"One.compute": 2, "empty": 0})
        self.assertEqual(function_decisions("broken.py", "def (:"), {})
        files = {"src.py": "import peer", "peer.py": "import src"}
        self.assertEqual(analyze_python(files)["cycles"], [["peer.py", "src.py"]])

    def test_hotspot_threshold_stable_order_and_limit(self):
        def function(name, branches):
            return f"def {name}(x):\n" + "    if x: pass\n" * branches

        files = {
            "z.py": function("largest", HOTSPOT_MIN + 2),
            "e.py": function("below", HOTSPOT_MIN - 1),
            "a.py": function("first", HOTSPOT_MIN) + function("second", HOTSPOT_MIN),
            **{f"other_{n}.py": function("equal", HOTSPOT_MIN) for n in range(11)},
        }
        hotspots = analyze_python(files)["hotspots"]
        self.assertEqual(len(hotspots), 10)
        self.assertEqual([h["qualname"] for h in hotspots[:3]], ["largest", "first", "second"])
        self.assertEqual([h["path"] for h in hotspots[3:]], sorted(files)[2:9])
