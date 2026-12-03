# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop beaver mascot" width="112" align="right">

English · [简体中文](README.zh-CN.md)

BeaverLoop turns reproducible problems in existing software into changes you can review. It checks the project's current behavior, asks Codex, Pi, or OMP for a scoped change in a separate Git worktree, and reruns saved checks before showing you the result.

[Quick start](#quick-start) · [Replay the report example](#replay-the-report-example) · [Before and after](#before-and-after) · [Assistant setup](#use-with-your-assistant) · [Start a local trial](#start-a-local-trial) · [Use your own checks](#use-your-own-checks) · [Review and continue](#review-and-continue) · [Contribute](#contributing)

## Quick start

### Read-only diagnosis

Give your coding assistant [this section of the homepage](https://github.com/yuyongyan29-dev/beaverloop#read-only-diagnosis) and ask from inside the project you want to check.

> Tell me what this project can verify right now. Leave it unchanged.

**Start with the inventory.** Run this full command in the project you want to check before running its tests. It looks up the latest public GitHub release and uses its wheel in a temporary environment on macOS, Linux, and Windows. You need Git, Python 3.11 or later, and uv. Use PowerShell on Windows.

```sh
uv run --no-project --python ">=3.11" python -I -c "
import re, subprocess, sys
from urllib.request import Request, urlopen

releases = 'https://github.com/yuyongyan29-dev/beaverloop/releases'
try:
    with urlopen(releases + '/latest', timeout=15) as response:
        latest = response.geturl()
except OSError as error:
    sys.exit(f'Cannot read the latest BeaverLoop release: {error}')

match = re.fullmatch(re.escape(releases) + r'/tag/(v[0-9]+[.][0-9]+[.][0-9]+)', latest)
if not match:
    sys.exit(f'Cannot identify a public BeaverLoop release. See {releases}')
tag = match[1]
wheel = f'{releases}/download/{tag}/beaverloop-{tag[1:]}-py3-none-any.whl'
try:
    with urlopen(Request(wheel, method='HEAD'), timeout=15):
        pass
except OSError as error:
    sys.exit(f'Cannot verify the installable wheel for {tag}: {error}. See {releases}')
arguments = sys.argv[1:]
if arguments[:1] == ['install']:
    command = ['uv', 'tool', 'install', wheel, *arguments[1:]]
else:
    command = ['uv', 'tool', 'run', '--isolated', '--from', wheel, 'beaverloop', *arguments]
sys.exit(subprocess.call(command))
" inspect . --json
```

The inventory reads the committed version. It lists entry points, test files, candidate checks, and Python architecture findings. At this point zero project tests have run.

You can pass a committed entry file directly, for example `beaverloop inspect server/index.js --json`. The report records it as `selected_entry` and identifies its checkout and revision. When present, `entry_candidate_checks` lists checks linked to that file. `entry_discovery_note` explains gaps in discovery for the entry.

**Run existing offline tests in a temporary copy.** Export the exact commit from the report's `revision` to a temporary directory outside the checkout. Run the project's documented offline test command there, or use the standard runner for a recognized Python `unittest`, `pytest`, or Node.js `node:test` file. If inspection finds no supported checks, report why zero ran. If a candidate is blocked, say what it needs.

Inspection also lists TypeScript suites and type-test files, plus explicit file targets in the root and nested `package.json` files. It reports committed targets, including files named by conditional exports. To run a TypeScript suite, [configure the project's own test command](#use-your-own-checks).

**Report the results in plain language.** Say what the scan found, which tests actually ran and how they turned out, and what remains unconfirmed.

## Before and after

These results come from pinned baselines and independently checked candidates. The links lead to the replay, recorded results, or the source revision used for the trial.

| Case | Before | After | Evidence or replay |
| --- | --- | --- | --- |
| Report export and retry | The CSV columns were out of order. A retry wrote 2 files. | Round 1 fixed the columns and retries still wrote duplicate files. Round 2 returned the first file without rewriting it and passed the original export check. | [Offline replay](#replay-the-report-example) |
| Agent Town session status | Finishing one tool cleared the waiting indicator for another. Ending a session also lost the completion count or hid a task still running. | The first round kept the waiting indicator. The second rechecked it, counted the completion once, and kept the running task visible. | [Replay from the public project entry](examples/agent_town/README.md) |
| Agent Town playback | An empty response and a 503 produced the same message. | The page distinguished failure from an empty list, supported keyboard retry, and sent 1 request while playback was already loading. | [Browser replay](examples/agent_town_replay/README.md) · [Recorded results](examples/agent_town_replay/evidence/results.json) |
| Agent Town reduced motion | The waiting marker bounced every 0.9 s and notices still slid for 0.3 s with reduced motion enabled. | The marker became still and notices appeared and disappeared without sliding. The second round rechecked the marker, and standard motion kept its original behavior. | [Browser replay](examples/agent_town_motion/README.md) |
| Linkding bookmark archive and restore | Repeated requests updated timestamps. After the sequential fixes, an overlapping API request could still overwrite a later title edit. | Single and bulk operations now share a conditional update. Both archive and restore preserve the later edit and avoid a duplicate in incremental sync. All four phases replay from an upgraded and restored SQLite backup. | [Four-phase replay](examples/linkding_archive/README.md) |
| JMESPath lexer | The target function had 22 branch decisions. | The candidate had 17. Before and after, 991 upstream tests passed with the same test skipped. | [Pinned source](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) · [Trial record](https://github.com/yuyongyan29-dev/beaverloop/pull/4) |
| sqlparse statement parsing | 3 upstream tests failed across grouping and transaction statements. | After two rounds, all 480 ordinary test cases passed. The second round reran the first grouping check. | [Replay with the upstream pytest suite](examples/sqlparse/README.md) |
| BeaverLoop's own controller | Later events could omit an earlier regression check, and a routine inspection could go ahead of a runtime error. | The saved run passed both the history and urgent-signal checks. | [Frozen checks](examples/self_host/config.py) · [Recorded results](benchmarks/reference-results.json) |
| Mistune command line | An explicit empty message could fall back to piped text. Tab expansion on ordinary Markdown exceeded the test's limit. | Explicit empty input stayed empty, and the tab-expansion candidate passed the same-input timing check. Both checks passed at the end. | [Frozen checks](examples/mistune/config.py) · [Replay guide](benchmarks/README.md) |
| humanize fractional formatting | 7 of 25 upstream fraction cases failed on the original source. | The complete loop passed all 25 after the two fixes in each of 3 replays. | [Three runs and offline verification](examples/humanize/README.md) |
| Zod JSON Schema export | 4 of 170 upstream export tests failed. | Round 1 passed 169 tests. Round 2 fixed the last string-format case and passed all 170, including the earlier tuple checks. | [Two-round replay](examples/zod_json_schema/README.md) |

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
| [WeChat template and iOS preview](examples/devices/README.md) | The source checkout can batch-check bound text and conditional template nodes at a pinned commit. The isolated iOS simulator rendered a local page and read back a target element. The example documents the separate WeChat simulator click trial and its current verification boundary. |

## Start a local trial

On macOS or Linux, sign in to Codex CLI, Pi, or OMP. To install BeaverLoop, rerun the [quick-start command](#read-only-diagnosis) with `install` in place of `inspect . --json`. Use `install --upgrade` for an existing installation. Then run these commands from the project you want to improve.

```sh
uv tool run --offline beaverloop start
uv tool run --offline beaverloop status --summary
```

These commands use the uv-installed release even if another executable appears first in your shell. To pin a specific version or install in an existing Python virtual environment, download its wheel from [GitHub Releases](https://github.com/yuyongyan29-dev/beaverloop/releases) and pass the file to `uv tool install` or `python -m pip install`. The examples below use `beaverloop` as shorthand for your selected launcher.

For a Linux trial, use your ordinary account and the distribution's Bubblewrap at `/usr/bin/bwrap`. The controller checks whether it can start the isolated environment before running a trial. If that check fails, its error explains the missing condition, and `beaverloop inspect` remains available. Linux project checks see a read-only source snapshot, distribution tools and a private temporary directory.

If you have more than one assistant installed, use `--host pi` or `--host omp` on first start to choose one. The controller puts candidate changes in a separate worktree and stores state outside the original project. Run `beaverloop stop` to stop after the current attempt, then `beaverloop start` to resume with the same state.

For Python complexity work, start a fresh trial with `beaverloop start --focus structure`. It looks for a complex function reached by a passing test, then checks original behavior, the function signature, nearby definitions, and the complexity of any new helpers. The trial can use either unittest or pytest to establish which lines were exercised. To try structure mode alongside an existing trial, use a separate state directory and initialize it with `init . --focus structure`.

This checkout also supports verified Python import decoupling through `--focus structure`. A passing check must call the exported object through the consumer's existing import. Each proposal changes one import and rechecks the call and dependency graph. Follow the [Invoke replay](examples/invoke/README.md) to try it with a custom offline check and a narrow edit scope.

BeaverLoop rechecks accepted structural changes when the project gains commits. The original behavioral test and the accepted decision counts for the target and its extracted helpers remain in the regression checks, even when the next target is another function in the same file.

### Choose what to investigate first

Pass `--focus frontend`, `--focus backend`, `--focus database`, or `--focus architecture` when starting a fresh trial. On an existing trial, run `beaverloop configure --focus architecture` to change the priority for the next proposal in the same worktree. Custom checks can declare one of these directions with `focus`. The original edit scope and regression checks follow the trial.

You can also set the business goal on the first run, for example `beaverloop start --focus backend --goal "Keep a retry from creating a second export"`. The first proposal uses that goal and the trial keeps it when the project gains commits. To create a named trial first, pass the same option to `init`. Use `status --summary` to see the saved goal and `configure --goal` to change it intentionally. Existing edit limits and independent checks still govern proposals.

For one committed entry file, run `beaverloop init path/to/file --goal "Describe the behavior to preserve"`, then `beaverloop start` from the same project. Automatic discovery uses the checks linked to that file and limits edits to the selected file. `status --summary` shows the entry and any reason the trial is inspection-only. If a later commit removes the file, an automatically discovered trial keeps the selection and holds feedback until committed checks can run again. When you supply `--config`, the checks and edit scope you explicitly configured govern execution on later revisions.

For frontend proposals, `frontend_references` accepts up to four paths to existing project design notes, styles, or components. BeaverLoop reads bounded excerpts from the trial snapshot. Referenced files are read-only, including the targets of internal links. Missing references are marked as unconfirmed.

## Use with your assistant

For a one-time diagnosis, follow [Quick start](#quick-start). For ongoing improvement trials, install BeaverLoop first. The [portable skill](skills/beaverloop/SKILL.md) installer uses Node.js 22.20.0 or later and npm. Replace `pi` with `claude-code` or `cursor` for those assistants.

```sh
# Use in this project
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --yes

# Use across your projects
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --global --yes
```

To begin an improvement trial, open a new assistant session in the project and ask it to start a trial in a separate worktree. If inspection found zero candidates, give it a public usage example or a local product entry and ask it to verify one real operation with test data before changing the project. The [Agent Town replay](examples/agent_town/README.md) follows this path.

If an assistant session uses a different uv tool directory, run `uv tool list --show-paths` in the shell where you installed BeaverLoop and give the new session the full path to the executable.

For Codex, you can install the optional plugin and review and enable its session hooks in Codex Hooks settings.

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

With a BeaverLoop installation that supports trial handoff, new trials remember the installation that started them. For an older trial, stop it and restart it with the updated installation from the original project to record that installation. The Codex plugin looks for the same installation among the commands available in the session. If it cannot find a match, it shows the trial state directory and leaves queued signals for the next run. Return to the original project and start BeaverLoop with that installation and the same state directory to continue.

## Use your own checks

Automatic discovery recognizes offline Python standard-library tests, standalone Node built-in tests, and some static HTML forms and fragment links. It checks whether a fragment target or its enclosing elements are hidden in supported cases. Checks that require computed browser styles are skipped. Older trials keep their frozen checks.

BeaverLoop also supports conventional offline pytest suites. `inspect` lists candidates. At startup, the trial runs fixtures and parametrized cases in a read-only snapshot. On Linux it uses the distribution's `/usr/bin/python3` and a frozen copy of the pytest runner. `beaverloop status` reports the collected case count and result per file under `pytest_baseline`. Later rounds must complete the same cases and preserve the test inputs the baseline read. Skips, missing dependencies, and incomplete runs are reported with reasons. The 32-check limit applies to supported checks. For projects that need their own environment or a smaller selection, configure the workflow below.

For an application workflow, copy the [report configuration](examples/report/config.json) outside your checkout. Fill in the goal, allowed paths, and checks for real task entry points. Each check specifies a command, expected standard output, and the events that trigger it. A check must exit successfully and match that output. Use `"on": ["*"]` to run a check at startup and on later events. Once a target check passes, later rounds recheck it when applicable.

Use `edit_paths` to narrow a check's edits within the project allowance. Keep checks and their dependencies outside the writable paths, use test data, and write temporary output under `TMPDIR`.

Verification snapshots preserve committed relative symbolic links that resolve inside the snapshot. The links are read-only. If a check directly names a link, the check also protects its target. A link that leads outside the snapshot or has no resolvable target stops verification and reports its path.

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app --config ~/my-app-trial.json
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
beaverloop --state ~/trial-my-app signal export-284 report.retry 'A retry wrote two files for one export'
```

Give each real event a stable ID so retries of the same event are deduplicated. The [Linkding replay](examples/linkding_archive/README.md) shows how to follow the same bookmark through an application request, an incremental query, a database migration, and backup restoration.

## Review and continue

- Use `beaverloop configure --add-check /path/to/check.json` when you discover another behavior to verify. The file holds one object in the same form as a `checks` entry. Use a new check ID, then queue a signal that matches its `on` value. A native pytest check first seals its cases and inputs against the committed project. Accepted rounds, previously frozen checks and the approved edit scope carry forward.
- Use `status` to see the trial worktree, baseline evidence, verified checks, pending rounds, and model calls. `status --summary` shows each check's last result, the event that produced it, and any missing evidence, including trials that made no changes. With BeaverLoop v0.3.5 or later, use `beaverloop review 1` (or `beaverloop --state ~/trial-my-app review 1` for the example above) to read the first round’s saved before-and-after file contents, signal, and check outputs. It reads that round’s own evidence and preserves its review status. With v0.3.4, use `status` for recorded results and inspect the trial worktree for the current diff. Use `accept 1` to mark a round reviewed or `reject 1 --reason '…'` to remove it and replay applicable later rounds. If a replay is blocked, `status --summary` shows the changed file or failed check, and `status` keeps the observed result under `replay_failure`.
- The default review limit is three pending rounds. Repeated failures cool down, and changes that repeatedly break earlier checks in overlapping files pause the controller. Use `resume` after reviewing the reason. An interrupted verification resumes from its saved attempt. Set a budget with `configure --daily-calls 3 --max-pending 2`. After the model budget is exhausted, a confirmed failure remains queued for a proposal while other signals can finish their offline checks. If the selected coding assistant is missing, verified failures wait for it on the same queue and independent checks can still finish.
- Checks can refer to reusable `cases` for retries, explicit empty values, latency, form navigation, and empty states. Use `status-motion` for notifications or [`keyboard-motion`](examples/animate_css/README.md) for keyboard playback. Use `related` to recheck similar entry points and `area` plus `preview` to review an offline before-and-after HTML preview. Use `preview 1` after the candidate passes. Open the preview file in a browser. Each version can use the full window width for comparison at the same breakpoint. The side-by-side mode stacks on narrow screens. Tab and arrow keys switch between versions and preserve each version's expanded state. Project scripts stay disabled.
- When the source gains commits, the watcher can start a new worktree and carry forward repeatable regressions, feedback, and the current day's usage. Pending review or manual edits can hold the transition. If a new revision makes earlier evidence uncertain, the status lists checks awaiting fresh evidence. A check that passes again on the committed baseline protects later changes even if no patch was needed. An explicit historical commit pins the starting point. While the local controller is running, both pinned and following trials can run scheduled checks once per UTC day after the start date. A worktree handoff keeps today's check due or already completed. Use an explicit old state directory to review or export historical rounds.
- `host` selects Codex, Pi, or OMP and `model` selects an available model in that host. The assistants return text edits, and the controller executes the independent checks. `max_calls_per_day` uses UTC and `agent_timeout` limits proposal time. Use test data and a small source scope.
- Use `configure --host pi --model <available-model>` to select the next proposal's assistant and model in the current trial. To keep the current assistant, use only `--model`. Switching assistants without a model uses the new assistant's default. Saved checks, review and usage carry forward. Use `status --summary` to see the next selection.
- Use `export <new-directory>` to write reviewed rounds as local commits in a separate copy. Use the [delivery and rollback guide](examples/deployment/README.md) for supported deployment gateways. Sending changes to a fork through `publish-pr` and publishing a release require authorization for the named repository.
- Add `start --github owner/repo` to read labeled issues and failed checks for the source repository. The poll runs every five minutes and deduplicates repeated issue contents and check attempts. Use `issue owner/repo number` to read one issue. The release command rechecks the reviewed commit and required checks before publication.

## Replay the report example

Run the offline report replay from a fresh checkout or an extracted [source distribution](https://github.com/yuyongyan29-dev/beaverloop/releases/latest). It checks normal export and retry on the original source and after each of the two saved patches. If you have extracted the source distribution, run the last command below from its root. Use `py -3` if that is your Python launcher on Windows.

```sh
git clone https://github.com/yuyongyan29-dev/beaverloop.git
cd beaverloop
python3 examples/report/replay.py
```

To generate two fresh proposals, sign in to Codex CLI, Pi, or OMP on macOS and run this from the repository root.

```sh
uv run --no-project --with . python examples/report/run_demo.py
```

Codex is the default. Use `--host pi` or `--host omp` to choose the assistant. Add `--model <available-model>` to select a model. The demo creates a temporary repository and trial worktree and prints their location. [Original trial](https://github.com/yuyongyan29-dev/beaverloop/pull/36)

## Contributing

Start with [the contribution guide](CONTRIBUTING.md) for public reproductions, verification, and the merge process. Include a small reproducible example, your version, and the expected output when [reporting a usage problem](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.yml).

Open a pull request from a fork branch based on current `main`. Include the before-and-after behavior, the checks you ran, and any coverage gaps. Use public test data and keep credentials and private project files out of reproductions.

```sh
python -m pip install . mypy ruff
python -m mypy src
python -m ruff check
python -m unittest discover -s tests -v
```

Continuous integration tests the first install on macOS, Linux, and Windows. To replay that check locally, install `uv` and `hatchling` in the development environment and set `BEAVERLOOP_UV_SMOKE=1` when running the tests.

BeaverLoop uses its own maintenance loop to check code debt and review evidence. A repeated cleanup links to the original request in the maintenance summary and the run moves on to the next candidate. For a local trial of this repository with its GitHub origin configured, use `beaverloop start --github yuyongyan29-dev/beaverloop`. Stop a running local trial before restarting it with GitHub polling enabled. [Maintenance guide (简体中文)](maintenance/README.md) · [Product requirements](PRD.md) · [MIT license](LICENSE)
