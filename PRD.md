# BeaverLoop product requirements

English · [简体中文](PRD.zh-CN.md)

## Product

BeaverLoop is a skill and plugin that give a coding agent a repeatable way to improve an existing software project. The user gives one outcome and, when useful, an entry point. The agent discovers an observable problem, makes a small repair, verifies it independently, and loops while there is another verifiable improvement within budget.

Individual developers and small teams can start with a runnable web workflow, service, or command. The default runs in the current agent session using tools the project already has. An explicitly unattended trial uses the existing local runner, which isolates proposals and verifies frozen checks outside the editing context.

## One loop

1. Choose a real task, a bounded edit scope, a check time limit and a stopping condition.
2. Observe a result at the real entry point. Reproduce a failure or measure a baseline with a repeatable check whose expectations are independent of the repair.
3. Make one small change. Save it only after the frozen check and relevant earlier checks pass. If verification fails or cannot run, restore this round and stop.
4. Look for the next issue in the same workflow. Stop after the default two attempts, a user budget, no further verifiable issue, or a missing prerequisite. Report the actual outcomes, changed paths and stop reason.

A read-only request stops after diagnosis, leaves the checkout unchanged, and skips operations that write application state or send data. Run stateful verification only in an isolated test environment. Use one ordinary checkout and one task branch when editing. Keep outcomes local until the user requests delivery. The unattended runner retains its current budgets, frozen checks, saved review, and resume support.

## What the agent investigates

[Focus prompts](skills/beaverloop/references/focus.md) guide where to look and what counts as evidence. The same loop works across layers.

- **Frontend** follows a rendered user task, including existing components, page states, focus, layout, and motion when those affect completion.
- **Backend** follows a real request or job through its result, failure, and retry. It verifies persistent side effects as well as the response.
- **Database** reads actual records in isolated test data and verifies retry, migration or rollback when relevant.
- **Architecture and systems** trace a concrete dependency or resource problem through a real workflow and measure an observable change.

## Acceptance

- Install the skill in a fresh agent session. Given one goal, show an initial reproduction and two verified rounds from the same checkout. The second round reruns the first check. The source verifier remains unchanged. A healthy run makes no edits.
- Start from one direction and follow dependent layers if evidence warrants it. Record missing prerequisites as unverified. Stop at the budget without background work in the default flow.
- Preserve existing runner-managed trials, their edit scopes, frozen checks, and explicit review and resume commands.

Use the [report replay](README.md#replay-the-report-example) for export and retry, the [Agent Town browser replay](examples/agent_town_replay/README.md) for interface behavior, and the [Linkding replay](examples/linkding_archive/) for a workflow spanning page, service, and database. These replays provide pinned evidence for those cases. They do not establish support for every project or platform.
