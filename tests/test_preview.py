import json
import tempfile
import unittest
from pathlib import Path

from self_improve.engine import Engine
from self_improve.preview import comparison, reopen_comparison

ARCHIVED = Path(__file__).parent / "fixtures" / "review-v032.html"


class FrozenPreviewTests(unittest.TestCase):
    def test_reopen_archived_round_offline_preserves_snapshots_and_state(self):
        stored = ARCHIVED.read_text(encoding="utf-8")
        current = comparison(
            "<details><summary>旧记录</summary>A &amp; B</details>",
            '<details><summary>本次详情</summary>Price "$after"</details>',
        )
        with tempfile.TemporaryDirectory() as directory:
            engine = Engine(Path(directory))
            raw = json.dumps({"version": 1, "rounds": [{"preview_html": stored}]})
            engine.state_path.write_text(raw, encoding="utf-8")
            self.assertEqual(engine.preview(1).read_text(encoding="utf-8"), current)
            self.assertEqual(engine.state_path.read_text(encoding="utf-8"), raw)
        self.assertEqual(reopen_comparison(current), current)

    def test_partial_and_unrecognized_archives_retain_their_original_output(self):
        stored = ARCHIVED.read_text(encoding="utf-8")
        for document in (
            "old preview",
            stored.removesuffix("</html>"),
            stored.replace('title="本轮方案"', 'title="另一份记录"'),
            stored.replace("Content-Security-Policy", "Description", 1),
        ):
            with self.subTest(document=document):
                self.assertEqual(reopen_comparison(document), document)
