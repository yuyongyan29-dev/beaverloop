# Reproduce the four-way comparison

English · [简体中文](README.zh-CN.md)

Replay a fixed event sequence against the same project history. All groups use the same named model, Codex isolation, editable scope, per-call timeout, call limit, and pending-review limit. They run independently with the source repository read-only. Each experiment uses a new directory outside the source and preserves its own results and worktrees.

## Run the benchmarks

Run from the BeaverLoop root with Python 3.11 or later, Git, macOS or Linux with isolated read-only verification, and an authenticated Codex CLI. On Linux, install from current source and confirm startup isolation first. Set the model to an exact model name available to your account. All groups use it.

```bash
export PYTHONPATH="$PWD/src"
export BENCH_MODEL='你的模型名'
export BENCH_DIR="$(mktemp -d)"
python3 -m benchmarks.compare --model "$BENCH_MODEL" --budget 4 --output "$BENCH_DIR/report"
```

The default task takes the report fixture and configuration from BeaverLoop commit `78d09ed592488af0bdc264e8bef6ef5ef13697bf`. The sequence checks the initial version, waits one idle slot, retries the report, then waits another idle slot. Independent checks read the generated files, records, and retry receipt.

**BeaverLoop itself.** Use the same pinned commit and check historical regression coverage and priority for urgent signals.

```bash
python3 examples/self_host/config.py > "$BENCH_DIR/self-config.json"
python3 -m benchmarks.compare --model "$BENCH_MODEL" --budget 4 --output "$BENCH_DIR/self" \
  --repo . --revision 78d09ed592488af0bdc264e8bef6ef5ef13697bf \
  --config "$BENCH_DIR/self-config.json" --signals benchmarks/self-signals.json
```

**Public fork.** The pinned Mistune revision checks explicit empty input and the cost of tab processing for ordinary Markdown containing zero tabs.

```bash
git clone https://github.com/yuyongyan29-dev/mistune.git "$BENCH_DIR/mistune-input"
python3 examples/mistune/config.py > "$BENCH_DIR/mistune-config.json"
python3 -m benchmarks.compare --model "$BENCH_MODEL" --budget 4 --output "$BENCH_DIR/mistune" \
  --repo "$BENCH_DIR/mistune-input" --revision f7ec702edfc1ad5579a76f881238841af266d93c \
  --config "$BENCH_DIR/mistune-config.json" --signals benchmarks/mistune-signals.json
```

**Two upstream fixes to one function.** The humanize negative mixed-number issue and integer rounding are triggered at startup and by a separate later event. See the [humanize replay](../examples/humanize/README.md) for three fixed-budget repetitions, patches, and upstream verification.

For another project, supply a local Git repository, full commit SHA, engine-compatible check configuration, and a JSON event array. The runner adds the first `startup` event. Use `null` for one idle slot and a unique `id`, `kind`, and `message` for each event. Messages arrive only in their own slots. The engine shows names of checks in the same edit scope. To test an undisclosed problem, use neutral IDs and verify that the first prompt does not reveal the later input, answer, or fix.

