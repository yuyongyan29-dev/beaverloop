# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop 的河狸吉祥物" width="112" align="right">

[English](README.md) · 简体中文

## 第一次使用

### 只读诊断

把[首页上的只读诊断入口](https://github.com/yuyongyan29-dev/beaverloop/blob/main/README.zh-CN.md#只读诊断)交给当前项目的编程助手，在项目里发这句话。

> 帮我看看这个项目现在能验证什么，先别改

**先列出能查什么。** 在要检查的项目目录运行下面的完整命令，再决定哪些测试能跑。它在临时环境中使用正式发布的 BeaverLoop，可在 macOS、Linux 和 Windows 上运行，需要 Git、Python 3.11 或更新版本和 uv。

```sh
uvx --isolated --from https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl beaverloop inspect . --json
```

这条命令读取项目已提交的版本。报告列出识别到的入口、测试文件、候选检查和 Python 结构问题。此时跑过的项目测试为零。

从当前源码安装时，可以直接指定已提交的入口文件，例如 `beaverloop inspect server/index.js --json`。报告用 `selected_entry` 记录指定的入口，并给出所在项目和提交号。

**已有的离线测试在临时副本里跑。** 按报告中的 `revision` 把对应提交导出到项目外的临时目录。在副本中使用项目已有的离线测试命令，或已识别的 Python `unittest`、Node.js `node:test` 标准测试工具。如果没发现支持的检查，说清跑了零项的原因。已有检查跑不起来时，说清缺少什么条件。

**用好懂的话汇报结果。** 说清找到了什么、实际跑了哪些测试和结果如何、还有什么无法确认。

BeaverLoop 帮你把现有软件里能复现的问题变成可以审阅的改动。它先检查项目行为，再让 Codex 或 Pi 在独立 Git 工作树提出改动。每轮都通过独立验收，并复查之前已经通过的检查。

[离线复跑报表](#复跑双路径样板) · [实测前后对比](#实测前后对比) · [编程助手接入](#在编程助手里使用) · [开始本地试跑](#让项目持续改进) · [指定自己的验收方式](#指定自己的验收方式) · [跨轮迭代与审核](#跨轮迭代与审核) · [参与贡献](#开发)

## 实测前后对比

以下试跑使用固定的起点，并独立检查候选改动。每一行都可以打开复跑步骤、结果记录或当时的源码版本。

| 案例 | 改前 | 改后 | 证据或复跑 |
| --- | --- | --- | --- |
| 报表导出与重试 | CSV 表头顺序错误，重试写了 2 份文件。 | 第一轮修好表头，重试仍重复生成文件。第二轮重试返回首份文件，没有重写，并通过首轮导出检查。 | [离线重放](#复跑双路径样板) |
| Agent 小镇会话状态 | 一个工具结束就清掉另一个工具的等待提示。结束会话还会漏计完成次数，或隐藏仍在运行的任务。 | 首轮保留等待提示。第二轮重验提示，确认完成只计一次，并保留仍在运行的任务。 | [从公开项目入口复跑](examples/agent_town/README.md) |
| Agent 小镇回放 | 空列表和 503 都显示同一条提示。 | 页面区分失败和空列表，支持键盘重试，加载期间重复触发只发 1 次请求。 | [浏览器重放](examples/agent_town_replay/README.md) · [逐组结果](examples/agent_town_replay/evidence/results.json) |
| Agent 小镇减少动效 | 开启减少动效后，等待标记仍每 0.9 秒跳动，通知仍滑动 0.3 秒。 | 标记静止，通知直接出现和消失。第二轮重查了标记，普通模式保留原动效。 | [浏览器重放](examples/agent_town_motion/README.md) |
| Linkding 书签归档与恢复 | 重复请求刷新时间戳，导致增量同步再次取得同一书签。 | 单条和批量操作只更新实际改变状态的记录，同时复验旧 SQLite 库升级和备份恢复。 | [三阶段重放](examples/linkding_archive/README.md) |
| JMESPath 词法分析 | 目标函数有 22 个分支决策。 | 候选降到 17 个。改前改后各有 991 项上游测试通过，均跳过同一项。 | [固定源码](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) · [试跑记录](https://github.com/yuyongyan29-dev/beaverloop/pull/4) |
| BeaverLoop 自身 | 后续事件可能漏查已通过的回归，例行巡检可能排在运行错误之前。 | 已保存的试跑同时通过历史回归和紧急信号排序检查。 | [冻结检查](examples/self_host/config.py) · [逐组结果](benchmarks/reference-results.json) |
| Mistune 命令行 | 显式传入空内容时可能改用管道文本。普通 Markdown 的制表符处理超过测试上限。 | 显式空输入保持为空，制表符处理通过了相同输入的耗时检查，最后两项检查同时通过。 | [冻结检查](examples/mistune/config.py) · [复跑说明](benchmarks/README.md) |
| humanize 分数格式 | 原版在 25 项上游分数用例中失败 7 项。 | 三次重放中，完整循环各做完两项修复，最终 25 项全通过。 | [三次记录与离线复核](examples/humanize/README.md) |

### 对照回放

报表、BeaverLoop 自身和 Mistune 的[参考回放](benchmarks/reference-results.json)在固定的信号顺序和调用预算下，每项任务都取得下表结果。修好的检查指起点失败且结束时通过的独立检查。

| 策略 | 每项任务修好的检查 | 每项任务的提案调用 |
| --- | ---: | ---: |
| 完整循环 | 2 | 2 |
| 定时提示 | 2 | 4 |
| 去掉跨轮记忆 | 2 | 2 |
| 单次提示 | 1 | 1 |

定时组在没有新信号的时段也调用了模型。完整组和去记忆组共享第一个成功轮次，这次调用计入两组。对照记录了调用次数和检查结果，跨轮记忆对长期质量的影响仍需验证。 [方法与复跑步骤](benchmarks/README.md)

### 平台验收

| 环境 | 已验证行为 |
| --- | --- |
| [扩展弹窗](examples/extension/README.md) | 临时 Chromium 加载静态扩展并读到预期的弹窗文字。 |
| [macOS 桌面](examples/platforms/README.md) | 核验器点击原生复选框、读回状态，并记录任务耗时和进程内存峰值。 |
| [微信模板与 iOS 预览](examples/devices/README.md) | 冻结检查编译并读回微信模板绑定的文字。独立 iOS 模拟器渲染本地页面并读回指定元素。微信模拟器点击另有专门试跑和当前验收范围。 |

## 让项目持续改进

在 macOS 上登录 Codex CLI 或 Pi，进入自己的 Git 项目目录，再运行安装和启动命令。只安装了 Pi 时会自动选用它；两个助手都安装时，可在首次启动时指定 `beaverloop start --host pi`。

```sh
uv tool install https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl
uv tool run --offline beaverloop start
uv tool run --offline beaverloop status --summary
```

后两行沿用 uv 安装的版本，即使终端优先找到另一份安装也能使用。已有安装时，升级可在第一行加 `--upgrade`。也可以在 Python 虚拟环境用 `python -m pip install` 安装同一地址，然后用该环境的 `python -I -m self_improve`。下文用 `beaverloop` 简写你所选的启动方式。

首次启动会为当前项目创建独立工作树，并在项目外保存进度。再次从项目或其子目录启动会找到同一个试跑。摘要显示正在做什么、哪些检查无法确认、还有哪些轮次等你审阅。使用 `beaverloop stop` 暂停后台，`beaverloop start` 恢复。默认试跑在本机运行，生成的修改保留在独立工作树里。

如果重点是拆解难维护的 Python 函数，可在**第一次启动**时运行 `beaverloop start --focus structure`。工具从已提交源码寻找分支较多的函数，先用现有标准库单测核对具体执行到的源码行，再选择一项改进。验收会复核原测试、函数签名、周边定义和新增辅助函数的分支数。缺少可验证的用例时会给出原因。分支决策数统计条件、循环、短路表达式和异常分支，8 个决策起列入候选；只记录实际跑到目标函数的测试。已有试跑时可用 `beaverloop --state ~/trial-structure init . --focus structure` 新建独立试验，再用相同的状态目录启动。

## 在编程助手里使用

只做一次诊断，直接用[第一次使用](#第一次使用)的命令。要持续试跑，再按[安装方式](#让项目持续改进)安装 BeaverLoop。[通用技能](skills/beaverloop/SKILL.md)的安装工具需要 Node.js 22.20.0 或更新版本和 npm。以下命令以 Pi 为例，使用 Claude Code 或 Cursor 时，把 `--agent pi` 改为 `--agent claude-code` 或 `--agent cursor`。

**个人安装**

个人在多个仓库使用同一个助手时，只需安装一次。技能保存在当前用户的目录里，项目文件保持原样。

```sh
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --global --yes
```

**项目安装**

在项目根目录运行以下命令，团队可以将技能和 `skills-lock.json` 一起纳入版本管理。

```sh
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --yes
```

安装结果列出 `beaverloop` 后，到要试跑的项目里新开助手会话，说「在独立工作树里开始持续改进」。后台试跑由 Codex CLI 或 Pi 执行。

如果只读诊断发现零项候选检查，可以把项目的公开使用示例或本地产品入口交给助手，让它先用测试数据验证一个真实操作，再决定是否在独立工作树里试改。[Agent 小镇复跑](examples/agent_town/README.md)展示了这个起点。

使用 Codex 时也可以安装对话插件。要让会话钩子生效，请在 Codex 的 Hooks 设置中审阅并启用。

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

## 指定自己的验收方式

自动发现支持离线 Python 标准库单测、独立 Node 内置测试，以及带表单和页内链接的静态 HTML 项目。页内链接的检查会核对目标及其外层是否隐藏。需要浏览器计算样式才能确定的情形会跳过，已冻结的旧试跑继续使用原检查。其他项目可提供自己的验收配置。

自定义流程可从 [报表配置](examples/report/config.json) 复制一份配置到项目外。设置任务目标 `goal`、允许改动的路径 `allow`，再填写 `checks`。一个检查包含独立运行的命令、预期的标准输出和可触发它的事件类型。退出码为零且标准输出与预期一致才算通过。`on` 写 `"*"` 时会在启动和后续事件上运行，目标检查通过后也会用于验证后续改动。

用实际任务入口验证文件、状态或输出。可在每项检查填写 `edit_paths`，将该轮的修改限制在项目 `allow` 和当前检查都允许的文件里。检查及其依赖的辅助文件应放在允许修改的范围之外，直接出现在检查命令中的源码文件也会被控制器保护。测试启动及写入使用测试数据与临时目录 `TMPDIR`。

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app --config ~/my-app-trial.json
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
```

启动会自动检查选定的 Git 版本。测试程序或应用观察到异常后，可以把事件交给已经运行的控制器。每个真实事件用一个稳定编号，重复提交同一编号会被去重。

```sh
beaverloop --state ~/trial-my-app signal export-284 report.retry '同一次重试产生了两份文件'
```

`status` 会给出独立工作树地址、已核验的检查、待审轮次和模型调用数。用 `git diff` 查看工作树里的已跟踪文件差异，新文件也保留在工作树里。`accept 1` 会标记第一轮已审，`reject 1 --reason '原因'` 会移除该轮并在重放时保护当时适用、在新基线上仍通过的检查。`stop` 会在当前尝试结束后停下，你可以用 `start` 在后台恢复，或用 `watch` 在前台恢复。升级时可继续使用原来的试跑状态目录。

## 跨轮迭代与审核

- `status` 展示各轮的文件、改前证据、通过的检查和验证结果。从源码安装时，即使没有产生改动，`status --summary` 也会逐项显示最近结果、触发信号和缺少的证据。待审默认最多三轮。同一失败两次进入冷却，连续试改在重叠文件上破坏原有检查会暂停。审阅原因后可以用 `resume` 解除暂停。已返回的提案在核验中被中断时，恢复会接着核验。用 `configure --daily-calls 3 --max-pending 2` 可以调整额度和待审上限，已发生的调用仍计入当日用量。
- 检查可用 `cases` 引用从可复跑用例整理的验收方法，包含 `retry`、`explicit-empty`、`latency`、`form-navigation`、`empty-state`。从当前源码安装时，还可以引用 `status-motion` 检查状态提醒的动效。只有当前检查引用的案例才进入助手上下文。检查可用 `related` 指定同类入口的检查编号，某轮修复后会自动排查。给体验检查同时设置 `area` 和 `preview`，后者为在只读快照中生成离线 HTML 的命令。通过后用 `preview 1` 查看改前和候选方案，审核前暂停同一区域的新提案。预览支持原生 HTML 交互，禁止运行项目脚本。
- 后台监测以当前提交启动的试跑。原项目有后续提交时，新版本在另一工作树继续，继承可复验的回归、反馈和当日用量。待审轮次和手改会先保留，状态中列出处理原因。显式指定历史提交可固定起点。从项目目录查看、审阅和导出时，指向当前版本的轮次。要回看历史轮次，可以用 `--state <旧试跑目录>` 指定其预览、审阅或导出。
- `host` 支持 `codex`（默认）和 `pi`，`model` 填已登录宿主可用的模型名。两种宿主都只返回文本编辑，控制器独立运行检查。配置中的 `max_calls_per_day` 按 UTC 日限制调用次数，`agent_timeout` 限制一次提案耗时。请使用测试数据，并缩小可发给模型的源码范围。
- 已审轮次可用 `export <新目录>` 在独立副本生成逐轮提交。授权交付某个本人 GitHub 复刻时，`publish-pr <所有者/仓库> <新目录>` 在该复刻中创建合并请求。`issue <所有者/仓库> <编号>` 只读导入问题单。`release <所有者/仓库> <请求编号> <标签> --head <完整提交号>` 要求通过检查、匹配已审源码与交付凭据，并回读 GitHub 版本。自动正常合并要求单提交及服务器严格的最新分支保护；已正常合并的多提交请求可以核对后发布 GitHub 版本。
- 启动时额外指定 `start --github 所有者/仓库`，后台每五分钟只读查询该源码仓库最近更新的 30 个带 `beaverloop` 标签的开放问题和当前提交最近的 30 条失败检查。同一问题内容和同一检查尝试各入队一次。
- 已有发布网关的项目可以按应用单独授权部署。发布后从实际应用核对版本与就绪情况，遇到明确失败且发布仍归本次操作所有时，可回退并复核旧版本。接入条件见[应用发布与回退](examples/deployment/README.md)。

## 复跑双路径样板

克隆 BeaverLoop 仓库，在根目录运行离线报表重放。Windows 上也可用 `py -3`。

```sh
git clone https://github.com/yuyongyan29-dev/beaverloop.git
cd beaverloop
python3 examples/report/replay.py
```

脚本在临时目录逐轮重放两份已保存的改动，每次都调用实际的报表命令，检查输出和文件。第一轮修正表头，第二轮在正常导出继续通过的前提下，确认重试只返回首份报表且保持文件原样。 [原试跑记录](https://github.com/yuyongyan29-dev/beaverloop/pull/36)

**从头运行。** 让 BeaverLoop 复现错误、调用模型并重新生成两轮提案。

在 macOS 上登录 Codex CLI 或 Pi 后，克隆本仓库，在仓库根目录运行下面这条命令。

```sh
uv run --no-project --with . python examples/report/run_demo.py
```

默认用 Codex。用 Pi 时在命令末尾加 `--host pi`，需要指定模型时再加 `--model <已登录助手可用的模型名>`。样板会创建临时仓库和独立工作树。正常路径验证只生成一份内容正确的报表，且调用数保持不变。重试路径把实际产生的重复报表事件交给后台程序，验证同一请求只保留首份报表且不会重写它，再重跑首轮检查。运行结束会显示本地试跑地址。

## 开发

欢迎提交问题复现、文档修正、测试和代码改进。参与前请读[贡献指南](CONTRIBUTING.md)，了解如何验证改动，以及哪些材料适合公开。

```sh
python -m pip install . mypy ruff
python -m mypy src
python -m ruff check
python -m unittest discover -s tests -v
```

本仓库每天在 GitHub 检查代码债务、风险改动和最近合并的验证记录。在首次启动、且 Git 远端 origin 指向本仓库时，使用 `beaverloop start --github yuyongyan29-dev/beaverloop`，下一轮提案就会读到近期 PR 的结论和缺失的验证证据。如果本地试跑已在后台运行，先执行 `beaverloop stop`，等 `beaverloop status` 显示已停止，再用上述命令启动。每项清理的补丁、检查和合并依据见[维护说明](maintenance/README.md)。

使用时遇到问题，可以在 GitHub 填写[问题反馈表](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.yml)。提交改进时，PR 页面会提示填写改动前后的验证结果。

设计详见 [PRD](PRD.md)，采用 [MIT 许可证](LICENSE)。
