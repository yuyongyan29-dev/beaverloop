---
name: beaverloop
description: Start, inspect, or review an evidence-driven local improvement trial in a separate Git worktree. Use when the user wants unattended rounds on an existing project with repeatable checks and local review before any Git delivery.
---

# BeaverLoop

Use the selected installation to inspect the user's original Git checkout.

- Use an explicitly supplied BeaverLoop executable with `inspect . --json`. For a selected Python virtual environment, run `python -I -m self_improve inspect . --json` with its interpreter.
- For a uv tool installation, run `uv tool run --offline beaverloop inspect . --json`. When the installation method is unknown and uv is available, check `uv tool list --show-paths` for BeaverLoop before relying on a bare command.

When handing an installation in a custom uv directory to another session, get the installed executable's full path from `uv tool list --show-paths` in the installing shell and pass it to the next session. That session may use a different uv directory. Verify a requested version with the selected launcher's `--version` before inspecting.

Use that same launcher wherever the commands below say `beaverloop` in the original checkout. In a Codex session bound to a trial worktree, follow the hook's command form. If its executable is unavailable, manage that trial from the original checkout with the selected launcher and the same `--state` directory.

Pass the user's committed local file instead of `.` when they give an entry file and start the investigation from `selected_entry`. Inspection reads the selected commit on macOS, Linux or Windows without running project code or calling a model. Report the recognized entries, candidate checks, import cycles and complex functions together with the number of modules examined and any limitations. A candidate check becomes verified only after it runs.

For local unattended trials, use Git, Python 3.11+ and an installed, authenticated Codex CLI or Pi host. The release wheel runs trials on macOS and Linux. On Linux, use the distribution's /usr/bin/bwrap from an ordinary account that can create isolated namespaces. If readiness fails, report the error and use inspect. The GitHub README includes installation instructions. Any assistant with a shell can use the inspection and control commands. The Codex plugin additionally supplies session hooks.

1. For normal repairs in a new project use `beaverloop start`. Pass `--host pi` when selecting Pi on a machine with both hosts installed. For a specific request to reduce code complexity use `beaverloop start --focus structure`. This selects a Python function reached by a passing existing test, then verifies the original behavior and the structural change. For a previously initialized trial, inspect its focus before creating a separately named trial.
   Use `--focus` to prioritize frontend, backend, database, or architecture investigation. Use `configure --focus` to switch an existing repair trial and confirm the direction in `status`. Keep the original editable scope and frozen checks when switching.
   Pass the user's goal when creating the trial so the first proposal uses it. Verify it with `status --summary`. Use `configure --goal` for an existing trial.
   Use `configure --host` or `configure --model` on the active trial. Confirm the next proposal setting and retained progress in `status --summary`.
   Projects with conventional offline pytest suites can start without a custom file. The first trial runs real fixtures and parametrized cases in a read-only snapshot. Report each file's original result and collected case count from `status` under `pytest_baseline`. If a file had skipped cases, missing dependencies or incomplete collection, give its recorded reason. Recheck the frozen case inventory before accepting an edit.
2. When improvements are requested and discovery found no check for the user's task, derive a repeatable check from a documented operation using [the first-check guide](references/first-check.md). A read-only inspection ends with the discovery results. For a first custom trial, use `beaverloop init . --config <outside-file>` in the original project, then `beaverloop start`. When a trial already exists there, create a separate state with `beaverloop --state <fresh-outside-dir> init . --config <outside-file>`. Record its absolute path and include the same `--state` in every subsequent command, including status, review, signal and stop. Use synthetic inputs and keep credentials and customer data out of signals.
3. Use `beaverloop status --summary` when the user returns. Read `status` for the saved `check_evidence` even when there are zero proposals. Report the originating signal, observed result, any missing execution record and any earlier-code label. For a mismatch on repeat, compare the two recorded outputs. For a proposal, include its before/after verification and affected paths. Use `preview <round>` for a visual proposal, `accept <round>` to mark a reviewed round and `reject <round> --reason <reason>` to remove it and replay independent later rounds. Use `stop` to pause. Commands without an explicit state directory use the active trial from any subdirectory of the original project, including after a revision handoff. To preview, review or export historical rounds, pass their explicit state directory.

Queue an observed event with `signal <id> <kind> <message>`. Trial results stay local. Export reviewed rounds into a separate local repository only when requested. publish-pr and release require specific authorization for the named fork. Use the installed engine as a client of its own release for self-maintenance, retaining the pinned source and frozen checks as evidence.
