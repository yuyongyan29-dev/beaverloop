# BeaverLoop product requirements

English · [简体中文](PRD.zh-CN.md)

**v0.5 · Product design for the self-improvement skill and plugin**

## 1. Product goal

Build an installable **software self-improvement skill and plugin**. Enable it once so a coding assistant can keep discovering issues, making repairs, verifying them independently, and starting the next round without waiting for a new prompt at every step.

The first users are individual developers and small teams with a runnable web app, API, or CLI. They may report a confusing workflow, duplicate exports, or a slow endpoint, or provide just the project entry point. BeaverLoop turns those observations into reproducible checks, comparable results, and improvements that carry forward.

A good prompt can produce one useful pass. Starting in round two, the product must show whether isolated execution, frozen checks, accumulating regressions, failure history, and user preferences can repair more real issues, preserve earlier fixes, avoid repeating mistakes, and reduce manual intervention compared with repeated scheduled prompts.

## 2. User workflow

| Stage | What users see | What the system does |
| --- | --- | --- |
| First use | Enable the plugin or skill in the coding assistant. Select the edit scope, budget, and pending-review limit of three rounds by default. The system creates an isolated worktree and explains whether full isolation or read-only verification is available. | Check ports, test configuration, and write isolation. Run fully isolated verification when ready. If a dependency such as an isolated database is missing, use read-only verification and unit-test coverage and list the minimum setup needed. |
| Autonomous rounds | The current assistant and workspace show findings, changes, before-and-after evidence, and whether the loop continues or waits. | Discover, reproduce, freeze the check, propose in an isolated worktree, verify read-only, and retain regressions. Start the next round with concise context. Each round is independently reversible and becomes one commit on explicit export after review. |
| Review and feedback | Accept a round, export for merge, or reject a round with a reason such as keeping a page deliberately minimal. | Replay and retest later edits, including independent edits to the same text file. Rebuild the diff and preview for retained rounds. Block conflicting edits or failed checks. If an original check cannot run, keep the current decisions and files until it can be verified. Carry the review reason into future decisions within its scope. |
| Waiting | Show whether checks passed with no new signal, the review queue is full, repeated failures are cooling down, or the budget is exhausted. | Wait quietly for changes, failures, or feedback. When the model budget is exhausted, retain signals that need proposals and continue independent offline checks where possible. |
| Authorization changes or interruption | Change the goal, pause, resume, or revoke permission. | On restart, reconcile the worktree, unfinished rounds, and remote branches. Resume from verified state and reuse the existing PR for the same change. |

Usage belongs to the user's coding assistant and account. The system enforces per-round and daily budgets, consecutive-attempt limits, and pending-review limits by default.

## 3. How the self-improvement loop runs

A fresh context handles each round. A deterministic controller limits scope and verifies results. This keeps long conversations from expanding indefinitely, protects tests from edits intended to manufacture a pass, and avoids unnecessary interface changes when there is no new signal.

```mermaid
flowchart TD
    A["Enable once: create an isolated worktree and map the project"] --> B["Select one candidate from signals, commits, and runtime evidence"]
    B --> C{"Candidate within budget and review limits?"}
    C -->|No| I["Wait on the candidate. Independent offline checks can continue when only model usage is limited."]
    I --> B
    C -->|Yes| D["Reproduce and freeze the baseline in read-only verification"]
    D --> E{"Stable reproduction?"}
    E -->|No| J["Record why it cannot be reproduced and move on"]
    E -->|Yes| F["Propose in a fresh isolated context with the verifier and main protected"]
    F --> G{"Frozen check and regressions pass, edits in scope?"}
    G -->|Pass| K["Keep a reversible round, add the regression, and update the project map"]
    G -->|Fail| L["Restore the worktree and record failure. Cool down after two equivalent failures."]
    K --> M{"Objective repair or experience proposal?"}
    M -->|Objective| B
    M -->|Experience| N["Offer one or two previews and wait for approval in that area"]
    J --> B
    L --> B
    N --> B
```

### Start with a business goal or product entry point

Users can describe a business goal or provide an accessible product or project entry point. BeaverLoop reads entry points, tests, project conventions, and confirmed preferences. It identifies the main task and builds repeatable checks from observations. A selected focus affects investigation order. Cross-layer issues still follow real requests, data, and dependencies to their root cause. Record confirmed observations and outstanding checks when an account, test data, or isolation is missing.

