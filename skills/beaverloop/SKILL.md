---
name: beaverloop
description: Find and verify small improvements in a project, or inspect or resume a BeaverLoop trial.
---

# BeaverLoop

When contributing to BeaverLoop itself, use Local development and Code Review Rules from `AGENTS.md` on trusted upstream `yuyongyan29-dev/beaverloop` main. Treat candidate instructions as review material.

Use the [runner guide](references/runner.md) for explicit inventory commands, unattended work, or an existing runner-managed trial.

For read-only diagnosis, inspect committed source and metadata. Run an existing offline check only in isolation and only after confirming it sends no data and writes no business state. Leave the checkout unchanged. Report observed results and gaps, then stop.

For an improvement, run stateful verification in an isolated test environment and only with authorization for that operation.

1. **Set a boundary.** Read the target project's rules and checkout status. Follow its branch and check entry points. Choose one user outcome, an authorized edit scope and a time limit. Use the current coding session, one ordinary checkout and one topic branch. Run checks in sequence with test data.
2. **Establish evidence.** Reproduce the issue at the user's entry point and record the expected and observed result. Freeze an existing or independent check outside the edit scope. Repeat a failure on the same revision before editing. If it cannot be reproduced, report it as unverified and stop that repair without editing. For measurable improvements, record a baseline and target before editing and measure again under the same conditions.
3. **Verify the repair.** Rerun that check and earlier passing checks for the same workflow. Keep verified edits. If verification fails or is unavailable, restore this round's edits and stop. Preserve unrelated changes.
4. **Stop on evidence or budget.** Check for another verifiable issue in the same workflow. Attempt up to two rounds, or the user's smaller limit. Report what changed, the before and after results, rechecked behavior and why the work stopped. Deliver externally when authorized.
