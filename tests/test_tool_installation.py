import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from contextlib import nullcontext
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unicodedata import category
from unittest.mock import patch
from urllib.parse import SplitResult, unquote, urlsplit

from markdown_it import MarkdownIt

from self_improve.inspection import default_state
from self_improve.project import git

SOURCE = Path(__file__).resolve().parents[1]
UV_COMMAND = ("uv", "tool", "run", "--offline", "beaverloop")
RELEASES = "https://github.com/yuyongyan29-dev/beaverloop/releases"
RUNNER_GUIDE = "skills/beaverloop/references/runner.md"
QUICKSTART_LAUNCHER = ("uv", "run", "--no-project", "--python", ">=3.11", "python", "-I", "-c")


MARKDOWN = MarkdownIt("gfm-like")


class GuideHtml(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []
        self.anchors: set[str] = set()
        self.href: str | None = None
        self.link_has_content = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if anchor := attributes.get("id"):
            self.anchors.add(anchor)
        if tag == "a":
            if name := attributes.get("name"):
                self.anchors.add(name)
            self.href = attributes.get("href")
            self.link_has_content = False
        elif tag == "img":
            self.link_has_content = True

    def handle_data(self, data):
        if self.href and data.strip():
            self.link_has_content = True

    def handle_endtag(self, tag):
        if tag != "a":
            return
        if self.href and self.link_has_content:
            self.links.append(self.href)
        self.href = None


def guide_html(text: str) -> GuideHtml:
    parser = GuideHtml()
    parser.feed(MARKDOWN.render(text))
    parser.close()
    return parser


def guide_links(text: str) -> list[str]:
    return guide_html(text).links


def normalized_heading(heading: str) -> str:
    return "".join(char for char in heading.strip().lower().replace(" ", "-")
                   if category(char)[0] in "LMN" or char in "-_")


def numbered_anchors(headings: list[str]) -> set[str]:
    used: set[str] = set()
    for heading in headings:
        slug = normalized_heading(heading)
        anchor = slug
        suffix = 0
        while anchor in used:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        used.add(anchor)
    return used


def guide_anchors(text: str) -> set[str]:
    tokens = MARKDOWN.parse(text)
    headings = [
        "".join(child.content for child in (tokens[index + 1].children or ())
                if child.type in ("text", "code_inline", "image"))
        for index, token in enumerate(tokens) if token.type == "heading_open"
    ]
    return numbered_anchors(headings) | guide_html(text).anchors


def local_guide_target(guide: Path, url: SplitResult) -> Path | None:
    path = unquote(url.path)
    if url.scheme or url.netloc:
        canonical = "/yuyongyan29-dev/beaverloop/blob/main/"
        if url.scheme == "https" and url.netloc == "github.com" and path.startswith(canonical):
            return (SOURCE / path.removeprefix(canonical)).resolve()
        return None
    if not path:
        return guide
    if path.startswith("/"):
        return (SOURCE / path.lstrip("/")).resolve()
    return (guide.parent / path).resolve()


def guide_targets(guide: Path, text: str) -> list[Path | None]:
    return [local_guide_target(guide, urlsplit(link)) for link in guide_links(text)]


def guide_paths(root: Path):
    if (root / ".git").exists():
        names = git(root, "ls-files", "-z", "--", "*.md").split("\0")
        yield from (root / name for name in names if name)
    else:
        yield from root.rglob("*.md")


class ReleaseInstallationTests(unittest.TestCase):
    def test_guide_discovery_includes_new_directories(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        guide = root / "new-directory" / "guide.zh-CN.md"
        guide.parent.mkdir()
        guide.write_text("# 说明\n", encoding="utf-8")
        self.assertEqual(list(guide_paths(root)), [guide])
        git(root, "init", "-q")
        git(root, "add", "--", str(guide.relative_to(root)))
        self.assertEqual(list(guide_paths(root)), [guide])

    def test_guide_links_exclude_comments_code_and_images(self):
        content = (
            "<!--\n[hidden translation](guide.zh-CN.md)\n-->\n"
            "`[literal translation](guide.zh-CN.md)`\n"
            "``[literal](another.md)\ncontinued``\n"
            "![translation image](guide.zh-CN.md)\n\n"
            "~~~md\n[link example](guide.zh-CN.md)\n~~~\n\n"
            "[`visible`](other.md)\n\n[also visible][reference]\n\n"
            "[reference]: example.md\n\n"
            "[](guide.zh-CN.md)\n\n"
            "[![Chinese](badge.svg)](readable.zh-CN.md)\n"
        )
        self.assertEqual(guide_links(content), ["other.md", "example.md", "readable.zh-CN.md"])

    def test_guide_navigation_checks_the_resolved_counterpart(self):
        guide = SOURCE / "README.md"
        expected = SOURCE / "README.zh-CN.md"
        self.assertIn(expected, guide_targets(guide, "[中文](./README.zh-CN.md)"))
        self.assertNotIn(expected, guide_targets(guide, "[中文](examples/README.zh-CN.md)"))
        nested = SOURCE / "examples" / "README.md"
        self.assertIn(expected, guide_targets(nested, "[中文](/README.zh-CN.md)"))
        url = "https://github.com/yuyongyan29-dev/beaverloop/blob/main/README.zh-CN.md"
        self.assertIn(expected, guide_targets(nested, f"[中文]({url})"))
        self.assertIn(expected, guide_targets(nested, f"Read the Chinese guide at {url}."))
        self.assertNotIn(expected, guide_targets(nested, f"`{url}`\n\n<!-- {url} -->"))
        unrelated = url.replace("/beaverloop/", "/other/")
        self.assertNotIn(expected, guide_targets(nested, f"[中文]({unrelated})"))

    def test_guide_anchors_include_duplicate_headings_and_explicit_anchors(self):
        text = (
            '## *Examples*\n\n## Examples\n\n## API कक्षा\n\n'
            '<a name="named"></a>\n<a id="identified"></a>\n'
        )
        self.assertEqual(guide_anchors(text), {"examples", "examples-1", "api-कक्षा", "named", "identified"})

    def test_translated_guides_link_to_their_english_counterparts(self):
        for translated in (guide for guide in guide_paths(SOURCE) if guide.name.endswith(".zh-CN.md")):
            original = translated.with_name(translated.name.replace(".zh-CN.md", ".md"))
            with self.subTest(translation=translated.relative_to(SOURCE)):
                self.assertTrue(original.is_file(), "Missing English entry point")
                self.assertIn(original, guide_targets(translated, translated.read_text(encoding="utf-8")))
                self.assertIn(translated, guide_targets(original, original.read_text(encoding="utf-8")))

    def assert_guide_link(self, guide, link):
        url = urlsplit(link)
        target = local_guide_target(guide, url)
        if target is None:
            return
        self.assertTrue(target.is_relative_to(SOURCE) and target.exists(), "Missing target")
        if url.fragment and target.suffix == ".md":
            anchors = guide_anchors(target.read_text(encoding="utf-8"))
            self.assertIn(unquote(url.fragment), anchors, "Missing heading")

    def test_agent_and_public_entry_points_link_to_packaged_guidance(self):
        for guide in guide_paths(SOURCE):
            for link in guide_links(guide.read_text(encoding="utf-8")):
                with self.subTest(guide=guide.relative_to(SOURCE), link=link):
                    self.assert_guide_link(guide, link)

    def test_codex_default_prompt_uses_the_agent_loop(self):
        manifest = SOURCE / ".codex-plugin/plugin.json"
        plugin = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(
            plugin["interface"]["defaultPrompt"],
            ["Use BeaverLoop to find and verify a small improvement in this project."],
        )

    def _quickstart(self):
        guide = (SOURCE / RUNNER_GUIDE).read_text(encoding="utf-8")
        (block,) = re.findall(r'(?s)```sh\n(uv run --no-project --python .*?)\n```', guide)
        command = shlex.split(block)
        prefix_length = len(QUICKSTART_LAUNCHER)
        self.assertEqual(tuple(command[:prefix_length]), QUICKSTART_LAUNCHER)
        self.assertEqual(command[prefix_length + 1:], ["inspect", ".", "--json"])
        return command

    def test_default_skill_links_to_the_optional_runner(self):
        package = tomllib.loads((SOURCE / "pyproject.toml").read_text(encoding="utf-8"))
        plugin = json.loads((SOURCE / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], package["project"]["version"])
        guide = (SOURCE / RUNNER_GUIDE).read_text(encoding="utf-8")
        self.assertIn("`uv tool list --show-paths`", guide)
        self.assertIn("`install`", guide)
        self.assertNotRegex(guide, r"(?m)^uv.* /?https://github[.]com/\S+/releases/download/")
        for name in ("README.md", "README.zh-CN.md"):
            with self.subTest(guide=name):
                page = (SOURCE / name).read_text(encoding="utf-8")
                self.assertIn("](skills/beaverloop/SKILL.md)", page)
                self.assertIn(f"]({RUNNER_GUIDE}#select-a-runner)", page)
                self.assertNotIn(" ".join(QUICKSTART_LAUNCHER), page)
        for name in ("README.md", "README.zh-CN.md"):
            demo = SOURCE / "examples/agent_town" / name
            with self.subTest(guide=str(demo.relative_to(SOURCE))):
                self.assertIn(f"](../../{RUNNER_GUIDE}#select-a-runner)", demo.read_text(encoding="utf-8"))
        skill = (SOURCE / "skills/beaverloop/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("](references/runner.md)", skill)
        self.assertNotIn(" ".join(QUICKSTART_LAUNCHER), skill)
        self.assertNotIn(" ".join(UV_COMMAND) + " start", skill)

    def _run_quickstart(self, latest, args, wheel_response=None):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = root / "quickstart.py"
        script.write_text(self._quickstart()[len(QUICKSTART_LAUNCHER)], encoding="utf-8")
        responses = [nullcontext(SimpleNamespace(geturl=lambda: latest))]
        if wheel_response is not None:
            responses.append(wheel_response)
        with (
            patch("urllib.request.urlopen", side_effect=responses) as urlopen,
            patch("subprocess.call", return_value=7) as run,
            patch.object(sys, "argv", ["-", *args]),
            self.assertRaises(SystemExit) as exit_code,
        ):
            runpy.run_path(str(script), run_name="__main__")
        self.assertEqual(urlopen.call_args_list[0].args, (f"{RELEASES}/latest",))
        self.assertTrue(all(call.kwargs == {"timeout": 15} for call in urlopen.call_args_list))
        return exit_code.exception.code, run.call_args, urlopen.call_args_list[1:]

    def test_quickstart_checks_the_exact_wheel_for_the_public_release(self):
        for version in ("0.3.4", "0.3.5"):
            wheel = f"{RELEASES}/download/v{version}/beaverloop-{version}-py3-none-any.whl"
            for args, expected in [
                (["inspect", ".", "--json"],
                 ["uv", "tool", "run", "--isolated", "--from", wheel, "beaverloop",
                  "inspect", ".", "--json"]),
                (["install", "--upgrade"], ["uv", "tool", "install", wheel, "--upgrade"]),
            ]:
                with self.subTest(version=version, args=args):
                    code, run, requests = self._run_quickstart(
                        f"{RELEASES}/tag/v{version}", args, nullcontext()
                    )
                    self.assertEqual(code, 7)
                    self.assertEqual(run.args, (expected,))
                    (request,) = requests
                    self.assertEqual(request.args[0].get_method(), "HEAD")
                    self.assertEqual(request.args[0].full_url, wheel)

    def test_quickstart_reports_an_unavailable_wheel_without_starting_uv(self):
        code, run, requests = self._run_quickstart(
            f"{RELEASES}/tag/v0.3.5", ["install"], OSError("404 Not Found")
        )
        self.assertIn("Cannot verify the installable wheel for v0.3.5: 404", code)
        self.assertIsNone(run)
        self.assertEqual(len(requests), 1)

    def test_quickstart_rejects_redirects_outside_the_public_stable_release(self):
        for latest in [
            f"{RELEASES}/latest",
            f"{RELEASES}/tag/v0.3.5-rc.1",
            f"{RELEASES}/tag/v0.3.5?download=other",
            f"{RELEASES.replace('github.com', 'example.com')}/tag/v0.3.5",
            f"{RELEASES.replace('/beaverloop/', '/other/')}/tag/v0.3.5",
        ]:
            with self.subTest(latest=latest):
                code, run, requests = self._run_quickstart(latest, ["install"])
                self.assertIn("Cannot identify a public BeaverLoop release", code)
                self.assertIsNone(run)
                self.assertEqual(requests, [])

    @unittest.skipUnless(os.environ.get("BEAVERLOOP_UV_SMOKE") == "1", "opt-in uv installation")
    def test_runner_launcher_ignores_the_projects_unavailable_python_pin(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        pin = root / ".python-version"
        pin.write_text("3.1\n", encoding="utf-8")
        uv = shutil.which("uv")
        self.assertIsNotNone(uv, "Install uv before running the quickstart test.")
        launch = self._quickstart()[:len(QUICKSTART_LAUNCHER)]
        launch[0] = uv
        env = dict(os.environ)
        env.pop("UV_PYTHON", None)
        env.pop("VIRTUAL_ENV", None)
        env.update(
            PATH=os.pathsep.join((str(Path(sys.executable).parent), os.defpath)),
            UV_PYTHON_DOWNLOADS="never",
            UV_CACHE_DIR=str(root / "cache"),
        )
        version = subprocess.check_output(
            [*launch, "import sys; print(*sys.version_info[:2])"],
            cwd=root, env=env, text=True, timeout=45,
        )
        self.assertGreaterEqual(tuple(map(int, version.split())), (3, 11))
        self.assertEqual(pin.read_text(encoding="utf-8"), "3.1\n")

    @unittest.skipUnless(os.environ.get("BEAVERLOOP_UV_SMOKE") == "1", "opt-in package build")
    def test_source_distribution_supports_contribution_and_offline_replay(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        subprocess.run(
            [sys.executable, "-m", "hatchling", "build", "-t", "sdist", "-d", str(root)],
            cwd=SOURCE,
            check=True,
            timeout=60,
        )
        (archive,) = root.glob("beaverloop-*.tar.gz")
        extracted = root / archive.name.removesuffix(".tar.gz")
        with tarfile.open(archive) as source:
            for member in source:
                destination = (root / member.name).resolve()
                self.assertTrue(destination.is_relative_to(extracted), member.name)
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                self.assertTrue(member.isfile(), member.name)
                contents = source.extractfile(member)
                self.assertIsNotNone(contents, member.name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with contents, destination.open("wb") as output:
                    shutil.copyfileobj(contents, output)
        self.assertFalse((extracted / ".git").exists())
        for page, targets in {
            "README.md": ("CONTRIBUTING.md", "PRD.md"),
            "README.zh-CN.md": ("CONTRIBUTING.zh-CN.md", "PRD.zh-CN.md"),
            "CONTRIBUTING.md": ("CONTRIBUTING.zh-CN.md", "maintenance/README.md"),
            "CONTRIBUTING.zh-CN.md": ("CONTRIBUTING.md", "maintenance/README.md"),
            "PRD.md": ("PRD.zh-CN.md",),
            "PRD.zh-CN.md": ("PRD.md",),
        }.items():
            with self.subTest(page=page):
                document = (extracted / page).read_text(encoding="utf-8")
                for target in targets:
                    self.assertIn(f"]({target})", document)
                    self.assertTrue((extracted / target).is_file(), f"Missing archive link: {target}")
        for path in (
            "maintenance/README.md",
            "maintenance/submit.py",
            "skills/beaverloop/SKILL.md",
            RUNNER_GUIDE,
            ".github/workflows/checks.yml",
            ".github/workflows/maintenance.yml",
            ".github/workflows/contribution-review.yml",
        ):
            with self.subTest(path=path):
                self.assertTrue((extracted / path).is_file(), f"Missing from source archive: {path}")
        output = subprocess.check_output(
            [sys.executable, "-I", "examples/report/replay.py"],
            cwd=extracted,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertIn("Baseline | retry: expected one report file, found 2", output)
        self.assertIn("Round 1 | retry: expected one report file, found 2", output)
        self.assertIn("Round 2 | normal: OK", output)
        self.assertIn("Round 2 | retry: OK", output)
        subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_cleanup_workflow.py"],
            cwd=extracted,
            check=True,
            timeout=60,
        )
        subprocess.run(
            [
                sys.executable, "-m", "unittest", "discover", "-s", "tests",
                "-p", "test_maintenance_audit.py", "-k", "test_agent_instruction_entry_points",
            ],
            cwd=extracted,
            check=True,
            timeout=60,
        )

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
