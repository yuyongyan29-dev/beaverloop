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