A custom `--repo` schedule may specify a full Git SHA in an event’s `revision` field. The commit must advance the same history and can change only implementation files within the approved scope. All four groups use the same committed tree at that slot, retain their archived workspaces, and keep counting against their original budgets. The full group follows the revision through the controller and rechecks prior behavior. The no-memory group rebuilds the controller. Match the event’s `kind` in the check’s `on` field so that prompt-only groups can see the same issue. [Linkding revision fixture](../examples/linkding_archive/README.md#compare-four-groups-across-a-source-revision)

## What each group receives

| Group | When it calls the model | Information retained |
| --- | --- | --- |
| `full` | The production engine handles signals until it waits or reaches a limit for the slot | Full engine state, including passed regressions, failed attempts, and feedback |
| `once` | One strong prompt at startup | Relevant checks, observations, and editable source, with the same workspace measured afterward |
| `scheduled` | The same strong prompt every slot, including idle slots | Current source, signals, and actual check output for each call, without chat history. Idle slots revisit the startup scope |
| `no_memory` | Start from the first verified tree from the full group, then continue in the same engine | Shares the first repair and calls through that point. Later attempts rebuild engine state from current source. The experiment retains its budget, event position, and pending limit while the group loses regression, failure, and feedback history |

Prompt-only groups may leave the project unchanged. Any returned edits still pass the same editable-scope, protected-path, and edit-count checks before being applied to their isolated workspace. Independent observations record the effects. The full and no-memory groups also use the product's own acceptance gate. Every call uses the same read-only proposal interface with tools disabled. The controller starts verification.

The no-memory group uses the same verified tree after round one. Shared calls count against both groups' budgets and execute once. If the first round fails verification, the comparison is marked ineligible and exits nonzero. Model or sandbox failure also leaves the experiment incomplete.

## Compare prior rejection feedback

The four-way comparison rebuilds the engine for its no-memory group and measures the combined effect of that change. The Zod matched experiment keeps the same controller state and independent checks. It varies only whether the next model call receives the recorded rejection. [Zod paired experiment](../examples/zod_json_schema/README.md#compare-access-to-a-previous-rejection)

## Read results

`result.json` records the starting commit and tree, model and Codex versions, implementation digests, configuration, events, common first-round tree, independent check output after each call, calls per slot, and totals. The saved worktrees are available for further review. A check claiming uncertainty must return an explicit result. If a probe is unavailable or returns unexpected output, the evaluation stops and records the check and output or environment error. That run is excluded from quality comparisons. Inspect the overall and group `status` values before comparing `metrics`. Use `after_first_round_metrics` to compare performance after the shared passing round. A passing check must exit normally and match the exact expected output.

| Metric | How it is counted |
| --- | --- |
| `effective_improvements` | Distinct checks that fail at the start of the current source version and pass at the end. `improved_checks` lists them. Use independent checks for distinct behaviors |
| `regression_transitions` | Per-call pass-to-fail transitions on retained source. Rejected and reverted attempts remain in call records |
| `external_regression_transitions` | Pass-to-fail transitions when the source changes at a scheduled revision slot. `revision_epochs` lists repairs obtained within each committed version |
| `repeated_failed_attempts` | Calls that again fix none of the same nonempty set of failed checks on the same visible source |
| `calls` | The group's actual or shared first-round calls. The budget is a call count with a per-call timeout. It does not measure tokens or price |
| `human_corrections` | An independent reviewer confirms these per group. The automated report keeps `null` until reviewed |

An independent reviewer can use the same criteria across the saved workspaces and round evidence and count each distinct correction once. In `reviews.json`, add one list for each of `full`, `once`, `scheduled`, and `no_memory`. Each entry needs a zero-based `slot` and a concrete `reason`. Deduplicate identical slots and reasons per group. Use `[]` for a reviewed group that needs zero corrections. The following command writes a summary with the review decisions and preserves the original report.

```bash
python3 -m benchmarks.review "$BENCH_DIR/report/result.json" reviews.json
```

Models can return different edits. Repeat the full experiment with the same settings to study consistency, retaining completed results and reasons for incomplete runs. Interpret overlapping checks together when they measure one behavior. The benchmark code and protocol tests establish how results are measured.

### Recorded reference runs

The [reference results](reference-results.json) contain pinned revisions, check digests, events, group call counts, and scores. On the report, BeaverLoop, and Mistune tasks, the full loop repaired two checks in two calls per task. The scheduled prompt repaired two in four calls. The no-memory group also repaired two, while one prompt repaired one. The full loop used fewer calls during idle slots on all three tasks. Long-term quality, human effort, and the net benefit of memory need more evidence. Use the event sequence and implementation digests in the JSON when reproducing a run.

The three public reference results retain the implementation digests from their runs. Metrics after round one were recomputed from saved call and check records. On all three tasks, the full and no-memory groups each made one call and found one additional verified fix after the branch point.

### Linkding across a source revision

In one GPT-6.2 Sol run, all four groups repaired overlapping archive requests at startup. The next commit adopted that fix and reintroduced a bulk retry that rewrote timestamps. All groups received the same commit and two frozen application checks.

| Group | Proposals counted | Calls while idle | Fixed the bulk retry after the commit | Final checks |
| --- | ---: | ---: | --- | ---: |
| `full` | 2 | 0 | Yes | 2/2 |
| `no_memory` | 2 | 0 | Yes | 2/2 |
| `once` | 1 | 0 | No | 1/2 |
| `scheduled` | 4 | 2 | Yes | 2/2 |

The full and no-memory groups shared the initial call, so the run sent eight requests. The new source and the full group’s final candidate each passed 237 upstream tests. The frozen bulk retry check caught the regression. The no-memory group obtained the same results as the full group in this run. Human corrections await independent review. The [recorded evidence](linkding-revision-results.json) also retains an incomplete exploratory run and its differing validation conditions. The eight saved proposals can be replayed with the documented locked dependencies without calling a model.