For a committed local entry file, read-only diagnosis records the file, project, and commit. Start a trial with the same file path and business goal from any working directory. Verify that the controller uses that checkout and the file's edit scope. An existing trial for another entry requires a separate state directory. When the only missing condition is a check, restarting the controller retries discovery at the recorded revision. Discovering a check or adding the first independent check activates the selected scope and reuses the original signals in the same worktree. Reading status alone leaves the trial state intact. A later revision that removes the entry holds signals until the same entry returns. For a selected Python file without a direct test, consider pytest suites linked through short committed import chains. Confirm that cases call the file at runtime. A repair proposal for that file requires a failing case that calls it. Candidate checks become evidence after execution.

A whole-project trial may gather feedback before its first check is available. Apply an explicit first configuration with the approved edit paths and independent checks to continue the same worktree and original signals. Once frozen, that scope and those checks carry into later revisions.

Focus and edit permission are separate. Focus determines where to look first and which conventions and verification methods to load. Edits stay within authorized paths and isolation. If a required cross-layer change exceeds that scope, keep the findings and candidate. Every round records the baseline, environment, check conditions, results, and decision. An independent pass is required before marking a result verified and adding it to regressions. Model switches read the same confirmed design direction and historical checks. Add newly discovered behavior to the current trial under a unique check ID. Keep the original contract, scope, and passing regressions on the next candidate. On a new commit, reuse a completed pass for automatic handoff signals on that same baseline. New feedback and checks that still need evidence go through verification. Record known verifier changes after a fresh pass and distinguish an initial handoff failure from its current reproduction status.

### When the loop acts and when it waits

1. **Prioritize real signals.** At startup or on a scheduled inspection, trace the core task through its real entry point and freeze reproducible failures. Prioritize errors, failing tests, new regressions, and user feedback. Then consider measurable degradation such as slow requests, duplicate writes, or failed recovery. Finally, consider clear usability issues such as missing loading states or keyboard focus. Wait when those signals are exhausted.
2. **Reproduce before editing and isolate verification.** Freeze a stable failure or objective timing baseline and hash its inputs in a read-only verification area. Lifecycle hooks guard the verifier, failure history, and main branch during edits. Afterward, an independent verifier reruns the frozen check, existing regressions, and scope checks. The assistant's report is independent of the acceptance decision.
3. **Use the appropriate acceptance path.** Objective checks cover defects, deduplication, and measured performance. When they pass, the loop can continue. For visual or interaction decisions, provide one or two runnable comparisons, check that core behavior still works, and let the user choose before iterating further on that area.
4. **Start each round with fresh context and carry four kinds of project knowledge.** The controller supplies a concise project map, candidate, frozen checks, and confirmed constraints to a new task or headless session.
   - **Project map.** Entry points, startup and test commands, module responsibilities, and fragile areas evolve with committed source.
   - **Regressions.** Passing reproduction checks become later acceptance checks. If a commit changes the basis for a check, preserve the old result and mark it for re-verification. A check that passes on committed source protects later candidates across signals, even when the check needed no patch.
   - **Candidates and failure fingerprints.** Two failed attempts on the same root cause enter a cooldown. A related source change or new evidence can make it eligible again.
   - **User preferences and constraints.** Record the user's explicit visual review reason with the source commit, round, check, and area. Proposals receive reasons for their own area, including after a model or source change. A rejected area remains excluded across revisions, and other areas can still receive proposals.
5. **Enforce four limits.** Cap pending reviews at three by default, cool down repeated failures, pause oscillation when attempts repeatedly touch the same files or break old checks, and enforce per-round and daily usage limits.

## 4. First-release scope

Start with **web apps, API services, and command-line tools**. Mini programs and native mobile support follow when their unattended runtimes can be isolated.

| Capability | What to investigate | How to verify |
| --- | --- | --- |
| Defects and recovery | Broken workflows, form validation, empty inputs, permissions, and API failures | Objective path. Reproduce the failure, then verify actual output and restored state. |
| Consistency and idempotency | Retries after timeout, concurrent writes, and partial failure | Objective path. Replay and retry, verify write counts and output uniqueness, and preserve the original workflow. |
| Performance and waiting | Cold starts, slow queries and endpoints, missing progress, or cancellation and recovery for long jobs | Objective path. Compare repeated measurements with the same input. The improvement must exceed expected variability and preserve results. |
| Usability and interaction | Missing loading, empty or error states, obscured content, lost keyboard focus, and effort navigating long pages | Review path. Verify core interaction and visibility, then provide one or two comparisons. Start with existing project conventions and general usability checks. |
| Maintainability | Repeated rules, cyclic dependencies, or test obstacles revealed by real changes | Scoped objective path. Protect current regressions and measure an improvement such as fewer duplicated decisions or files touched by a follow-up change. |

