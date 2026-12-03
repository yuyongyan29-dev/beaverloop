"""Replay two recorded repairs against a pinned public Node.js test suite."""

import argparse
import re
import subprocess
import tempfile
from pathlib import Path

REVISION = "48866469ca1793e1f163a964fc77e839f5038a3f"
REGRESSIONS = (
    ("separator = '_'", "separator = '~'"),
    ("return words.join(separator);", "return words.join(separator.toLowerCase());"),
)
CHECKS = """\
import decamelize from './index.js';
console.log(JSON.stringify([decamelize('helloWorld'), decamelize('helloWorld', {separator: 'X'})]));
"""


def replace_once(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise SystemExit(f"The pinned source does not contain exactly one occurrence of {before!r}.")
    return source.replace(before, after)


def verify(directory: Path, stage: str, expected: str, failures: int) -> None:
    labels = subprocess.check_output(
        ["node", "--input-type=module", "--eval", CHECKS], cwd=directory, text=True, timeout=30,
    ).strip()
    suite = subprocess.run(
        ["node", "--test", "--test-reporter=tap", "test.js"],
        cwd=directory, capture_output=True, text=True, timeout=60, check=False,
    )
    summary = dict(re.findall(r"^# (tests|pass|fail|skipped) (\d+)$", suite.stdout, re.MULTILINE))
    target = {"tests": "32", "pass": str(32 - failures), "fail": str(failures), "skipped": "0"}
    if labels != expected or summary != target or suite.returncode != int(failures > 0):
        raise SystemExit(
            f"{stage} did not match the recorded result. Labels: {labels}. "
            f"Expected: {expected}.\n{suite.stdout}{suite.stderr}"
        )
    print(f"{stage} | {labels} | {summary['pass']}/32 upstream tests passed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="A local decamelize Git checkout containing the pinned commit")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="beaverloop-decamelize-") as temporary:
        directory = Path(temporary)
        for name in ("package.json", "index.js", "test.js"):
            committed = subprocess.check_output(
                ["git", "-C", str(args.checkout), "show", f"{REVISION}:{name}"], timeout=20,
            )
            (directory / name).write_bytes(committed)
        implementation = directory / "index.js"
        pristine = implementation.read_text(encoding="utf-8")
        source = pristine
        for original, broken in REGRESSIONS:
            source = replace_once(source, original, broken)
        implementation.write_text(source, encoding="utf-8")
        verify(directory, "Controlled baseline", '["hello~world","helloxworld"]', 19)
        for (original, broken), (stage, expected, failures) in zip(REGRESSIONS, (
            ("Round 1", '["hello_world","helloxworld"]', 6),
            ("Round 2", '["hello_world","helloXworld"]', 0),
        ), strict=True):
            source = replace_once(source, broken, original)
            implementation.write_text(source, encoding="utf-8")
            verify(directory, stage, expected, failures)


if __name__ == "__main__":
    main()
