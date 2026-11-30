---
name: software-self-improvement
description: Start, inspect, or review an evidence-driven local improvement trial in a separate Git worktree. Use when the user wants unattended rounds on an existing project with repeatable checks and local review before any Git delivery.
---

# Software self-improvement

Use `self-improve --help` to check for the runner. Install the project from its repository if the runner is unavailable and installing it is in scope. It requires Git, Python 3.11+, macOS with `sandbox-exec`, and a signed-in Codex CLI.

1. Find the user's actual task entry point and its existing checks. Prepare a trial config outside the project checkout. Use `examples/report/config.json` as the format. Set `allow` to the smallest set of editable source paths and pick checks that verify real outputs. The runner matches an exit code of zero and exact `stdout`. Choose test inputs and write generated files to the supplied temporary directory.
2. Use `self-improve --state <outside-repo-dir> init <repo> --config <file>` then `start` on the same state directory. Starting the runner queues the baseline checks and lets the controller work after the chat closes. Connect subsequent test or application events with `signal <id> <kind> <message>`. Use stable event IDs and omit credentials and customer data.
3. Use `status` to inspect the evidence, checks and worktree. Show the user the relevant diff and how to reproduce the check. Use `accept <round>` to mark a reviewed local round, `reject <round> --reason <reason>` when the user explicitly rejects it, and `stop` to pause after the current attempt.

Trial results stay local. Commit, push, merge, and deploy only when separately authorized as actions outside this trial workflow.
