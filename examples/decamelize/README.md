# Replay two rounds of decamelize separator fixes

English · [简体中文](README.zh-CN.md)

The trial introduced two controlled faults into a temporary copy of decamelize. It started from the committed `index.js` entry point. Automatic discovery listed the upstream test file and explained its exclusion because the file contains `process`. After a first check was configured, the same worktree handled the original feedback.

Each round used one model proposal. Round one fixed the default separator. Round two preserved the custom separator exactly and reran the first round's frozen check. The reviewed local export restored the pinned upstream implementation. [Pinned decamelize source](https://github.com/sindresorhus/decamelize/tree/48866469ca1793e1f163a964fc77e839f5038a3f)

| Stage | Default separator | Custom separator `X` | Upstream tests passed |
| --- | --- | --- | --- |
| Controlled baseline | `hello~world` | `helloxworld` | 13/32 |
| Round 1 | `hello_world` | `helloxworld` | 26/32 |
| Round 2 | `hello_world` | `helloXworld` | 32/32 |

## Replay without a model

Run these commands from the BeaverLoop checkout or an extracted source distribution. You need Git, Node.js 22 or newer, and Python 3.11 or newer. Bash and Zsh accept the commands below. On Windows, use a disposable destination for the Git clone and pass its path to `py -3 examples/decamelize/replay.py`.

```sh
pilot=$(mktemp -d)
git clone --no-checkout https://github.com/sindresorhus/decamelize.git "$pilot/source"
python3 examples/decamelize/replay.py "$pilot/source"
```

You can also pass an existing local Git checkout containing the pinned commit. The script reads three committed files and runs entirely in a temporary copy. It replays the two recorded edits, checks both separator outputs at each stage, and runs all 32 original upstream tests each time. Keeping the first repair is required for round two to pass.

The upstream tests include timing assertions. If a timing assertion fails, wait for other CPU-intensive jobs to finish before replaying.
