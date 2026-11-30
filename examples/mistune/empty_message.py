"""Explicit empty Markdown input takes precedence over unrelated piped text."""

import os
import subprocess
import sys
from pathlib import Path

env = dict(os.environ, PYTHONPATH=str(Path.cwd() / "src"))
for message, piped, text in [
    ("", "unrelated data", ""),
    ("**Hi**", "ignored", "<p><strong>Hi</strong></p>"),
]:
    result = subprocess.run(
        [sys.executable, "-m", "mistune", "-m", message],
        check=False,
        input=piped,
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0 and result.stdout.strip() == text, (
        "An explicitly supplied -m argument should render its exact value, even when empty. "
        f"Observed {result.returncode}, {result.stdout!r}"
    )
print("OK")
