import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.discovery import discover_config, project_map
from self_improve.engine import editable, load_settings
from self_improve.inspection import inspect_project, inspection_text
from self_improve.project import LoopError, git

PYTHON_TEST = """\
import unittest
from calc import add

class Addition(unittest.TestCase):
    def test_add(self):
        print('unrelated application output')
        self.assertEqual(add(3, 2), 5)
"""
NODE_TEST = """\
const test = require('node:test');
const assert = require('node:assert/strict');
const {add} = require('../lib/calc.cjs');
test('addition', () => { console.log('unrelated output'); assert.equal(add(3, 2), 5); });
"""


class DiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.workspace / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")

    def write(self, name: str, content: str) -> None:
        file = self.repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def revision(self, files: dict[str, str]) -> str:
        for name, content in files.items():
            self.write(name, content)
        git(self.repo, "add", "--all")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@invalid",
            "commit",
            "-qm",
            "fixture",
        )
        return git(self.repo, "rev-parse", "HEAD").strip()

    def run_check(self, check):
        # Synthetic fixtures only; normal engine invocations use the read-only sandbox.
        return subprocess.run(
            check["argv"], cwd=self.repo, capture_output=True, text=True, timeout=10, check=False
        )

    def test_selected_source_reports_only_its_checks_even_when_the_repository_exceeds_the_limit(self):
        revision = self.revision({
            "calc.py": "def add(a, b): return a + b\n",
            "other.py": "def add(a, b): return a - b\n",
            "test_calc.py": PYTHON_TEST,
            "test_other.py": PYTHON_TEST.replace("from calc import", "from other import"),
        })
        complete = inspect_project(self.repo, revision)["candidate_checks"]
        self.assertEqual(len(complete), 2)
        expected = [name for name in complete if "-test_calc-" in name]
        self.assertEqual(len(expected), 1)
        self.write("calc.py", "raise RuntimeError('dirty source must stay unread')\n")
        changed = git(self.repo, "status", "--porcelain")
        with patch("self_improve.discovery._MAX_CHECKS", 1):
            report = inspect_project(self.repo / "calc.py", revision)
        self.assertEqual(report["selected_entry"], "calc.py")
        self.assertEqual(report["revision"], revision)
        self.assertEqual(report["candidate_checks"], [])
        self.assertIn("Found more than 1 supported", report["discovery_note"])
        self.assertEqual(report["entry_candidate_checks"], expected)
        self.assertEqual(report["entry_discovery_note"], "")
        self.assertIn("Candidate checks linked to this entry: 1 (not run).", inspection_text(report))
        self.assertEqual(git(self.repo, "status", "--porcelain"), changed)

    def test_repository_documentation_link_does_not_hide_runnable_tests(self):
        self.revision({
            "calc.py": "def add(a, b): return a + b\n",
            "test_calc.py": PYTHON_TEST,
            "docs/intro.md": "Usage\n",
        })
        self.write("README.md", "docs/intro.md")
        blob = git(self.repo, "hash-object", "-w", "README.md").strip()
        git(self.repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},README.md")
        git(
            self.repo, "-c", "user.name=Test", "-c", "user.email=test@invalid",
            "commit", "-qm", "documentation link",
        )
        checks = discover_config(self.repo, "HEAD")["checks"]
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]["edit_paths"], ["calc.py"])

    def test_package_reexport_of_unittest_can_discover_and_run_real_cases(self):
        revision = self.revision(
            {
                "tests/__init__.py": "import unittest\n",
                "tests/test_add.py": PYTHON_TEST.replace(
                    "import unittest", "from tests import unittest"
                ),
                "calc.py": "def add(a,b): return a+b\n",
            }
        )
        config = discover_config(self.repo, revision)
        self.assertEqual(config["allow"], ["calc.py"])
        result = self.run_check(config["checks"][0])
        self.assertEqual((result.returncode, result.stdout), (0, "PASS\n"), result)

    def test_committed_python_suite_protects_evidence_and_reports_real_assertion(self):
        sha = self.revision(
            {
                "src/calc.py": "def add(a, b): return a - b\n",
                "tests/test_calc.py": "import baseline_values\n" + PYTHON_TEST,
                "src/baseline_values.py": "def verify(value): assert value == 5\n",
                "src/unused.py": "pass\n",
                "src/test_support.py": "pass\n",
                "probe.py": "pass\n",
                "pyproject.toml": '[project.scripts]\nsum = "calc:add"\n',
            }
        )
        original = discover_config(self.repo, sha)
        self.write("tests/test_calc.py", "raise RuntimeError('working tree only')\n")
        self.write("test_injected.py", "import unittest\nfrom probe import do_thing\n")
        self.assertEqual(discover_config(self.repo, "HEAD"), original)
        self.assertEqual(original["allow"], ["src/calc.py"])
        file = self.workspace / "config.json"
        file.write_text(json.dumps(original))
        settings = load_settings(file)
        check = settings["checks"][0]
        for forbidden in (
            "src/unused.py",
            "src/test_support.py",
            "src/baseline_values.py",
            "probe.py",
            "tests/test_calc.py",
        ):
            self.assertFalse(editable(forbidden, settings, check))
        info = project_map(self.repo, "HEAD")
        self.assertEqual(
            (info["revision"], info["entrypoints"], info["test_files"]),
            (sha, ["src/calc.py"], ["src/test_support.py", "tests/test_calc.py"]),
        )
        self.write("tests/test_calc.py", PYTHON_TEST)
        before = self.run_check(check)
        self.assertEqual(
            (before.returncode, before.stdout, before.stderr),
            (1, "FAIL test_calc.Addition.test_add AssertionError: 1 != 5\n", ""),
        )
        repeated = self.run_check(check)
        self.assertEqual((before.stdout, before.stderr), (repeated.stdout, repeated.stderr))
        self.write("src/calc.py", "def add(a, b): return a + b\n")
        after = self.run_check(check)
        self.assertEqual((after.returncode, after.stdout, after.stderr), (0, "PASS\n", ""))

    def test_python_inconclusive_is_distinct_from_actionable_failure(self):
        self.revision({"calc.py": "def add(a,b): return 5\n", "test_calc.py": PYTHON_TEST})
        check = discover_config(self.repo, "HEAD")["checks"][0]
        self.assertEqual(check["inconclusive_exit"], 77)
        for body in (
            "import missing_test_dependency\n" + PYTHON_TEST,
            PYTHON_TEST.replace(
                "def test_add(self):", "@unittest.skip('offline')\n    def test_add(self):"
            ),
            "import unittest\nfrom calc import add\n",
            PYTHON_TEST.replace(
                "self.assertEqual(add(3, 2), 5)", "raise ConnectionError('offline')"
            ),
            PYTHON_TEST.replace(
                "self.assertEqual(add(3, 2), 5)",
                (
                    "import socket\n        try:\n            socket.getaddrinfo('127.0.0.1', 80, flags=socket.AI_NUMERICHOST)\n"
                    "        except OSError:\n            pass\n        self.fail('service missing')"
                ),
            ),
        ):
            with self.subTest(body=body):
                self.write("test_calc.py", body)
                result = self.run_check(check)
                self.assertEqual(result.returncode, 77)
                self.assertTrue(result.stdout.startswith("UNCONFIRMED "), result.stdout)

    def test_missing_python_module_is_reported_without_a_repair_signal(self):
        module = "beaverloop_fixture_missing_dependency"
        self.revision(
            {
                "calc.py": "def add(a,b): return a+b\n",
                "test_calc.py": f"import {module}\n" + PYTHON_TEST,
            }
        )
        check = discover_config(self.repo, "HEAD")["checks"][0]
        result = self.run_check(check)
        self.assertEqual(result.returncode, check["inconclusive_exit"])
        self.assertEqual(result.stdout, f"UNCONFIRMED missing Python module: {module}\n")
        self.assertEqual(result.stderr, "")

    def test_child_process_is_classified_before_it_can_run(self):
        test = PYTHON_TEST.replace(
            "self.assertEqual(add(3, 2), 5)",
            "import subprocess, sys\n        subprocess.run([sys.executable, '-c', "
            "\"open('child-started','w').close()\"], check=True)",
        )
        self.revision({"calc.py": "def add(a,b): return a+b\n", "test_calc.py": test})
        result = self.run_check(discover_config(self.repo, "HEAD")["checks"][0])
        self.assertEqual(result.returncode, 77)
        self.assertFalse((self.repo / "child-started").exists())

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_node_reporter_ignores_timings_and_noise_and_distinguishes_runtime_errors(self):
        self.revision(
            {
                "lib/calc.cjs": "exports.add = (a,b) => a-b;\n",
                "tests/calc.test.cjs": NODE_TEST,
                "package.json": json.dumps({"bin": {"calc": "./lib/calc.cjs"}}),
            }
        )
        check = discover_config(self.repo, "HEAD")["checks"][0]
        self.assertEqual(check["edit_paths"], ["lib/calc.cjs"])
        self.assertEqual(project_map(self.repo, "HEAD")["entrypoints"], ["lib/calc.cjs"])
        initial = self.run_check(check)
        self.assertEqual(initial.returncode, 1)
        self.assertTrue(initial.stdout.startswith("FAIL addition "), initial)
        self.assertEqual(initial.stdout, self.run_check(check).stdout)
        self.write("lib/calc.cjs", "exports.add = (a,b) => a+b;\n")
        actual = self.run_check(check)
        self.assertEqual((actual.returncode, actual.stdout, actual.stderr), (0, "PASS\n", ""))
        for source in (
            NODE_TEST.replace("test('addition'", "test.skip('addition'"),
            NODE_TEST.replace("node:assert/strict", "./absent.cjs"),
            "const test = require('node:test');\n",
        ):
            self.write("tests/calc.test.cjs", source)
            result = self.run_check(check)
            self.assertEqual(result.returncode, 77, result)

    def test_many_unsupported_test_files_do_not_hide_a_supported_check(self):
        files = {f"tests/test_{number:02}.py": "import pytest\n" for number in range(40)}
        files["tests/test_working.py"] = PYTHON_TEST
        files["calc.py"] = "def add(a,b): return a+b\n"
        self.revision(files)

        settings = discover_config(self.repo, "HEAD")
        self.assertEqual(settings["allow"], ["calc.py"])
        self.assertEqual(len(settings["checks"]), 1)
        self.assertEqual(settings["checks"][0]["argv"][-1], "tests/test_working.py")
        self.assertEqual(project_map(self.repo, "HEAD")["test_file_count"], 41)
        result = self.run_check(settings["checks"][0])
        self.assertEqual((result.returncode, result.stdout), (0, "PASS\n"))

    def test_network_or_unresolved_js_dependencies_never_generate_repairs(self):
        files = {
            "lib/calc.cjs": "exports.add = () => fetch('https://example.invalid');",
            "tests/calc.test.cjs": NODE_TEST,
        }
        self.revision(files)
        with self.assertRaisesRegex(LoopError, "offline test"):
            discover_config(self.repo, "HEAD")
        files["lib/calc.cjs"] = "const request = require('network-client');\n"
        self.revision(files)
        with self.assertRaisesRegex(LoopError, "--config"):
            discover_config(self.repo, "HEAD")

    def test_package_inventory_reads_nested_exports_and_typescript_tests_from_commit(self):
        files = {
            "package.json": json.dumps({"exports": "./lib/public.mjs"}),
            "lib/public.mjs": "",
            "packages/core/package.json": json.dumps({
                "main": "./lib/compat.cjs",
                "bin": "./bin/run",
                "exports": {
                    ".": {"import": "./src/public.ts", "require": "./dist/absent.cjs"},
                    "./widget": [None, {"development": "./src/widget.tsx"}],
                    "./item/*": "./src/*.ts",
                    "./manifest": "./package.json",
                    "./outside": "./../outside.ts",
                },
            }),
            "packages/core/lib/compat.cjs": "",
            "packages/core/bin/run": "",
            "packages/core/src/public.ts": "",
            "packages/core/src/widget.tsx": "",
            "packages/core/src/internal.ts": "",
            "packages/outside.ts": "",
            "packages/broken/package.json": "{",
            "build/package.json": json.dumps({"exports": "./bundle.js"}),
            "build/bundle.js": "",
            "tests/test_calc.py": PYTHON_TEST,
            "calc.py": "def add(a,b): return a+b\n",
            **{f"packages/core/src/suite-{n:02}.test.ts": "" for n in range(41)},
            "packages/core/tests/widget.cts": "",
        }
        sha = self.revision(files)
        self.write("packages/core/dist/absent.cjs", "")
        self.write("packages/core/src/dirty.spec.mts", "")
        inventory = project_map(self.repo, sha)
        self.assertEqual(inventory["entrypoints"], [
            "lib/public.mjs",
            "packages/core/bin/run",
            "packages/core/lib/compat.cjs",
            "packages/core/src/public.ts",
            "packages/core/src/widget.tsx",
        ])
        self.assertEqual(inventory["test_file_count"], 43)
        self.assertEqual(inventory["omitted_package_manifests"], 1)
        self.assertNotIn("packages/core/src/dirty.spec.mts", inventory["test_files"])
        self.assertTrue(inventory["truncated"])
        checks = discover_config(self.repo, sha)["checks"]
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]["edit_paths"], ["calc.py"])

    def test_type_checks_are_listed_without_declarations_or_runnable_checks(self):
        sha = self.revision({
            "packages/core/test-d/api.ts": "export {};\n",
            "src/api.test-d.ts": "export {};\n",
            "src/surface.spec-d.mts": "export {};\n",
            "test/helpers.d.ts": "export {};\n",
            "test/helpers.d.cts": "export {};\n",
            "test-d/helpers.d.mts": "export {};\n",
            "test-d/build.js": "export {};\n",
        })
        inventory = project_map(self.repo, sha)
        self.assertEqual(inventory["test_files"], [
            "packages/core/test-d/api.ts",
            "src/api.test-d.ts",
            "src/surface.spec-d.mts",
        ])
        self.assertEqual(inventory["test_file_count"], 3)
        with self.assertRaisesRegex(LoopError, "--config"):
            discover_config(self.repo, sha)

    def test_discovery_refuses_oversized_scope_but_map_is_bounded(self):
        files = {f"tests/test_{n:02}.py": PYTHON_TEST for n in range(41)}
        files["calc.py"] = "def add(a,b): return a+b\n"
        self.revision(files)
        with self.assertRaisesRegex(LoopError, "--config"):
            discover_config(self.repo, "HEAD")
        info = project_map(self.repo, "HEAD")
        self.assertEqual(info["test_file_count"], 41)
        self.assertTrue(info["truncated"])
        self.assertEqual(len(info["test_files"]), 40)
