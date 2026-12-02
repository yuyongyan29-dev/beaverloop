# Continue a real playback fix across model changes

English · [简体中文](README.zh-CN.md)

When a user selects Replay in Agent Town, both an empty response and an HTTP 503 show the same no-events message. This trial separates those states and verifies that repeated activation while a response is pending sends only one request. The next round retains the checks that already passed. The application runs locally with synthetic events. [Pinned Agent Town revision](https://github.com/yuyongyan29-dev/agent-town/tree/b2f685a9bdbc32ba70f3405b249ef8e268497d34)

All four runs used the same revision, checks, signals, and call limit. Each starting model ran once with the basic prompt and once with project design conventions. Those conventions came from existing pages and covered reuse of toolbar and notice components, concise Chinese copy, and retention of accepted interaction choices. The edit scope was the playback start function. Frozen checks protected other interactions and styles. The second round switched models and requested a change only when a check still failed.

| First-round model | Design context | Round 2 result | Model calls |
| --- | --- | --- | --- |
| GPT‑6.2 Sol | Basic prompt | Round 1 had already eliminated the duplicate request | 1 |
| GPT‑6.2 Astra | Basic prompt | Round 1 had already eliminated the duplicate request | 1 |
| GPT‑6.2 Sol | Project design conventions | Astra removed the duplicate request and preserved the first-round behavior | 2 |
| GPT‑6.2 Astra | Project design conventions | Sol removed the duplicate request and preserved the first-round behavior | 2 |

All four final candidates passed real browser checks. Each setting ran once. The records can be replayed, but the sample is too small to establish a general quality or call-count benefit. [Per-run results](evidence/results.json)

## Replay recorded results

Run the first block under [the motion example's setup](../agent_town_motion/README.md#replay-the-verified-results) and keep the resulting `trial` directory and `town` worktree. Run these commands from the BeaverLoop repository root.

```bash
replay="$PWD/examples/agent_town_replay"
export PLAYWRIGHT_BROWSERS_PATH="$trial/browsers"
for arm in sol-base astra-base sol-design astra-design; do
  git -C "$trial/source" worktree add --detach "$trial/$arm" b2f685a9bdbc32ba70f3405b249ef8e268497d34
  git -C "$trial/$arm" apply --unidiff-zero "$replay/evidence/$arm.patch"
  "$trial/browser/bin/python" "$replay/browser.py" "$trial/town" "$trial/$arm/public/js/main.js" 2
done
```

The browser opens the real page and starts playback by keyboard. The local test controls the failure response, while empty and recovered data come from the same local backend. It covers 390 pixels with reduced motion and 1280 pixels with standard motion. The script checks error and empty states, recovery, entry into and exit from playback, and the request count when a response is delayed.

## Replay the playback fix and reduced-motion follow-up

In another trial, GPT‑6.2 Sol repaired the playback failure notice. The candidate was accepted after a browser confirmed keyboard retry. GPT‑6.1 Sol then changed only the notification styles. Both rounds used the same toolbar and project guidance, and round two passed the prior notice and empty-state checks again. [Recorded results](evidence/sol-notice-results.json)

From the BeaverLoop repository root, run the first block under [the motion example's setup](../agent_town_motion/README.md#replay-the-verified-results), then run the commands below in the same terminal. The first includes the playback repair. The second adds the reduced-motion change.

```bash
replay="$PWD/examples/agent_town_replay"
export PLAYWRIGHT_BROWSERS_PATH="$trial/browsers"
revision=b2f685a9bdbc32ba70f3405b249ef8e268497d34
for phase in notice-first notice-second; do
  git -C "$trial/source" worktree add --detach "$trial/$phase" "$revision"
  git -C "$trial/$phase" apply --unidiff-zero "$replay/evidence/sol-notice-error.patch"
done
git -C "$trial/notice-second" apply --unidiff-zero "$replay/evidence/sol-notice-motion.patch"
"$trial/browser/bin/python" "$replay/notice_motion.py" "$trial/town" "$trial/notice-first" 1 &&
"$trial/browser/bin/python" "$replay/notice_motion.py" "$trial/town" "$trial/notice-second" 2
```

Both stages trigger a failure notice from the real page by keyboard, wait for it to disappear, and retry to read the empty state. At 390 pixels with reduced motion, round two has no entrance animation and zero exit transition. At 1280 pixels with standard motion it retains the 0.3-second transition. Replay requires no model account. [Agent Town license](evidence/LICENSE-agent-town.txt)

## Repeat one trial and switch models

On macOS with Codex authenticated, choose two models you can call. Add `--design` to `config.py` to include the design context. Use a separate trial directory per run.

```bash
"$trial/browser/bin/python" -m pip install https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl
loop="$trial/browser/bin/beaverloop"
state="$trial/replay-with-design"
revision=b2f685a9bdbc32ba70f3405b249ef8e268497d34
"$trial/browser/bin/python" "$replay/config.py" "$trial/town" --model gpt-6.2-sol --design > "$trial/replay.json"
"$loop" --state "$state" init "$trial/town" --revision "$revision" --config "$trial/replay.json"
"$loop" --state "$state" run
"$loop" --state "$state" status --summary
"$trial/browser/bin/python" "$replay/browser.py" "$trial/town" "$state/worktree/public/js/main.js" 1
```

After round one passes, hand off using the same state directory. If the duplicate request is already under control, the second round retains the first candidate.

```bash
"$trial/browser/bin/python" "$replay/switch.py" "$state" --model gpt-6.1-sol
"$loop" --state "$state" status --summary
"$trial/browser/bin/python" "$replay/browser.py" "$trial/town" "$state/worktree/public/js/main.js" 2
```
