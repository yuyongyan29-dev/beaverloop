import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.delivery import export_reviewed, poll_github, publish_reviewed, queue_issue
from self_improve.engine import Engine
from self_improve.project import LoopError, git, read_json
from self_improve.sandbox import ProbeResult


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "source"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        for name in ("a", "b", "c"):
            (self.repo / name).write_text("broken")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Demo",
            "-c",
            "user.email=demo@example.invalid",
            "commit",
            "-qm",
            "base",
        )
        git(self.repo, "remote", "add", "origin", "git@github.com:upstream/demo.git")
        self.base = git(self.repo, "rev-parse", "HEAD").strip()
        config = self.root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "goal": "Recover output",
                    "allow": ["a", "b", "c"],
                    "checks": [
                        {"id": n, "argv": ["example-runner"], "stdout": "fixed", "edit_paths": [n]}
                        for n in ("a", "b", "c")
                    ],
                }
            )
        )
        self.engine = Engine(self.root / "trial")
        self.engine.initialize(self.repo, config, "HEAD")
        self.target = self.root / "export"
        self.probes = []

        def verify(snapshot, check, settings):
            self.assertFalse((snapshot / ".git").exists())
            self.probes.append(check["id"])
            return ProbeResult(0, (snapshot / check["id"]).read_text(), "")

        self.enterContext(patch.object(self.engine, "check", side_effect=verify))

    def add_round(self, name, status="reviewed", before="broken", after="fixed", guards=()):
        state = self.engine.load()
        state["rounds"].append(
            {
                "number": len(state["rounds"]) + 1,
                "check": name,
                "event": "startup",
                "summary": name,
                "before": "exit 1\nstdout: broken\nstderr: ",
                "status": status,
                "verified_checks": [name, *guards],
                "changes": [{"path": name, "before": before, "after": after}],
            }
        )
        self.engine.save(state)

    def test_read_only_poll_deduplicates_issues_and_ci_for_this_commit(self):
        issue = {"number": 2, "title": "export", "body": "retry twice"}
        failure = {
            "id": 8,
            "run_attempt": 2,
            "conclusion": "failure",
            "head_sha": self.base,
            "name": "checks",
        }
        answers = [
            [issue, {**issue, "number": 3, "pull_request": {}}],
            {"workflow_runs": [failure, {**failure, "head_sha": "unrelated", "id": 9}]},
        ]
        with patch("self_improve.delivery._api", side_effect=answers * 2) as api:
            with self.assertRaises(LoopError):
                poll_github(self.engine, "upstream/other")
            api.assert_not_called()
            for _ in range(2):
                poll_github(self.engine, "upstream/demo")
        self.assertFalse(any(len(call.args) != 1 for call in api.call_args_list))
        kinds = [event["kind"] for event in self.engine.events(self.engine.load())]
        self.assertEqual(kinds, ["github.issue", "github.ci", "startup"])

    def test_export_is_independent_and_reproducible_with_one_commit_per_review(self):
        self.add_round("a")
        self.add_round("b", "pending")
        self.add_round("c", guards=("a", "b"))
        result = export_reviewed(self.engine, self.target)
        self.assertEqual(git(result, "rev-list", "--count", f"{self.base}..HEAD").strip(), "2")
        self.assertEqual(git(result, "symbolic-ref", "--short", "HEAD").strip(), "beaverloop/trial")
        self.assertEqual(git(result, "remote"), "")
        self.assertEqual(git(result, "status", "--porcelain"), "")
        self.assertEqual((result / "b").read_text(), "broken")
        self.assertEqual(self.probes[-2:], ["a", "c"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").strip(), self.base)
        repeated = export_reviewed(self.engine, self.root / "repeat")
        self.assertEqual(git(result, "rev-parse", "HEAD"), git(repeated, "rev-parse", "HEAD"))
        with self.assertRaisesRegex(LoopError, "unused"):
            export_reviewed(self.engine, result)

    def test_export_from_a_depth_one_source(self):
        self.add_round("a")
        shallow = self.root / "depth-one"
        git(self.root, "clone", "-q", "--depth", "1", self.repo.as_uri(), str(shallow))
        self.assertEqual(git(shallow, "rev-parse", "--is-shallow-repository").strip(), "true")
        state = self.engine.load()
        state["repo"] = str(shallow)
        self.engine.save(state)
        exported = export_reviewed(self.engine, self.target)
        self.assertEqual(git(exported, "rev-parse", "HEAD^").strip(), self.base)
        self.assertEqual((exported / "a").read_text(), "fixed")

    def test_replay_rejects_omitted_dependency_and_failed_final_probe(self):
        self.add_round("a", "pending")
        self.add_round("a", before="fixed", after="better")
        with self.assertRaisesRegex(LoopError, "depends"):
            export_reviewed(self.engine, self.target)
        self.assertFalse(self.target.exists())
        state = self.engine.load()
        state["rounds"][1]["changes"][0]["before"] = "broken"
        self.engine.save(state)
        with self.assertRaisesRegex(LoopError, "verification failed"):
            export_reviewed(self.engine, self.target)
        self.assertFalse(self.target.exists())

    def test_export_keeps_a_preexisting_green_guard_missing_from_an_old_round(self):
        self.add_round("a")

        def verify(snapshot, check, settings):
            value = (snapshot / "a").read_text()
            if check["id"] == "c":
                return ProbeResult(0, "fixed" if value == "broken" else "regressed", "")
            return ProbeResult(0, value if check["id"] == "a" else "broken", "")

        with (
            patch.object(self.engine, "check", side_effect=verify),
            self.assertRaisesRegex(LoopError, "round 1: c"),
        ):
            export_reviewed(self.engine, self.target)
        self.assertFalse(self.target.exists())

    def test_no_reviewed_round_or_unapproved_path_has_no_effect(self):
        for status in ("pending", "rejected", "blocked"):
            self.add_round("a", status)
        with self.assertRaisesRegex(LoopError, "no reviewed"):
            export_reviewed(self.engine, self.target)
        self.add_round("a")
        state = self.engine.load()
        state["rounds"][-1]["changes"][0]["path"] = "secret"
        self.engine.save(state)
        with self.assertRaisesRegex(LoopError, "protected"):
            export_reviewed(self.engine, self.target)
        self.assertFalse(self.target.exists())

    def test_simulated_owned_fork_publication_is_exact_and_idempotent(self):
        self.add_round("a")
        name = "owner/demo"
        prefix = f"repos/{name}"
        branch = "beaverloop/trial"
        head = None
        pr = None
        persist_update = True
        changes = []

        def push(root, repo, sha):
            nonlocal head
            self.assertEqual(repo, name)
            self.assertEqual(git(root, "remote"), "")
            self.assertEqual(sha, git(root, "rev-parse", "HEAD").strip())
            head = sha
            changes.append("push")

        def update_evidence(payload, method):
            self.assertEqual(method, "PATCH")
            if persist_update:
                pr["body"] = payload["body"]
                changes.append("update evidence")

        def api(path, payload=None, *, method="POST"):
            nonlocal pr
            if path == "user":
                return {"login": "owner"}
            if path == prefix:
                return {
                    "fork": True,
                    "full_name": name,
                    "owner": {"login": "owner"},
                    "parent": {"full_name": "upstream/demo"},
                    "default_branch": "main",
                    "permissions": {"push": True},
                }
            if path == prefix + "/git/ref/heads/main":
                return {"object": {"sha": self.base}}
            if path == prefix + "/git/matching-refs/heads/" + branch:
                return [{"ref": "refs/heads/" + branch, "object": {"sha": head}}] if head else []
            if path.startswith(prefix + "/pulls?"):
                return [pr] if pr else []
            if path == prefix + "/pulls" and payload:
                self.assertEqual(payload["base"], "main")
                self.assertEqual(payload["head"], branch)
                self.assertIn("exit 1", payload["body"])
                self.assertIn("verified exit 0", payload["body"])
                changes.append("open")
                pr = {
                    "number": 2,
                    "state": "open",
                    "body": payload["body"],
                    "head": {"repo": {"full_name": name}, "ref": branch, "sha": head},
                    "base": {"repo": {"full_name": name}, "ref": "main", "sha": self.base},
                }
                return pr
            if path == prefix + "/pulls/2":
                pr["head"]["sha"] = head
                if payload:
                    update_evidence(payload, method)
                return pr
            self.fail((path, payload))

        with (
            patch("self_improve.delivery._api", side_effect=api),
            patch("self_improve.delivery._push", side_effect=push),
        ):
            first = publish_reviewed(self.engine, self.target, name)
            self.assertEqual(publish_reviewed(self.engine, self.target, name), first)
            self.assertEqual(first, "https://github.com/owner/demo/pull/2")
            self.assertEqual(changes, ["push", "open"])
            receipt = read_json(self.engine.directory / "publication.json")
            self.assertEqual(
                receipt,
                {
                    "repo": name,
                    "pr_number": 2,
                    "topic": branch,
                    "head_sha": head,
                    "base": "main",
                    "base_sha": self.base,
                },
            )
            pr["body"] += "\n\nHuman notes"
            self.add_round("c", guards=["a"])
            persist_update = False
            with self.assertRaisesRegex(LoopError, "Could not confirm the updated pull request evidence"):
                publish_reviewed(self.engine, self.root / "expanded", name)
            self.assertEqual(read_json(self.engine.directory / "publication.json"), receipt)
            self.assertNotIn("Round 2", pr["body"])
            persist_update = True
            publish_reviewed(self.engine, self.root / "expanded", name)
            self.assertEqual(changes, ["push", "open", "push", "update evidence"])
            self.assertIn("Human notes", pr["body"])
            self.assertIn("Round 2", pr["body"])
            head = "a" * 40
            with self.assertRaisesRegex(LoopError, "unrelated work"):
                publish_reviewed(self.engine, self.root / "expanded", name)
            self.assertEqual(changes, ["push", "open", "push", "update evidence"])

    def test_write_requires_correct_owner_fork_project_and_baseline(self):
        self.add_round("a")
        correct = {
            "fork": True,
            "full_name": "owner/demo",
            "owner": {"login": "owner"},
            "parent": {"full_name": "upstream/demo"},
            "default_branch": "main",
            "permissions": {"push": True},
        }
        for changes, sha in (
            ({"fork": False}, self.base),
            ({"owner": {"login": "other"}}, self.base),
            ({"parent": {"full_name": "somewhere/else"}}, self.base),
            ({}, "f" * 40),
        ):
            with self.subTest(changes=changes, sha=sha):
                responses = [{"login": "owner"}, {**correct, **changes}, {"object": {"sha": sha}}]
                with (
                    patch("self_improve.delivery._api", side_effect=responses),
                    patch("self_improve.delivery._push") as push,
                ):
                    with self.assertRaises(LoopError):
                        publish_reviewed(self.engine, self.target, "owner/demo")
                    push.assert_not_called()
                    self.assertFalse(self.target.exists())

    def test_issue_import_uses_only_get_and_deduplicates_evidence(self):
        evidence = {"number": 7, "title": "Bad output", "body": "Reproducible with empty input"}
        with patch("self_improve.delivery._api", return_value=evidence) as remote:
            self.assertTrue(queue_issue(self.engine, "upstream/demo", 7))
            self.assertFalse(queue_issue(self.engine, "upstream/demo", 7))
            self.assertEqual(
                {c.args for c in remote.call_args_list}, {("repos/upstream/demo/issues/7",)}
            )
            evidence["body"] = "Fails with long input too"
            self.assertTrue(queue_issue(self.engine, "upstream/demo", 7))
            evidence["pull_request"] = {}
            with self.assertRaisesRegex(LoopError, "pull request"):
                queue_issue(self.engine, "upstream/demo", 7)
