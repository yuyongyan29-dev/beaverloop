# Replay Linkding archive and restore

English · [简体中文](README.zh-CN.md)

The replay follows the same bookmark through the web bulk action, the authenticated API, incremental sync and an isolated SQLite database. Sequential retries pass after the first two fixes. A later check pauses the API after reading a bookmark, applies the web bulk action, saves a title through the API, then resumes the original request. Before the last fix, that request overwrites the title and timestamp and returns the bookmark again in incremental sync. The final patch makes both entry points use the same conditional database update, preserving the later edit during archive and restore.

Each phase upgrades a database from migration 0045, runs the real Django request handlers, restores the old backup and repeats the checks. Use Git, uv and Python 3.13. Dependency setup needs network access. The replay uses temporary checkouts and databases and makes zero model calls. [Run the replay](#run-locally)

## What each round verifies

The first round fixed single-item archive and restore retries. The second kept that check and covered mixed bulk selections. Each bulk operation still issued one SQL update and left other owners’ bookmarks unchanged. The third round added the overlap check to the same workflow. [Pinned Linkding revision](https://github.com/sissbruecker/linkding/tree/27b7303baf41bb28babc610ac8eaa486e1ddfab5)

## Run locally

Run from the BeaverLoop repository root.

```bash
(
set -eu
example="$PWD/examples/linkding_archive"
trial="$(mktemp -d)"
revision=27b7303baf41bb28babc610ac8eaa486e1ddfab5
git clone --no-checkout https://github.com/sissbruecker/linkding.git "$trial/source"
for phase in baseline single batch overlap; do
  git -C "$trial/source" worktree add --detach "$trial/$phase" "$revision"
done
git -C "$trial/single" apply "$example/reviewed.patch"
for phase in batch overlap; do
  git -C "$trial/$phase" apply "$example/reviewed.patch"
  git -C "$trial/$phase" apply --unidiff-zero "$example/next-round.patch"
done
git -C "$trial/overlap" apply "$example/overlap-round.patch"
(cd "$trial/baseline" && uv sync --locked --python 3.13)
runner="$trial/baseline/.venv/bin/python"
for phase in baseline single batch overlap; do
  "$runner" -I -B "$example/check.py" "$trial/$phase" "$phase"
done
)
```

| Phase | Single retry | Bulk retry | Preserves concurrent edits |
| --- | --- | --- | --- |
| `baseline` | Fails | Fails | Unchecked |
| `single` | Passes | Fails | Unchecked |
| `batch` | Passes | Passes | Fails on archive and restore |
| `overlap` | Passes | Passes | Passes on archive and restore |

`bookmarks` is 2 and `restored_backup_replayed` is `true` at every phase. The two overlap results report the final archive state, preservation of the title and edit timestamp, and exclusion from incremental results. The patches apply only to the isolated replay. [Linkding license](LICENSE-linkding.txt)

## Compare four groups across a source revision

Start at the source version that has already repaired sequential and bulk retries. Initially, overlapping API and web requests can still overwrite modification times and titles. At the second signaled slot, all groups receive a commit that adopts the overlapping-request fix and reintroduces a bulk timestamp regression. The checks read real request results and a temporary SQLite database.

Run these commands from the BeaverLoop source directory. Use the macOS verifier’s Python 3.13 or later. Setup fetches the public locked dependencies. Trials stay in local isolated worktrees with test data.

```bash
export PYTHONPATH="$PWD/src"
trial="$(mktemp -d)"
runtime="$(command -v python3)"
git clone https://github.com/sissbruecker/linkding.git "$trial/linkding"
git -C "$trial/linkding" checkout --detach 27b7303baf41bb28babc610ac8eaa486e1ddfab5
(cd "$trial/linkding" && uv export --locked --no-dev --no-emit-project \
  --no-emit-package uwsgi --no-emit-package supervisor \
  --output-file "$trial/linkding-requirements.txt")
uv pip install --python "$runtime" --target "$trial/vendor" --require-hashes \
  -r "$trial/linkding-requirements.txt"
uv pip install --python "$runtime" --target "$trial/vendor" --no-deps 'tzdata==2025.3'
"$runtime" -c 'from shutil import make_archive; import sys; make_archive(sys.argv[1], "zip", root_dir=sys.argv[2])' \
  "$trial/deps" "$trial/vendor"
initial="$("$runtime" examples/linkding_archive/prepare_benchmark.py "$trial/linkding" \
  "$trial/deps.zip" "$trial/prepared")"
model='model-available-in-your-account'
"$runtime" -m benchmarks.compare --repo "$trial/prepared/source" --revision "$initial" \
  --config "$trial/prepared/config.json" --signals "$trial/prepared/signals.json" \
  --model "$model" --budget 4 --output "$trial/result"
```

The fixture records dependency files, frozen checks, and both committed source trees outside the source checkout. Read each group’s `status`, `revision_epochs`, and proposal count per slot in `result.json`. See the [benchmark method and observed results](../../benchmarks/README.md#linkding-across-a-source-revision).
