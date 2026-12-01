import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.inspection import default_state
from self_improve.project import git

SOURCE = Path(__file__).resolve().parents[1]
UV_COMMAND = ("uv", "tool", "run", "--offline", "beaverloop")


class FirstVisitTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "app.py").write_text("raise RuntimeError('project code ran')\n")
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
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}))

    def test_inspect_reads_the_commit_from_a_subdirectory_without_running_or_initializing(self):
        (self.repo / "app.py").write_text("def dirty(:")
        (self.repo / "child").mkdir()
        before = git(self.repo, "worktree", "list", "--porcelain")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(self.repo / "child"), "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["entrypoints"], ["app.py"])
        self.assertEqual(report["python"]["modules_analyzed"], 1)
        self.assertEqual(report["python"]["unparsed"], [])
        self.assertTrue(report["discovery_note"])
        self.assertEqual(default_state(self.repo), default_state(self.repo / "child"))
        self.assertFalse(default_state(self.repo).exists())
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    def test_quickstart_and_skill_use_the_selected_installation(self):
        guides = {
            filename: (SOURCE / filename).read_text(encoding="utf-8")
            for filename in ("README.md", "README.zh-CN.md")
        }
        assets = []
        for filename, guide in guides.items():
            with self.subTest(filename=filename):
                matches = re.findall(
                    r"^uvx --isolated --from (\S+) beaverloop inspect [.]$", guide, re.MULTILINE
                )
                self.assertEqual(
                    len(matches), 1, "Include one isolated inspection in each quickstart."
                )
                assets.extend(matches)
        self.assertEqual(len(assets), 2)
        asset, other_asset = assets
        self.assertEqual(asset, other_asset, "Both quickstarts must use the same release.")
        self.assertRegex(
            asset,
            r"^https://github[.]com/yuyongyan29-dev/beaverloop/releases/download/"
            r"v(?P<version>[0-9]+[.][0-9]+[.][0-9]+)/beaverloop-(?P=version)-py3-none-any[.]whl$",
        )
        command = " ".join(UV_COMMAND)
        for filename, quickstart in guides.items():
            with self.subTest(filename=filename):
                self.assertIn(
                    f"uv tool install {asset}\n{command} start\n{command} status --summary",
                    quickstart,
                    "Run the uv-installed version in both launch commands.",
                )
        skill = (SOURCE / "skills/beaverloop/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"`{command} inspect . --json`", skill)
        for guide in (*guides.values(), skill):
            self.assertIn(
                "`uv tool list --show-paths`",
                guide,
                "Show how to pass the installed executable to a session using another uv directory.",
            )

    @unittest.skipUnless(os.environ.get("BEAVERLOOP_UV_SMOKE") == "1", "opt-in uv installation")
    def test_uv_quickstart_runs_the_installed_tool_with_missing_or_shadowed_command(self):
        root = self.repo.parent
        dist = root / "dist"
        subprocess.run(
            [sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(dist)],
            cwd=SOURCE,
            check=True,
            timeout=60,
        )
        (wheel,) = dist.glob("*.whl")
        version = tomllib.loads((SOURCE / "pyproject.toml").read_text())["project"]["version"]
        uv = shutil.which("uv")
        self.assertIsNotNone(uv, "Install uv before running the wheel quickstart test.")
        git_bin = Path(shutil.which("git")).parent
        system_path = os.pathsep.join((str(git_bin), os.defpath))
        env = dict(
            os.environ,
            UV_TOOL_DIR=str(root / "tools"),
            UV_TOOL_BIN_DIR=str(root / "tools-bin"),
            UV_CACHE_DIR=str(root / "cache"),
            UV_PYTHON=sys.executable,
            PATH=system_path,
        )
        subprocess.run(
            [uv, "tool", "install", str(wheel)], cwd=self.repo, env=env, check=True, timeout=90
        )
        shadow = root / "older-bin"
        shadow.mkdir()
        stale = shadow / ("beaverloop.cmd" if os.name == "nt" else "beaverloop")
        stale.write_text("@echo stale\n" if os.name == "nt" else "#!/bin/sh\necho stale\n")
        stale.chmod(0o755)
        revision = git(self.repo, "rev-parse", "HEAD").strip()

        def run(*args):
            return subprocess.check_output(
                args, cwd=self.repo, env=env, text=True, timeout=45
            ).strip()

        launcher = (uv, *UV_COMMAND[1:])
        for path, resolved in [
            (system_path, None),
            (os.pathsep.join((str(shadow), system_path)), stale),
        ]:
            with self.subTest(resolved=resolved):
                env["PATH"] = path
                found = shutil.which("beaverloop", path=path)
                self.assertEqual(Path(found) if found else None, resolved)
                self.assertEqual(run(*launcher, "--version"), f"beaverloop {version}")
                self.assertIn(revision[:12], run(*launcher, "inspect", str(self.repo)))
                report = json.loads(run(*launcher, "inspect", ".", "--json"))
                self.assertEqual(report["revision"], revision)

        isolated = (uv, "tool", "run", "--offline", "--isolated", "--from", str(wheel), "beaverloop")
        self.assertEqual(run(*isolated, "--version"), f"beaverloop {version}")
        self.assertEqual(json.loads(run(*isolated, "inspect", ".", "--json"))["revision"], revision)

        executable = shutil.which("beaverloop", path=env["UV_TOOL_BIN_DIR"])
        self.assertIsNotNone(executable)
        listing = run(uv, "tool", "list", "--show-paths")
        self.assertIn(os.path.normcase(f"({executable})"), os.path.normcase(listing))
        env.update(UV_TOOL_DIR=str(root / "other-tools"), UV_TOOL_BIN_DIR=str(root / "other-bin"))
        self.assertNotIn("beaverloop", run(uv, "tool", "list"))
        self.assertEqual(run(executable, "--version"), f"beaverloop {version}")
        report = json.loads(run(executable, "inspect", ".", "--json"))
        self.assertEqual(report["revision"], revision)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertFalse(default_state(self.repo).exists())