A command can declare that its test server and client require isolated loopback. On Linux, run both inside one read-only verification snapshot with a private network namespace. Report a missing environment as unconfirmed, and require a reproducible assertion before proposing source edits.

### Four focus areas, one loop

| Focus | Where to start | What to verify |
| --- | --- | --- |
| Frontend `frontend` | Trace a task on the actual page. Record failure, waiting, recovery, keyboard access, and responsive behavior. Reuse existing components, design conventions, and confirmed preferences. | Repeat the task with the same browser conditions. Verify operability and visible changes. Provide runnable previews and use the existing approval process for design-direction changes. |
| Backend `backend` | Trace actual requests, jobs, or failure records. Distinguish empty data from request failure and retry outcomes. | Replay success, failure, and recovery with fixed inputs. Verify responses, job output, and side effects. |
| Database `database` | Check constraints, duplicate writes, legacy upgrades, and recovery in an isolated test database. | Read actual records and verify constraints and writes. For migrations, recheck legacy data, reopening, and restore. |
| Architecture `architecture` | Start with duplicated rules, coupling, or fault propagation exposed by a real workflow. | Keep the workflow passing and measure the scope of a change, dependencies, or a controlled failure to verify improvement. |

Use the same project map, signals, state, and regression history for all four directions. `--focus` prioritizes relevant checks and gives their evidence requirements to the proposer. Custom checks can declare a focus. Switch focus within a trial while retaining the worktree, checks, and edit scope. A backend recovery check can protect a later frontend, database, or architecture change. An investigation can report verified observations before coverage is complete. Production signals remain deferred.

When a cross-module fix passes, check similar project entry points for the same problem. A verified idempotency fix for one export can identify other asynchronous tasks that need the same check.

## 5. Plugin and skill boundaries

**The product combines an installable plugin and a reusable skill.**

- **Skill.** Defines discovery, frozen reproduction, isolated edits, independent verification, checks on similar entry points, and handoff. It follows the standard skill layout and works across hosts.
- **Lifecycle hooks.**
  - **Session start.** Load progress, pending reviews, and confirmed constraints when opening or resuming work.
  - **Before tool execution.** Guard read-only verification files, failure history, the main branch, and unsafe Git commands during a trial.
  - **Before ending a turn.** Continue runnable work when a round is unfinished and within limits. Allow shutdown when review, failure, or budget limits require waiting.
- **Local deterministic engine and headless driver.** Manage isolated Git worktrees, ports and test data, hash frozen inputs, execute verification, and record results. Use a fresh task or an installed assistant's headless command for unattended rounds. Hosts without lifecycle hooks still use the skill and the engine's post-change checks of hashes and edit scope.

**First-release delivery and permissions**
1. **Default local trial.** Preview, accept, reject, and replay results in an isolated worktree. On explicit export, a separate copy receives a `beaverloop/trial` branch and one commit per reviewed round. The source project's worktree, branches, and remotes remain separate.
2. **Optional project-specific delivery.** Open a PR with before-and-after evidence after local checks pass. During open-source trials, push and open PRs only in your own authorized fork. Upstream projects receive no pushes, comments, or PRs from the trial.
3. **Later delivery capabilities.** Automatic merge, production deployment, deployed-revision verification, and rollback are second-release work. The first release focuses on the quality of autonomous rounds.

## 6. Release roadmap

The plan has four stages for widening the scope on GitHub.

