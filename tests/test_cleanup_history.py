import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
import cleanup_history as history

REPO = "example/project"
BASE = "a" * 40
HEAD = "b" * 40
BLOB = "c" * 40
NAME = "src/pkg/old file.py"
DIFF = (
    b"diff --git a/src/pkg/old file.py b/src/pkg/old file.py\n"
    b"index 1111111..ccccccc 100644\n"
    b"--- a/src/pkg/old file.py\t\n"
    b"+++ b/src/pkg/old file.py\t\n"
    b"@@ -1,2 +1,2 @@\n"
    b"-value = f'\xc3\xa9'\r\n"
    b"+value = '\xc3\xa9'\r\n"
    b" context\n"
)
DIGEST = hashlib.sha256(DIFF).hexdigest()


def pull(number=1, *, base=BASE, digest=DIGEST):
    branch = f"maintenance/cleanup-{base[:12]}-{digest[:12]}"
    return {
        "number": number,
        "base": {"ref": "main", "sha": "d" * 40, "repo": {"full_name": REPO}},
        "head": {
            "ref": branch,
            "label": f"example:{branch}",
            "sha": HEAD,
            "repo": {"full_name": REPO},
        },
        "user": {"login": "github-actions[bot]", "type": "Bot", "id": 41898282},
        "state": "open",
        "merged_at": None,
        "title": "untrusted title",
        "body": "untrusted description",
    }


def expected(number=1, status="open"):
    return {
        "pr": number,
        "status": status,
        "base": BASE,
        "head": HEAD,
        "path": NAME,
        "sha256": DIGEST,
    }


