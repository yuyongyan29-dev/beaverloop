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

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_native_typescript_checks_keep_tests_and_types_out_of_the_edit_scope(self):
        features = subprocess.check_output(["node", "-p", "process.features.typescript"], text=True)
        if features.strip() not in {"strip", "transform"}:
            self.skipTest("requires Node.js with native type stripping enabled")
        entry = "lib/calc.mts"
        suite = "tests/calc.test.mts"
        body = (
            "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
            "import {add} from '../lib/calc.mts';\n"
            "test('addition', () => { const total: number = add(3, 2); assert.equal(total, 5); });\n"
        )
        self.revision({
            entry: "export function add(a: number, b: number): number { return a - b; }\n",
            suite: body,
            "tests/calc.test-d.ts": body,
            "tests/types.d.mts": "declare type Amount = number;\n",
            "tests/calc.test.tsx": body,
            "tests/extensionless.test.mts": body.replace("../lib/calc.mts", "../lib/calc"),
            "tests/alias.test.mts": body.replace("../lib/calc.mts", "#calc"),
        })
        configuration = discover_config(self.repo, "HEAD")
        self.assertEqual(configuration["allow"], [entry])
        check, = configuration["checks"]
        report = inspect_project(self.repo / entry)
        self.assertEqual(report["entry_candidate_checks"], [check["id"]])
        self.assertEqual(check["argv"][-1], "./" + suite)
        original = self.run_check(check)
        self.assertEqual(original.returncode, 1, original)
        self.assertTrue(original.stdout.startswith("FAIL addition "), original)
        self.write(entry, "export function add(a: number, b: number): number { return a + b; }\n")
        candidate = self.run_check(check)
        self.assertEqual((candidate.returncode, candidate.stdout), (0, "PASS\n"), candidate)
        self.write(entry, "enum Amount { One = 1 }; export const add = () => Amount.One;\n")
        unavailable = self.run_check(check)
        self.assertEqual(unavailable.returncode, 77, unavailable)
        self.assertTrue(unavailable.stdout.startswith("UNCONFIRMED "), unavailable)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_native_node_graph_excludes_type_only_modules_and_keeps_value_imports(self):
        features = subprocess.check_output(["node", "-p", "process.features.typescript"], text=True)
        if features.strip() not in {"strip", "transform"}:
            self.skipTest("requires Node.js with native type stripping enabled")
        logic = "lib/calc.mts"
        types = "lib/options.mts"
        direct = "qa/verify-calc.mts"
        native = "tests/calc.test.mts"
        inputs = (
            "import type {\n  Options,\n} from '../lib/options.mts';\n"
            "import type Display from '@types/ui';\n"
            "import type * as Formatting from '@types/format';\n"
            "import {score} from '../lib/calc.mts';\n"
        )
        self.revision({
            logic: (
                "import type { Threshold } from '@types/settings';\n"
                "export type { Frame } from '@types/view';\n"
                "export type * from '@types/report';\n"
                "export const score = (x: number): number => x + 1;\n"
            ),
            types: "export interface Options { minimum: number }\n",
            direct: "import assert from 'node:assert/strict';\n" + inputs + "assert.equal(score(2), 3);\n",
            native: (
                "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
                + inputs + "test('score', () => assert.equal(score(2), 3));\n"
            ),
            "qa/verify-mixed.mts": (
                "import assert from 'node:assert/strict';\n"
                "import {type Options, configure} from '@types/settings';\n" + inputs
                + "assert.equal(score(2), 3);\n"
            ),
            "qa/verify-runtime-type.mts": (
                "import assert from 'node:assert/strict';\n"
                "import type from '@types/settings';\n" + inputs + "assert.equal(score(2), 3);\n"
            ),
            "qa/verify-side-effect.mts": (
                "import assert from 'node:assert/strict';\n"
                "import '@types/settings';\n" + inputs + "assert.equal(score(2), 3);\n"
            ),
        })
        choices = discover_config(self.repo, "HEAD")
        self.assertEqual(choices["allow"], [logic])
        checks = choices["checks"]
        self.assertEqual({check["argv"][-1] for check in checks}, {"./" + direct, "./" + native})
        report = inspect_project(self.repo / types)
        self.assertEqual(report["entry_candidate_checks"], [])
        for check in checks:
            with self.subTest(check=check["id"]):
                self.assertEqual(check["edit_paths"], [logic])
                self.assertEqual(self.run_check(check).stdout, "PASS\n")

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_qa_assertion_scripts_are_discovered_but_only_pass_after_running_an_assertion(self):
        entry = "lib/total.mjs"
        suite = "qa/verify-total.mjs"
        body = (
            "import {equal} from 'node:assert/strict';\n"
            "import {total} from '../lib/total.mjs';\n"
            "console.log('project output', Math.random());\nequal(total(), 4);\n"
        )
        commonjs = "qa/verify-total.cjs"
        commonjs_body = (
            "const assert = require('node:assert/strict');\n"
            "const {total} = require('../lib/total.cjs');\n"
            "assert.equal(total(), 4);\n"
        )
        self.revision({
            entry: "export const total = () => 2;\n",
            "lib/total.cjs": "exports.total = () => 4;\n",
            suite: body,
            commonjs: commonjs_body,
            "qa/rebuild.mjs": body,
            "qa/verify-network.mjs": "import 'node:http';\n" + body,
        })
        report = inspect_project(self.repo / entry)
        checks = discover_config(self.repo, "HEAD")["checks"]
        self.assertEqual({check["argv"][-1] for check in checks}, {"./" + suite, "./" + commonjs})
        esm, = [check for check in checks if check["argv"][-1] == "./" + suite]
        cjs, = [check for check in checks if check["argv"][-1] == "./" + commonjs]
        self.assertEqual(report["entry_candidate_checks"], [esm["id"]])
        self.assertIn(suite, report["test_files"])
        self.assertEqual(esm["edit_paths"], [entry])
        self.assertEqual(self.run_check(cjs).stdout, "PASS\n")
        initial = self.run_check(esm)
        self.assertEqual(initial.returncode, 1, initial)
        self.assertTrue(initial.stdout.startswith("FAIL "), initial)
        repeat = self.run_check(esm)
        self.assertEqual((initial.stdout, initial.stderr), (repeat.stdout, repeat.stderr))
        self.write(entry, "export const total = () => 4;\n")
        repaired = self.run_check(esm)
        self.assertEqual((repaired.returncode, repaired.stdout), (0, "PASS\n"), repaired)
        self.assertEqual(repaired.stderr, "")
        for modified in (
            body.replace("equal(total(), 4);", "if (false) equal(total(), 4); console.log('PASS');"),
            body.replace("equal(total(), 4);", "try { equal(total(), 5); } catch {}"),
            body.replace("equal(total(), 4);", "throw new TypeError('bad fixture');"),
            body.replace("../lib/total.mjs", "../lib/missing.mjs"),
        ):
            self.write(suite, modified)
            unavailable = self.run_check(esm)
            self.assertEqual(unavailable.returncode, 77, unavailable)
            self.assertTrue(unavailable.stdout.startswith("UNCONFIRMED "), unavailable)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_native_qa_assertion_fails_reproducibly_without_a_package_module_type(self):
        features = subprocess.check_output(["node", "-p", "process.features.typescript"], text=True)
        if features.strip() not in {"strip", "transform"}:
            self.skipTest("requires Node.js with native type stripping enabled")
        self.revision({
            "package.json": "{}\n",
            "lib/total.ts": "export const total: number = 2;\n",
            "qa/verify-total.ts": (
                "import assert from 'node:assert/strict';\n"
                "import {total} from '../lib/total.ts';\n"
                "assert.equal(total, 4);\n"
            ),
        })
        check, = discover_config(self.repo, "HEAD", entry="lib/total.ts")["checks"]
        first, repeat = (self.run_check(check), self.run_check(check))
        self.assertEqual(first.returncode, 1, first)
        self.assertTrue(first.stdout.startswith("FAIL "), first)
        self.assertEqual((first.stdout, first.stderr), (repeat.stdout, repeat.stderr))

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_selected_node_entry_has_direct_and_indirect_tests_without_expanding_default_scope(self):
        entry = "lib/total.mjs"
        suite = (
            "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
            "import {total} from '../lib/total.mjs';\n"
            "test('total', () => assert.equal(total(1, 2), 3));\n"
        )
        sources = {
            entry: "export function total(a, b) {return a + b;}\n",
            "lib/checkout.mjs": "export {total} from './total.mjs';\n",
            "tests/input.mjs": "export const values = [1, 2];\n",
            "tests/total.test.mjs": suite,
            "tests/checkout.test.mjs": suite.replace("../lib/total.mjs", "../lib/checkout.mjs").replace(
                "test('total'", "import {values} from './input.mjs';\ntest('total'"
            ).replace("total(1, 2)", "total(...values)"),
        }
        self.revision(sources)
        config = discover_config(self.repo, "HEAD")
        self.assertEqual(config["allow"], ["lib/checkout.mjs", entry])
        default = {check["argv"][-1]: check for check in config["checks"]}
        self.assertEqual(default["./tests/checkout.test.mjs"]["edit_paths"], ["lib/checkout.mjs"])
        scoped = discover_config(self.repo, "HEAD", entry=entry)
        report = inspect_project(self.repo / entry)
        self.assertEqual(report["entry_candidate_checks"], [check["id"] for check in scoped["checks"]])
        self.assertEqual(len(scoped["checks"]), 2)
        self.assertEqual(scoped["allow"], [entry])
        for check in scoped["checks"]:
            with self.subTest(check=check["id"]):
                self.assertEqual(check["edit_paths"], [entry])
                self.assertFalse(editable("tests/input.mjs", scoped, check))
                self.assertEqual(self.run_check(check).stdout, "PASS\n")
        self.write(entry, "export function total(a,b) { return a-b; }\n")
        self.assertEqual([self.run_check(check).returncode for check in scoped["checks"]], [1, 1])

    def test_offline_node_trial_rejects_transitive_network_or_second_test_entry(self):
        suite = NODE_TEST.replace("../lib/calc.cjs", "./fixture.cjs")
        files = {
            "lib/calc.cjs": "exports.add = (a,b) => a+b;\n",
            "tests/calc.test.cjs": suite,
            "tests/other.test.cjs": "throw 'do not import other test files';\n",
        }
        for problem, reason in (
            ("require('./other.test.cjs');\n", "unsupported import './other.test.cjs'"),
            ("require('node:http');\n", "unsupported import 'node:http'"),
            ("fetch('https://example.invalid');\n", "matches the automatic discovery exclusion for 'fetch'"),
        ):
            with self.subTest(problem=problem):
                self.revision({**files, "tests/fixture.cjs": problem + "module.exports = require('../lib/calc.cjs');\n"})
                report = inspect_project(self.repo / 'lib/calc.cjs')
                self.assertEqual(report["entry_candidate_checks"], [])
                for field in ("discovery_note", "entry_discovery_note"):
                    self.assertIn("'tests/calc.test.cjs'", report[field])
                    self.assertIn("'tests/fixture.cjs'", report[field])
                    self.assertIn(reason, report[field])

    def test_inspect_explains_why_a_reported_node_test_was_not_selected(self):
        self.revision({
            "index.js": "export default value => value;\n",
            "test.js": (
                "import process from 'node:process';\n"
                "import test from 'node:test';\n"
                "import value from './index.js';\n"
                "test('clock reading', () => { process.hrtime.bigint(); value(1); });\n"
            ),
        })
        report = inspect_project(self.repo / "index.js")
        self.assertEqual(report["test_files"], ["test.js"])
        self.assertEqual(report["entry_candidate_checks"], [])
        for field in ("discovery_note", "entry_discovery_note"):
            self.assertIn("'test.js': matches the automatic discovery exclusion for 'process'", report[field])
            self.assertIn("node --test", report[field])
            self.assertIn("--config", report[field])

        self.revision({
            "index.js": "export default value => value;\n",
            "test.js": (
                "// process this value\n"
                "import test from 'node:test';\n"
                "import value from './index.js';\n"
                "test('same value', () => value(1));\n"
            ),
        })
        report = inspect_project(self.repo / "index.js")
        self.assertEqual(report["entry_candidate_checks"], [])
        self.assertIn("matches the automatic discovery exclusion for 'process'", report["entry_discovery_note"])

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

    def test_oversized_suite_does_not_hide_eligible_checks(self):
        implementation = "def add(a, b): return a + b\n#" + "x" * 1100 + "\n"
        sha = self.revision({
            "calc.py": implementation,
            "arithmetic.py": implementation,
            "test_a.py": PYTHON_TEST,
            "test_b.py": "import arithmetic\n" + PYTHON_TEST,
            "test_c.py": PYTHON_TEST,
        })
        with patch("self_improve.discovery._MAX_CONTEXT", 1800):
            report = inspect_project(self.repo / "calc.py", sha)
            config = discover_config(self.repo, sha, entry="calc.py")
        eligible = report["entry_candidate_checks"]
        self.assertEqual(eligible, report["candidate_checks"])
        self.assertEqual(len(eligible), 2)
        self.assertIn("-test_a-", eligible[0])
        self.assertIn("-test_c-", eligible[1])
        self.assertIn("test_b.py", report["entry_discovery_note"])
        self.assertIn("proposal budget", inspection_text(report))
        self.assertEqual(config["allow"], ["calc.py"])
        for check in config["checks"]:
            self.assertEqual(check["edit_paths"], ["calc.py"])
            self.assertEqual(self.run_check(check).stdout, "PASS\n")

    def test_all_oversized_suites_report_the_budget_and_stay_inspection_only(self):
        implementation = "def add(a, b): return a + b\n#" + "x" * 1100 + "\n"
        sha = self.revision({
            "calc.py": implementation,
            "arithmetic.py": implementation,
            "test_large.py": "import arithmetic\n" + PYTHON_TEST,
        })
        with patch("self_improve.discovery._MAX_CONTEXT", 1800):
            report = inspect_project(self.repo / "calc.py", sha)
            with self.assertRaisesRegex(LoopError, "proposal budget.*test_large.py"):
                discover_config(self.repo, sha, entry="calc.py")
        self.assertEqual(report["entry_candidate_checks"], [])
        self.assertIn("test_large.py", report["entry_discovery_note"])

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