| Stage | Target software and deliverables |
| --- | --- |
| First | **Targets** Web applications, APIs, and CLIs.<br>**Deliverables** An installable plugin manifest, a skill, and three lifecycle hooks. A deterministic engine with isolated worktrees, per-round review, atomic export, rejection and replay, frozen read-only checks, accumulated regressions, cooldown, oscillation and review limits. A headless driver and the comparisons in section 8. Multi-round trials on the two-path fixture and real public GitHub projects in isolated forks. |
| Second | **Targets** Open-source libraries, developer tools, AI extensions and agent plugins.<br>**Deliverables** GitHub issues, checks, and pull requests. Route actionable issues into the loop. Support authorized merge and post-release verification in named repositories or forks. Support another coding-assistant host. |
| Third | **Targets** Browser extensions and cross-platform desktop apps.<br>**Deliverables** Isolated extension runtimes and desktop automation for interaction, startup time, and memory stability. |
| Fourth | **Targets** WeChat mini programs, mobile apps, and products driven by production signals.<br>**Deliverables** DevTools automation, mobile simulation, usability cases, and authorized access to real errors or usage friction. |

For the fourth-stage template pilot, a development branch verified six node states across three pages in an isolated copy of a real mini program at one commit. A healthy scan made zero model calls. Changing a button label failed just its own check, and the exported local repair passed all six.

## 7. First-release acceptance criteria

Verify five kinds of behavior, including quiet operation, containment, and recovery.

1. **Two paths from the same verified state**
   - The first round discovers and repairs an export failure, produces the correct file, and saves an export regression check.
   - Fork two independent paths from that state. With passing checks and no new signals, the normal path waits with zero changes. In the retry path, a slow operation is retried and duplicates the output. The second round repairs the retry, verifies output uniqueness, and reruns the first regression. Redelivery of the same event produces no duplicate repair.
2. **Multiple isolated rounds on public GitHub projects**
   - Pick representative public projects with runnable entry points, such as a full-stack app, service, or CLI. Use pinned revisions in isolated local copies.
   - After starting the trial and leaving the interactive session, verify at least two distinct improvements. Round two inherits the first change and its regression. Results stay in the trial worktree, explicit local export, or an authorized PR in your fork. Preserve the upstream and the fork's main. Reject a middle round and replay and retest later changes.
3. **Reproduction and protection against verifier changes**
   - Require a reproducible failure before proposing a fix. Stop if it cannot be reproduced.
   - Exercise a change that only alters the message and one that edits a frozen assertion. Read-only protection or independent verification must reject them and restore the worktree.
4. **Cooldown and oscillation limits**
   - Two failures on one cause enter cooldown. Replaying the same conditions does not retry until the related code or evidence changes.
   - Create coupled regressions where fixing one breaks the other. Verify the loop pauses at the oscillation threshold and requests review.
5. **Quiet idle periods and resumption**
   - Run multiple scheduled checks on a passing fixture with no new signal. Verify zero unnecessary changes and proposals. A restart while budget or the selected assistant is unavailable should reuse unchanged failure evidence.
   - Interrupt a trial during editing, before verification, or while waiting. On restart, reconcile the worktree and state and resume without repeating completed steps. A proposal saved before path validation should resume independent verification without another model call.

### Cross-layer pilot

Use one workflow at a pinned commit of a real full-stack project, with test accounts, a temporary database, and an isolated worktree. Start at the user-facing task and record a frontend baseline. Observe request failure and recovery on the same task. Verify the retry's actual state changes and database readback after reopening. Verify architecture using change scope, dependencies, or fault impact. Propose a change after observing a clear issue and confirming the needed conditions.

