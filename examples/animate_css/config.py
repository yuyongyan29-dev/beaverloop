"""Print an external trial contract from the frozen verifier beside this file."""

import json
from pathlib import Path

REVISION = "3f8ab233dbbd9d2fe577528d2296382954be3d1a"
EDIT_PATHS = ["docsSource/compileAnimationList.js", "docs/style.css"]
PREVIEW = """
const fs = require('node:fs');
const html = require('./docsSource/compileAnimationList')();
const list = html.match(/<ul[^>]*>[\\s\\S]*?<\\/ul>/)[0];
process.stdout.write('<style>' + fs.readFileSync('docs/style.css', 'utf8') +
  '</style><main class="animation-list" style="position:static;transform:none">' + list + '</main>');
"""


def configuration():
    return {
        "goal": (
            "Let keyboard users select and play animations through the existing playback action. "
            "Preserve original names, order, separate copy buttons, visual text appearance and "
            "reduced-motion behavior. Change the generator and style at source."
        ),
        "allow": EDIT_PATHS,
        "max_pending": 1,
        "max_calls_per_day": 2,
        "agent_timeout": 180,
        "checks": [
            {
                "id": "keyboard-animation-playback",
                "cases": ["keyboard-motion"],
                "edit_paths": EDIT_PATHS,
                "on": ["startup"],
                "argv": ["python3", "-"],
                "stdin": Path(__file__).with_name("keyboard.py").read_text(encoding="utf-8"),
                "stdout": "OK\n",
                "inconclusive_exit": 77,
                "area": "animation-menu",
                "preview": ["node", "--jitless", "-e", PREVIEW],
            }
        ],
    }


if __name__ == "__main__":
    print(json.dumps(configuration(), indent=2))
