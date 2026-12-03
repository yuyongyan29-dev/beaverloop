# 换模型继续修复真实回放流程

[English](README.md) · 简体中文

在 Agent 小镇点击「回放」，接口正常返回空列表和接口返回 503 都会显示「没有可回放的事件」。这个试跑把两种状态分开，并验证请求未完成时连续激活回放只发一次请求。同一试跑的下一轮沿用已通过的检查。应用运行在本机临时实例，使用测试事件。 [Agent 小镇固定版本](https://github.com/yuyongyan29-dev/agent-town/tree/b2f685a9bdbc32ba70f3405b249ef8e268497d34)

四组使用同一版本、检查、信号和调用上限。每个首轮模型各做一次，分别使用基础说明和补充设计约定的说明。约定来自既有页面，包括沿用工具栏和提示组件、保留短中文文案，并在下一轮继续遵守已经采纳的交互。可编辑范围固定在回放启动函数所在的代码段，其他交互和样式受到冻结检查保护。第二轮改用另一模型，只有检查仍失败时才请求改动。

| 首轮模型 | 设计约定 | 第二轮结果 | 模型调用 |
| --- | --- | --- | --- |
| GPT‑6.2 Sol | 基础说明 | 重复请求已经在首轮解决 | 1 |
| GPT‑6.2 Astra | 基础说明 | 重复请求已经在首轮解决 | 1 |
| GPT‑6.2 Sol | 附项目设计约定 | Astra 修复重复请求并守住首轮验收 | 2 |
| GPT‑6.2 Astra | 附项目设计约定 | Sol 修复重复请求并守住首轮验收 | 2 |

四份最终候选均通过实际浏览器验收。这次各组只运行一次，记录可以复看，样本不足以判断补充提示能否普遍改善质量或减少调用。 [逐组结果](evidence/results.json)

## 重放保存的结果

先执行[动效案例的环境准备](../agent_town_motion/README.zh-CN.md#直接重放已验证的结果)中的第一个命令块，保留其中生成的 `trial` 和 `town` 工作树。以下命令从 BeaverLoop 仓库根目录运行。

```bash
replay="$PWD/examples/agent_town_replay"
export PLAYWRIGHT_BROWSERS_PATH="$trial/browsers"
for arm in sol-base astra-base sol-design astra-design; do
  git -C "$trial/source" worktree add --detach "$trial/$arm" b2f685a9bdbc32ba70f3405b249ef8e268497d34
  git -C "$trial/$arm" apply --unidiff-zero "$replay/evidence/$arm.patch"
  "$trial/browser/bin/python" "$replay/browser.py" "$trial/town" "$trial/$arm/public/js/main.js" 2
done
```

浏览器检查打开真实页面，用键盘触发回放。失败响应由本地测试控制，空响应和恢复后的数据来自同一个本机后端。两组显示条件覆盖 390 像素的减少动效模式及 1280 像素的普通模式。浏览器脚本会核对错误提示、空状态、恢复、开始和退出回放，以及延迟响应时的请求次数。

## 复跑回放提示和减少动效的两轮交接

另一次试跑由 GPT‑6.2 Sol 修复回放失败提示，浏览器确认键盘可以重试后才采纳。GPT‑6.1 Sol 接着只改通知样式。两轮都使用来自同一版本的工具栏组件和项目说明，第二轮再次通过第一轮的提示和空态检查。 [实测记录](evidence/sol-notice-results.json)

从 BeaverLoop 仓库根目录先执行[动效案例的环境准备](../agent_town_motion/README.zh-CN.md#直接重放已验证的结果)中的第一个命令块，再在同一终端执行下面的命令。第一个包含回放修复，第二个同时包含回放修复和通知动效改进。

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

两轮都会在实际页面用键盘触发失败通知，等待通知消失并重试读回空态。第二轮在 390 像素的减少动效模式中无入场动画、退出过渡为零，在 1280 像素的普通模式中保留原有 0.3 秒过渡。复跑无需模型账户。 [Agent 小镇许可证](evidence/LICENSE-agent-town.txt)

## 复跑报表抽屉的键盘焦点

原页面按 Enter 可以打开报表，但焦点留在工具栏。按 Esc 可以关闭抽屉，焦点却没有回到报表按钮。两组试跑都由 GPT-6.2 Sol 把打开后的焦点移入抽屉，再由 GPT-6.1 Sol 修复关闭后的焦点回归。两组都调用两次，从相同提交出发，使用相同验收和审阅理由，唯一差异是是否提供设计摘录。

配对结束后，新增的实际浏览器检查发现了一处回归。抽屉已经关闭时，在“派单”上按 Esc，无摘录组仍将焦点抢回“报表”，有摘录组保留“派单”焦点。BeaverLoop 把新增检查纳入验收，在一组保留两轮，在另一组退回第二轮。两组原有验收均通过。这里只跑了一对，设计摘录能否普遍改善效果仍待验证。[逐组记录](evidence/drawer-focus-results.json)

从 BeaverLoop 根目录先运行[动效案例的环境准备](../agent_town_motion/README.zh-CN.md#直接重放已验证的结果)中的第一个命令块，再执行以下命令。浏览器在 390 像素减少动效模式和 1280 像素普通模式检查同一组操作。复跑无需调用模型。

```sh
replay="$PWD/examples/agent_town_replay"
export PLAYWRIGHT_BROWSERS_PATH="$trial/browsers"
revision=b2f685a9bdbc32ba70f3405b249ef8e268497d34
for stage in first reviewed rejected; do
  git -C "$trial/source" worktree add --detach "$trial/drawer-$stage" "$revision"
done
git -C "$trial/drawer-first" apply --unidiff-zero --include=public/js/hud.js "$replay/evidence/drawer-with-context.patch"
git -C "$trial/drawer-reviewed" apply --unidiff-zero "$replay/evidence/drawer-with-context.patch"
git -C "$trial/drawer-rejected" apply --unidiff-zero "$replay/evidence/drawer-without-context.patch"
"$trial/browser/bin/python" "$replay/drawer_keyboard.py" "$trial/town" "$trial/town" original
for stage in first reviewed rejected; do
  "$trial/browser/bin/python" "$replay/drawer_keyboard.py" "$trial/town" "$trial/drawer-$stage" "$stage"
done
```

## 重跑其中一组并换模型

在 macOS 已登录 Codex 的环境中，选用自己能调用的两个模型。运行 `config.py` 时可加 `--design`。每组使用不同试跑目录。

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

第一轮通过后，用同一状态目录交接。第二轮若发现重复请求已得到控制，会保留原候选。

```bash
"$trial/browser/bin/python" "$replay/switch.py" "$state" --model gpt-6.1-sol
"$loop" --state "$state" status --summary
"$trial/browser/bin/python" "$replay/browser.py" "$trial/town" "$state/worktree/public/js/main.js" 2
```