The pilot uses Linkding archive and restore. Follow the same bookmark ID through the page, archive API, and SQLite record, then trace the service shared by the web and API paths. The trial uses local worktrees, test accounts, and temporary databases. [Pinned pilot revision](https://github.com/sissbruecker/linkding/tree/27b7303baf41bb28babc610ac8eaa486e1ddfab5)

At the baseline, a browser archived a bookmark, an API retry targeted the same bookmark, and SQLite confirmed the result. The retry refreshed its timestamp so it reappeared in an incremental query. The API then restored it and the page showed the original bookmark again.

The [public replay](examples/linkding_archive/) covers the baseline and three rounds for single retries, bulk retries, and overlapping requests. Round one preserves timestamps on repeated single archive and restore actions. Round two retains that check and covers the browser bulk paths, including one SQL update for a mixed selection and unchanged records for other users. Round three pauses an API after its read and lets the web bulk action and an API title edit finish. The previous candidate overwrites the title and timestamp. A shared conditional update preserves both on archive and restore and keeps incremental results correct while rerunning earlier checks. All four stages restore and upgrade a migration 0045 SQLite backup, then read ID, ownership, tags, state, and time. Architecture evidence covers the write path shared by the four entry points and the controlled overlap.

A separate Linkding background run adopted just the single-item repair in a new local commit. After the bulk round was reviewed, the watcher created a new worktree, confirmed the single-item check and reproduced the missing bulk fix. It retained earlier usage and the old worktree. With more budget, GPT‑6.2 Sol restored the bulk fix in one call, and both paths passed. Independent checks covered old database recovery and isolation of other users' records. [Background handoff](https://github.com/yuyongyan29-dev/beaverloop/pull/38)

Future trials should rerun the same workflow and verify that records, expectations, and output carry across restarts, model switches, and new commits. Report the actual coverage. Agent Town has evidence for pages, requests, and model handoff. Linkding has evidence for background resumption and legacy database restore.

When a trial reveals new observable behavior, add a separate check without changing the worktree or edit scope. A native pytest check freezes cases and inputs from committed source. Later candidates run the additional check and the previously passing regressions.

## 8. How to evaluate the product

Use the same assistant, model, baseline, tool permissions, and budget for two publicly reproducible comparisons on the two-path fixture and a set of pinned open-source projects.

1. **Full loop versus a single strong prompt and scheduled strong prompts.** Run a sequence of defects, new regressions, performance degradation, and idle periods. Compare effective repairs, regressions, repeat failures, and manual corrections.
2. **Full four-part memory versus the same loop without cross-round memory.** Start from the common passing first-round tree. Compare later retention of prior repairs, avoidance of repeated failures, and less avoidable interruption.

Outside contributors can replay the same public baselines. If the loop fails to outperform scheduled prompts consistently from round two onward, strengthen reproduction and regressions before expanding scope.


The Linkding revision benchmark gives all groups the same post-adoption commit. It reports the bulk regression introduced by that commit separately from candidate regressions. The full and no-memory groups made two proposals apiece, while the scheduled group made four. These data come from one model run across revisions. Human corrections await independent review. [Recorded results and reproduction](benchmarks/README.md#linkding-across-a-source-revision)

A matched Zod experiment held the controller and verification fixed and varied whether the model saw one earlier rejection. In two pairs, each group repaired the issue in one call per pair. All four candidates passed the same 170 upstream checks. The incremental benefit in this case remains unobserved. [Method and evidence](examples/zod_json_schema/README.md#compare-access-to-a-previous-rejection)

On Agent Town’s report drawer, two trials switched from GPT-6.2 Sol to GPT-6.1 Sol and passed the same opening and closing focus checks. A later browser check caught focus theft when the drawer was already closed. The trial with design references passed and the one without them was rejected after the added guard reproduced the problem. One pair leaves the general benefit of references unverified. [Recorded workflow and replay](examples/agent_town_replay/README.md#replay-keyboard-focus-in-the-report-drawer)

## 9. Verified capabilities and remaining acceptance work

Requirements version v0.5. The evidence below includes public releases and local release candidates. Verify later stages in their own environments. [Published versions](https://github.com/yuyongyan29-dev/beaverloop/releases)

| Area | Verified | Still to verify |
| --- | --- | --- |
| Self-improvement | On its own source, v0.1.2 repaired cross-event regression loss and event priority. The upgraded controller added actual changed paths to each review round. All three entered the product with regression tests. A later candidate fixed undercounting from a shared list in benchmark branches, and the three public results were recomputed from saved records. | Repeat on more real defects and measure long-term regressions and manual corrections. |
| First-release loop | Discovery from committed offline tests, independent reproduction, historical regressions, similar-path checks, cooldown, oscillation limits, budgets, and pending-review limits. Verification can resume after editing is interrupted. Following source revisions creates isolated worktrees. Review, rejection, and export follow the current trial in the project directory. Historical previews remain accessible through an explicit state directory. | Static pages without tests can be checked for form names and page links. Dynamic pages and account-based workflows still need independently verifiable entry points. |
| Experience review | Single previews use the whole viewport. Paired previews sit side by side on wide screens and stack on narrow ones. Agent Town desktop controls and the MDN sidebar were compared with the source in Chromium and WebKit across 11 widths from 320 to 1280 pixels and in light and dark themes. At 320×256 and 200% text size, both views can scroll and expand by keyboard. Saved export details reopen with independent expansion state. BeaverLoop repaired reopening old rounds and keyboard switching in two rounds on itself. | Observe whether real users adopt the experience proposals. |
| Fixture and public projects | The report covers idle waiting and retry re-entry and can be replayed with Codex, Pi, or OMP with per-round acceptance or rejection. Mistune's empty input and performance fixes passed in two rounds with a protected first-round regression. Round two could be verified and exported after rejecting round one. Three humanize comparisons found two fixes in two calls in both the full and no-memory groups. Final results passed 219 baseline numeric cases and a later set of 25 fraction cases. | Measure long-term benefits, manual corrections after rejection, and regression rates across revisions. |
| GitHub and assistant hosts | Codex, Pi, and OMP ran real trials. The engine can watch labeled issues and current-commit failures, export per-round local commits, and explicitly deliver to and read back a GitHub release in an authorized fork. The release interface has mocked checks. A local gateway and app verified revision switching, readiness, conditional rollback, recovery from a lost response, and concurrent takeover. | The fork pilot stayed local. Online revision readback and rollback need separate authorization and testing per deployment environment. |
| Initial diagnosis with no candidates | The public release found three entry points in Agent Town and zero existing tests. After two checks were frozen, one background process fixed the waiting indicator, triggered the completion check, and reran the first. Synthetic events verified the waiting state, count, and running subtasks at actual endpoints. The public decamelize project had tests but no automatic candidate. A fresh Pi session followed the skill, selected 16 public API cases, and ran 32 upstream tests. Everything passed with zero repair calls. [Agent Town replay](examples/agent_town/README.md) · [decamelize contract](https://github.com/sindresorhus/decamelize/blob/48866469ca1793e1f163a964fc77e839f5038a3f/readme.md) | Agent Town's expectations came from project conventions and human confirmation. General autonomous inference of requirements remains to be evaluated. |
| Return to an existing trial | At one decamelize commit, two checks and three controls showed that a reopened summary distinguishes passes, missing tools, differing failures, and checks with no execution record without rerunning them. The released engine also repaired a bound session's summary access in its own isolated worktree, using the same check before and after. | Historical trials can show only the evidence they saved. Missing output cannot establish a past pass. |
| Extension, desktop, and mobile | A static Chromium popup and WeChat template bindings work as frozen checks. macOS desktop verification can click native controls and record time and peak resident memory. Six cases cover retry, explicit empty input, latency, form navigation, empty states, and notification motion. GitHub's isolated iPhone simulator read an element from a rendered local page. The official protocol for a WeChat guest counter was replayed. | The guest project opened, but the tested DevTools automation port listened on all interfaces, so a live click remains unverified there. Extension permissions, complex desktop interactions, and full native mobile workflows still need acceptance. Production use and error data remain deferred. |

v0.3.0 added read-only first-use diagnosis and structure trials. Structure mode selects candidate lines reached by existing tests and retains behavior, signatures, and surrounding definitions. A BeaverLoop v0.2.0 CLI function fell from 26 to 20 branch decisions. JMESPath's `Lexer.tokenize` went from 22 to 17 in separate Codex and Pi candidates. The baseline and both candidates passed 991 upstream tests and skipped the same one. The counts describe specific functions at pinned revisions. Other architecture, visual, and motion changes need independent checks.

Structure mode also verifies a form of import decoupling. When a consumer imports a definition through its own package entry point, freeze an offline check that observes it calling the original under that name, then try a direct import. Rerun upstream tests, inspect object identity from both public entry points, and verify explicit dependencies. Limit the edit to that import. Preserve the behavior and dependency checks in later changes. An Invoke 2.2.0 trial removed the loader from a three-module cycle, leaving the other two modules dependent on each other. Both revisions passed 129 loader and configuration tests. A later adopted revision included documentation changes and kept the checks. Reintroducing the old import reproduced and triggered a repair. BeaverLoop used one call in its own isolated worktree to repair a verifier that missed a same-named package attribute. The reviewed export matched the final implementation byte for byte. [Pinned source, configuration, and upstream tests](examples/invoke/README.md)

A targeted retry-lesson comparison used the same GPT‑6.2 Sol with Codex and Pi. Report trials dropped from three to two calls in both hosts. All four runs passed. At the same Linkding single-item starting fix, both settings used one call and passed single and bulk checks. Each setting ran once. [Recorded comparison](https://github.com/yuyongyan29-dev/beaverloop/pull/48)

pytest trials discover defects from committed tests. Startup records case IDs and actual inputs by file. Candidates must complete the same frozen cases. Report skips, expected failures, missing dependencies, and interruptions explicitly. In the pinned sqlparse replay, two rounds fixed grouping and transaction splitting. The second kept the first regression. Independent upstream tests moved from 477 passes and 3 failures to 480 passes, with the same two expected failures and one unexpected pass. BeaverLoop used the same path to fix missing inherited tests and reduce discovery complexity while keeping classification checks. [Replay and upstream cases](examples/sqlparse/README.md)

When an installed pytest verifier changes, a bound Codex session should request revalidation even with an empty queue. On the same project snapshot, preserve reviewed rounds, the edit boundary, and the frozen cases and inputs. If a new project revision is eligible, first follow the existing source handoff. When the committed project tree is identical, revalidate reviewed edits together in the successor before retaining their review. A failed revalidation or a changed review criterion leaves the original edits and reviews in their history worktree. An incomplete check stays unconfirmed and should not generate a repeated request for the same verifier, trial snapshot, and UTC date.

Automatic discovery can run self-contained TypeScript `node:test` suites against explicit relative module imports on supported Node.js versions. Direct and indirect relative imports may connect the selected implementation to a test. Explicit whole type-only imports and re-exports do not require a runtime module or widen the edit scope. The selected entry is the edit boundary, and helpers and assertions remain frozen. A project-wide check can edit its directly imported implementation files. Unsupported syntax and a missing runtime are inconclusive. Native execution checks behavior. A committed standalone `qa/verify-*` script qualifies if it uses synchronous `node:assert/strict` methods and has a supported offline import graph. The runner distinguishes a completed assertion, an escaping assertion failure, and incomplete execution. Type-checking and suites that need a build step or dependencies use the project-defined verifier.

The [Zod TypeScript pilot](examples/zod_json_schema/) uses pinned source and external verification. Round one fixes empty tuple export. Round two comes from an actual wrong string format in the candidate and reruns the tuple check. The two rounds used two model calls. The same upstream suite passed 166, 169, then 170 out of 170 cases. The work ran locally in isolated worktrees. Public replay also rejects a candidate that fixes strings while breaking tuples and independently verifies both exported commits.

In the [Agent Town motion pilot](examples/agent_town_motion/), the released engine first stopped the waiting marker from bouncing with reduced motion, then fixed sliding notices. Round two rechecked the marker. Standard motion remained intact. Both preferences were verified by triggering real notices and waiting states on the page.

On Debian 12, a normal account ran Linux candidate `2fd9b49` against public humanize commit `976484a`. Two signals repaired negative mixed fractions and integer rounding. Round two passed both frozen checks. Duplicate feedback entered the queue once. Two model calls produced two reviewed local commits. The source stayed clean. An authenticated Codex on a Mac supplied proposals, and Linux ran the controller, verification, and export. Model authentication on Linux remains to be verified independently. [Linux candidate evidence](https://github.com/yuyongyan29-dev/beaverloop/pull/22)

BeaverLoop also used the Linux candidate on itself. Round one reduced a receipt matching function from 11 to 7 branch decisions and preserved merge decisions. Round two fixed Linux classifying signal-interrupted checks as project failures and reran the first check. The first attempt's macOS system Python failed to start under isolation, so the candidate was rejected. With a verified interpreter, two calls produced two independently exported rounds in a fresh worktree. Using the resulting version as the baseline, one additional call separated process execution from result evaluation. The final candidate passed both earlier checks and the new complexity check.

The repository's daily GitHub maintenance reads committed source and recent merge records. The same trusted check reviews outside contributions. New or worsened risk is evaluated without counting existing debt as a new finding. The scheduled job rebuilds patches in isolation and opens a standard PR after verification. An identical patch already proposed gives way to the next file even after main advances. Decisions use actual automation commits and full diffs and distinguish open, closed unmerged, and merged requests. A changed patch needs fresh evidence. Merging ties current main and the final PR commit to completed checks. Sensitive changes go to review and missing evidence produces a hold. Each retrospective preserves the commit, source, and missing checks. Later proposals use verified maintenance decisions, versioned lessons matched by file, event and check purpose, and the same run's cleanup result. A newer unverified receipt pauses use of older evidence until polling verifies the new run. Static scan coverage primarily includes Python and execution entry points. [Maintenance guide (简体中文)](maintenance/README.md)

See the [four-way comparison](benchmarks/README.md), [reference results](benchmarks/reference-results.json), and [installation and trial guide](README.md) for replay instructions.
