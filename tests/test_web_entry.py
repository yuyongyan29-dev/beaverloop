import subprocess
import tempfile
import unittest
from pathlib import Path

from self_improve.project import git, tracked
from self_improve.web_entry import static_checks

PAGE = """<!doctype html><html><body>
<a href="#contact">Contact us</a>
<form><input type="email" name="email"></form>
</body></html>"""


class StaticEntryTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        git(self.repo, "init", "-q")
        self.page = self.repo / "index.html"

    def commit(self, files):
        for name, document in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(document)
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "static website",
        )
        return git(self.repo, "rev-parse", "HEAD").strip()

    def checks(self, revision="HEAD"):
        return static_checks(self.repo, revision, set(tracked(self.repo, revision)))

    def probe(self, check, html):
        self.page.write_text(html)
        result = subprocess.run(
            check["argv"], cwd=self.repo, capture_output=True, text=True, timeout=5, check=False
        )
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout

    def test_frozen_probe_reports_reproducible_failures_and_accepts_two_concrete_repairs(self):
        self.commit({"index.html": PAGE})
        (check,) = self.checks()
        self.assertEqual(
            (check["edit_paths"], check["preview"]), (["index.html"], ["cat", "index.html"])
        )
        before = self.probe(check, PAGE)
        self.assertEqual(before, self.probe(check, PAGE))
        self.assertEqual(before[0], 1)
        self.assertIn("with 0 destinations", before[1])
        self.assertIn("lacks an accessible name", before[1])
        fixed = PAGE.replace("<form>", '<form id="contact">').replace(
            "<input", '<label for="mail">Email</label><input id="mail"'
        )
        self.assertEqual(self.probe(check, fixed), (0, "PASS\n"))
        duplicate_target = fixed.replace("<body>", '<body><span id="contact"></span>')
        self.assertIn("with 2 destinations", self.probe(check, duplicate_target)[1])
        self.assertEqual(
            self.probe(
                check,
                fixed.replace('href="#contact"', 'href="#form"').replace(
                    'id="contact"', 'id="form"'
                ),
            ),
            (0, "PASS\n"),
        )

    def test_removing_or_hiding_the_frozen_interaction_cannot_satisfy_acceptance(self):
        self.commit({"index.html": PAGE})
        (check,) = self.checks()
        for changed in (
            "<p>Checked</p>",
            PAGE.replace("<form>", "<form hidden>"),
            PAGE.replace('type="email"', 'type="hidden"'),
            PAGE.replace('name="email"', 'name="other"'),
            PAGE.replace("#contact", "/contact"),
            PAGE.replace("<body>", "<body><script>render()</script>"),
        ):
            status, detail = self.probe(check, changed)
            self.assertEqual(status, 77, changed)
            self.assertTrue(detail.startswith("UNCONFIRMED "))

    def test_static_name_variants_hidden_controls_and_legacy_targets(self):
        valid = """<form>
          <label>Search <input type="search"></label>
          <label for="city">City</label><input id="city">
          <span id="label">Message</span><textarea aria-labelledby="label"></textarea>
          <input aria-label="Email"><input title="Phone"><input placeholder="Postal code">
          <input type="hidden"><fieldset disabled><input></fieldset>
          <div aria-hidden="true"><input></div>
        </form><a href="#section">Go</a><a name="section"></a>
        <a href="#top">Top</a><a href="other.html#absent">Other page</a>"""
        self.commit({"index.html": valid})
        (check,) = self.checks()
        self.assertEqual(self.probe(check, valid), (0, "PASS\n"))

    def test_dynamic_or_uncertain_documents_are_skipped_without_running_project_code(self):
        docs = {
            "index.html": PAGE + '<script>require("fs").writeFileSync("ran", "yes")</script>',
            "empty.html": "<p>Static introduction</p>",
            "fields.html": "<form><select><option>A</option></select><input></form>",
            "style.html": '<link rel="stylesheet" href="theme.css"><input>',
            "base.html": '<base href="elsewhere/"><a href="#team">Team</a>',
            "template.html": '<form action="{{ route }}"><input></form>',
            "wrapped.html": "<form><label>Both <input><input></label></form>",
            "ambiguous.html": '<span id="a"></span><input aria-labelledby="a">',
            "wrapped.js": "<input>",
        }
        self.commit(docs)
        self.assertEqual(self.checks(), [])
        self.assertFalse((self.repo / "ran").exists())

    def test_selection_reads_committed_blobs_and_bounds_the_number_of_entries(self):
        sha = self.commit(
            {
                "index.html": PAGE,
                "public/index.html": PAGE,
                "docs/index.html": PAGE,
                "about.html": PAGE,
                "contact.html": PAGE,
                "tests/index.html": PAGE,
            }
        )
        first = self.checks(sha)
        self.assertEqual(len(first), 4)
        self.assertEqual(first[0]["edit_paths"], ["index.html"])
        self.assertNotIn(["tests/index.html"], [check["edit_paths"] for check in first])
        self.page.write_text("<script>dynamic()</script>")
        self.assertEqual(first, self.checks(sha))