class CleanupHistoryTests(unittest.TestCase):
    def setUp(self):
        self.pr = pull()
        self.pages = {1: [self.pr]}
        self.file = {
            "sha": BLOB, "filename": NAME, "status": "modified", "additions": 1, "deletions": 1,
        }
        date = "2026-11-30T01:02:03Z"
        identity = {"name": "BeaverLoop", "email": "beaverloop@users.noreply.github.com", "date": date}
        self.parent = {"sha": BASE, "commit": {"committer": {"date": date}}}
        self.detail = {
            "author": identity.copy(), "committer": identity.copy(),
            "message": f"清理 {NAME} 中已验证的冗余写法",
        }
        self.commit = {
            "sha": HEAD, "parents": [{"sha": BASE}], "files": [self.file], "commit": self.detail,
        }
        self.diff = DIFF
        self.request = self.enterContext(patch.object(history, "_get", side_effect=self.response))

    def response(self, endpoint, media="application/vnd.github+json"):
        url = urlsplit(endpoint)
        if url.path == f"repos/{REPO}/pulls":
            query = parse_qs(url.query)
            page = int(query.pop("page")[0])
            self.assertEqual(
                query,
                {
                    "state": ["all"], "base": ["main"], "sort": ["created"],
                    "direction": ["asc"], "per_page": ["100"],
                },
            )
            return json.dumps(self.pages[page]).encode()
        if url.path == f"repos/{REPO}/commits/{BASE}":
            return json.dumps(self.parent).encode()
        self.assertEqual(url.path, f"repos/{REPO}/commits/{self.pr['head']['sha']}")
        if media == "application/vnd.github.diff":
            return self.diff
        return json.dumps(self.commit).encode()

    def test_returns_original_parent_exact_bytes_and_all_statuses_in_pr_order(self):
        one, two, three = pull(1), pull(2), pull(3)
        two.update(state="closed")
        three.update(state="closed", merged_at="2026-03-04T12:00:00Z")
        self.pages[1] = [two, three, one]
        self.assertEqual(
            history.read_history(REPO),
            [expected(1), expected(2, "closed-unmerged"), expected(3, "merged")],
        )

    def test_enumerates_beyond_one_page_without_reading_fork_diffs(self):
        external = [pull(i) for i in range(1, 101)]
        for pr in external:
            pr["head"]["repo"] = {"full_name": "other/project"}
        self.pages = {1: external, 2: [pull(101)]}
        self.assertEqual(history.read_history(REPO), [expected(101)])
        self.assertEqual(self.request.call_count, 5)

    def test_open_list_does_not_fetch_more_pages_after_its_deadline(self):
        first_page = json.dumps([pull(number) for number in range(1, 101)]).encode()
        with (
            patch.object(history, "_get", return_value=first_page) as get,
            patch.object(history, "monotonic", side_effect=[101, 112]),
            self.assertRaisesRegex(TimeoutError, "deadline"),
        ):
            history.open_cleanup_requests(REPO, deadline=112)

        self.assertEqual(get.call_count, 1)
        self.assertIn("state=open", get.call_args.args[0])
        self.assertEqual(get.call_args.kwargs["timeout"], 11)

    def test_ignores_other_branches_sources_and_impostors_without_reading_commits(self):
        for target, changes in [
            (self.pr["user"], {"id": 3}),
            (self.pr["user"], {"type": "User"}),
            (self.pr["base"], {"ref": "other"}),
            (self.pr["base"], {"repo": {"full_name": "other/repo"}}),
            (self.pr["head"], {"label": "someone:branch"}),
            (self.pr["head"], {"ref": "maintenance/other", "label": "example:maintenance/other"}),
            (self.pr["head"], {"repo": None}),
        ]:
            with self.subTest(changes=changes), patch.dict(target, changes):
                self.request.reset_mock()
                self.assertEqual(history.read_history(REPO), [])
                self.assertEqual(self.request.call_count, 1)

    def test_digest_filter_checks_all_64_characters(self):
        self.assertEqual(history.read_history(REPO, only_digest=DIGEST), [expected()])
        self.request.reset_mock()
        self.assertEqual(history.read_history(REPO, only_digest="0" * 64), [])
        self.assertEqual(self.request.call_count, 1)
        self.request.reset_mock()
        self.assertEqual(history.read_history(REPO, only_digest=DIGEST[:12] + "0" * 52), [])
        self.assertEqual(self.request.call_count, 4)

    def test_lookup_lists_once_and_fetches_only_immutable_evidence_for_requested_digests(self):
        second_diff = DIFF.replace(b"value", b"count")
        second_digest = hashlib.sha256(second_diff).hexdigest()
        second_head = "d" * 40
        second = pull(2, digest=second_digest)
        second["head"]["sha"] = second_head
        unrelated = pull(3, digest="e" * 64)
        unrelated["head"]["sha"] = "e" * 40
        self.pages[1] = [self.pr, second, unrelated]

        def respond(endpoint, media="application/vnd.github+json"):
            if endpoint == f"repos/{REPO}/commits/{second_head}":
                if media == "application/vnd.github.diff":
                    return second_diff
                return json.dumps(dict(self.commit, sha=second_head)).encode()
            return self.response(endpoint, media)

        self.request.side_effect = respond
        lookup = history.cleanup_lookup(REPO)
        self.assertEqual(self.request.call_count, 1)
        self.pr["state"] = "closed"
        self.pages[1] = []
        self.assertEqual(lookup(DIGEST), [expected()])
        self.assertEqual(self.request.call_count, 4)
        self.assertEqual(
            lookup(second_digest), [dict(expected(2), sha256=second_digest, head=second_head)]
        )
        self.assertEqual(lookup(DIGEST[:12] + "0" * 52), [])
        self.assertEqual(lookup(DIGEST), [expected()])
        self.assertEqual(self.request.call_count, 7)
        self.assertEqual(history.read_history(REPO, only_digest=DIGEST), [])
        self.assertEqual(self.request.call_count, 8)

    def test_repository_bot_changes_must_match_the_generated_commit_on_its_actual_parent(self):
        for target, changes in [
            (self.detail["author"], {"name": "Other job"}),
            (self.detail["committer"], {"email": "other@example.invalid"}),
            (self.detail, {"message": "A different workflow"}),
            (self.parent["commit"]["committer"], {"date": "2026-11-30T02:00:00Z"}),
        ]:
            with self.subTest(changes=changes), patch.dict(target, changes):
                self.assertEqual(history.read_history(REPO), [])
        with patch.dict(self.parent, sha="d" * 40), self.assertRaisesRegex(ValueError, "commit"):
            history.read_history(REPO)

    def test_altered_head_with_old_branch_name_uses_current_immutable_diff(self):
        self.pr["head"]["sha"] = self.commit["sha"] = "e" * 40
        self.diff = DIFF.replace(b"value", b"other")
        self.assertEqual(history.read_history(REPO), [])

    def test_real_parent_and_exactly_one_modified_source_are_required(self):
        for change in [
            {"parents": []},
            {"parents": [{"sha": BASE}] * 2},
            {"parents": [{"sha": "e" * 40}]},
            {"files": []},
            {"files": [self.file] * 2},
        ]:
            with self.subTest(change=change), patch.dict(self.commit, change):
                self.assertEqual(history.read_history(REPO), [])
        for change in [
            {"filename": "tests/hello.py"}, {"filename": "src/../test.py"},
            {"filename": "src/file.pyc"}, {"status": "added"}, {"status": "renamed"},
            {"status": "removed"},
        ]:
            with self.subTest(change=change), patch.dict(self.file, change):
                self.assertEqual(history.read_history(REPO), [])

    def test_both_sides_must_be_regular_files(self):
        for index, regular in [
            (b"index 1111111..ccccccc 120000", False),
            (b"index 1111111..ccccccc 160000", False),
            (b"index 1111111..ccccccc 100755", True),
            (b"old mode 100644\nnew mode 100755\nindex 1111111..ccccccc", False),
            (b"old mode 120000\nnew mode 100644\nindex 1111111..ccccccc", False),
        ]:
            with self.subTest(index=index):
                self.diff = DIFF.replace(b"index 1111111..ccccccc 100644", index)
                digest = hashlib.sha256(self.diff).hexdigest()
                self.pages[1] = [pull(digest=digest)]
                rows = history.read_history(REPO)
                self.assertEqual([row["sha256"] for row in rows], [digest] if regular else [])

    def test_missing_or_contradictory_api_evidence_is_an_error(self):
        for data, error in [
            (dict(self.commit, sha="d" * 40), ValueError),
            (dict(self.commit, files=None), TypeError),
        ]:
            with (
                self.subTest(data=data), patch.object(self, "commit", data),
                self.assertRaises(error),
            ):
                history.read_history(REPO)
        for changes in [{"sha": "d" * 40}, {"additions": 2}, {"filename": "src/different.py"}]:
            with (
                self.subTest(changes=changes), patch.dict(self.file, changes),
                patch.dict(self.detail, message=history.cleanup_title(self.file["filename"])),
                self.assertRaises(ValueError),
            ):
                history.read_history(REPO)
        for incomplete in [b"", DIFF[:-1], DIFF.removesuffix(b" context\n")]:
            with (
                self.subTest(incomplete=incomplete), patch.object(self, "diff", incomplete),
                self.assertRaises((ValueError, subprocess.CalledProcessError)),
            ):
                history.read_history(REPO)
        del self.pr["merged_at"]
        with self.assertRaises(KeyError):
            history.read_history(REPO)

    def test_failed_or_duplicate_pages_cannot_become_empty_or_partial_history(self):
        self.pages = {1: [pull(i) for i in range(1, 101)], 2: [pull(100)]}
        for pr in self.pages[1]:
            pr["head"]["repo"] = None
        with self.assertRaisesRegex(ValueError, "repeated"):
            history.read_history(REPO)
        self.pages[2] = {}
        with self.assertRaisesRegex(TypeError, "incomplete"):
            history.read_history(REPO)
        page = json.dumps(self.pages[1]).encode()
        self.request.side_effect = [page, subprocess.CalledProcessError(1, "gh")]
        with self.assertRaises(subprocess.CalledProcessError):
            history.read_history(REPO)

    def test_invalid_input_never_queries_github(self):
        for name in ["../other", "owner/..", "owner/repo?forks=all"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                history.read_history(name)
        with self.assertRaises(ValueError):
            history.read_history(REPO, only_digest=DIGEST[:12])
        self.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
