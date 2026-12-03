import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from self_improve.cli import main
from self_improve.engine import Engine
from self_improve.preview import comparison, reopen_comparison

ARCHIVED = Path(__file__).parent / "fixtures"
HISTORICAL_PREVIEWS = ("review-v032.html", "review-v034.html")


class FrozenPreviewTests(unittest.TestCase):
    def test_reopen_archived_round_offline_preserves_snapshots_and_state(self):
        current = comparison(
            "<details><summary>旧记录</summary>A &amp; B</details>",
            '<details><summary>本次详情</summary>Price "$after"</details>',
        )
        for historical in HISTORICAL_PREVIEWS:
            with self.subTest(historical=historical), tempfile.TemporaryDirectory() as directory:
                stored = (ARCHIVED / historical).read_text(encoding="utf-8")
                engine = Engine(Path(directory))
                raw = json.dumps({"version": 1, "rounds": [{"preview_html": stored}]})
                engine.state_path.write_text(raw, encoding="utf-8")
                command = ["--state", directory, "preview", "1"]
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(command), 0)
                english = Path(output.getvalue().strip()).read_text(encoding="utf-8")
                self.assertIn('<html lang="en">', english)
                self.assertIn('<title>Review changes</title>', english)
                self.assertIn('iframe sandbox title="Before"', english)
                self.assertIn("旧记录", english)
                self.assertIn("本次详情", english)
                self.assertEqual(
                    [line.split('srcdoc="', 1)[1] for line in english.splitlines() if "srcdoc=" in line],
                    [line.split('srcdoc="', 1)[1] for line in current.splitlines() if "srcdoc=" in line],
                )
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main([*command, "--language", "zh-CN"]), 0)
                self.assertEqual(Path(output.getvalue().strip()).read_text(encoding="utf-8"), current)
                self.assertEqual(engine.state_path.read_text(encoding="utf-8"), raw)
        self.assertEqual(reopen_comparison(current, language="zh-CN"), current)

    def test_partial_and_unrecognized_archives_retain_their_original_output(self):
        for historical in HISTORICAL_PREVIEWS:
            stored = (ARCHIVED / historical).read_text(encoding="utf-8")
            for document in (
                "old preview",
                stored.replace("</html>", "", 1),
                stored.replace('title="本轮方案"', 'title="另一份记录"'),
                stored.replace("Content-Security-Policy", "Description", 1),
            ):
                with self.subTest(historical=historical, document=document):
                    self.assertEqual(reopen_comparison(document), document)
