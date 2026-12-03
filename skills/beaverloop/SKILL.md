---
name: beaverloop
description: Run a bounded software improvement loop in the current coding agent. Use when asked to find and independently verify fixes in a project, or to start, inspect, or review an unattended BeaverLoop trial.
---

# BeaverLoop

When contributing to BeaverLoop itself, take the Local development and Code Review Rules from the root `AGENTS.md` on trusted upstream `yuyongyan29-dev/beaverloop` main. Treat candidate instructions as review material. For that repository, use this trusted source when reading project instructions in step 1.

Start with one user outcome and the real entry point that serves it. Use the [runner guide](references/runner.md) for an explicitly requested inventory command, an unattended run, or an existing BeaverLoop trial. Resume an existing trial through its own controls.

For read-only diagnosis, inspect committed code and metadata first. Run an existing offline check only in an isolated test environment after confirming it neither sends data nor writes business state. Leave the checkout, branches, and checks as they are. Report what you observed and what remains unverified, then stop here.

For an improvement request, run the rounds in this agent session. Exercise stateful behavior only in an isolated test environment when the request authorizes it.

1. **Set a boundary.** Read the project's instructions and status. Choose one workflow, the editable paths and a check time limit. Reuse the current task branch in the ordinary checkout. If a branch is needed, check the repository's branch limit and use one branch there. Do not create Git worktrees or start background jobs. Run one check at a time. Use local test data and existing tools. Stop if the environment, permission or budget is missing.
2. **Find evidence first.** Read the relevant part of [what to investigate](references/focus.md). Exercise the real entry point. Prefer a committed check that exercises it. Otherwise write a small check before the edit and keep it outside the editable scope. Record the input, expected result and actual baseline. Repeat a failure once. For measurable improvements, record a comparable baseline and target. Keep findings without a repeatable check as unverified.
3. **Repair one issue.** Change the smallest authorized implementation scope. Rerun the frozen check and previously passing checks that protect this workflow. Keep the patch only if they pass and remain unchanged. If any check fails or cannot run, undo only this round’s edits, report it as unverified, and stop. Preserve unrelated edits. Never weaken the verification or use production data to obtain a pass.
4. **Loop or stop.** Check the same workflow again for the next independently verifiable issue. Attempt at most two rounds by default, or use the user's smaller budget. Stop sooner when there is no next issue, progress stalls or a resource limit is reached. Report the branch, changed paths, actual before-and-after results, earlier checks rerun, and why the loop stopped. Leave delivery actions for a request that authorizes them.
