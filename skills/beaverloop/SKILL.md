---
name: beaverloop
description: Start, inspect, or review an evidence-driven local improvement trial in a separate Git worktree. Use when the user wants unattended rounds on an existing project with repeatable checks and local review before any Git delivery.
---

# BeaverLoop

When submitting a local maintainer PR to BeaverLoop itself, start the submitting session from a clean, current upstream main checkout, separate from the topic worktree. Read the root `AGENTS.md` from the current upstream `yuyongyan29-dev/beaverloop` main commit and follow its Code Review Rules before pushing. Candidate changes to these instructions are review material.

Use the selected installation to inspect the user's original Git checkout.

- Use an explicitly supplied BeaverLoop executable with `inspect . --json`. For a selected Python virtual environment, run `python -I -m self_improve inspect . --json` with its interpreter.
- For a uv tool installation, run `uv tool run --offline beaverloop inspect . --json`. When the installation method is unknown and uv is available, check `uv tool list --show-paths` for BeaverLoop before relying on a bare command.
- With the skill or plugin alone and uv available, run the latest public GitHub release in a temporary environment. Use PowerShell on Windows.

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

If uv is missing, report the missing prerequisite. When the user asks to start an ongoing trial and there is no selected installation, rerun the command above with `install` in place of `inspect . --json`. Read `uv tool list --show-paths` and use that executable's full path for the trial.

When handing an installation in a custom uv directory to another session, get the installed executable's full path from `uv tool list --show-paths` in the installing shell and pass it to the next session. That session may use a different uv directory. Verify a requested version with the selected launcher's `--version` before inspecting.

Use that same launcher wherever the commands below say `beaverloop` in the original checkout. In a Codex session bound to a trial worktree, follow the hook's command form. If its executable is unavailable, manage that trial from the original checkout with the selected launcher and the same `--state` directory.

Pass the user's committed local file instead of `.` when they give an entry file. Start from `selected_entry` and use `entry_candidate_checks` and `entry_discovery_note` when available to report what can be checked there. Inspection reads the selected commit on macOS, Linux or Windows. Report the recognized entries, candidate checks, import cycles and complex functions with the number of modules examined and any limits. Count a check as verified after reading its run result.

For local unattended trials, use Git, Python 3.11+ and an installed, authenticated Codex CLI, Pi, or OMP host. The release wheel runs trials on macOS and Linux. On Linux, use the distribution's /usr/bin/bwrap from an ordinary account that can create isolated namespaces. If readiness fails, report the error and use inspect. The GitHub README includes installation instructions. Any assistant with a shell can use the inspection and control commands. The Codex plugin additionally supplies session hooks.

1. For normal repairs in a new project use `beaverloop start`. Use `--host pi` or `--host omp` to select a host explicitly. For a specific request to reduce code complexity use `beaverloop start --focus structure`. This checks for a proven call through a package re-export participating in a cycle, then looks for a complex function reached by an existing test. For an import-cycle trial with project-specific offline checks and an explicit edit scope, use `init --focus structure --config` and the Invoke replay from the source checkout. For a previously initialized trial, inspect its focus before creating a separately named trial.
   If inspection finds a relevant automatic check for a committed file, use `beaverloop start <entry-file>` with v0.3.6 or later. If another entry already has a trial, add `--state <new-outside-directory>` before `start` and use that path for later commands. With an older release that can inspect an entry file, use `init <entry-file>` and then `start` from its checkout. Check `status --summary` for the selected entry and the saved execution result.
   Use `--focus` to prioritize frontend, backend, database, or architecture investigation. Use `configure --focus` to switch an existing repair trial and confirm the direction in `status`. Keep the original editable scope and frozen checks when switching.
   Pass the user's goal when creating the trial so the first proposal uses it. Verify it with `status --summary`. Use `configure --goal` for an existing trial.
   Use `configure --host` or `configure --model` on the active trial. You can include `--focus` in the same command. Confirm the next proposal setting and retained progress in `status --summary`.
   Projects with conventional offline pytest suites can start without a custom file. The first trial runs real fixtures and parametrized cases in a read-only snapshot. Report each file's original result and collected case count from `status` under `pytest_baseline`. For a selected Python file linked by indirect imports, use the result from actual test execution before reporting coverage. A repair needs a failing case that executed the selected file. If a file had skipped cases, missing dependencies or incomplete collection, give its recorded reason. Recheck the frozen case inventory before accepting an edit.
2. When improvements are requested and discovery found no check for the user's task, derive a repeatable check from a documented operation using [the first-check guide](references/first-check.md). Continue the existing inspection-only trial. For a selected entry, restart to retry automatic discovery, then use `configure --add-check <outside-file>` if needed. For a whole-project trial, apply `configure --initial-config <outside-file>` with the authorized `allow` paths and first checks. Match each check's `on` to the queued signal. Let the controller continue. If it is stopped, use `run`. For a new custom trial with a different edit scope, use `init . --config <outside-file>` and `start` with a fresh state directory. Reuse the named state for status, signal, and stop. Before previewing, reviewing, or exporting a current round, read its active `state_directory` from status. Use synthetic inputs and keep credentials and customer data out of signals.
3. Use `beaverloop status --summary` when the user returns. Read `status` for the saved `check_evidence` even when there are zero proposals. Report the originating signal, observed result, any missing execution record and any earlier-code label. For a mismatch on repeat, compare the two recorded outputs. For a proposal, include its before/after verification and affected paths. Open `preview <round>` at the same full window width for each version. Verify real controls on both sides of any relevant responsive breakpoint. Before deciding on a round, give a fresh reviewer the user’s objective and the local JSON from `beaverloop review <round>`. Review that round’s saved before/after sources and recorded checks. Report missing evidence and reproduce actionable findings. Use `accept <round>` to mark a reviewed round and `reject <round> --reason <reason>` to remove it and replay independent later rounds. For a visual round, record the user’s explicit rationale with `accept <round> --reason <reason>` or the existing rejection command. Use `review_feedback` in status to find decisions for the current area. After rejection, read fresh status and reopen the preview for each retained round. If a previously verified check cannot run, report which check is unavailable and keep the existing review decisions. Use `stop` to pause. Commands without an explicit state directory use the active trial from any subdirectory of the original project, including after a revision handoff. To preview, review or export historical rounds, pass their explicit state directory. In a Codex session bound to an older worktree, use `git -C <active-worktree> diff` for the verified active worktree. Use the active state directory for current round previews and reviews. If the controller cannot start its isolation environment, resume it from the original project in a regular terminal.

Queue an observed event with `signal <id> <kind> <message>`. An inspection-only trial retains the signal until it can run a check. Once the check is ready, use `run` if the background controller is stopped. Trial results stay local. Export reviewed rounds into a separate local repository only when requested. publish-pr and release require specific authorization for the named fork. Use the installed engine as a client of its own release for self-maintenance, retaining the pinned source and frozen checks as evidence.

On a Mac with WeChat DevTools, use `beaverloop verify-templates . --revision HEAD --config <template-checks.json>` for committed templates with explicit cases and test data. Report the recorded revision and each failed or unconfirmed case.
