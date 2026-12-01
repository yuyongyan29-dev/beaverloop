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

from self_improve.inspection import default_state
from self_improve.project import git

SOURCE = Path(__file__).resolve().parents[1]
UV_COMMAND = ("uv", "tool", "run", "--offline", "beaverloop")


class ReleaseInstallationTests(unittest.TestCase):
    def test_homepage_install_commands_match_the_package_and_plugin(self):
        root = Path(__file__).resolve().parents[1]
        package = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        version = package["project"]["version"]
        plugin = json.loads((root / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], version, "Set the plugin and package to the same version.")
        asset = (
            "https://github.com/yuyongyan29-dev/beaverloop/releases/download/"
            f"v{version}/beaverloop-{version}-py3-none-any.whl"
        )
        for name in ("README.md", "README.zh-CN.md"):
            with self.subTest(guide=name):
                guide = (root / name).read_text(encoding="utf-8")
                assets = re.findall(
                    r"(?m)^uv.* (https://github[.]com/\S+/releases/download/\S+[.]whl)", guide
                )
                self.assertEqual(assets, [asset, asset], f"Update both installation examples in {name}.")
                self.assertIn(f"uvx --isolated --from {asset} beaverloop inspect . --json", guide)
                command = " ".join(UV_COMMAND)
                self.assertIn(
                    f"uv tool install {asset}\n{command} start\n{command} status --summary",
                    guide,
                )
                self.assertIn("`uv tool list --show-paths`", guide)

        skill = (root / "skills/beaverloop/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"`{' '.join(UV_COMMAND)} inspect . --json`", skill)
        self.assertIn("`uv tool list --show-paths`", skill)

    @unittest.skipUnless(os.environ.get("BEAVERLOOP_UV_SMOKE") == "1", "opt-in uv installation")
    def test_uv_quickstart_runs_the_installed_tool_with_missing_or_shadowed_command(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = root / "project"
        repo.mkdir()
        git(repo, "init", "-q")
        git(
            repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "fixture",
        )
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
            [uv, "tool", "install", str(wheel)], cwd=repo, env=env, check=True, timeout=90
        )
        shadow = root / "older-bin"
        shadow.mkdir()
        stale = shadow / ("beaverloop.cmd" if os.name == "nt" else "beaverloop")
        stale.write_text("@echo stale\n" if os.name == "nt" else "#!/bin/sh\necho stale\n")
        stale.chmod(0o755)
        revision = git(repo, "rev-parse", "HEAD").strip()

        def run(*args):
            return subprocess.check_output(
                args, cwd=repo, env=env, text=True, timeout=45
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
                self.assertIn(revision[:12], run(*launcher, "inspect", str(repo)))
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
        self.assertEqual(git(repo, "status", "--porcelain"), "")
        self.assertFalse(default_state(repo).exists())
