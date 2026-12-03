# Repair Zod JSON Schema export across two rounds

English · [简体中文](README.zh-CN.md)

This trial starts from a pinned Zod commit. Round one repairs empty tuples for four target formats, including tuples with rest elements and callback paths. After it passes, calling the public API on the candidate still exposes an internal format name for string patterns. Round two repairs that output, keeps formats such as URL and email, and rechecks empty tuples. Codex with GPT‑6.2 Sol made one proposal per round. Both edit the same TypeScript source file. [Pinned baseline](https://github.com/colinhacks/zod/tree/19c40d2072288b4cafec851e9d056a72a88e5973)

| Stage | Empty tuples | String patterns | Zod export tests passed |
| --- | --- | --- | --- |
| Baseline | Fails | Fails | 166 / 170 |
| Round 1 | Passes | Fails | 169 / 170 |
| Round 2 | Passes | Passes | 170 / 170 |

The last column uses Zod's original tests from a fixed reference revision, run independently with Vitest. The same tests compared the baseline, both candidates, and the reference. The reference passed all 170. [Upstream tests](https://github.com/colinhacks/zod/blob/fef16cba0cf6668eb25ecc32fdfe2ce0a46f6f80/packages/zod/src/v4/classic/tests/to-json-schema.test.ts)

## Prepare an isolated source copy

Run from the BeaverLoop repository root with Git, Python 3.11, and Node.js 24.16.0. Fetching source requires network access. The temporary repository contains the pinned Zod source, its license, and a module declaration for loading TypeScript. BeaverLoop creates an isolated checkout from it. [Node.js TypeScript support](https://nodejs.org/download/release/v24.16.0/docs/api/typescript.html)

```bash
example="$PWD/examples/zod_json_schema"
trial="$(mktemp -d)"
revision=19c40d2072288b4cafec851e9d056a72a88e5973
mkdir "$trial/source" "$trial/project"
git -C "$trial/source" init --quiet
git -C "$trial/source" fetch --quiet --depth 1 https://github.com/colinhacks/zod.git "$revision"
git -C "$trial/source" archive FETCH_HEAD packages/zod/src LICENSE | tar -x -C "$trial/project"
printf '%s\n' '{"type":"module","private":true}' > "$trial/project/package.json"
git -C "$trial/project" init --quiet
git -C "$trial/project" add .
git -C "$trial/project" -c user.name=Trial -c user.email=trial@example.invalid \
  -c commit.gpgsign=false commit --quiet -m 'Isolated Zod source'

probe() {
  (cd "$1" && node --experimental-transform-types --disable-warning=ExperimentalWarning \
    --input-type=module - "$2" < "$example/probe.mjs")
}
```

## Replay both rounds

Run from the repository root. The controller replays saved patches without a model account. The script also proposes a string-pattern-only fix and confirms the first-round tuple check rejects it and the checkout still contains the first repair. The two passing rounds become local commits, and the replay calls Zod's public API again on the export. The temporary copy is removed at the end.

```bash
uv run --no-project --with . python examples/zod_json_schema/replay.py "$trial/source"
```

Expect `Pattern-only proposal | tuple: FAIL`, `After rejection | tuple: OK`, and two `OK` results at `Export`. If Node is missing or isolation cannot run a check, the script identifies the stage and exits without claiming a pass.

## Start a fresh trial from the baseline

On macOS, authenticate Codex CLI and install uv. These commands propose changes from the prepared temporary project. Changes stay in the isolated local checkout. Round two uses the actual string-format failure from the first candidate.

```bash
loop() { uv run --no-project --with . beaverloop "$@"; }
state="$trial/state"
python3 "$example/config.py" > "$trial/config.json"
loop --state "$state" init "$trial/project" --config "$trial/config.json" --host codex
loop --state "$state" run
loop --state "$state" status --summary
probe "$state/worktree" tuple
```

After round one passes, continue in the same trial. Fix prerequisites if the result says `UNCONFIRMED`. Send the signal once you observe the string-pattern failure.

```bash
rc=0
observed="$(probe "$state/worktree" pattern)" || rc=$?
if [ "$rc" -eq 1 ]; then
  loop --state "$state" accept 1 &&
  loop --state "$state" signal observed-pattern schema.pattern "$observed" &&
  loop --state "$state" run &&
  loop --state "$state" status --summary &&
  probe "$state/worktree" tuple &&
  probe "$state/worktree" pattern
fi
```

[Zod source license](LICENSE-zod)

## Compare access to a previous rejection

Use the same pinned Zod checkout, Node.js and authenticated Codex CLI. Set an exact model available to your account. Each group first replays the tuple repair and the independently rejected pattern-only patch. These two preparations use recorded edits. The next proposal uses the real model once per group. Both groups keep the previous review, failure count, edit scope and tuple check. The comparison verifies identical proposal input after replacing `previous_failure` with `null` in both copies. Only the comparison group receives the original rejection text.

```sh
python3 -m examples.zod_json_schema.failure_feedback "$trial/source" \
  --model "$BENCH_MODEL" --output "$trial/feedback-first"
python3 -m examples.zod_json_schema.failure_feedback "$trial/source" \
  --model "$BENCH_MODEL" --output "$trial/feedback-second" --reverse
```

Run from the BeaverLoop root with this source installed. The second command switches which group goes first. Keep both result directories outside the source checkout. Compare `accepted` and `pattern_fixed` in a `complete` result. The live tuple and pattern checks run again on each retained source. The raw response and model result stay with the individual experiment. This test measures whether showing a single rejection improves the next proposal.

In two recorded pairs with GPT-6.2 Sol, the groups went first once each. All four proposals passed the tuple and pattern checks on their first call. Each resulting tree also passed all 170 tests from the same upstream file. These pairs did not show an incremental benefit from the prior rejection receipt. Human corrections were not independently scored. [Recorded comparison](../../benchmarks/zod-failure-feedback-results.json)
