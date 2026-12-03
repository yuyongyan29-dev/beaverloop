# Start with Agent Town before it has tests

English · [简体中文](README.zh-CN.md)

Agent Town displays a coding assistant's activity in a town. The public revision has three application entry points. BeaverLoop's initial diagnosis found zero test files. The project documents session events that can be sent directly, so synthetic events can verify what a user sees on the page. [Pinned upstream revision and sample events](https://github.com/yuyongyan29-dev/agent-town/blob/b2f685a9bdbc32ba70f3405b249ef8e268497d34/README.md#L71-L87)

Follow the [runner installation guide](../../skills/beaverloop/references/runner.md#select-a-runner) and use `beaverloop --version` to confirm the command is available on your PATH. You also need Git and Python 3.11 or later. Run the command from the BeaverLoop root. It fetches the pinned public revision into a temporary directory and inspects it. On macOS with Node.js 20 or later, it also uses a read-only source snapshot, temporary user directory, and synthetic events to reproduce two known problems. Linux and Windows display the read-only diagnosis. This step makes zero model calls.

```sh
python3 examples/agent_town/run_demo.py
```

On macOS, add `--improve` with authenticated Codex, Pi, or OMP to run a trial in an isolated checkout. Once the background controller has started, you can close the terminal. Keeping it open shows each round before the controller waits for new events. Use `beaverloop --state <state-directory> status --summary` to see pending changes and `beaverloop --state <state-directory> stop` to pause. Use `--host pi` to select Pi. Both modes accept `--source /path/to/agent-town` for offline use with an existing checkout containing the pin.

```sh
python3 examples/agent_town/run_demo.py --improve
```

v0.3.2 replays both rounds. Starting with v0.3.3, the assistant also receives guidance to verify both the completion count and running subtasks in round two.

## What each round verifies

| Synthetic event sequence | Baseline | After round 1 | After round 2 |
| --- | --- | --- | --- |
| One of two active tools awaits approval while the other finishes | The waiting indicator disappears early | The indicator stays visible until the approval-waiting tool finishes | Still passes |
| End a session without the optional reason, then repeat the event | The session completes with a count of 0 | The count is still 0 | The count is 1, matching an explicit normal ending |
| End a session normally while a subtask is still active | The subtask disappears early | The subtask still disappears early | The subtask stays visible until its own completion event |

These results come from one v0.3.2 background trial. Two expectations were frozen from the public entry point before startup. After the first repair, the controller triggered the second check. Each round made one model call. Round two passed both checks. The local session and reporting endpoints independently confirmed the table at each stage. An earlier count-only check missed the disappearing subtask, so both visible outcomes are now required. Fresh proposals and round counts may vary. The script reports rounds with recorded passing evidence.

For your own project, choose an operation with a clear expected result. Cover a normal and an edge input, then choose an adjacent behavior to recheck after the fix. The controller waits when checks pass and there are no new events. [How the checks connect](config.py) · [Waiting indicator check](waiting.mjs) · [Session completion check](completion.mjs)
