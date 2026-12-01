import json
import sys
import tempfile
import unittest
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd() / "src"))
from self_improve.engine import Engine


class ReviewedPaths(unittest.TestCase):
    def test_status_shows_each_rounds_paths_without_their_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = Engine(Path(directory))
            engine.inbox.mkdir()
            engine.save(
                {
                    "version": 1,
                    "base": "fixture",
                    "activity": "waiting",
                    "budget_day": "",
                    "calls_today": 0,
                    "settings": {"max_calls_per_day": 4, "checks": []},
                    "processed": [],
                    "failure_notes": {},
                    "feedback": [],
                    "rounds": [
                        {
                            "number": 1,
                            "check": "render",
                            "event": "startup",
                            "before": "incorrect result",
                            "summary": "Fix rendering",
                            "verified_checks": ["render"],
                            "status": "pending",
                            "changes": [
                                {
                                    "path": "renderer.py",
                                    "before": "private original source",
                                    "after": "private changed source",
                                }
                            ],
                        },
                    ],
                }
            )
            report = engine.status()
            self.assertIsNone(report["model"])
            self.assertIsNone(report["goal"])
            self.assertEqual(
                report["rounds"][0].get("paths"),
                ["renderer.py"],
                "A reviewer needs the exact affected paths for each round in status.",
            )
            self.assertNotIn("private original source", json.dumps(report))
            self.assertNotIn("private changed source", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
