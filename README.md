# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop beaver mascot" width="112" align="right">

English · [简体中文](README.zh-CN.md)

Install BeaverLoop to let your agent keep improving a project toward a goal you give it. Your agent proposes changes in an isolated checkout. BeaverLoop verifies each change independently and reruns earlier checks in later rounds.

[Quick start](#quick-start) · [Read-only diagnosis](#read-only-diagnosis) · [Before and after](#before-and-after) · [Use your own checks](#use-your-own-checks) · [Review and continue](#review-and-continue) · [Contribute](#contributing)

## Quick start

### Use with your assistant

**Codex plugin**

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

Review and enable the session hooks in Codex Hooks settings to continue trials from a session.

**Portable skill**

Install in the root of the project. This example uses Pi. Replace `pi` with `claude-code` for Claude Code, `cursor` for Cursor, or `universal` for Oh My Pi. The installer needs Node.js 22.20.0 or later and npm.

```sh
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --yes
```

Add `--global` to use the skill across projects. See the [skill instructions](skills/beaverloop/SKILL.md).

### Give your agent a goal

Open a new agent session in the Git project you want it to improve. For example, ask:

> Use BeaverLoop to keep improving report export in this project. Start by reproducing the duplicate files created on retry. Try a fix in an isolated checkout and verify it independently. Keep using that checkout for later rounds when there is another verifiable issue, rerun earlier checks, and leave each round for review.

Continuous trials run on macOS and Linux with Git, Python 3.11 or later, uv, and a signed-in Codex CLI, Pi, or Oh My Pi to propose changes. The skill can be installed in several agents; a continuous trial calls the supported assistant you select. Your agent can install the local runner from the skill instructions. Linux also needs [Bubblewrap](#start-a-local-trial). If discovery finds no usable check, give the agent a real workflow or a repeatable check.

## Read-only diagnosis

For a one-time check before installing, start with a read-only diagnosis.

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

You can pass a committed entry file directly, for example `beaverloop inspect server/index.js --json`. The report records it as `selected_entry` and identifies its checkout and revision. When present, `entry_candidate_checks` lists checks linked to that file. `entry_discovery_note` explains gaps in discovery for the entry. If no supported test imports a selected Python file directly, short import chains can nominate pytest suites. The trial checks whether a test actually calls into the file before using it as evidence. The edit scope remains that one file.

**Run existing offline tests in a temporary copy.** Export the exact commit from the report's `revision` to a temporary directory outside the checkout. Run the project's documented offline test command there, or use the standard runner for a recognized Python `unittest`, `pytest`, or Node.js `node:test` file. If inspection finds no supported checks, report why zero ran. If a candidate is blocked, say what it needs.

When no automatic check qualifies, the inspection can name excluded Node.js tests and the import or construct it encountered. Use the documented offline command in the temporary copy, then [configure that check](#use-your-own-checks) to use it in later rounds.

Inspection also lists TypeScript suites and type-test files, plus explicit file targets in the root and nested `package.json` files. It reports committed targets, including files named by conditional exports. Self-contained TypeScript `node:test` suites can run automatically on Node.js 22.18 or later. They use file extensions in relative imports and syntax supported by native type stripping. Configure the project's own test command for other runners, type-only checks, JSX, decorators, path aliases or external dependencies. [Custom checks](#use-your-own-checks) · [Node.js TypeScript support](https://nodejs.org/docs/latest-v22.x/api/typescript.html#type-stripping)

For offline Node.js checks, discovery follows committed relative imports through local implementation and test helpers. Selecting an entry permits edits to that file even when a test reaches it indirectly. For a whole-project trial, each check’s edit scope comes from its directly imported implementation files. Test helpers and assertions stay read-only. Whole `import type` and `export type` declarations are excluded from runtime discovery. Value imports still need supported dependencies. Discovery also supports committed standalone scripts such as `qa/verify-total.ts` that use synchronous methods from `node:assert/strict` and have no external dependencies. BeaverLoop confirms a pass only after an assertion method succeeds. A script that finishes without a successful assertion is unconfirmed.

**Report the results in plain language.** Say what the scan found, which tests actually ran and how they turned out, and what remains unconfirmed.

## Before and after

These results come from pinned baselines and independently checked candidates. The links lead to the replay, recorded results, or the source revision used for the trial.

| Case | Before | After | Evidence or replay |
| --- | --- | --- | --- |
| Report export and retry | The CSV columns were out of order. A retry wrote 2 files. | Round 1 fixed the columns and retries still wrote duplicate files. Round 2 returned the first file without rewriting it and passed the original export check. | [Offline replay](#replay-the-report-example) |
| Agent Town session status | Finishing one tool cleared the waiting indicator for another. Ending a session also lost the completion count or hid a task still running. | The first round kept the waiting indicator. The second rechecked it, counted the completion once, and kept the running task visible. | [Replay from the public project entry](examples/agent_town/README.md) |
| Agent Town playback | An empty response and a 503 produced the same message. | The page distinguished failure from an empty list, supported keyboard retry, and sent 1 request while playback was already loading. | [Browser replay](examples/agent_town_replay/README.md) · [Recorded results](examples/agent_town_replay/evidence/results.json) |
| Agent Town reduced motion | The waiting marker bounced every 0.9 s and notices still slid for 0.3 s with reduced motion enabled. | The marker became still and notices appeared and disappeared without sliding. The second round rechecked the marker, and standard motion kept its original behavior. | [Browser replay](examples/agent_town_motion/README.md) |
| Agent Town report drawer | Enter opened the drawer with focus left on the toolbar. Escape lost the return path. | Two rounds moved focus into the drawer and back to the report button. An extra check caught a candidate that stole focus with the drawer already closed. | [Browser replay](examples/agent_town_replay/README.md#replay-keyboard-focus-in-the-report-drawer) |
| Linkding bookmark archive and restore | Repeated requests updated timestamps. After the sequential fixes, an overlapping API request could still overwrite a later title edit. | Single and bulk operations now share a conditional update. Both archive and restore preserve the later edit and avoid a duplicate in incremental sync. All four phases replay from an upgraded and restored SQLite backup. | [Four-phase replay](examples/linkding_archive/README.md) |
| JMESPath lexer | The target function had 22 branch decisions. | The candidate had 17. Before and after, 991 upstream tests passed with the same test skipped. | [Pinned source](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) · [Trial record](https://github.com/yuyongyan29-dev/beaverloop/pull/4) |
| sqlparse statement parsing | 3 upstream tests failed across grouping and transaction statements. | After two rounds, all 480 ordinary test cases passed. The second round reran the first grouping check. | [Replay with the upstream pytest suite](examples/sqlparse/README.md) |
| decamelize separator behavior | Two controlled regressions broke the default separator and lowercased a custom separator. 13 of 32 upstream tests passed. | Round 1 restored the default and passed 26 tests. Round 2 preserved the custom separator and rechecked the default. All 32 passed. | [Replay with the upstream Node.js suite](examples/decamelize/README.md) |
| BeaverLoop's own controller | Later events could omit an earlier regression check, and a routine inspection could go ahead of a runtime error. | The saved run passed both the history and urgent-signal checks. | [Frozen checks](examples/self_host/config.py) · [Recorded results](benchmarks/reference-results.json) |
| BeaverLoop's offline review | The same page showed desktop navigation in the 901 px pane and hid it in the 900 px pane. | In a local trial, round 1 replayed the equal-width fix. In round 2, Sol restored the high-contrast divider while BeaverLoop reran the equal-width check. Chromium and WebKit both displayed the same layout. | [Browser regression tests](tests/browser/test_preview_browser.py) |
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

The Linkding comparison also tested a source update that adopted the first fix and introduced a new bulk retry regression. The complete loop and the no-memory group each repaired it in two total calls. The scheduled prompt used four calls. [Results by group and reproduction](benchmarks/README.md#linkding-across-a-source-revision)

A matched Zod experiment varied only whether the model saw the last rejection. Each group repaired the issue in one call in both pairs. All four candidates passed the same 170 upstream tests. [Paired results and reproduction](examples/zod_json_schema/README.md#compare-access-to-a-previous-rejection)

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

If you have more than one assistant installed, use `--host pi` or `--host omp` on first start to choose one. Starting in BeaverLoop v0.3.12, each new trial checks out only the selected commit outside the original project. The source repository gets no new linked worktree or branch. Existing trials can continue from their linked worktrees. A continuing trial retains up to three checkouts. Archive an older checkout and keep its state to continue to another revision. Run `beaverloop stop` to stop after the current attempt, then `beaverloop start` to resume with the same state.

For Python complexity work, start a fresh trial with `beaverloop start --focus structure`. It looks for a complex function reached by a passing test, then checks original behavior, the function signature, nearby definitions, and the complexity of any new helpers. The trial can use either unittest or pytest to establish which lines were exercised. To try structure mode alongside an existing trial, use a separate state directory and initialize it with `init . --focus structure`.

This checkout also supports verified Python import decoupling through `--focus structure`. A passing check must call the exported object through the consumer's existing import. Each proposal changes one import and rechecks the call and dependency graph. Follow the [Invoke replay](examples/invoke/README.md) to try it with a custom offline check and a narrow edit scope.

BeaverLoop rechecks accepted structural changes when the project gains commits. The original behavioral test and the accepted decision counts for the target and its extracted helpers remain in the regression checks, even when the next target is another function in the same file.

Local proposals and independent checks share one execution slot and run at reduced priority. If the slot is occupied, the signal stays queued without consuming a model call. They require at least 5 GiB free on the temporary volume throughout and stop if available space falls by 2 GiB. A private iOS Simulator preview has a 4 GiB allowance for cold-start disk use and the same 5 GiB free-space floor.

### Choose what to investigate first

Pass `--focus frontend`, `--focus backend`, `--focus database`, or `--focus architecture` when starting a fresh trial. On an existing trial, run `beaverloop configure --focus architecture` to change the priority for the next proposal in the same checkout. You can combine `--focus` with `--model`, the goal, or limits in the same command. Custom checks can declare one of these directions with `focus`. The original edit scope and regression checks follow the trial.

You can also set the business goal on the first run, for example `beaverloop start --focus backend --goal "Keep a retry from creating a second export"`. The first proposal uses that goal and the trial keeps it when the project gains commits. To create a named trial first, pass the same option to `init`. Use `status --summary` to see the saved goal and `configure --goal` to change it intentionally. Existing edit limits and independent checks still govern proposals.

With BeaverLoop v0.3.6 or later, start from a committed entry file with `beaverloop start path/to/file --goal "Describe the behavior to preserve"`. The path can point to a different checkout. Run `beaverloop status --summary` from that checkout to see the entry and any reason the trial is inspection-only. If a trial already uses another entry, start with a fresh directory using `beaverloop --state /path/to/new-trial start path/to/file` and use the same state path for subsequent commands. Earlier releases that support entry files use `init path/to/file` followed by `start` from the checkout.

Automatic discovery uses the checks linked to the selected entry file and limits edits to that file. If a later commit removes it, an automatically discovered trial keeps the selection and holds feedback until committed checks can run again. When you supply `--config` to `init`, the checks and edit scope you explicitly configured govern execution on later revisions. The background controller follows later revisions. Use `beaverloop run` to follow them before processing the queue from the terminal.

`inspect` lists candidates that fit the proposal budget and reports skipped oversized checks. Run the checks independently before treating them as evidence.

After upgrading, use `start` or `run` on the existing inspection-only trial. The controller retries automatic discovery for the selected entry at its recorded revision. It can resume the original signals in the same checkout. If no check is available, add the first independent check with `beaverloop configure --add-check /path/to/check.json` on the same trial. Set the check's `on` to match the original queued signal. If you set `edit_paths`, include the selected file. Keep the check driver separate from that file so the driver stays read-only. The check, goal, and edit scope follow the entry across source revisions. For a custom trial covering several files, specify its scope and checks with `init --config`.

From a registered BeaverLoop checkout, the usual commands such as `status`, `signal`, and `start` use the existing trial and its active successor. To view or review a historical round, pass its exact `--state`. After upgrading an older named trial, run `start` once with its original `--state` to register that checkout.

For frontend proposals, `frontend_references` accepts up to four paths to existing project design notes, styles, or components. BeaverLoop reads bounded excerpts from the trial snapshot. Referenced files are read-only, including the targets of internal links. Missing references are marked as unconfirmed.

## Codex session hooks

If a new assistant session cannot find the BeaverLoop installation you want to use, run `uv tool list --show-paths` in the shell where you installed it and give the assistant the absolute path to the executable. If uv lists a relative path, resolve it in that shell first.

In a session bound to a trial, the stop hook can ask Codex to run the active trial once when it has queued feedback, an eligible new commit, or pytest checks ready after an installation repair or verifier upgrade. These checks can start with an empty queue. An unresolved attempt stays quiet in later sessions until the verifier, trial snapshot, or UTC date changes. You can also run the trial explicitly to retry a temporary failure. This also works after the original checkout is archived. The hook verifies the active trial with its recorded BeaverLoop installation. An active pause or a running controller leaves the queue for that trial. The hook waits on signals already blocked by the recorded proposal host, daily limit, or pytest revalidation. It can still continue independently runnable checks. A new pytest environment or a later UTC day can make a held check eligible to retry. Use `status --summary` to read the active checkout. Run `git -C <active-worktree> diff` to see its edits, and pass the worktree's parent directory to `--state` for `review`, `preview`, `accept`, or `reject`. Plain `git diff` stays with the worktree the session opened.

The hook stays quiet when the controller's readiness check cannot start the verification sandbox. The Codex tool sandbox can also reject a run after the hook reports readiness. In that case, BeaverLoop reports the restriction before switching revisions and preserves the queue. Use the regular-terminal command in the hook message from the source project to continue the same trial. Codex can still read the trial status.

Trials record which BeaverLoop installation to use for Codex controls. If you move BeaverLoop to a new tool directory or virtual environment, stop the controller and run `start` with the new launcher from the original project. Use the same trial state directory. This updates the active trial's installation and continues its queued signals. An already-bound Codex session can still read its historical checkout. For active-trial controls, it looks for the recorded installation in absolute directories from the current session’s `PATH` and uv tool settings. If the session cannot find it, resume from the original project using the full launcher path and the same `--state` directory.

## Use your own checks

Automatic discovery recognizes offline Python standard-library tests, standalone Node built-in tests, and some static HTML forms and fragment links. It checks whether a fragment target or its enclosing elements are hidden in supported cases. Checks that require computed browser styles are skipped. Older trials keep their frozen checks.

BeaverLoop also supports conventional offline pytest suites. `inspect` lists candidates. At startup, the trial runs fixtures and parametrized cases in a read-only snapshot. On Linux it uses the distribution's `/usr/bin/python3` and a frozen copy of the pytest runner. `beaverloop status` reports the collected case count and result per file under `pytest_baseline`. Later rounds must complete the same cases and preserve the test inputs the baseline read. Skips, missing dependencies, and incomplete runs are reported with reasons. The 32-check limit applies to supported checks. For projects that need their own environment or a smaller selection, configure the workflow below.

If startup reports an unusable pytest dependency, [install the wheel in its own environment](#start-a-local-trial) and use `beaverloop run` from the original project with the same state directory. If every check in a repair trial is a pytest check that failed to collect cases because of the installation, BeaverLoop freezes the first inventory and retries the original signals in the existing worktree. Previously frozen inventories follow the regular revalidation path. If only some checks still have no inventory, keep that trial and use a new state directory to configure and run those checks. If a structure trial never created its structural check, use a new state directory with `start --focus structure`.

For an application workflow, copy the [report configuration](examples/report/config.json) outside your checkout. Fill in the goal, allowed paths, and checks for real task entry points. Each check specifies a command, expected standard output, and the events that trigger it. A pass requires exit code 0 and an exact match for the entire standard output, including the final newline. Use `"on": ["*"]` to run a check at startup and on later events. Once a target check passes, later rounds recheck it when applicable.

For a verifier that can report missing prerequisites, set `"inconclusive_exit": 77` and use this output convention:

| Outcome | What the command returns |
| --- | --- |
| Passed | Print `PASS` with a newline if you configured `"stdout": "PASS\n"`, and exit 0. Send extra logs to standard error so they do not change the matching output. |
| Behavior failed | Put `FAIL ` at the start of standard output, followed by a stable assertion message, and exit 1. Keep timestamps and other changing values out of both output streams so the repeat can confirm the same failure. |
| Unconfirmed | For missing fixtures, dependencies, or other setup errors, explain the reason on standard error and exit 77. Read the recorded outcome in `beaverloop status` before requesting a proposal. |

For a command verifier that starts a local mock HTTP server, set `"requires_loopback": true` on that check. Run the server and client in the same check on Linux. Bubblewrap creates a separate network namespace for the command, with its own loopback interface. The same output rules apply. Environments without isolated loopback, including macOS, report the check as unconfirmed. Do not use host service addresses or production data for these checks. [Bubblewrap network namespace setup](https://github.com/containers/bubblewrap/blob/main/bubblewrap.c)

Use `edit_paths` to narrow a check's edits within the project allowance. Keep checks and their dependencies outside the writable paths, use test data, and write temporary output under `TMPDIR`. An existing text file up to 250,000 UTF-8 bytes can be proposed for an explicit command check that lists only that exact path in `edit_paths`. The project allowance and frozen verification still apply. Other proposal scopes retain their existing size limits.

Verification snapshots preserve committed relative symbolic links that resolve inside the snapshot. The links are read-only. If a check directly names a link, the check also protects its target. A link that leads outside the snapshot or has no resolvable target stops verification and reports its path.

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app --config ~/my-app-trial.json
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
beaverloop --state ~/trial-my-app signal export-284 report.retry 'A retry wrote two files for one export'
```

If an existing **whole-project trial** is inspection-only, apply this first configuration with `beaverloop --state ~/trial-my-app configure --initial-config ~/my-app-trial.json`. The background controller picks up the checks. If it is stopped, use `beaverloop --state ~/trial-my-app run`. Review the configuration’s `allow` paths before applying it. Write paths and patterns relative to the project root. At least one check must be associated with a readable, editable source file in the project's allowance. To create a file, name its path explicitly under a directory. Escape glob characters in literal names, for example `app/[[]id]/page.tsx` for `app/[id]/page.tsx`. Match each initial check's `on` to a queued signal you want it to verify. The original checkout, queued signals, and any goal you explicitly set carry forward. Existing runtime settings carry forward unless the configuration supplies new values. A trial started at a single file uses [the selected-entry instructions](#start-a-local-trial).

Give each real event a stable ID. A linked trial remembers received IDs across source revisions, so a retry from either the original session or the active checkout keeps the original delivery. Use a new ID for a distinct event. Older trials can recover IDs from earlier trial directories that are still available. The [Linkding replay](examples/linkding_archive/README.md) shows how to follow the same bookmark through an application request, an incremental query, a database migration, and backup restoration.

## Review and continue

- For a visual round, add `--reason` to `accept 1` to save a design choice the user explicitly confirmed. `status` records visual acceptance and rejection reasons in `review_feedback`, with the source commit, round, check, and area. Later proposals receive the reasons for their own `area`, even after changing assistants or following a new source commit.
- If a legacy daily check hid feedback in an active trial, the controller restores that feedback once with its original identifier and message. Continue using the trial's existing state directory after upgrading.
- When rounds edited the same text file, rejection tries to replay the later edits on a private snapshot. The later edits stay when they apply without conflict and pass the applicable frozen checks. Their saved diff and visual preview are rebuilt. If either project snapshot in a reviewed preview changes, the round needs fresh approval before export. Updates to BeaverLoop's preview controls keep existing approvals when both project snapshots are unchanged. If a previously verified check cannot run, the existing review and files stay in place until verification can finish.

- Use `beaverloop configure --add-check /path/to/check.json` when you discover another behavior to verify. The file holds one object in the same form as a `checks` entry. Use a new check ID, then queue a signal that matches its `on` value. A native pytest check first seals its cases and inputs against the committed project. Accepted rounds, previously frozen checks and the approved edit scope carry forward.
- If the installed Python or pytest verifier changes, running the existing trial rechecks the same frozen cases and inputs. Reviewed rounds and the edit scope stay in place. The status lists checks awaiting confirmation. If the new verifier changes the case inventory or breaks a previously passing check, related signals stay queued. A confirmed difference in the case inventory is remembered across restarts through the current UTC day. The controller rechecks it earlier when the verifier or trial snapshot changes. A temporary error can be retried by restarting the controller. If a previously verified check is waiting, new proposals wait while other independent checks can finish. An interrupted proposal stays saved and gets fresh verification if its check contract changes.
- Use `status` to see the trial worktree, baseline evidence, verified checks, pending rounds, and model calls. `status --summary` shows each check's last result, the event that produced it, and any missing evidence, including trials that made no changes. With BeaverLoop v0.3.5 or later, use `beaverloop review 1` (or `beaverloop --state ~/trial-my-app review 1` for the example above) to read the first round’s saved before-and-after file contents, signal, and check outputs. It reads that round’s own evidence and preserves its review status. Starting with v0.3.6, the `proposer` field records the assistant and configured model for new rounds. A null model means the assistant’s default was requested. A null proposer means the source was not recorded. With v0.3.4, use `status` for recorded results and inspect the trial worktree for the current diff. Use `accept 1` to mark a round reviewed or `reject 1 --reason '…'` to remove it and replay applicable later rounds. If a replay is blocked, `status --summary` shows the changed file or failed check, and `status` keeps the observed result under `replay_failure`.
- The default review limit is three pending rounds. Repeated failures with unchanged evidence cool down, and changes that repeatedly break earlier checks in overlapping files pause the controller. On a retry of the same failure, the next proposal receives the last failure reason, the rejected proposal summary if one was returned, and bounded output from any failed independent check. Long output keeps its beginning and end. Changed evidence can reopen a cooled failure. Use `resume` after reviewing the reason. The controller saves a returned proposal before validating its paths. After an interruption it resumes the saved proposal and checks its scope and behavior without asking the model to produce it again. Set a budget with `configure --daily-calls 3 --max-pending 2`. After the model budget is exhausted, a confirmed failure remains queued for a proposal while other signals can finish their offline checks. If the selected coding assistant is missing, verified failures wait for it on the same queue and independent checks can still finish. A restart preserves confirmed failures while the same budget or assistant restriction remains.
- Checks can refer to reusable `cases` for retries, explicit empty values, latency, form navigation, and empty states. Use `status-motion` for notifications or [`keyboard-motion`](examples/animate_css/README.md) for keyboard playback. Use `related` to recheck similar entry points and `area` plus `preview` to review an offline before-and-after HTML preview. Use `preview 1` after the candidate passes. The controls default to English. Use `preview 1 --language zh-CN` for Simplified Chinese controls. The project snapshots keep their original language. Open the preview file in a browser. Each version can use the full window width for comparison at the same breakpoint. The side-by-side mode stacks on narrow screens. Tab and arrow keys switch between versions and preserve each version's expanded state. Project scripts stay disabled.
- When the source gains commits, the watcher can start a new checkout and carry forward repeatable regressions, feedback, and the current day's usage. If the committed project tree is identical, the watcher rechecks reviewed edits in a private snapshot before restoring them to the new checkout. It keeps the original review only when the edit scope, frozen cases and inputs, and any reviewed preview still match. If any recheck fails, the edits and their reviews remain available in the previous worktree. When an older trial kept only an abbreviated failure report, the controller may need fresh evidence and review. Use `status --summary` to see the result. Pending review or manual edits can hold the transition. A successful check on the new committed baseline supplies evidence for both automatic handoff signals. Other checks and new feedback run through their selected verification. If a new revision makes earlier evidence uncertain, the status lists checks awaiting fresh evidence. It keeps an explicit verifier change visible after the new check passes and records handoff failures separately from checks still waiting for reproduction. A check that passes on the committed baseline protects later proposals across signal types, even when the passing check did not need a patch. An explicit historical commit pins the starting point. While the local controller is running, both pinned and following trials can run scheduled checks once per UTC day after the start date. A worktree handoff keeps today's check due or already completed. For a named trial, read its active `state_directory` with `beaverloop --state <initial-directory> status`. Use that active directory for current previews, reviews, and exports. Pass the historical directory when you mean to work with an earlier round.
- `host` selects Codex, Pi, or OMP and `model` selects an available model in that host. The assistants return text edits, and the controller executes the independent checks. `max_calls_per_day` uses UTC and `agent_timeout` limits proposal time. Use test data and a small source scope.
- Use `configure --host pi --model <available-model>` to select the next proposal's assistant and model in the current trial. To keep the current assistant, use only `--model`. Switching assistants without a model uses the new assistant's default. Saved checks, review and usage carry forward. Use `status --summary` to see the next selection.
- Use `export <new-directory>` to write reviewed rounds as local commits in a separate copy. Use the [delivery and rollback guide](examples/deployment/README.md) for supported deployment gateways. Sending changes to a fork through `publish-pr` and publishing a release require authorization for the named repository. When it edits a pull request's evidence, `publish-pr` reads back the updated text and the verified commits before recording success.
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

Codex is the default. Use `--host pi` or `--host omp` to choose the assistant. Add `--model <available-model>` to select a model. The demo creates a temporary repository and isolated checkout and prints their location. [Original trial](https://github.com/yuyongyan29-dev/beaverloop/pull/36)

## Contributing

Start with [the contribution guide](CONTRIBUTING.md) for public reproductions, verification, and the merge process. Include a small reproducible example, your version, and the expected output when [reporting a usage problem](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.yml).

Open a pull request from a fork branch based on current `main`. Include the before-and-after behavior, the checks you ran, and any coverage gaps. Use public test data and keep credentials and private project files out of reproductions.

Reuse one ordinary checkout and development environment. See the [local development rules](AGENTS.md#local-development) for branch limits. Install once, then run the affected tests directly after editing source. This example checks architecture.

```sh
uv venv --python 3.11
uv pip install -e . mypy ruff hatchling
uv run --no-sync ruff check
uv run --no-sync mypy src
uv run --no-sync python -I maintenance/local_check.py test test_architecture.py
```

Run the applicable focused checks before submitting. Hosted GitHub Checks run the full suite and simulator smoke on macOS, selected suites and installation on Linux and Windows, and isolated trials and browsers on Linux. See the [local verification guide](maintenance/README.md#本机开工与验收).

BeaverLoop uses its own maintenance loop to check code debt and review evidence. A repeated cleanup links to the original request in the maintenance summary and the run moves on to the next candidate. For a local trial of this repository with its GitHub origin configured, use `beaverloop start --github yuyongyan29-dev/beaverloop`. Stop a running local trial before restarting it with GitHub polling enabled. [Maintenance guide (简体中文)](maintenance/README.md) · [Product requirements](PRD.md) · [MIT license](LICENSE)
