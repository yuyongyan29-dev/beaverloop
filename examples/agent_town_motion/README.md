# 在真实项目里连续改进动效

Agent 小镇的等待标记会持续跳动，通知会滑入、滑出。打开系统的「减少动态效果」后，固定版本仍播放这两种动画。BeaverLoop 在独立工作树里分两轮修改样式。第二轮会重测第一轮的等待标记。试跑使用本地产生的测试会话。[Agent 小镇基准版本](https://github.com/yuyongyan29-dev/agent-town/tree/b2f685a9bdbc32ba70f3405b249ef8e268497d34)

| 系统偏好 | 原版 | 第一轮 | 第二轮 |
| --- | --- | --- | --- |
| 减少动态效果 | 标记每 0.9 秒跳动，通知滑动 0.3 秒 | 标记静止，通知保留原动效 | 标记静止，通知直接出现和消失 |
| 普通动效 | 标记跳动，通知滑入、滑出 | 与原版一致 | 与原版一致 |

三次都在实际页面点击了「回放」，读到了通知文字，并确认通知自行消失。随后向本机临时实例发送等待事件，读到可见的感叹号。这里测量的是页面上的标记和通知。

## 直接重放已验证的结果

从 BeaverLoop 仓库根目录运行，需要 Git、Node.js 20 及以上、Python 3.11 及以上。以下步骤使用新的临时目录。浏览器和依赖装在试跑环境中，重放无需调用模型。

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

下面直接运行真实小镇。每次启动都会分配本机临时端口，并以空的临时用户目录运行。两次输出分别给出普通模式和减少动效模式下实际读取的状态。浏览器和服务在命令结束时关闭。

```bash
export PLAYWRIGHT_BROWSERS_PATH="$trial/browsers"
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$trial/town/public/style.css" --round 0
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$trial/candidate/public/style.css" --round 2
```

## 让已安装的 BeaverLoop 自己跑两轮

在支持本地试跑的 macOS 上，沿用上面的临时目录与浏览器。正式版 v0.3.2 可以运行这份配置。它先冻结原样式，核对新增规则只作用于减少动效时的指定控件。浏览器再独立读取真正运行的控件。

```bash
python3 "$example/config.py" > "$trial/config.json"
beaverloop --state "$trial/state" init "$trial/town" --config "$trial/config.json"
beaverloop --state "$trial/state" run
beaverloop --state "$trial/state" status --summary
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$trial/state/worktree/public/style.css" --round 1
```

第一轮有待审修复且浏览器验证通过后，采纳这一轮，再提交已复现的通知反馈。

```bash
beaverloop --state "$trial/state" accept 1
beaverloop --state "$trial/state" signal replay-motion feedback '回放通知在减少动态效果模式下仍会滑动，请保留内容与清除时机。'
beaverloop --state "$trial/state" run
beaverloop --state "$trial/state" status --summary
"$trial/browser/bin/python" "$example/replay.py" "$trial/town" "$trial/state/worktree/public/style.css" --round 2
```

两轮都有各自的离线对照页，运行 `beaverloop --state "$trial/state" preview 2` 后，可在浏览器打开输出的文件。模型重新生成的候选取决于当次提案，采纳时以实际轮次和浏览器结果为准。
