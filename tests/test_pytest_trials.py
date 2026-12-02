import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.discovery import discover_config
from self_improve.engine import Engine, editable
from self_improve.inspection import inspect_project
from self_improve.native_checks import check_platform
from self_improve.project import LoopError, git, snapshot
from self_improve.pytest_checks import _python_identity, _receipt
from self_improve.structure import verify_structure
from self_improve.updates import observe_revision


class Project(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")

    def write(self, name, source):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def commit(self):
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )

    def start(self, focus="repairs"):
        self.commit()
        engine = Engine(self.root / "state")
        engine.initialize(self.repo, None, "HEAD", focus=focus)
        return engine


class PytestInventoryTests(Project):
    def test_linux_runtime_identity_follows_the_distribution_interpreter(self):
        interpreter = self.root / "python3"
        interpreter.write_bytes(b"first interpreter")
        with patch("sys.platform", "linux"), patch("self_improve.pytest_checks._LINUX_PYTHON", interpreter):
            before = _python_identity()
            interpreter.write_bytes(b"updated interpreter")
            self.assertNotEqual(_python_identity(), before)

    def test_inspection_sees_mixed_frameworks_and_never_imports_project_or_local_plugins(self):
        self.write("price.py", "raise RuntimeError('implementation ran during inspection')")
        self.write("conftest.py", "raise RuntimeError('fixture ran during inspection')")
        self.write(
            "tests/test_price.py",
            "from unittest import mock\nfrom price import quote\n"
            "def test_price(): assert quote() == 1",
        )
        self.write(
            "tests/test_legacy.py",
            "import unittest\nfrom price import quote\n"
            "class TestLegacy(unittest.TestCase):\n def test_price(self): self.assertTrue(quote())",
        )
        self.commit()
        actual = inspect_project(self.repo)
        self.assertEqual(
            [name.split("-")[1] for name in actual["candidate_checks"]], ["pytest", "pytest"]
        )
        before = discover_config(self.repo, "HEAD")
        self.write("tests/test_price.py", "import never_import_dirty_checkout\n")
        self.assertEqual(discover_config(self.repo, "HEAD"), before)

    def test_classes_inheriting_cases_and_unittest_aliases_keep_their_native_runner(self):
        self.write("price.py", "def quote(): return 7")
        cases = {
            "test_inherited": (
                (
                    "class Checks:\n def test_money(self): assert quote()==7\n"
                    "class TestShop(Checks): pass"
                ),
                "pytest",
            ),
            "test_mixin": (
                (
                    "from unittest.mock import patch\nclass Mix: pass\nclass TestShop(Mix):\n"
                    " def test_money(self): assert quote()==7"
                ),
                "pytest",
            ),
            "test_alias": (
                (
                    "from unittest import TestCase as Case\nclass TestShop(Case):\n"
                    " def test_money(self): self.assertTrue(quote())"
                ),
                "unittest",
            ),
            "test_local": (
                (
                    "import unittest as u\nclass Legacy(u.TestCase): pass\nclass TestShop(Legacy):\n"
                    " def test_money(self): self.assertTrue(quote())"
                ),
                "unittest",
            ),
            "test_mixed": (
                (
                    "import unittest\nclass TestShop(unittest.TestCase): pass\n"
                    "def test_price(): assert quote()==7"
                ),
                "pytest",
            ),
        }
        for name, (body, _) in cases.items():
            self.write("tests/" + name + ".py", "from price import quote\n" + body + "\n")
        self.commit()
        configured = discover_config(self.repo, "HEAD")["checks"]
        self.assertEqual(
            [check["id"].split("-")[1] for check in configured],
            [cases[name][1] for name in sorted(cases)],
        )

    def test_only_selected_pytest_files_consume_the_discovery_budget(self):
        self.write("pytest.ini", "[pytest]\npython_files=check_*.py\ntestpaths=checks\n")
        self.write("price.py", "def quote(): return 9\n")
        self.write(
            "checks/check_price.py",
            "from price import quote\ndef test_price(): assert quote()==9\n",
        )
        for index in range(34):
            self.write(f"archive/test_old_{index}.py", "raise RuntimeError('not selected')")
        self.commit()
        self.assertEqual(len(discover_config(self.repo, "HEAD")["checks"]), 1)


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires the real read-only verifier")
class NativePytestTests(Project):
    def test_selected_pytest_entry_limits_editing_when_other_modules_are_executed(self):
        self.write("price.py", "def price(): return 3\n")
        self.write("fees.py", "def fee(): return 1\n")
        self.write(
            "tests/test_price.py",
            "from price import price\nfrom fees import fee\n"
            "def test_total(): assert price() + fee() == 4\n",
        )
        self.commit()
        engine = Engine(self.root / "scope")
        engine.initialize(self.repo / "price.py", None, "HEAD")
        state = engine.load()
        check, = state["settings"]["checks"]
        self.assertEqual(state["settings"]["allow"], ["price.py"])
        self.assertEqual(check["platform"]["implementation"], ["price.py"])
        self.assertFalse(editable("fees.py", state["settings"], check))
        self.assertEqual(state["pytest_baseline"]["tests/test_price.py"]["outcome"], "pass")
        while engine.step(lambda *_: self.fail("The selected source already passes.")):
            pass
        self.assertEqual(engine.status()["check_evidence"][check["id"]]["outcome"], "passed")

    def test_append_pytest_seals_committed_inputs_and_keeps_a_reviewed_round(self):
        self.write("price.py", "def total(): return 1\ndef fee(): return 0\n")
        self.write("tests/test_fee.py", "from price import fee\ndef test_fee(): assert fee() == 5\n")
        self.commit()
        config = self.root / "config.json"
        config.write_text(json.dumps({
            "goal": "Keep the amount and fee consistent.",
            "allow": ["price.py"],
            "checks": [{
                "id": "total", "on": ["startup"],
                "argv": ["python3", "-c", "import price; print(price.total())"], "stdout": "2\n",
            }],
        }))
        engine = Engine(self.root / "trial")
        engine.initialize(self.repo, config, "HEAD")
        self.assertTrue(engine.step(lambda *_: {
            "summary": "Fix the total", "files": {"price.py": "def total(): return 2\ndef fee(): return 0\n"},
        }))
        engine.review(1, None)
        while engine.step(lambda *_: self.fail("The reviewed total already passes.")):
            pass
        before = engine.load()
        additional = self.root / "check.json"
        check = {
            "id": "fee", "on": ["fee.feedback"], "edit_paths": ["price.py"],
            "platform": {"kind": "pytest", "test": "tests/missing.py"},
        }
        additional.write_text(json.dumps(check))
        with self.assertRaisesRegex(LoopError, "Could not freeze the appended pytest check"):
            engine.add_check(additional)
        self.assertEqual(engine.load(), before)

        check["platform"]["test"] = "tests/test_fee.py"
        additional.write_text(json.dumps(check))
        engine.add_check(additional)
        added = engine.load()
        self.assertEqual(added["rounds"], before["rounds"])
        self.assertEqual(added["settings"]["allow"], before["settings"]["allow"])
        self.assertEqual(added["settings"]["checks"][:-1], before["settings"]["checks"])
        self.assertEqual(added["pytest_baseline"]["tests/test_fee.py"]["collected_cases"], 1)
        self.assertIn("tests/test_fee.py", added["settings"]["checks"][-1]["platform"]["inputs"])
        engine.signal("fee", "fee.feedback", "The fee should be five.")

        def test_proposal(context, _timeout):
            self.assertEqual(context["protected_checks"], ["total"])
            total = 1 if context["attempts_at_this_version"] == 0 else 2
            return {"summary": "Fix the fee", "files": {"price.py": f"def total(): return {total}\ndef fee(): return 5\n"}}

        self.assertTrue(engine.step(test_proposal))
        self.assertEqual(engine.load()["rounds"], before["rounds"])
        self.assertIn("Independent check failed: total", engine.status()["latest_attempts"][0])
        self.assertTrue(engine.step(test_proposal))
        self.assertEqual(engine.load()["rounds"][1]["verified_checks"], ["fee", "total"])

        engine.review(2, None)
        self.write("price.py", (engine.worktree / "price.py").read_text())
        self.write(
            "tests/test_fee.py",
            "from price import fee, total\ndef test_fee(): assert fee() == 5\n"
            "def test_total_unchanged(): assert total() == 2\n",
        )
        self.commit()
        child = observe_revision(engine)
        self.assertIsNotNone(child)
        new = child.load()
        self.assertEqual(new["pytest_baseline"]["tests/test_fee.py"]["collected_cases"], 2)
        self.assertIn("fee", child.status()["revision_notice"]["changed_or_unconfirmed_checks"])
        self.assertEqual(child.status()["check_evidence"]["fee"], {"outcome": "unrecorded"})

        self.write("notes.txt", "Unrelated committed note.")
        self.commit()
        successor = observe_revision(child)
        self.assertIsNotNone(successor)
        self.assertIn("fee", successor.status()["revision_notice"]["changed_or_unconfirmed_checks"])
        while successor.step(lambda *_: self.fail("The owner-committed checks should pass.")):
            pass
        self.assertEqual(successor.status()["check_evidence"]["fee"]["outcome"], "passed")
        self.assertIn("fee", Engine.guards(successor.load()))

    def test_append_pytest_keeps_data_reads_frozen_and_accepts_prior_implementation_imports(self):
        self.write("price.py", "def total(): return 1\n")
        self.write("fees.py", "def fee(): return 0\n")
        self.write(
            "tests/test_total.py",
            "from price import total\nfrom fees import fee\n"
            "def test_total():\n assert fee() >= 0\n assert total() == 2\n",
        )
        self.write("tests/test_fee.py", "import price\nfrom fees import fee\ndef test_fee(): assert fee() == 5\n")
        self.write(
            "tests/test_fee_with_data.py",
            "from pathlib import Path\nfrom fees import fee\n"
            "def test_fee():\n assert Path('price.py').read_text()\n assert fee() == 5\n",
        )
        self.commit()
        config = self.root / "config.json"
        config.write_text(json.dumps({
            "goal": "Keep the amount and fee consistent.",
            "allow": ["price.py", "fees.py"],
            "checks": [{
                "id": "total", "on": ["startup"], "edit_paths": ["price.py"],
                "platform": {"kind": "pytest", "test": "tests/test_total.py"},
            }],
        }))
        engine = Engine(self.root / "trial")
        engine.initialize(self.repo, config, "HEAD")
        self.assertTrue(engine.step(lambda *_: {
            "summary": "Fix the total", "files": {"price.py": "def total(): return 2\n"},
        }))
        engine.review(1, None)
        unchanged = engine.load()
        frozen = unchanged["settings"]["checks"][0]["platform"]
        self.assertEqual(frozen["implementation"], ["price.py"])
        self.assertNotIn("fees.py", frozen["inputs"])
        additional = self.root / "check.json"
        check = {
            "id": "fee", "on": ["fee.feedback"], "edit_paths": ["fees.py"],
            "platform": {"kind": "pytest", "test": "tests/test_fee_with_data.py"},
        }
        additional.write_text(json.dumps(check))
        with self.assertRaisesRegex(LoopError, "verifier file modified by an active round"):
            engine.add_check(additional)
        self.assertEqual(engine.load(), unchanged)
        check["platform"]["test"] = "tests/test_fee.py"
        additional.write_text(json.dumps(check))
        engine.add_check(additional)
        state = engine.load()
        spec = state["settings"]["checks"][-1]["platform"]
        self.assertNotIn("price.py", spec["inputs"])
        self.assertEqual(spec["implementation"], ["fees.py"])
        self.assertEqual(state["settings"]["checks"][:-1], unchanged["settings"]["checks"])
        while engine.step(lambda *_: self.fail("The reviewed total already passes.")):
            pass
        engine.signal("fee", "fee.feedback", "The fee should be five.")
        self.assertTrue(engine.step(lambda *_: {
            "summary": "Fix the fee", "files": {"fees.py": "def fee(): return 5\n"},
        }))
        self.assertEqual(engine.load()["rounds"][-1]["verified_checks"], ["fee", "total"])

    test_path = "tests/test_price.py"

    def test_linked_fixture_remains_frozen_through_the_repair(self):
        self.write("price.py", "def quote(): return 4\n")
        self.write("fixture_data/price.txt", "5\n")
        (self.repo / "defaults").symlink_to("fixture_data", target_is_directory=True)
        self.write(
            self.test_path,
            "from pathlib import Path\nfrom price import quote\n"
            "def test_price():\n"
            "    expected = Path('defaults/price.txt').read_text()\n"
            "    assert quote() == int(expected)\n",
        )
        engine = self.start()
        state = engine.load()
        check = state["settings"]["checks"][0]
        baseline = engine.status()["pytest_baseline"][self.test_path]
        self.assertEqual((baseline["outcome"], baseline["collected_cases"]), ("fail", 1))
        self.assertIn("fixture_data/price.txt", check["platform"]["inputs"])
        self.assertFalse(editable("fixture_data/price.txt", state["settings"], check))
        self.assertTrue(engine.step(lambda *_: {
            "summary": "Correct the price", "files": {"price.py": "def quote(): return 5\n"}
        }))
        round_record = engine.status()["rounds"][0]
        self.assertIn(check["id"], round_record["verified_checks"])
        self.assertTrue((engine.worktree / "defaults").is_symlink())
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_repairs_reexported_implementation_and_freezes_parametrized_test_ids(self):
        self.write("src/shop/__init__.py", "from .pricing import quote\n")
        self.write("src/shop/pricing.py", "def quote(n): return n - 1\n")
        self.write("src/shop/unused.py", "def unused(): return 9\n")
        self.write("tests/conftest.py", "import pytest\n@pytest.fixture\ndef units(): return 2\n")
        self.write(
            self.test_path,
            "import pytest\nfrom shop import quote\n"
            "@pytest.mark.parametrize('n', [1, 2])\ndef test_quote(units, n):\n"
            "    print('PASS')\n    assert quote(n) == n + units\n",
        )
        engine = self.start()
        state = engine.load()
        check = state["settings"]["checks"][0]
        baseline = engine.status()["pytest_baseline"][self.test_path]
        self.assertEqual((baseline["outcome"], baseline["collected_cases"]), ("fail", 2))
        self.assertEqual(check["edit_paths"], ["src/shop/pricing.py"])
        self.assertFalse(editable(self.test_path, state["settings"], check))
        with snapshot(engine.worktree, set(state["tracked"])) as trial:
            first = check_platform(trial, check["platform"], 10)
            self.assertEqual(first, check_platform(trial, check["platform"], 10))
            self.assertEqual(first.returncode, 1)
            self.assertIn("test_quote[1]", first.stdout)
            (trial / "src/shop/pricing.py").write_text("def quote(n): return n + 2\n")
            self.assertEqual(check_platform(trial, check["platform"], 10).stdout, "PASS\n")
            tests = trial / self.test_path
            tests.write_text(tests.read_text().replace("[1, 2]", "[1]"))
            self.assertEqual(check_platform(trial, check["platform"], 10).returncode, 77)
            changed = {**check["platform"], "runtime": "0" * 64}
            self.assertEqual(check_platform(trial, changed, 10).returncode, 77)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_structure_uses_executed_function_lines_from_the_original_pytest_case(self):
        self.write(
            "src/price.py",
            "def quote(n):\n"
            + "".join(f"    if n == {i}: return {i + 10}\n" for i in range(9))
            + "    return 0\n",
        )
        self.write(
            self.test_path,
            "from price import quote\ndef test_quote():\n"
            "    assert [quote(n) for n in range(10)] == [*range(10,19),0]\n",
        )
        engine = self.start(focus="structure")
        state = engine.load()
        spec = state["settings"]["checks"][-1]["platform"]
        self.assertEqual((spec["kind"], spec["pytest"]["count"]), ("python-structure", 1))
        self.assertGreaterEqual(len(spec["observed_lines"]), 3)
        with snapshot(engine.worktree, set(state["tracked"])) as root:
            self.assertEqual(verify_structure(root, spec, 10).returncode, 1)
            (root / "src/price.py").write_text("def quote(n): return n + 10 if 0 <= n < 9 else 0\n")
            self.assertEqual(verify_structure(root, spec, 10).returncode, 0)

    def test_initially_incomplete_suites_are_not_resent_as_repair_work(self):
        self.write("price.py", "def quote(): return 9\n")
        self.write(
            self.test_path,
            "from price import quote\nimport missing_store_library\n"
            "def test_quote(): assert quote() == 8\n",
        )
        engine = self.start()
        self.assertFalse(engine.step(lambda *_: self.fail("incomplete suite requested a model")))
        status = engine.status()
        self.assertEqual(status["agent_calls_today"], 0)
        self.assertIn("missing_store_library", json.dumps(status["inconclusive_checks"]))
        self.assertEqual(status["pytest_baseline"][self.test_path]["outcome"], "unknown")

    def test_skips_failures_and_interrupted_phases_cannot_report_success(self):
        cases = {
            "skip": "@pytest.mark.skip\ndef test_price(): pass",
            "xfail": "@pytest.mark.xfail\ndef test_price(): assert False",
            "xpass": "@pytest.mark.xfail(strict=True)\ndef test_price(): pass",
            "missing": "import missing_store_library\ndef test_price(): pass",
            "setup": "@pytest.fixture\ndef units(): assert False\ndef test_price(units): pass",
            "teardown": "@pytest.fixture\ndef units():\n yield 1\n assert False\ndef test_price(units): pass",
            "zero": "def helper(): pass",
            "unexpected": "def test_price(): raise ValueError('bad fixture or data')",
            "partial": "def test_price(): assert False\n@pytest.mark.skip\ndef test_more(): pass",
            "environment": "def test_price():\n import socket\n try: socket.gethostname()\n except OSError: pass",
            "async": "async def test_price(): assert False",
        }
        for label, case in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                (root / "test_price.py").write_text("import pytest\n" + case + "\n")
                result = _receipt(root, "test_price.py", 10)
                self.assertEqual(result["status"], "unknown", result)
                self.assertTrue(result["message"])

    def test_project_output_and_early_exit_do_not_make_a_passing_receipt(self):
        from self_improve.project import LoopError

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "test_price.py").write_text(
                "def test_price():\n import os\n os.write(1,b'PASS\\n')\n os._exit(0)\n"
            )
            with self.assertRaisesRegex(LoopError, "complete verification report"):
                _receipt(root, "test_price.py", 10)

    def test_project_config_selects_custom_names_and_applies_autouse_fixtures_to_testcase(self):
        self.write(
            "pytest.ini",
            "[pytest]\npython_files = check_*.py\naddopts = --strict-markers --import-mode=importlib\n",
        )
        self.write("price.py", "def quote(): return 9\n")
        self.write(
            "conftest.py",
            "import pytest, price\n@pytest.fixture(autouse=True)\ndef currency(monkeypatch):\n"
            " monkeypatch.setattr(price, 'dollars', 9, raising=False)\n",
        )
        self.write(
            "cases/check_price.py",
            "import unittest, price\nclass TestQuote(unittest.TestCase):\n"
            " def test_amount(self): self.assertEqual(price.quote(), price.dollars)\n",
        )
        engine = self.start()
        self.assertEqual(inspect_project(self.repo)["test_files"], ["cases/check_price.py"])
        self.assertEqual(
            engine.status()["pytest_baseline"]["cases/check_price.py"]["outcome"], "pass"
        )
        self.assertFalse(
            engine.step(lambda *_: self.fail("native unittest ignored an autouse fixture"))
        )

    def test_custom_checks_freeze_fixture_and_expected_data_and_refresh_new_case_ids(self):
        from self_improve.updates import refresh_trial

        self.write("price.py", "def quote(): return 9\n")
        self.write("expected.txt", "9")
        self.write(
            "conftest.py",
            "from pathlib import Path\nimport pytest\n@pytest.fixture\ndef expected(): return int(Path('expected.txt').read_text())\n",
        )
        source = (
            "import pytest\nfrom price import quote\n@pytest.mark.parametrize('n',[1])\n"
            "def test_price(n, expected): assert quote() == expected\n"
        )
        self.write(self.test_path, source)
        self.commit()
        config = self.root / "checks.json"
        config.write_text(
            json.dumps(
                {
                    "goal": "repair",
                    "allow": ["*"],
                    "checks": [
                        {"id": "prices", "platform": {"kind": "pytest", "test": self.test_path}}
                    ],
                }
            )
        )
        engine = Engine(self.root / "state")
        engine.initialize(self.repo, config, "HEAD")
        state = engine.load()
        check = state["settings"]["checks"][0]
        self.assertEqual(check["platform"]["count"], 1)
        for name in ("expected.txt", "conftest.py", self.test_path):
            self.assertIn(name, check["platform"]["inputs"])
            self.assertFalse(editable(name, state["settings"], check))
        with snapshot(engine.worktree, set(state["tracked"])) as root:
            (root / "expected.txt").write_text("99")
            self.assertEqual(check_platform(root, check["platform"], 10).returncode, 77)
        self.write(self.test_path, source.replace("[1]", "[1,2]"))
        self.commit()
        successor = refresh_trial(engine, self.root / "next")
        self.assertEqual(
            successor.status()["pytest_baseline"][self.test_path]["collected_cases"], 2
        )
        self.assertEqual(successor.load()["settings"]["checks"][0]["platform"]["count"], 2)
        self.assertEqual(engine.load()["settings"]["checks"][0]["platform"]["count"], 1)

    def test_custom_check_that_was_missing_a_dependency_recovers_on_the_new_commit(self):
        from self_improve.updates import refresh_trial

        self.write("price.py", "def quote(): return 9\n")
        self.write(
            self.test_path,
            "from price import quote\nfrom amounts import expected\n"
            "def test_price(): assert quote()==expected\n",
        )
        self.commit()
        config = self.root / "checks.json"
        config.write_text(
            json.dumps(
                {
                    "goal": "check",
                    "allow": ["price.py"],
                    "checks": [
                        {"id": "prices", "platform": {"kind": "pytest", "test": self.test_path}}
                    ],
                }
            )
        )
        engine = Engine(self.root / "state")
        engine.initialize(self.repo, config, "HEAD")
        self.assertEqual(engine.status()["pytest_baseline"][self.test_path]["outcome"], "unknown")
        self.write("amounts.py", "expected = 9\n")
        self.commit()
        successor = refresh_trial(engine, self.root / "ready")
        self.assertEqual(successor.status()["pytest_baseline"][self.test_path]["outcome"], "pass")
        self.assertEqual(engine.status()["pytest_baseline"][self.test_path]["outcome"], "unknown")

    def test_installed_interpreter_can_verify_without_exposing_other_user_files(self):
        from self_improve import sandbox

        marker = self.root / "private-file"
        marker.write_text("outside the verifier")
        # Exercise the interpreter's own grants even when it lives in a shared toolchain.
        profile = sandbox._MACOS_PROFILE.replace("/opt/homebrew/", "/absent-toolchain/").replace(
            "/usr/local/", "/absent-toolchain/"
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(sandbox, "_MACOS_PROFILE", profile),
            patch("self_improve.sandbox.shutil.which", return_value=None),
        ):
            root = Path(folder).resolve()
            code = (
                "import sys\ntry:\n open(sys.argv[1]).read()\n"
                "except (FileNotFoundError, PermissionError):\n print(sys.version_info[:2])\n"
            )
            result = sandbox.run_probe(
                root, ("python3", "-I", "-S", "-c", code, str(marker)), "", 8, installed_python=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = str(sys.version_info[:2])
            if sys.platform == "linux":
                expected = subprocess.check_output(
                    [str(sandbox._LINUX_PYTHON), "-I", "-S", "-c", "import sys; print(sys.version_info[:2])"],
                    text=True,
                ).strip()
            self.assertEqual(result.stdout.strip(), expected)

    def test_parameter_ids_cannot_shrink_via_an_editable_implementation(self):
        self.write("price.py", "def samples(): return [1,2]\ndef quote(n): return n + 1\n")
        self.write(
            self.test_path,
            "import pytest\nfrom price import samples, quote\n"
            "@pytest.mark.parametrize('n', samples())\ndef test_price(n): assert quote(n) > n\n",
        )
        engine = self.start()
        state = engine.load()
        spec = state["settings"]["checks"][0]["platform"]
        with snapshot(engine.worktree, set(state["tracked"])) as root:
            (root / "price.py").write_text("def samples(): return [1]\ndef quote(n): return n+1\n")
            result = check_platform(root, spec, 10)
            self.assertEqual(result.returncode, 77)
            self.assertIn("cases changed", result.stdout)

    def test_unrelated_passing_case_cannot_give_a_fixture_only_failure_an_editable_source(self):
        self.write("price.py", "def quote(): return 9\n")
        self.write(
            self.test_path,
            "from price import quote\ndef test_green(): assert quote()==9\n"
            "def test_fixture_only(): assert 2==3\n",
        )
        engine = self.start()
        self.assertEqual(engine.status()["pytest_baseline"][self.test_path]["outcome"], "unknown")
        self.assertFalse(engine.step(lambda *_: self.fail("borrowed another case's source")))

    def test_two_independent_failures_in_one_file_include_both_implementations(self):
        self.write("discount.py", "def amount(): return 3\n")
        self.write("shipping.py", "def charge(): return 2\n")
        self.write(
            self.test_path,
            "from discount import amount\nfrom shipping import charge\n"
            "def test_discount(): assert amount()==4\ndef test_shipping(): assert charge()==5\n",
        )
        engine = self.start()
        state = engine.load()
        check = state["settings"]["checks"][0]
        self.assertEqual(check["platform"]["implementation"], ["discount.py", "shipping.py"])
        with snapshot(engine.worktree, set(state["tracked"])) as root:
            before = check_platform(root, check["platform"], 10)
            self.assertIn("test_discount:", before.stdout)
            self.assertIn("test_shipping:", before.stdout)
            (root / "discount.py").write_text("def amount(): return 4\n")
            self.assertEqual(check_platform(root, check["platform"], 10).returncode, 1)
            (root / "shipping.py").write_text("def charge(): return 5\n")
            self.assertEqual(check_platform(root, check["platform"], 10).returncode, 0)

    def test_source_that_also_supplies_expected_fixture_data_is_read_only(self):
        self.write("tariff.py", "def expected(): return 9\n")
        self.write("price.py", "def quote(): return 9\n")
        self.write(
            "tests/conftest.py",
            "import pytest\nfrom tariff import expected\n"
            "@pytest.fixture\ndef gold(): return expected()\n",
        )
        self.write(
            self.test_path, "from price import quote\ndef test_price(gold): assert quote()==gold\n"
        )
        self.write(
            "tests/test_tariff.py",
            "from tariff import expected\ndef test_tariff(): assert expected()==9\n",
        )
        engine = self.start()
        state = engine.load()
        by_file = {c["platform"]["test"]: c for c in state["settings"]["checks"]}
        self.assertIn("tariff.py", by_file[self.test_path]["platform"]["inputs"])
        self.assertFalse(editable("tariff.py", state["settings"], by_file["tests/test_tariff.py"]))
        with snapshot(engine.worktree, set(state["tracked"])) as root:
            (root / "tariff.py").write_text("def expected(): return 12\n")
            (root / "price.py").write_text("def quote(): return 12\n")
            self.assertEqual(
                check_platform(root, by_file[self.test_path]["platform"], 10).returncode, 77
            )

    def test_project_treating_a_missing_plugin_option_as_an_error_shows_its_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pytest.ini").write_text(
                "[pytest]\nfilterwarnings=error\nabsent_plugin_option = 42\n"
            )
            (root / "test_price.py").write_text("def test_price(): assert 1 == 1\n")
            result = _receipt(root, "test_price.py", 10)
            self.assertEqual(result["status"], "unknown")
            self.assertIn("absent_plugin_option", result["message"])

    def test_module_level_autouse_fixture_is_honored_for_unittest_classes(self):
        self.write("price.py", "def quote(): return 9\n")
        self.write(
            self.test_path,
            "import pytest, unittest, price\n@pytest.fixture(autouse=True)\n"
            "def currency(monkeypatch): monkeypatch.setattr(price,'dollars',9,raising=False)\n"
            "class TestQuote(unittest.TestCase):\n def test_amount(self): self.assertEqual(price.quote(), price.dollars)\n",
        )
        engine = self.start()
        self.assertEqual(engine.status()["pytest_baseline"][self.test_path]["outcome"], "pass")

    def test_interrupted_initial_collection_can_restart_from_the_same_destination(self):
        self.write("price.py", "def quote(): return 9\n")
        self.write(self.test_path, "from price import quote\ndef test_price(): assert quote()==9\n")
        self.commit()
        engine = Engine(self.root / "state")
        worktrees = git(self.repo, "worktree", "list", "--porcelain")
        with (
            patch("self_improve.pytest_checks._receipt", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            engine.initialize(self.repo, None, "HEAD")
        self.assertFalse(engine.directory.exists())
        self.assertEqual(worktrees, git(self.repo, "worktree", "list", "--porcelain"))
        engine.initialize(self.repo, None, "HEAD")
        self.assertEqual(engine.status()["pytest_baseline"][self.test_path]["outcome"], "pass")

    def test_project_selection_and_required_plugins_cannot_silently_change_a_frozen_file(self):
        cases = {
            "deselect": ("[pytest]\naddopts = -k price\n", "unknown"),
            "plugin": ("[pytest]\naddopts = -p missing_trial_plugin\n", "unknown"),
            "required_plugins": ("[pytest]\nrequired_plugins = missing_trial_plugin\n", "unknown"),
            "path": ("[pytest]\ntestpaths = elsewhere\n", "unknown"),
            "naming": ("[pytest]\npython_files = check_*.py\n", "unknown"),
            "normal": ("[pytest]\naddopts = -q -ra --tb=short\ntestpaths = tests\n", "pass"),
        }
        for label, (config, outcome) in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                (root / "tests").mkdir()
                (root / "pytest.ini").write_text(config)
                (root / self.test_path).write_text("def test_price(): assert 3 == 3\n")
                self.assertEqual(_receipt(root, self.test_path, 10)["status"], outcome)

    def test_fixture_or_import_only_calls_cannot_back_a_structural_edit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "prices.py").write_text("def quote(): return 2\n")
            (root / "conftest.py").write_text(
                "import pytest\nfrom prices import quote\n"
                "@pytest.fixture\ndef units(): return quote()\n"
            )
            (root / "test_price.py").write_text(
                "from prices import quote\nbase = quote()\n"
                "def test_price(units): assert base == units\n"
            )
            proof = _receipt(root, "test_price.py", 10, ("prices.py", "quote"))
            self.assertEqual((proof["status"], proof["calls"], proof["lines"]), ("pass", 0, []))

    def test_assertions_from_pytest_raises_and_fail_are_actionable(self):
        for body in ("with pytest.raises(ValueError): int(1)", "pytest.fail('price mismatch')"):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                (root / "test_price.py").write_text(
                    "import pytest\ndef test_price():\n    " + body + "\n"
                )
                report = _receipt(root, "test_price.py", 10)
                self.assertEqual(report["status"], "fail", report)
                self.assertIn("test_price.py::test_price", report["message"])
