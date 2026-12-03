import json
import sys
import tempfile
import unittest
from pathlib import Path

from self_improve.architecture import PythonImports, analyze_python
from self_improve.engine import Engine
from self_improve.import_cycle import ImportRoute, _candidates, check_import_edit, validate_cycle
from self_improve.project import LoopError, git, snapshot
from self_improve.updates import _compare_guard, refresh_trial

FACADE = "from .leaf import convert as public\nfrom .orders import price\n"
CONSUMER = (
    "from . import public as rate  # public API\n\ndef price(value):\n    return rate(value)\n"
)
DIRECT = CONSUMER.replace("from . import public", "from .leaf import convert")
LEAF = "def convert(value):\n    return value + 10\n"
TEST = """import unittest
from pkg.orders import price
from pkg.leaf import convert

class Prices(unittest.TestCase):
    def test_price(self):
        self.assertEqual(price(5), 15)
"""
ORDER = "pkg/orders.py"
ROUTE = ImportRoute(ORDER, "pkg.orders", "pkg", "pkg.leaf", "public", "convert", "rate")


def files():
    return {"pkg/__init__.py": FACADE, ORDER: CONSUMER, "pkg/leaf.py": LEAF}


class ImportSelectionTests(unittest.TestCase):
    def test_one_import_only_preserves_alias_unicode_crlf_and_comments(self):
        for old, new in ((CONSUMER, DIRECT), (CONSUMER, DIRECT.replace(".leaf", "pkg.leaf"))):
            check_import_edit(
                "# 服务\r\n" + old.replace("\n", "\r\n"),
                "# 服务\r\n" + new.replace("\n", "\r\n"),
                ROUTE,
            )
        for replacement in (
            DIRECT.replace("as rate", "as other"),
            DIRECT.replace("  # public API", ""),
            DIRECT.replace("return rate(value)", "return 15"),
            DIRECT.replace("from .leaf", "from .other"),
            DIRECT.replace("rate(value)", "10 + value"),
            "def price(value):\n    from .leaf import convert as rate\n    return rate(value)\n",
        ):
            with self.subTest(replacement=replacement), self.assertRaises(LoopError):
                check_import_edit(CONSUMER, replacement, ROUTE)

    def test_preserves_explicit_export_intent_without_introducing_a_redundant_alias(self):
        route = ImportRoute(ORDER, "pkg.orders", "pkg", "pkg.leaf", "price", "price", "price")
        check_import_edit("from . import price", "from .leaf import price", route)
        check_import_edit("from . import price as price", "from .leaf import price as price", route)
        with self.assertRaises(LoopError):
            check_import_edit("from . import price", "from .leaf import price as price", route)

    def test_renamed_public_alias_can_return_to_its_defining_name(self):
        route = ImportRoute(ORDER, "pkg.orders", "pkg", "pkg.leaf", "public", "convert", "convert")
        check_import_edit("from . import public as convert", "from .leaf import convert", route)

    def test_graph_covers_read_only_helpers_and_nested_imports(self):
        self.assertEqual(list(_candidates(PythonImports(files()), None)), [ROUTE])
        self.assertEqual(list(_candidates(PythonImports(files()), ["pkg/leaf.py"])), [])
        sources = files() | {"pkg/helpers.py": "def later():\n    import pkg\n"}
        sources[ORDER] += "\ndef indirect():\n    from .helpers import later\n    later()\n"
        self.assertEqual(list(_candidates(PythonImports(sources), None)), [])
        shadow = files() | {"pkg/__init__.py": FACADE + "public = object()\n"}
        self.assertEqual(list(_candidates(PythonImports(shadow), None)), [])
        mutable = files() | {
            "pkg/__init__.py": FACADE + "def replace(fn):\n    global public\n    public = fn\n"
        }
        self.assertEqual(list(_candidates(PythonImports(mutable), None)), [])
        wildcard = files() | {"pkg/__init__.py": FACADE + "from .leaf import *\n"}
        self.assertEqual(list(_candidates(PythonImports(wildcard), None)), [])

    def test_uncertain_same_name_child_keeps_both_possible_edges_for_verification(self):
        sources = files() | {"pkg/helper.py": "", "pkg/internal.py": "def helper(): pass"}
        sources["pkg/__init__.py"] = FACADE + "from .internal import helper\nif True: version = 1\n"
        sources[ORDER] += "\ndef later():\n    from pkg import helper\n    return helper()\n"
        self.assertEqual(list(_candidates(PythonImports(sources), None)), [])

    def test_function_assigning_package_global_cannot_hide_a_possible_cycle(self):
        sources = files() | {"pkg/helper.py": "", "pkg/internal.py": "def worker(): pass"}
        sources["pkg/__init__.py"] = (
            FACADE
            + "def configure():\n    global helper\n    from .internal import worker\n    helper = worker\n"
        )
        sources[ORDER] += "\ndef later():\n    from pkg import helper\n    return helper()\n"
        self.assertEqual(list(_candidates(PythonImports(sources), None)), [])

    def test_strict_reexport_cannot_be_silently_changed_into_a_renamed_private_import(self):
        before = CONSUMER.replace("as rate", "as public").replace("return rate", "return public")
        sources = files() | {ORDER: before}
        self.assertEqual(list(_candidates(PythonImports(sources), None)), [])
        route = ImportRoute(ORDER, "pkg.orders", "pkg", "pkg.leaf", "public", "convert", "public")
        after = before.replace("from . import public", "from .leaf import convert")
        with self.assertRaises(LoopError):
            check_import_edit(before, after, route)

    def test_absolute_same_package_submodule_export_does_not_create_a_cycle(self):
        s = {
            "pkg/__init__.py": "from pkg import grouping\nfrom pkg.runner import run",
            "pkg/runner.py": "from pkg import grouping\ndef run(): pass",
            "pkg/grouping.py": "",
        }
        self.assertEqual(analyze_python(s)["cycles"], [])
        s["pkg/__init__.py"] += "\ngrouping = run\n"
        self.assertEqual(analyze_python(s)["cycles"], [["pkg/__init__.py", "pkg/runner.py"]])

    def test_unknown_contract_cannot_request_an_arbitrary_runner(self):
        with self.assertRaises(LoopError):
            validate_cycle(
                {
                    "kind": "python-import-cycle",
                    "route": vars(ROUTE),
                    "witness": {"id": "x", "argv": ["sh", "check"], "stdin": "", "stdout": "ok"},
                }
            )


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires the read-only verification sandbox")
class ImportRoundTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "source"
        self.repo.mkdir()
        for name, source in (files() | {"tests/test_prices.py": TEST}).items():
            path = self.repo / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(source)
        git(self.repo, "init", "-q")
        self.commit("baseline")

    def commit(self, label):
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@invalid",
            "commit",
            "-qm",
            label,
        )

    def test_normal_autodiscovery_repairs_carries_and_repairs_a_real_regression(self):
        engine = Engine(self.root / "trial")
        engine.initialize(self.repo, None, "HEAD", focus="structure")
        state = engine.load()
        target = state["settings"]["checks"][-1]
        self.assertEqual(target["platform"]["route"], vars(ROUTE))
        calls = []

        def propose(context, _timeout):
            calls.append(context)
            after = DIRECT if len(calls) > 1 else DIRECT + "# change outside the import\n"
            return {"summary": "Use the defining module.", "files": {ORDER: after}}

        while engine.step(propose):
            pass
        self.assertEqual(len(calls), 2)
        self.assertIn("only the single re-export import", calls[1]["previous_failure"])
        self.assertEqual((self.repo / ORDER).read_text(), CONSUMER)
        self.assertEqual((engine.worktree / ORDER).read_text(), DIRECT)
        engine.review(1, None)
        evolved = DIRECT + "\ndef unrelated():\n    return 'ok'\n"
        (self.repo / ORDER).write_text(evolved)
        (self.repo / "README.md").write_text("Document the new public entry.\n")
        self.commit("adopt and continue editing")
        child = refresh_trial(engine, self.root / "successor")
        self.assertEqual(child.load()["focus"], "structure")
        self.assertIn(target["id"], child.load()["inherited_guards"])
        self.assertEqual(child.load()["rounds"], [])
        (self.repo / ORDER).write_text(
            evolved.replace("from .leaf import convert", "from . import public")
        )
        self.commit("restore the old cycle")
        grandchild = refresh_trial(child, self.root / "regression")
        self.assertIn(target["id"], grandchild.load()["revision_notice"]["checks_to_reproduce"])
        while grandchild.step(
            lambda *_: {"summary": "Repair recurring dependency.", "files": {ORDER: evolved}}
        ):
            pass
        self.assertEqual((grandchild.worktree / ORDER).read_text(), evolved)
        self.assertEqual(len(grandchild.load()["rounds"]), 1)

    def test_replay_both_input_sets_on_the_new_implementation_only(self):
        parent = Engine(self.root / "old")
        parent.initialize(self.repo, None, "HEAD", focus="structure")
        state = parent.load()
        checks = state["settings"]["checks"]
        target = checks[-1]
        # A reviewed helper change still exists only in the old trial worktree.
        (parent.worktree / "pkg/leaf.py").write_text(LEAF.replace("+ 10", "+ 99"))
        with snapshot(self.repo, set(state["tracked"])) as fresh:
            (fresh / ORDER).write_text(DIRECT)
            (fresh / "README.md").write_text("Adoption notes")
            updated = dict(state, tracked=[*state["tracked"], "README.md"])
            decision = _compare_guard(
                parent, parent, updated, fresh, target, target, {ORDER, "README.md"}, {"README.md"}
            )
            self.assertEqual(decision, "passed")

    def test_a_weakened_expectation_cannot_receive_credit_for_previous_behavior(self):
        expected = "expected-price.txt"
        (self.repo / expected).write_text("15")
        suite = "from pathlib import Path\n" + TEST.replace(
            "price(5), 15", 'price(5), int(Path("expected-price.txt").read_text())'
        )
        (self.repo / "tests/test_prices.py").write_text(suite)
        self.commit("freeze the original price expectation")
        parent = Engine(self.root / "inputs")
        parent.initialize(self.repo, None, "HEAD", focus="structure")
        state = parent.load()
        target = state["settings"]["checks"][-1]
        with snapshot(self.repo, set(state["tracked"])) as fresh:
            (fresh / ORDER).write_text(DIRECT)
            (fresh / "pkg/leaf.py").write_text(LEAF.replace("+ 10", "+ 9"))
            (fresh / expected).write_text("14")
            self.assertEqual(parent.check(fresh, target, state["settings"]).stdout, "PASS\n")
            decision = _compare_guard(
                parent, parent, state, fresh, target, target, {ORDER, "pkg/leaf.py", expected}, {expected}
            )
            self.assertEqual(decision, "inconclusive")

    def test_only_exercising_the_leaf_an_alias_or_startup_is_insufficient(self):
        test_path = self.repo / "tests/test_prices.py"
        for n, (source, test) in enumerate(
            (
                (CONSUMER, TEST.replace("price(5)", "convert(5)")),
                (
                    CONSUMER.replace(
                        "def price", "from .leaf import convert as other\n\ndef price"
                    ).replace("return rate(value)", "return other(value)"),
                    TEST,
                ),
                (CONSUMER + "\nvalue = price(5)\n", TEST.replace("price(5)", "convert(5)")),
            )
        ):
            (self.repo / ORDER).write_text(source)
            test_path.write_text(test)
            self.commit(str(n))
            engine = Engine(self.root / str(n))
            engine.initialize(self.repo, None, "HEAD", focus="structure")
            self.assertFalse(
                any(
                    c.get("platform", {}).get("kind") == "python-import-cycle"
                    for c in engine.load()["settings"]["checks"]
                )
            )

    def test_inherited_python_constructor_must_still_be_called_at_the_consuming_site(self):
        (self.repo / "pkg/base.py").write_text(
            "class Base:\n    def __init__(self, n): self.n = n + 10\n"
        )
        (self.repo / "pkg/leaf.py").write_text(
            "from .base import Base\nclass convert(Base): pass\n"
        )
        (self.repo / ORDER).write_text(
            CONSUMER.replace("return rate(value)", "return rate(value).n")
        )
        self.commit("use a Python constructor inherited from another module")
        engine = Engine(self.root / "inherited")
        engine.initialize(self.repo, None, "HEAD", focus="structure")
        self.assertEqual(engine.load()["settings"]["checks"][-1]["platform"]["route"], vars(ROUTE))

    def test_custom_configured_scope_is_respected_and_preserved_at_refresh(self):
        runtime = "import sys\nfrom pathlib import Path\nsys.path.insert(0,str(Path.cwd()))\nfrom pkg.orders import price\nassert price(5)==15\nprint('OK')"
        config = self.root / "config.json"
        cfg = {
            "goal": "Keep the documented price.",
            "allow": [ORDER],
            "checks": [
                {
                    "id": "public-price",
                    "argv": ["python3", "-I", "-S", "-B", "-c", runtime],
                    "stdout": "OK\n",
                }
            ],
        }
        config.write_text(json.dumps(cfg))
        engine = Engine(self.root / "custom")
        engine.initialize(self.repo, config, "HEAD", focus="structure")
        target = engine.load()["settings"]["checks"][-1]
        self.assertEqual(target["platform"]["kind"], "python-import-cycle")
        self.assertEqual(engine.load()["settings"]["allow"], [ORDER])
        self.assertEqual(engine.load()["settings"]["goal"], cfg["goal"])
        (self.repo / ORDER).write_text(CONSUMER + "\n# unrelated\n")
        self.commit("different base, same import")
        child = refresh_trial(engine, self.root / "next")
        self.assertEqual(child.load()["focus"], "structure")
        self.assertEqual(child.load()["settings"]["checks"], engine.load()["settings"]["checks"])
