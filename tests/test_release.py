import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.project import LoopError
from self_improve.release import release_reviewed

BASE, HEAD, MERGE, OTHER = (n * 40 for n in "abcd")
REPO = "someone/fork"
TAG = "v1.0"
ROOT = "repos/" + REPO


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.engine = SimpleNamespace(
            directory=self.dir,
            controller=nullcontext,
            load=lambda: {"repo": str(self.dir), "base": BASE},
        )
        self.receipt = {
            "repo": REPO,
            "pr_number": 3,
            "base": "main",
            "topic": "beaverloop/trial",
            "base_sha": BASE,
            "head_sha": HEAD,
        }
        self.save()
        self.pr = {
            "number": 3,
            "state": "open",
            "draft": False,
            "mergeable": True,
            "mergeable_state": "clean",
            "merged": False,
            "merge_commit_sha": None,
            "head": {"ref": "beaverloop/trial", "sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
        }
        self.base = BASE
        self.parents = [BASE, HEAD]
        self.topic_parent = BASE
        self.tag = None
        self.release = None
        self.rules = {
            "required_status_checks": {"strict": True, "contexts": ["tests"]},
            "enforce_admins": {"enabled": True},
            "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False},
        }
        self.actual_ci = True
        self.checks = [{"status": "completed", "conclusion": "success", "head_sha": HEAD}]
        self.writes = []
        self.done_but_lost = None
        for target, kw in [
            ("_api", {"side_effect": self.api}),
            ("_owned_fork", {"return_value": "main"}),
            ("_export", {"return_value": self.dir}),
            ("git", {"return_value": HEAD}),
        ]:
            patcher = patch("self_improve.release." + target, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self):
        (self.dir / "publication.json").write_text(json.dumps(self.receipt))

    def api(self, path, payload=None, *, method="POST"):
        endpoint = path.removeprefix(ROOT + "/")
        if payload is not None:
            self.writes.append((endpoint, method, payload))
            if endpoint == "pulls/3/merge":
                self.pr.update(merged=True, state="closed", merge_commit_sha=MERGE)
                self.base = MERGE
            elif endpoint == "git/refs":
                self.tag = payload["sha"]
            elif endpoint == "releases":
                self.release = {"tag_name": TAG, "draft": False, "prerelease": False}
            else:
                self.fail(f"unexpected remote write: {endpoint}")
            if self.done_but_lost == endpoint:
                raise LoopError("temporary connection loss")
            return {}
        if endpoint == "pulls/3":
            return self.pr
        if endpoint.startswith("commits/" + HEAD + "/check-runs?"):
            return {"total_count": len(self.checks), "check_runs": self.checks}
        if endpoint.startswith("commits/" + HEAD + "/status?"):
            return {"total_count": 0, "statuses": []}
        if endpoint.startswith("actions/runs?"):
            return {"workflow_runs": [{"head_sha": HEAD, "conclusion": "success", "id": 9}]}
        if endpoint.startswith("actions/runs/9/jobs?"):
            return {
                "jobs": [
                    {
                        "status": "completed",
                        "runner_id": 23 if self.actual_ci else 0,
                        "conclusion": "success",
                        "steps": [
                            {
                                "conclusion": "success",
                                "started_at": "start",
                                "completed_at": "finish",
                            }
                        ],
                    }
                ]
            }
        if endpoint == "git/ref/heads/main":
            return {"object": {"sha": self.base}}
        if endpoint == "git/commits/" + HEAD:
            return {"parents": [{"sha": self.topic_parent}]}
        if endpoint == "git/commits/" + MERGE:
            return {"parents": [{"sha": p} for p in self.parents]}
        if endpoint == "branches/main/protection":
            return self.rules
        if endpoint == "git/ref/tags/" + TAG and self.tag:
            return {"ref": "refs/tags/" + TAG, "object": {"type": "commit", "sha": self.tag}}
        if endpoint == "releases/tags/" + TAG and self.release:
            return self.release
        if endpoint in ("git/ref/tags/" + TAG, "releases/tags/" + TAG):
            raise LoopError("gh: Not Found (HTTP 404)")
        if endpoint.startswith("compare/"):
            return {"status": "diverged", "merge_base_commit": {"sha": BASE}}
        self.fail(f"unexpected request: {endpoint}")

    def publish(self):
        return release_reviewed(self.engine, REPO, 3, TAG, HEAD)

    def test_exact_merge_release_and_idempotent_retry(self):
        self.assertEqual(self.publish(), f"https://github.com/{REPO}/releases/tag/{TAG}")
        self.assertEqual(
            self.writes,
            [
                ("pulls/3/merge", "PUT", {"sha": HEAD, "merge_method": "merge"}),
                ("git/refs", "POST", {"ref": "refs/tags/" + TAG, "sha": MERGE}),
                ("releases", "POST", {"tag_name": TAG, "name": TAG, "target_commitish": MERGE}),
            ],
        )
        self.assertEqual(self.publish(), f"https://github.com/{REPO}/releases/tag/{TAG}")
        self.assertEqual(len(self.writes), 3)

    def test_mutations_that_succeeded_before_a_lost_response_are_read_back(self):
        for endpoint in ("pulls/3/merge", "git/refs", "releases"):
            with self.subTest(endpoint=endpoint):
                self.done_but_lost = endpoint
                self.pr.update(merged=False, state="open", merge_commit_sha=None)
                self.base = BASE
                self.release = self.tag = None
                self.writes.clear()
                self.publish()
                self.assertEqual(len(self.writes), 3)

    def test_bad_receipt_reviewed_export_or_wrong_repo_never_writes(self):
        for key, value in (
            ("repo", "upstream/project"),
            ("pr_number", 4),
            ("topic", "feature"),
            ("base_sha", OTHER),
            ("head_sha", OTHER),
        ):
            with self.subTest(field=key):
                clean = self.receipt[key]
                self.receipt[key] = value
                self.save()
                with self.assertRaises(LoopError):
                    self.publish()
                self.receipt[key] = clean
        self.save()
        with patch("self_improve.release.git", return_value=OTHER), self.assertRaises(LoopError):
            self.publish()
        self.pr["head"]["repo"]["full_name"] = "upstream/project"
        with self.assertRaises(LoopError):
            self.publish()
        self.assertEqual(self.writes, [])

    def test_open_pr_with_missing_protection_drift_no_ci_or_existing_tag_stays_open(self):
        for field, value in (
            ("rules", {}),
            ("base", OTHER),
            ("actual_ci", False),
            ("tag", OTHER),
            ("topic_parent", OTHER),
            ("checks", [{"status": "completed", "conclusion": "failure", "head_sha": HEAD}]),
        ):
            with self.subTest(field=field):
                original = getattr(self, field)
                setattr(self, field, value)
                with self.assertRaises(LoopError):
                    self.publish()
                setattr(self, field, original)
        self.assertFalse(self.writes)

    def test_previously_merged_pr_must_have_exact_parents_and_reachable_merge(self):
        self.pr.update(merged=True, state="closed", merge_commit_sha=MERGE)
        for parents, base, tag in (
            ([BASE], MERGE, None),
            ([OTHER, HEAD], MERGE, None),
            ([BASE, HEAD], OTHER, None),
            ([BASE, HEAD], MERGE, OTHER),
        ):
            with self.subTest(parents=parents, base=base, tag=tag):
                self.parents, self.base, self.tag = parents, base, tag
                with self.assertRaises(LoopError):
                    self.publish()
        self.assertFalse(self.writes)
