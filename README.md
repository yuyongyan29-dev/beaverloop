# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop 的河狸吉祥物" width="144">

中文 · [English quick start](#quick-start-in-english)

BeaverLoop 帮你从现有项目中找出值得改的问题。打开项目目录，可以先看它识别了哪些入口、测试和复杂函数。开启持续改进后，Codex 或 Pi 在独立工作树提出修改，每轮都要重跑冻结的检查。你可以离开对话，回来逐轮查看、采纳或退回。

## 第一次使用

想先看看一轮改动怎么影响下一轮，可以在克隆本仓库后运行 `python3 examples/report/replay.py`，Windows 可用 `py -3 examples/report/replay.py`。只需 Git 和 Python 3.11 或更新版本。[离线重放与完整试跑](#复跑双路径样板)

已有 Git、Python 3.11 或更新版本和 uv 时，在想检查的 Git 项目目录运行下面两行。安装包来自 GitHub 正式版本。只读诊断可在 macOS、Linux 和 Windows 上使用，无需模型账户。它读取已提交的代码，显示入口、候选检查、Python 模块的循环导入与复杂函数。

```sh
uv tool install https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl
beaverloop inspect
```

也可以在现有 Python 虚拟环境里用 `python -m pip install` 安装同一地址。如果已安装 BeaverLoop，在 uv 安装命令中加入 `--upgrade`。要从其他目录检查项目，可把项目路径传给 `beaverloop inspect`。其他工具可通过 `inspect --json` 读取同一份结果，包括分析范围及未解析文件。

诊断结果分别列出找到的测试文件和可直接运行的候选检查。候选仍待实际执行。若有测试文件却没有候选，先看诊断给出的原因。可以请编程助手从项目的使用说明和现有测试选一个实际操作，写下可重复执行的检查，再按[自定义验收步骤](#指定自己的验收方式)启动独立试跑。例如，[Linkding 的公开样例](examples/linkding_archive/)用同一个书签核对归档、恢复、增量查询和旧库升级，可以先在本地重放三阶段结果，无需模型账户。

### 在编程助手里使用

先按上方步骤安装 BeaverLoop。[通用技能](skills/beaverloop/SKILL.md)的安装工具需要 Node.js 22.20.0 或更新版本和 npm。以下命令以 Pi 为例，使用 Claude Code 或 Cursor 时，把 `--agent pi` 改为 `--agent claude-code` 或 `--agent cursor`。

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

安装结果列出 `beaverloop` 后，到要检查的项目里新开所选助手的会话，说「用 BeaverLoop 检查这个项目，告诉我发现了哪些测试，哪些已经跑过」。首次只读诊断会列出候选检查。想让它实际运行检查并持续改进时，再说「在独立工作树里开始持续改进」。后台试跑由 Codex CLI 或 Pi 执行，所需环境见下节。

其他能运行本地命令的助手也可以直接执行 `beaverloop inspect . --json`。

使用 Codex 时也可以安装对话插件。要让会话钩子生效，请在 Codex 的 Hooks 设置中审阅并启用。

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

## 让项目持续改进

在 macOS 上，用已登录的 Codex CLI 或 Pi，进入自己的 Git 项目目录。只安装了 Pi 时会自动选用它；两个助手都安装时，可在首次启动时指定 `beaverloop start --host pi`。

```sh
beaverloop start
beaverloop status --summary
```

首次启动会为当前项目创建独立工作树，并在项目外保存进度。再次从项目或其子目录启动会找到同一个试跑。摘要显示正在做什么、哪些检查无法确认、还有哪些轮次等你审阅。使用 `beaverloop stop` 暂停后台，`beaverloop start` 恢复。默认试跑在本机运行，生成的修改保留在独立工作树里。

从当前源码试用时，首次发现可复现的失败后，如果控制器找不到选定的助手，摘要会显示等待原因并保留该信号。同一失败只在进入等待时复核，模型调用额度保持原值。助手恢复后，控制器会接着处理已排队的失败。

如果重点是拆解难维护的 Python 函数，可在**第一次启动**时运行 `beaverloop start --focus structure`。工具从已提交源码寻找分支较多的函数，先用现有标准库单测核对具体执行到的源码行，再选择一项改进。验收会复核原测试、函数签名、周边定义和新增辅助函数的分支数。缺少可验证的用例时会给出原因。分支决策数统计条件、循环、短路表达式和异常分支，8 个决策起列入候选；只记录实际跑到目标函数的测试。已有试跑时可用 `beaverloop --state ~/trial-structure init . --focus structure` 新建独立试验，再用相同的状态目录启动。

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

## 复跑双路径样板

**离线重放。** 在仓库根目录运行 `python3 examples/report/replay.py`。脚本把样板复制到临时目录，逐轮应用之前试跑生成的两份补丁，每次都调用实际的报表命令，检查输出和文件。原版会报表头顺序错误。第一轮正常导出通过，重复请求仍生成两份文件。第二轮正常导出依然通过，重复请求只返回首份报表且不重写。脚本结束会清理临时目录。重放不调用模型，适合先核对这两轮证据。 [原试跑记录](https://github.com/yuyongyan29-dev/beaverloop/pull/36)

**从头运行。** 让 BeaverLoop 复现错误、调用模型并重新生成两轮提案。

在 macOS 上登录 Codex CLI 或 Pi 后，克隆本仓库，在仓库根目录运行下面这条命令。

```sh
uv run --no-project --with . python examples/report/run_demo.py
```

默认用 Codex。用 Pi 时在命令末尾加 `--host pi`，需要指定模型时再加 `--model <已登录助手可用的模型名>`。样板会创建临时仓库和独立工作树。正常路径验证只生成一份内容正确的报表，且调用数保持不变。重试路径把实际产生的重复报表事件交给后台程序，验证同一请求只保留首份报表且不会重写它，再重跑首轮检查。运行结束会显示本地试跑地址。

## 跨轮迭代与审核

- `status` 展示各轮的文件、改前证据、通过的检查和验证结果。待审默认最多三轮。同一失败两次进入冷却，连续试改在重叠文件上破坏原有检查会暂停。审阅原因后可以用 `resume` 解除暂停。已返回的提案在核验中被中断时，恢复会接着核验。用 `configure --daily-calls 3 --max-pending 2` 可以调整额度和待审上限，已发生的调用仍计入当日用量。
- 检查可用 `cases` 引用从可复跑用例整理的验收方法，包含 `retry`、`explicit-empty`、`latency`、`form-navigation`、`empty-state`。从当前源码安装时，还可以引用 `status-motion` 检查状态提醒的动效。只有当前检查引用的案例才进入助手上下文。检查可用 `related` 指定同类入口的检查编号，某轮修复后会自动排查。给体验检查同时设置 `area` 和 `preview`，后者为在只读快照中生成离线 HTML 的命令。通过后用 `preview 1` 查看改前和候选方案，审核前暂停同一区域的新提案。预览支持原生 HTML 交互，禁止运行项目脚本。
- 后台监测以当前提交启动的试跑。原项目有后续提交时，新版本在另一工作树继续，继承可复验的回归、反馈和当日用量。待审轮次和手改会先保留，状态中列出处理原因。显式指定历史提交可固定起点。从项目目录查看、审阅和导出时，指向当前版本的轮次。要回看历史轮次，可以用 `--state <旧试跑目录>` 指定其预览、审阅或导出。
- `host` 支持 `codex`（默认）和 `pi`，`model` 填已登录宿主可用的模型名。两种宿主都只返回文本编辑，控制器独立运行检查。配置中的 `max_calls_per_day` 按 UTC 日限制调用次数，`agent_timeout` 限制一次提案耗时。请使用测试数据，并缩小可发给模型的源码范围。
- 已审轮次可用 `export <新目录>` 在独立副本生成逐轮提交。授权交付某个本人 GitHub 复刻时，`publish-pr <所有者/仓库> <新目录>` 在该复刻中创建合并请求。`issue <所有者/仓库> <编号>` 只读导入问题单。`release <所有者/仓库> <请求编号> <标签> --head <完整提交号>` 要求通过检查、匹配已审源码与交付凭据，并回读 GitHub 版本。自动正常合并要求单提交及服务器严格的最新分支保护；已正常合并的多提交请求可以核对后发布 GitHub 版本。
- 启动时额外指定 `start --github 所有者/仓库`，后台每五分钟只读查询该源码仓库最近更新的 30 个带 `beaverloop` 标签的开放问题和当前提交最近的 30 条失败检查。同一问题内容和同一检查尝试各入队一次。
- 已有发布网关的项目可以按应用单独授权部署。发布后从实际应用核对版本与就绪情况，遇到明确失败且发布仍归本次操作所有时，可回退并复核旧版本。接入条件见[应用发布与回退](examples/deployment/README.md)。

## 已运行的用例

| 项目 | 验收内容 |
| --- | --- |
| [BeaverLoop 自身](examples/self_host/config.py) | 在旧版本上复现换事件时遗漏历史回归、运行错误排在巡检后，逐轮改进控制器 |
| [humanize 历史修复对照](examples/humanize/README.md) | 同一数字格式化函数的两次真实修复，公开三次完整回放及可独立复验的改动 |
| [Mistune 开源复刻](examples/mistune/config.py) | 修复显式空参数被管道内容替换，优化普通 Markdown 的制表符处理；按固定输入重复采样 |
| [JMESPath](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) | 在该提交以结构模式启动，已有词法分析单测实际执行了目标函数的 54 行；候选改动将该函数的分支决策从 22 个降到 17 个，改前改后各通过 991 项原项目测试 |
| [换模型继续修复回放](examples/agent_town_replay/) | 在真实前端与本机后端验收失败、空状态和恢复，核对两种模型交接时保留的实际行为 |
| [Linkding 归档与旧库升级](examples/linkding_archive/) | 在独立工作树对照单条和批量归档与恢复，核对真实接口、旧库迁移和备份恢复 |
| [Agent 小镇的动效](examples/agent_town_motion/) | 真实界面的等待标记和通知分两轮适配系统动效偏好。可直接重放验证过的补丁，也可让 BeaverLoop 从原版重新试跑 |
| [报表双路径](examples/report/config.json) | 正常路径保持安静，重复导出触发第二轮，第一轮结果持续通过 |
| [扩展弹窗](examples/extension/README.md)与[桌面窗口](examples/platforms/README.md) | 在临时测试浏览器核对静态扩展的实际文字；在 macOS 原生窗口点击控件、读取状态和耗时 |
| [小程序模板与手机预览](examples/devices/) | 微信开发者工具离线编译并渲染绑定数据；iOS 独立模拟器已回读本地静态页面元素。微信模拟器另有专用游客实例的计数点击验收入口 |

[四组对照评测](benchmarks/README.md)对同一代码、模型、权限、预算和事件流比较有效修复与代价。出厂的自动发现覆盖可识别的离线测试和静态页面入口，其他业务流程需提供验收。平台的本地试跑与 GitHub 的版本发布都可以在不接入生产数据的情况下使用。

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

## Quick start in English

BeaverLoop finds improvable behavior in Git projects, proposes changes in a separate worktree, and rechecks earlier fixes on later rounds. You review each verified round before sharing it.

### Inspect your own project

With Git, Python 3.11 or later, and uv available, open your project directory and run this command on macOS, Linux, or Windows. It runs the published version in an isolated environment, even if another version is already installed. [How uv runs tools](https://docs.astral.sh/uv/guides/tools/#running-tools)

```sh
uvx --isolated --from https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl beaverloop inspect .
```

Inspection reads the selected Git commit and reports recognizable entry points, test files, candidate checks, and Python architecture findings. Found tests and candidate checks have yet to run. Inspection uses no model account. Add `--json` for output that another tool or assistant can read.

### See two rounds without a model account

Clone this repository and run the report replay from its root. Use `py -3` in place of `python3` if that is your Python launcher.

```sh
git clone https://github.com/yuyongyan29-dev/beaverloop.git
cd beaverloop
python3 examples/report/replay.py
```

The replay runs the report command before and after each saved change. The first round fixes the CSV columns. The second stops a retry from writing over the first report and reruns the original export check.

### Start a trial on macOS

Sign in to Codex CLI or Pi, then install BeaverLoop for continued use. Run the commands in the Git project you want to improve.

```sh
uv tool install https://github.com/yuyongyan29-dev/beaverloop/releases/download/v0.3.2/beaverloop-0.3.2-py3-none-any.whl
beaverloop start
beaverloop status --summary
```

Use `beaverloop start --host pi` to select Pi on the first run. BeaverLoop creates a separate worktree and keeps proposals there for local review. `beaverloop stop` stops the background controller after its current attempt. Run `beaverloop start` again to resume.

If your shell cannot find `beaverloop` after installation, run `uv tool update-shell` and open a new terminal. [Installing tools with uv](https://docs.astral.sh/uv/guides/tools/#installing-tools)

When running from the current source, the controller keeps a reproducible failure queued if it cannot find the selected coding assistant. The status shows what it is waiting for. It keeps the model budget and waits without repeatedly running the same check.

A check can use a real entry point from your own project. Start with the [report configuration](examples/report/config.json), choose the writable paths, and specify a command and its expected output. Use [the custom check commands](#指定自己的验收方式) to initialize a separately named trial.

### Use it with a coding assistant

Any assistant that can run local shell commands can use `beaverloop inspect . --json`. The [English skill](skills/beaverloop/SKILL.md) explains inspection, trial setup, and review to the assistant. Install it with the [skill commands for Pi, Claude Code, or Cursor](#在编程助手里使用). The same section shows how to install the optional Codex plugin.

To report a problem, include your BeaverLoop version, a small public reproduction, and the output you expected. [Usage issue form](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.yml)
