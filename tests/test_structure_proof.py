import json
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent, indent

from self_improve.structure_proof import observe_test


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
class StructureProofTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "src").mkdir()
        self.write(
            "src/price.py",
            """\
            class Price:
                def total(self, value):
                    if value < 0:
                        return 0
                    return value + 1
            """,
        )

    def write(self, path, source):
        (self.root / path).write_text(dedent(source), encoding="utf-8")

    def observe(self, body, *, imports="", qualname="Price.total"):
        self.write(
            "test_price.py",
            "import unittest\nfrom price import Price\n"
            + imports
            + "\nclass TestPrice(unittest.TestCase):\n    def test_total(self):\n"
            + indent(dedent(body), "        "),
        )
        return observe_test(self.root, "test_price.py", "src/price.py", qualname, 10)

    def test_counts_calls_and_only_lines_run_by_the_passing_case(self):
        result = self.observe("for value in (1, 2):\n    self.assertEqual(Price().total(value), value + 1)")
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(json.loads(result.stdout), {"calls": 2, "lines": [3, 5]})

    def test_import_time_and_same_qualified_name_in_another_file_do_not_count(self):
        self.write("src/other.py", (self.root / "src/price.py").read_text())
        result = self.observe(
            "self.assertEqual(OtherPrice().total(1), 2)",
            imports="Price().total(1)\nfrom other import Price as OtherPrice",
        )
        self.assertEqual(result.returncode, 77, result)

    def test_nested_functions_use_the_python_qualified_name(self):
        self.write(
            "src/price.py",
            """\
            class Price:
                def total(self):
                    def total():
                        return 3
                    return total
            """,
        )
        imports = "inner = Price().total()"
        body = "self.assertEqual(inner(), 3)"
        self.assertEqual(self.observe(body, imports=imports).returncode, 77)
        result = self.observe(body, imports=imports, qualname="Price.total.<locals>.total")
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(json.loads(result.stdout), {"calls": 1, "lines": [4]})

    def test_failure_skip_missing_dependency_and_early_exit(self):
        for body, status in [
            ("self.assertEqual(Price().total(1), 4)", 1),
            ("Price().total(1)\nself.skipTest('unavailable')", 77),
            ("import missing_structure_proof_dependency", 77),
            ("import os\nos._exit(0)", 77),
        ]:
            with self.subTest(body=body):
                result = self.observe(body)
                self.assertEqual(result.returncode, status, result)

    def test_offline_restrictions_and_read_only_snapshot_still_apply(self):
        for body in [
            ("import subprocess\n"
            "try:\n    subprocess.run(['true'], check=True)\n"
            "except PermissionError:\n    pass\n"
            "self.assertEqual(Price().total(1), 2)"),
            ("from pathlib import Path\n"
            "self.assertEqual(Price().total(1), 2)\n"
            "Path('changed').write_text('modified')"),
        ]:
            with self.subTest(body=body):
                result = self.observe(body)
                self.assertEqual(result.returncode, 77, result)
                self.assertFalse((self.root / "changed").exists())
