---
name: beaverloop
description: Start, inspect, or review an evidence-driven local improvement trial in a separate Git worktree. Use when the user wants unattended rounds on an existing project with repeatable checks and local review before any Git delivery.
---

# BeaverLoop

Run `beaverloop inspect . --json` from the user's Git checkout. This reads the selected commit on macOS, Linux or Windows without running project code or calling a model. Report the recognized entries, candidate checks, import cycles and complex functions together with the number of modules examined and any limitations. A candidate check becomes verified only after it runs.

For local unattended trials, use macOS with Git, Python 3.11+, and the installed, authenticated Codex CLI or Pi host. The GitHub README links the release wheel. Any assistant with a shell can use the inspection and control commands. The Codex plugin additionally supplies session hooks.

1. For normal repairs in a new project use `beaverloop start`. Pass `--host pi` when selecting Pi on a machine with both hosts installed. The v0.3.2 release supports function complexity. For module decoupling, install this checkout into a dedicated environment using the checkout’s `examples/invoke/README.md` instructions. The [module-decoupling change](https://github.com/yuyongyan29-dev/beaverloop/pull/23) links the candidate source for separately installed skills. For these structural trials use `beaverloop start --focus structure`. It first looks for a verified call through a parent package re-export that participates in an import cycle, then falls back to a complex function exercised by an existing test. A separately initialized structural trial can use `--config` to supply an isolated project behavior check and its permitted source paths. For a previously initialized trial, inspect its focus before creating a separately named trial.
2. For a custom workflow, prepare an external configuration with a narrow editable scope and independent checks of real outputs. Use `beaverloop --state <outside-repo-dir> init <repo> --config <file>`, then `start` on that state. An external runner can queue a repeatable signal with `signal <id> <kind> <message>`. Keep credentials and customer data out of signals.
3. Use `beaverloop status --summary` for a returning user or `status` for machine-readable details. Include before/after evidence, affected paths and checks that were inconclusive. Use `preview <round>` for a visual proposal, `accept <round>` to mark a reviewed round and `reject <round> --reason <reason>` to remove it and replay independent later rounds. Use `stop` to pause. Commands without an explicit state directory use the active trial from any subdirectory of the original project, including after a revision handoff. To preview, review or export historical rounds, pass their explicit state directory.

Trial results stay local. Export reviewed rounds into a separate local repository only when requested. publish-pr and release require specific authorization for the named fork. Use the installed engine as a client of its own release for self-maintenance, retaining the pinned source and frozen checks as evidence.
