# Improve motion across two rounds in Agent Town

English · [简体中文](README.zh-CN.md)

Agent Town's waiting marker bounces continuously and its notifications slide. The pinned version still plays both animations with the system's reduced-motion setting enabled. BeaverLoop changes the styles in two rounds in an isolated worktree. Round two reruns the waiting-marker check. The trial uses local synthetic sessions. [Pinned Agent Town baseline](https://github.com/yuyongyan29-dev/agent-town/tree/b2f685a9bdbc32ba70f3405b249ef8e268497d34)

| System preference | Baseline | Round 1 | Round 2 |
| --- | --- | --- | --- |
| Reduced motion | The marker bounces every 0.9 seconds and notifications slide for 0.3 seconds | The marker stays still and notifications keep their original motion | The marker stays still and notifications appear and disappear directly |
| Standard motion | The marker bounces and notifications slide in and out | Same as the baseline | Same as the baseline |

At every stage, the verifier clicked Replay on the real page, read the notification text, and observed it disappear. It then sent a waiting event to the temporary local instance and read the visible exclamation mark.

## Replay the verified results

Run from the BeaverLoop repository root with Git, Node.js 20 or later, and Python 3.11 or later. These steps use a fresh temporary directory for the browser and dependencies. Replay makes zero model calls.

```bash
example="$PWD/examples/agent_town_motion"
trial="$(mktemp -d)"
git clone --no-checkout https://github.com/yuyongyan29-dev/agent-town.git "$trial/source"
git -C "$trial/source" worktree add --detach "$trial/town" b2f685a9bdbc32ba70f3405b249ef8e268497d34
git -C "$trial/source" worktree add --detach "$trial/candidate" b2f685a9bdbc32ba70f3405b249ef8e268497d34
git -C "$trial/candidate" apply "$example/reviewed.patch"
(cd "$trial/town" && npm ci --ignore-scripts --no-audit --no-fund)
python3 -m venv "$trial/browser"
"$trial/browser/bin/python" -m pip install playwright==1.65.2
PLAYWRIGHT_BROWSERS_PATH="$trial/browsers" "$trial/browser/bin/python" -m playwright install --only-shell chromium
```

Start the real Agent Town application. Each run uses a temporary localhost port and an empty temporary user directory. The two outputs show observed browser states in standard and reduced motion. The browser and server close when the command ends.

```bash
export PLAYWRIGHT_BROWSERS_PATH="$trial/browsers"
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$trial/town/public/style.css" --round 0
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$trial/candidate/public/style.css" --round 2
```

## Run two rounds with BeaverLoop

On macOS with local trials enabled, reuse the temporary directory and browser above. The v0.3.2 release can run this configuration. The trial freezes the original styles and checks that new rules affect the named controls only with reduced motion. An independent browser then reads the running controls.

```bash
loop=beaverloop
state="$trial/state"
python3 "$example/config.py" > "$trial/config.json"
"$loop" --state "$state" init "$trial/town" --config "$trial/config.json"
```

After initialization, run and verify the first round.

```bash
"$loop" --state "$state" run
"$loop" --state "$state" status --summary
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$state/worktree/public/style.css" --round 1
```

When round one has a pending fix and the browser check passes, accept it and queue the reproduced notification feedback.

```bash
"$loop" --state "$state" accept 1
"$loop" --state "$state" signal replay-motion feedback '回放通知在减少动态效果模式下仍会滑动，请保留内容与清除时机。'
"$loop" --state "$state" run
"$loop" --state "$state" status --summary
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$state/worktree/public/style.css" --round 2
```

Each round has an offline comparison. Run `"$loop" --state "$state" preview 2` and open the reported file in a browser. Regenerated proposals vary by run. Review the actual candidate and browser results before accepting.

## Use the case in a source installation

The source includes the `status-motion` case. When selected, it asks both motion proposals to trigger the notification, verify both system preferences, and recheck the prior round. The trial configuration and browser still determine whether the result passes.

Run the following from the BeaverLoop repository root. The v0.3.2 release can use the default configuration in the preceding section.

```bash
python3 -m venv "$trial/beaverloop-source"
"$trial/beaverloop-source/bin/python" -m pip install .
python3 "$example/config.py" --status-motion > "$trial/config-with-case.json"
loop="$trial/beaverloop-source/bin/beaverloop"
state="$trial/state-with-case"
"$loop" --state "$state" init "$trial/town" --config "$trial/config-with-case.json"
```

After initialization, continue with the first-round commands above. Each path uses its own trial directory. The source trial uses the executable it just installed.
