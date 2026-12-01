# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop beaver mascot" width="112" align="right">

English · [简体中文](README.zh-CN.md)

BeaverLoop turns reproducible problems in existing software into changes you can review. It checks the project's current behavior, asks Codex or Pi for a scoped change in a separate Git worktree, and reruns saved checks before showing you the result.

[Quick start](#quick-start) · [Before and after](#before-and-after) · [Assistant setup](#use-with-your-assistant) · [Review and continue](#review-and-continue) · [Contribute](#contributing)

## Quick start

**Inspect your own project.** With Git, Python 3.11 or later, and uv installed, run this in a Git checkout on macOS, Linux, or Windows. It uses the published release in an isolated environment and requires no model account.

```sh
uvx --isolated --from https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl beaverloop inspect .
```

Inspection reads committed source and reports recognized entry points, test files, candidate checks, and Python architecture findings. Candidates still need to run before they count as verified. Add `--json` for output a tool or assistant can read.

**Replay two rounds without a model.** From a fresh checkout of this repository, run the report sample. Use `py -3` if that is your Python launcher on Windows.

```sh
git clone https://github.com/yuyongyan29-dev/beaverloop.git
cd beaverloop
python3 examples/report/replay.py
```

[Start a local trial](#start-a-local-trial) · [Use a check from your own application](#use-your-own-checks)

## Before and after

These results come from pinned baselines and independently checked candidates. The links lead to the replay, recorded results, or the source revision used for the trial.

| Case | Before | After | Evidence or replay |
| --- | --- | --- | --- |
| Report export and retry | The CSV columns were out of order. A retry wrote 2 files. | Round 1 fixed the columns and retries still wrote duplicate files. Round 2 returned the first file without rewriting it and passed the original export check. | [Offline replay](#replay-the-report-example) |
| Agent Town playback | An empty response and a 503 produced the same message. | The page distinguished failure from an empty list, supported keyboard retry, and sent 1 request while playback was already loading. | [Browser replay](examples/agent_town_replay/README.md) · [Recorded results](examples/agent_town_replay/evidence/results.json) |
| Agent Town reduced motion | The waiting marker bounced every 0.9 s and notices still slid for 0.3 s with reduced motion enabled. | The marker became still and notices appeared and disappeared without sliding. The second round rechecked the marker, and standard motion kept its original behavior. | [Browser replay](examples/agent_town_motion/README.md) |
| Linkding bookmark archive and restore | Repeated requests updated timestamps, so incremental sync received the same bookmark again. | Single and bulk operations updated only records whose state changed. The trial also verified migration from an older SQLite database and replay after restoring a backup. | [Three-phase replay](examples/linkding_archive/README.md) |
| JMESPath lexer | The target function had 22 branch decisions. | The candidate had 17. Before and after, 991 upstream tests passed with the same test skipped. | [Pinned source](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) · [Trial record](https://github.com/yuyongyan29-dev/beaverloop/pull/4) |
| sqlparse statement parsing | 3 upstream tests failed across grouping and transaction statements. | After two rounds, all 480 ordinary test cases passed. The second round reran the first grouping check. | [Replay with the upstream pytest suite](examples/sqlparse/README.md) |
| BeaverLoop's own controller | Later events could omit an earlier regression check, and a routine inspection could go ahead of a runtime error. | The saved run passed both the history and urgent-signal checks. | [Frozen checks](examples/self_host/config.py) · [Recorded results](benchmarks/reference-results.json) |
| Mistune command line | An explicit empty message could fall back to piped text. Tab expansion on ordinary Markdown exceeded the test's limit. | Explicit empty input stayed empty, and the tab-expansion candidate passed the same-input timing check. Both checks passed at the end. | [Frozen checks](examples/mistune/config.py) · [Replay guide](benchmarks/README.md) |
| humanize fractional formatting | 7 of 25 upstream fraction cases failed on the original source. | The complete loop passed all 25 after the two fixes in each of 3 replays. | [Three runs and offline verification](examples/humanize/README.md) |

### Benchmark replays

The report, BeaverLoop, and Mistune [reference replays](benchmarks/reference-results.json) each recorded the results below under a fixed signal sequence and call budget. Each repair counts one distinct check that failed at the baseline and passed at the end.

| Strategy | Checks repaired per task | Proposal calls per task |
| --- | ---: | ---: |
| Complete loop | 2 | 2 |
| Scheduled prompt | 2 | 4 |
| Loop without cross-round memory | 2 | 2 |
| One prompt | 1 | 1 |

The scheduled prompt also called the model in slots with no new signal. The complete loop and the loop without memory shared their first successful round, with that call counted for both. The comparison measures calls and passing checks. The observed results leave the effect of memory on long-term quality open. [Method and reproduction](benchmarks/README.md)

### Platform checks

| Environment | Verified behavior |
| --- | --- |
| [Extension popup](examples/extension/README.md) | A temporary Chromium profile loaded the static extension and read the expected popup text. |
| [macOS desktop](examples/platforms/README.md) | The probe toggled a native checkbox, read its state, and reported task time and peak process memory. |
| [WeChat template and iOS preview](examples/devices/README.md) | Frozen checks compile and read bound WeChat template text. The isolated iOS simulator rendered a local page and read back a target element. The example documents the separate WeChat simulator click trial and its current verification boundary. |

## Start a local trial

On macOS, sign in to Codex CLI or Pi and run these commands from the Git project you want to improve.

```sh
uv tool install https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl
uv tool run --offline beaverloop start
uv tool run --offline beaverloop status --summary
```

The last two commands use the uv-installed release even if another executable appears first in your shell. Add `--upgrade` to the install command when updating. With an existing Python virtual environment, you can install the same URL with `python -m pip install` and use that interpreter to run `python -I -m self_improve`. The examples below use `beaverloop` as shorthand for your selected launcher.

If both assistants are installed, append `--host pi` on first start to choose Pi. The controller puts candidate changes in a separate worktree and stores state outside the original project. Run `beaverloop stop` to stop after the current attempt, then `beaverloop start` to resume with the same state.

For Python complexity work, start a fresh trial with `beaverloop start --focus structure`. It looks for a complex function reached by a passing test, then checks original behavior, the function signature, nearby definitions, and the complexity of any new helpers. A source installation can use either unittest or pytest to establish which lines were exercised. To try structure mode alongside an existing trial, use a separate state directory and initialize it with `init . --focus structure`.

## Use with your assistant

Install BeaverLoop first. The [portable skill](skills/beaverloop/SKILL.md) installer uses Node.js 22.20.0 or later and npm. Replace `pi` with `claude-code` or `cursor` for those assistants.

```sh
# Use in this project
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --yes

# Use across your projects
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --global --yes
```

Open a new assistant session in the project and ask it to inspect with BeaverLoop and say which checks ran. To continue, ask it to start an improvement trial in a separate worktree. Assistants with a shell can also use the inspection command directly with `--json`.

For Codex, you can install the optional plugin and review and enable its session hooks in Codex Hooks settings.

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

## Use your own checks

Automatic discovery recognizes offline Python standard-library tests, standalone Node built-in tests, and some static HTML forms and fragment links. It checks whether a fragment target or its enclosing elements are hidden in supported cases. Checks that require computed browser styles are skipped. Older trials keep their frozen checks.

A source installation also supports conventional offline pytest suites. `inspect` lists candidates. At startup, the trial runs fixtures and parametrized cases in a read-only snapshot. `beaverloop status` reports the collected case count and result per file under `pytest_baseline`. Later rounds must complete the same cases and preserve the test inputs the baseline read. Skips, missing dependencies, and incomplete runs are reported with reasons. The 32-check limit applies to supported checks. For projects that need their own environment or a smaller selection, configure the workflow below.

For an application workflow, copy the [report configuration](examples/report/config.json) outside your checkout. Fill in the goal, allowed paths, and checks for real task entry points. Each check specifies a command, expected standard output, and the events that trigger it. A check must exit successfully and match that output. Use `"on": ["*"]` to run a check at startup and on later events. Once a target check passes, later rounds recheck it when applicable.

Use `edit_paths` to narrow a check's edits within the project allowance. Keep checks and their dependencies outside the writable paths, use test data, and write temporary output under `TMPDIR`.

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app --config ~/my-app-trial.json
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
beaverloop --state ~/trial-my-app signal export-284 report.retry 'A retry wrote two files for one export'
```

Give each real event a stable ID so retries of the same event are deduplicated. The [Linkding replay](examples/linkding_archive/README.md) shows how to follow the same bookmark through an application request, an incremental query, a database migration, and backup restoration.

## Review and continue

- Use `status` to see the trial worktree, baseline evidence, verified checks, pending rounds, and model calls. Review changes in that worktree. Use `accept 1` to mark a round reviewed or `reject 1 --reason '…'` to remove it and replay applicable later rounds.
- The default review limit is three pending rounds. Repeated failures cool down, and changes that repeatedly break earlier checks in overlapping files pause the controller. Use `resume` after reviewing the reason. An interrupted verification resumes from its saved attempt. Set a budget with `configure --daily-calls 3 --max-pending 2`.
- Checks can refer to reusable `cases` for retries, explicit empty values, latency, form navigation, and empty states. A current source installation also includes `status-motion`. Use `related` to recheck similar entry points and `area` plus `preview` to review an offline before-and-after HTML preview. Use `preview 1` after the candidate passes. The preview supports native HTML interaction, and project scripts are disabled.
- When the source gains commits, the watcher can start a new worktree and carry forward repeatable regressions, feedback, and the current day's usage. Pending review or manual edits can hold the transition. An explicit historical commit pins the starting point. Use an explicit old state directory to review or export historical rounds.
- `host` selects Codex or Pi and `model` selects an available model in that host. The assistants return text edits, and the controller executes the independent checks. `max_calls_per_day` uses UTC and `agent_timeout` limits proposal time. Use test data and a small source scope.
- Use `export <new-directory>` to write reviewed rounds as local commits in a separate copy. Use the [delivery and rollback guide](examples/deployment/README.md) for supported deployment gateways. Sending changes to a fork through `publish-pr` and publishing a release require authorization for the named repository.
- Add `start --github owner/repo` to read labeled issues and failed checks for the source repository. The poll runs every five minutes and deduplicates repeated issue contents and check attempts. Use `issue owner/repo number` to read one issue. The release command rechecks the reviewed commit and required checks before publication.

## Replay the report example

The [quick-start replay](#quick-start) runs the real report command against the original source and each of two saved patches. It checks both normal export and the retry path after each patch.

To generate two fresh proposals, sign in to Codex CLI or Pi on macOS and run this from the repository root.

```sh
uv run --no-project --with . python examples/report/run_demo.py
```

Codex is the default. Add `--host pi` to use Pi, or `--model <available-model>` to choose a model explicitly. The demo creates a temporary repository and trial worktree and prints their location. [Original trial](https://github.com/yuyongyan29-dev/beaverloop/pull/36)

## Contributing

Start with [the contribution guide](CONTRIBUTING.md) for public reproductions, verification, and the merge process. Include a small reproducible example, your version, and the expected output when [reporting a usage problem](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.yml).

Open a pull request from a fork branch based on current `main`. Include the before-and-after behavior, the checks you ran, and any coverage gaps. Use public test data and keep credentials and private project files out of reproductions.

```sh
python -m pip install . mypy ruff
python -m mypy src
python -m ruff check
python -m unittest discover -s tests -v
```

BeaverLoop uses its own maintenance loop to check code debt and review evidence. For a local trial of this repository with its GitHub origin configured, use `beaverloop start --github yuyongyan29-dev/beaverloop`. Stop a running local trial before restarting it with GitHub polling enabled. [Maintenance guide](maintenance/README.md) · [Product requirements](PRD.md) · [MIT license](LICENSE)
