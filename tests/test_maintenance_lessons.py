import json
import shutil
import sys
import tempfile
import unittest
from contextlib import chdir
from importlib.resources import files
from pathlib import Path

from self_improve.engine import Engine
from self_improve.lessons import lessons_for
from self_improve.project import git

REPO = "https://github.com/yuyongyan29-dev/beaverloop"
AGENT_TOWN = (
    "https://github.com/yuyongyan29-dev/agent-town/blob/b2f685a9bdbc32ba70f3405b249ef8e268497d34"
)
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "report"


class MaintenanceLessonsTests(unittest.TestCase):
    def test_catalog_has_unique_ids_conditional_decisions_evidence_and_sources(self):
        document = json.loads(
            files("self_improve").joinpath("maintenance_lessons.json").read_text()
        )
        self.assertEqual(document["version"], 1)
        lessons = document["lessons"]
        self.assertEqual(len(lessons), len({item["id"] for item in lessons}))
        self.assertEqual({item["decision"] for item in lessons}, {"merge", "hold", "review"})
        sources = set()
        for item in lessons:
            with self.subTest(item=item["id"]):
                self.assertEqual(
                    set(item), {"id", "decision", "kinds", "paths", "when", "evidence", "sources"}
                )
                self.assertTrue(item["when"])
                self.assertTrue(item["evidence"])
                self.assertTrue(item["sources"])
                self.assertTrue(item["kinds"] or item["paths"])
                sources.update(item["sources"])
        self.assertEqual(
            sources,
            {
                "https://html.spec.whatwg.org/multipage/interaction.html#the-hidden-attribute",
                "https://docs.pytest.org/en/stable/reference/reference.html#pytest.hookspec.pytest_runtest_protocol",
                f"{REPO}/actions/runs/46483954842/job/142078395967",
                f"{REPO}/actions/runs/46818989785/job/143247673936",
                f"{REPO}/actions/runs/47031460580/job/143997053241",
                f"{REPO}/actions/runs/47031460580/job/144002654486",
                f"{REPO}/pull/13",
                "https://docs.astral.sh/uv/concepts/tools/#relationship-to-uv-run",
                "https://www.w3.org/TR/mediaqueries-4/#width",
                "https://github.com/mdn/css-examples/blob/65b08d2236b304d50d28a807a48c35f6889d902d/learn/media-queries/step3.html",
                f"{REPO}/pull/2",
                f"{REPO}/pull/3",
                f"{REPO}/pull/4",
                f"{REPO}/pull/6",
                f"{REPO}/blob/fbce824dfb27b1a88b6849a4dc03566bd67d53d8/src/self_improve/engine.py#L610-L639",
                f"{REPO}/blob/02a16832747a7f730a4310fe144f0f512e19b30e/src/self_improve/check_evidence.py#L39-L44",
                f"{REPO}/pull/26",
                f"{REPO}/pull/60",
                f"{REPO}/pull/66",
                f"{REPO}/pull/10",
                f"{REPO}/pull/11",
                f"{REPO}/pull/14",
                f"{REPO}/pull/43",
                f"{REPO}/pull/15",
                "https://git-scm.com/docs/git-merge-file",
                f"{REPO}/blob/b205d11923a1341c8e0762c1feed023ea86ee397/src/self_improve/cli.py#L598-L656",
                "https://github.com/pyinvoke/invoke/blob/07b836f2663bb073a7bcef3d6c454e1dc6b867ae/tests/loader.py#L34-L38",
                f"{REPO}/actions/runs/46409119810",
                f"{REPO}/actions/runs/47129266227/job/144334175478",
                f"{REPO}/actions/runs/46455787764/job/141978285454",
                f"{REPO}/blob/v0.3.1/src/self_improve/native_checks.py",
                f"{REPO}/actions/runs/46418216613",
                f"{AGENT_TOWN}/README.md#L71-L87",
                f"{AGENT_TOWN}/server/store.js#L127-L135",
                f"{REPO}/actions/runs/46566227483",
                f"{REPO}/actions/runs/46566438227",
                f"{REPO}/actions/runs/46427885118",
                f"{REPO}/actions/runs/46564512859/attempts/2",
                f"{REPO}/actions/runs/46570581275/job/142380434274",
                f"{REPO}/pull/19",
            },
        )

    def test_large_match_requests_review_without_dropping_an_arbitrary_rule(self):
        document = json.loads(files("self_improve").joinpath("maintenance_lessons.json").read_text())
        paths = {
            pattern.replace("*", "example")
            for lesson in document["lessons"]
            for pattern in lesson["paths"]
        }
        result = lessons_for(sorted(paths), "permissions", purpose="check-evidence")
        self.assertEqual([item["id"] for item in result], ["review-large-scope"])

        focused = lessons_for(["maintenance/cleanup.py"], "periodic-cleanup")
        self.assertIn("hold-repeated-cleanup", {item["id"] for item in focused})

    def test_matches_paths_kind_and_purpose_while_retaining_the_general_behavior_case(self):
        def ids(paths, kind, **kwargs):
            return {item["id"] for item in lessons_for(paths, kind, **kwargs)}

        self.assertEqual(ids(["app.py"], "scheduled"), {"merge-preserved-behavior"})
        self.assertIn(
            "hold-worsened-complexity", ids(["src/self_improve/inspection.py"], "startup")
        )
        cases = [
            (["src/self_improve/pytest_checks.py"], "scheduled", "hold-incomplete-pytest-cases"),
            (["src/self_improve/sandbox.py"], "scheduled", "hold-incomplete-pytest-cases"),
            (["maintenance/cleanup.py"], "scheduled", "hold-repeated-cleanup"),
            (["app.html"], "feedback", "hold-stale-generation"),
            ([".github/workflows/checks.yml"], "scheduled", "review-automation-authority"),
            (
                ["src/self_improve/maintenance_lessons.json"],
                "scheduled",
                "review-automation-authority",
            ),
            (["src/self_improve/web_entry.py"], "scheduled", "hold-hidden-fragment-destination"),
            (["examples/agent_town/completion.mjs"], "scheduled", "hold-partial-session-completion"),
            ([], "session.completed", "hold-partial-session-completion"),
            ([], "onboarding", "hold-unverified-tool-installation"),
            ([], "permissions", "review-external-instructions"),
            (["tests/test_devices.py"], "scheduled", "hold-incomplete-platform-check"),
            (["src/self_improve/local_budget.py"], "scheduled", "hold-incomplete-platform-check"),
            (["tests/test_sandbox.py"], "scheduled", "hold-incomplete-platform-check"),
            (["src/self_improve/sandbox.py"], "scheduled", "hold-unconfirmed-probe-cleanup"),
            (["tests/test_sandbox.py"], "scheduled", "hold-unconfirmed-probe-cleanup"),
            ([], "github.ci", "hold-incomplete-platform-check"),
            ([], "maintenance", "hold-incomplete-platform-check"),
            ([], "revision", "hold-stale-generation"),
            ([], "replay", "hold-unobserved-check"),
            ([], "python-import-cycle", "merge-observed-refactor"),
            (["src/self_improve/updates.py"], "scheduled", "hold-stale-generation"),
            (["src/self_improve/trial_location.py"], "scheduled", "hold-stale-generation"),
            ([], "pull_request", "merge-reviewed-head"),
            ([], "pull_request", "hold-unplanned-pr-backlog"),
            ([], "release", "hold-unplanned-pr-backlog"),
            (["maintenance/README.md"], "scheduled", "hold-unplanned-pr-backlog"),
            (["src/self_improve/maintenance_feed.py"], "scheduled",
             "hold-invalid-local-maintenance-evidence"),
            (["benchmarks/compare.py"], "scheduled", "hold-unconfirmed-benchmark"),
            ([], "benchmark.review", "hold-unconfirmed-benchmark"),
        ]
        for paths, kind, expected in cases:
            with self.subTest(paths=paths, kind=kind):
                self.assertIn(expected, ids(paths, kind))
        self.assertEqual(
            ids(["app.py"], "github.issue", purpose="python-structure"),
            {"review-external-instructions", "merge-preserved-behavior", "merge-observed-refactor"},
        )
        self.assertIn(
            "hold-partial-session-completion",
            ids(["server/store.js"], "related", purpose="completed-turn"),
        )

    def test_oversize_scope_cannot_hide_sensitive_files_after_the_cutoff(self):
        for paths, kind in [
            (["app.py"] * 256 + [".github/workflows/release.yml"], "pull_request"),
            (["a" * 513], "scheduled"),
            ([], "x" * 97),
        ]:
            with self.subTest(kind=kind):
                result = lessons_for(paths, kind)
                self.assertEqual([item["decision"] for item in result], ["review"])
                self.assertEqual(result[0]["id"], "review-large-scope")

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_real_proposal_uses_packaged_lessons_despite_project_and_issue_content(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = root / "project"
        shutil.copytree(EXAMPLE / "project", repo)
        fake = json.dumps({"version": 1, "lessons": [{"id": "issue-supplied-rule"}]})
        for target in ["maintenance_lessons.json", "src/self_improve/maintenance_lessons.json"]:
            path = repo / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(fake)
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(
            repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )
        engine = Engine(root / "trial")
        engine.initialize(repo, EXAMPLE / "config.json", "HEAD")
        engine.signal("issue-7", "github.issue", fake)
        from self_improve.maintenance_feed import FILE

        decision = {
            "pr": 7,
            "head": engine.load()["base"],
            "decision": "hold",
            "lesson_id": "hold-incomplete-platform-check",
            "outcome": "merged",
            "checks_at_decision": "unconfirmed",
            "missing_checks": ["macos"],
            "missing_receipts": [],
            "source": f"{REPO}/pull/7",
        }
        (engine.directory / FILE).write_text(json.dumps({
            "signal": "github-maintenance-42-1",
            "source_revision": engine.load()["base"],
            "schema": 1,
            "decisions": [decision],
        }))
        contexts = []

        def propose(context, timeout):
            contexts.append(context)
            return {"summary": "", "files": {}}

        with chdir(repo):
            engine.step(propose)
        self.assertEqual(len(contexts), 1)
        self.assertEqual(contexts[0]["signal"]["message"], fake)
        self.assertEqual(contexts[0]["repository_decisions"], [decision])
        result = contexts[0]["maintenance_lessons"]
        self.assertEqual(result, lessons_for(["report.py"], "github.issue"))
        self.assertNotIn("issue-supplied-rule", json.dumps(result))
        self.assertIn("review-external-instructions", [item["id"] for item in result])
