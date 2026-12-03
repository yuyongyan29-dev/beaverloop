# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop 的河狸吉祥物" width="112" align="right">

[English](README.md) · 简体中文

BeaverLoop 帮你把现有软件里能复现的问题变成可以审阅的改动。它先检查项目行为，再让 Codex、Pi 或 OMP 在独立 Git 工作树提出改动。每轮都通过独立验收，并复查之前已经通过的检查。

[第一次使用](#第一次使用) · [离线复跑报表](#复跑双路径样板) · [实测前后对比](#实测前后对比) · [编程助手接入](#在编程助手里使用) · [开始本地试跑](#让项目持续改进) · [指定自己的验收方式](#指定自己的验收方式) · [跨轮迭代与审核](#跨轮迭代与审核) · [参与贡献](#开发)

## 第一次使用

### 只读诊断

把[首页上的只读诊断入口](https://github.com/yuyongyan29-dev/beaverloop/blob/main/README.zh-CN.md#只读诊断)交给当前项目的编程助手，在项目里发这句话。

> 帮我看看这个项目现在能验证什么，先别改

**先列出能查什么。** 在要检查的项目目录运行下面的完整命令，再决定哪些测试能跑。它从 GitHub 查找最新正式版，在临时环境使用该版的安装包，可在 macOS、Linux 和 Windows 上运行，需要 Git、Python 3.11 或更新版本和 uv。Windows 上使用 PowerShell。

```sh
uv run --no-project --python ">=3.11" python -I -c "
import re, subprocess, sys
from urllib.request import Request, urlopen

releases = 'https://github.com/yuyongyan29-dev/beaverloop/releases'
try:
    with urlopen(releases + '/latest', timeout=15) as response:
        latest = response.geturl()
except OSError as error:
    sys.exit(f'Cannot read the latest BeaverLoop release: {error}')

match = re.fullmatch(re.escape(releases) + r'/tag/(v[0-9]+[.][0-9]+[.][0-9]+)', latest)
if not match:
    sys.exit(f'Cannot identify a public BeaverLoop release. See {releases}')
tag = match[1]
wheel = f'{releases}/download/{tag}/beaverloop-{tag[1:]}-py3-none-any.whl'
try:
    with urlopen(Request(wheel, method='HEAD'), timeout=15):
        pass
except OSError as error:
    sys.exit(f'Cannot verify the installable wheel for {tag}: {error}. See {releases}')
arguments = sys.argv[1:]
if arguments[:1] == ['install']:
    command = ['uv', 'tool', 'install', wheel, *arguments[1:]]
else:
    command = ['uv', 'tool', 'run', '--isolated', '--from', wheel, 'beaverloop', *arguments]
sys.exit(subprocess.call(command))
" inspect . --json
```

这条命令读取项目已提交的版本。报告列出识别到的入口、测试文件、候选检查和 Python 结构问题。此时跑过的项目测试为零。

可以直接指定已提交的入口文件，例如 `beaverloop inspect server/index.js --json`。报告用 `selected_entry` 记录指定的入口，并给出所在项目和提交号。如果报告包含 `entry_candidate_checks`，其中列出与该文件直接相关的候选检查。`entry_discovery_note` 说明该入口有哪些发现限制。

**已有的离线测试在临时副本里跑。** 按报告中的 `revision` 把对应提交导出到项目外的临时目录。在副本中使用项目已有的离线测试命令，或已识别的 Python `unittest`、`pytest` 或 Node.js `node:test` 标准测试工具。如果没发现支持的检查，说清跑了零项的原因。已有检查跑不起来时，说清缺少什么条件。

诊断还会列出 TypeScript 测试和类型测试，以及根目录和子包的 `package.json` 中明确指向的文件入口，包括条件导出指向的已提交文件。实际运行 TypeScript 测试时，可[配置项目自己的测试命令](#指定自己的验收方式)。

**用好懂的话汇报结果。** 说清找到了什么、实际跑了哪些测试和结果如何、还有什么无法确认。

## 实测前后对比

以下试跑使用固定的起点，并独立检查候选改动。每一行都可以打开复跑步骤、结果记录或当时的源码版本。

| 案例 | 改前 | 改后 | 证据或复跑 |
| --- | --- | --- | --- |
| 报表导出与重试 | CSV 表头顺序错误，重试写了 2 份文件。 | 第一轮修好表头，重试仍重复生成文件。第二轮重试返回首份文件，没有重写，并通过首轮导出检查。 | [离线重放](#复跑双路径样板) |
| Agent 小镇会话状态 | 一个工具结束就清掉另一个工具的等待提示。结束会话还会漏计完成次数，或隐藏仍在运行的任务。 | 首轮保留等待提示。第二轮重验提示，确认完成只计一次，并保留仍在运行的任务。 | [从公开项目入口复跑](examples/agent_town/README.zh-CN.md) |
| Agent 小镇回放 | 空列表和 503 都显示同一条提示。 | 页面区分失败和空列表，支持键盘重试，加载期间重复触发只发 1 次请求。 | [浏览器重放](examples/agent_town_replay/README.zh-CN.md) · [逐组结果](examples/agent_town_replay/evidence/results.json) |
| Agent 小镇减少动效 | 开启减少动效后，等待标记仍每 0.9 秒跳动，通知仍滑动 0.3 秒。 | 标记静止，通知直接出现和消失。第二轮重查了标记，普通模式保留原动效。 | [浏览器重放](examples/agent_town_motion/README.zh-CN.md) |
| Linkding 书签归档与恢复 | 重复请求刷新时间戳。修好顺序重试后，交错的接口请求仍可能覆盖后来保存的标题。 | 单条与批量操作共用条件更新。归档和恢复均保住后来保存的内容，增量同步不会重复取得书签。四个阶段都复跑了旧 SQLite 库升级与备份恢复。 | [四阶段重放](examples/linkding_archive/README.zh-CN.md) |
| JMESPath 词法分析 | 目标函数有 22 个分支决策。 | 候选降到 17 个。改前改后各有 991 项上游测试通过，均跳过同一项。 | [固定源码](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) · [试跑记录](https://github.com/yuyongyan29-dev/beaverloop/pull/4) |
| sqlparse 语句解析 | 语句分组和事务语句共有 3 项上游断言失败。 | 两轮后，480 项常规测试全部通过。第二轮重跑了首轮的分组检查。 | [用上游 pytest 测试重放](examples/sqlparse/README.zh-CN.md) |
| BeaverLoop 自身 | 后续事件可能漏查已通过的回归，例行巡检可能排在运行错误之前。 | 已保存的试跑同时通过历史回归和紧急信号排序检查。 | [冻结检查](examples/self_host/config.py) · [逐组结果](benchmarks/reference-results.json) |
| Mistune 命令行 | 显式传入空内容时可能改用管道文本。普通 Markdown 的制表符处理超过测试上限。 | 显式空输入保持为空，制表符处理通过了相同输入的耗时检查，最后两项检查同时通过。 | [冻结检查](examples/mistune/config.py) · [复跑说明](benchmarks/README.zh-CN.md) |
| humanize 分数格式 | 原版在 25 项上游分数用例中失败 7 项。 | 三次重放中，完整循环各做完两项修复，最终 25 项全通过。 | [三次记录与离线复核](examples/humanize/README.zh-CN.md) |
| Zod JSON Schema 导出 | 170 项上游导出测试中有 4 项失败。 | 第一轮通过 169 项。第二轮修复剩余的字符串格式问题，170 项全部通过，包括第一轮的空元组检查。 | [两轮重放](examples/zod_json_schema/README.zh-CN.md) |

### 对照回放

报表、BeaverLoop 自身和 Mistune 的[参考回放](benchmarks/reference-results.json)在固定的信号顺序和调用预算下，每项任务都取得下表结果。修好的检查指起点失败且结束时通过的独立检查。

| 策略 | 每项任务修好的检查 | 每项任务的提案调用 |
| --- | ---: | ---: |
| 完整循环 | 2 | 2 |
| 定时提示 | 2 | 4 |
| 去掉跨轮记忆 | 2 | 2 |
| 单次提示 | 1 | 1 |

定时组在没有新信号的时段也调用了模型。完整组和去记忆组共享第一个成功轮次，这次调用计入两组。对照记录了调用次数和检查结果，跨轮记忆对长期质量的影响仍需验证。 [方法与复跑步骤](benchmarks/README.zh-CN.md)

### 平台验收

| 环境 | 已验证行为 |
| --- | --- |
| [扩展弹窗](examples/extension/README.zh-CN.md) | 临时 Chromium 加载静态扩展并读到预期的弹窗文字。 |
| [macOS 桌面](examples/platforms/README.zh-CN.md) | 核验器点击原生复选框、读回状态，并记录任务耗时和进程内存峰值。 |
| [微信模板与 iOS 预览](examples/devices/README.zh-CN.md) | 当前源码可按指定提交批量核对微信模板的绑定文字与条件节点，并记录逐项结果。独立 iOS 模拟器渲染本地页面并读回指定元素。微信模拟器点击另有专门试跑和当前验收范围。 |

## 让项目持续改进

在 macOS 或 Linux 上登录 Codex CLI、Pi 或 OMP。安装时重跑[只读诊断中的命令](#只读诊断)，把最后的 `inspect . --json` 换成 `install`。升级用 `install --upgrade`。安装后进入自己的 Git 项目目录，运行下面两行。如果装了多个助手，首次启动时可通过 `--host pi` 或 `--host omp` 指定使用哪一个。

```sh
uv tool run --offline beaverloop start
uv tool run --offline beaverloop status --summary
```

这两行沿用 uv 安装的版本，即使终端优先找到另一份安装也能使用。要固定版本或装进现有的 Python 虚拟环境，从 [GitHub 发行页](https://github.com/yuyongyan29-dev/beaverloop/releases) 下载对应的 wheel 文件，然后把文件路径交给 `uv tool install` 或 `python -m pip install`。下文用 `beaverloop` 简写你所选的启动方式。

Linux 试跑使用普通账户和发行版安装到 `/usr/bin/bwrap` 的 Bubblewrap。试跑前会实际检查能否启动隔离环境，失败会提示原因，仍可用 `beaverloop inspect` 做只读诊断。Linux 上的项目检查只能看到只读源码快照、发行版工具和独立临时目录。

首次启动会为当前项目创建独立工作树，并在项目外保存进度。再次从项目或其子目录启动会找到同一个试跑。摘要显示正在做什么、哪些检查无法确认、还有哪些轮次等你审阅。使用 `beaverloop stop` 暂停后台，`beaverloop start` 恢复。默认试跑在本机运行，生成的修改保留在独立工作树里。

如果重点是拆解难维护的 Python 函数，可在**第一次启动**时运行 `beaverloop start --focus structure`。工具从已提交源码寻找分支较多的函数，先用通过的测试核对具体执行到的源码行，再选择一项改进。试跑可使用 unittest 或 pytest 核对执行范围。验收会复核原测试、函数签名、周边定义和新增辅助函数的分支数。缺少可验证的用例时会给出原因。分支决策数统计条件、循环、短路表达式和异常分支，8 个决策起列入候选；只记录实际跑到目标函数的测试。已有试跑时可用 `beaverloop --state ~/trial-structure init . --focus structure` 新建独立试验，再用相同的状态目录启动。

当前源码的结构模式也可验证包内导入解耦。先让原有检查从消费模块实际调用包入口转出的对象，再试改一条导入并重验调用和依赖关系。可按 [Invoke 示例](examples/invoke/README.zh-CN.md) 提供自定义离线检查和限定修改范围。

项目有了新提交，试跑会重新验证已审核的结构改进。即使下一轮改的是同一文件中的另一个函数，原有行为测试仍会执行，之前改好的函数和提取出的辅助函数也继续按已验收的分支决策数检查。

### 选择先调查的方向

开启新试跑时可用 `--focus frontend`、`--focus backend`、`--focus database` 或 `--focus architecture`。已有试跑可以运行 `beaverloop configure --focus architecture`，在同一个工作树调整下一份提案的优先方向。自定义检查可用 `focus` 声明适用方向。原来的修改范围和回归检查随试跑接续。

首次启动时可以直接带上业务目标，例如 `beaverloop start --focus backend --goal "重试时沿用第一次导出的文件"`。首轮提案使用这个目标。项目有新提交时，后续试跑会继承目标。需要先建立单独的试跑时，把同一个参数传给 `init`。用 `status --summary` 查看已保存的目标，需要调整时用 `configure --goal`。试改仍受原有的修改范围和独立验收约束。

针对一个已提交文件试跑时，先运行 `beaverloop init 路径 --goal "描述要保住的行为"`，再从同一个项目运行 `beaverloop start`。自动发现只选取与入口相关的检查，并将可修改范围限定在该文件。用 `status --summary` 查看所选入口和只读原因。后继提交移除入口时，使用自动发现的试跑会保留原入口和反馈，等已提交的检查可以运行时再处理。使用 `--config` 时，后续版本按你明确配置的检查和编辑范围运行。

前端提案可用 `frontend_references` 引用最多四个已有的项目设计文档、样式或组件路径。BeaverLoop 从试跑快照读取有限的摘录。引用文件与内部链接的目标均只读，缺少的参考会标为待确认。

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

安装结果列出 `beaverloop` 后，到要试跑的项目里新开助手会话，说「在独立工作树里开始持续改进」。后台试跑由已选择的编程助手执行。

如果只读诊断发现零项候选检查，可以把项目的公开使用示例或本地产品入口交给助手，让它先用测试数据验证一个真实操作，再决定是否在独立工作树里试改。[Agent 小镇复跑](examples/agent_town/README.zh-CN.md)展示了这个起点。

如果助手会话使用另一份 uv 工具目录，在安装 BeaverLoop 的终端运行 `uv tool list --show-paths`，把可执行文件的完整路径交给新会话。

使用 Codex 时也可以安装对话插件。要让会话钩子生效，请在 Codex 的 Hooks 设置中审阅并启用。

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

支持接续功能的 BeaverLoop 会记录创建试跑时使用的安装。已有试跑可先停止，再回到原项目用更新后的安装重启来补记。Codex 插件会从当前会话可用的命令中寻找同一安装。找不到时会显示试跑的状态目录，并把待处理信号留到下次运行。回到原项目，用记录的安装和同一状态目录启动 BeaverLoop，即可继续。

## 指定自己的验收方式

自动发现支持离线 Python 标准库单测、独立 Node 内置测试，以及带表单和页内链接的静态 HTML 项目。页内链接的检查会核对目标及其外层是否隐藏。需要浏览器计算样式才能确定的情形会跳过，已冻结的旧试跑继续使用原检查。其他项目可提供自己的验收配置。

BeaverLoop 还可接入常见的离线 pytest 测试。`inspect` 列出候选，启动试跑后才在只读快照内运行测试准备代码和参数化用例。Linux 使用发行版的 `/usr/bin/python3` 和冻结的 pytest 运行代码。`beaverloop status` 的 `pytest_baseline` 按文件记录收集的用例数和结果。之后每轮都必须跑完同一批用例，并保留基线实际读取的测试输入。跳过、缺依赖和执行中断会记录具体原因。32 条上限按支持的检查计算。项目需要自有环境或缩小验收范围时，可使用下方的配置。

自定义流程可从 [报表配置](examples/report/config.json) 复制一份配置到项目外。设置任务目标 `goal`、允许改动的路径 `allow`，再填写 `checks`。一个检查包含独立运行的命令、预期的标准输出和可触发它的事件类型。退出码为零且标准输出与预期一致才算通过。`on` 写 `"*"` 时会在启动和后续事件上运行，目标检查通过后也会用于验证后续改动。

用实际任务入口验证文件、状态或输出。可在每项检查填写 `edit_paths`，将该轮的修改限制在项目 `allow` 和当前检查都允许的文件里。检查及其依赖的辅助文件应放在允许修改的范围之外，直接出现在检查命令中的源码文件也会被控制器保护。测试启动及写入使用测试数据与临时目录 `TMPDIR`。

验收快照可保留解析后仍位于快照内的已提交相对符号链接。链接本身只读，检查直接引用链接时也会保护链接目标。链接指向快照外或目标无法解析时，验收会停止并报告链接路径。

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app --config ~/my-app-trial.json
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
```

启动会自动检查选定的 Git 版本。测试程序或应用观察到异常后，可以把事件交给已经运行的控制器。每个真实事件用一个稳定编号，重复提交同一编号会被去重。

```sh
beaverloop --state ~/trial-my-app signal export-284 report.retry '同一次重试产生了两份文件'
```

`status` 会给出独立工作树地址、已核验的检查、待审轮次和模型调用数。使用 BeaverLoop v0.3.5 或更新版本时，用上例的 `beaverloop --state ~/trial-my-app review 1` 读取第一轮保存的改前改后文件、触发信号和检查输出。它读取该轮自己的证据，并保留审核状态。使用 v0.3.4 时，用 `status` 查看已记录的结果，并到试跑工作树查看当前改动。`accept 1` 会标记第一轮已审，`reject 1 --reason '原因'` 会移除该轮并在重放时保护当时适用、在新基线上仍通过的检查。`stop` 会在当前尝试结束后停下，你可以用 `start` 在后台恢复，或用 `watch` 在前台恢复。升级时可继续使用原来的试跑状态目录。

## 跨轮迭代与审核

- 发现新的待验行为时，可以把一个与 `checks` 条目同格式的检查保存为 JSON，再运行 `beaverloop configure --add-check /path/to/check.json`。给它取一个新编号，再发送与 `on` 匹配的信号。原生 pytest 检查先以已提交版本冻结用例和输入。此前的已审核轮次、冻结检查和已获授权的编辑范围会继续接续。
- `status` 展示各轮的文件、改前证据、通过的检查和验证结果。即使没有产生改动，`status --summary` 也会逐项显示最近结果、触发信号和缺少的证据。待审默认最多三轮。同一失败两次进入冷却，连续试改在重叠文件上破坏原有检查会暂停。重放受阻时，`status --summary` 会指出变化的文件或失败的检查，`status` 的 `replay_failure` 保留实际结果。审阅原因后可以用 `resume` 解除暂停。已返回的提案在核验中被中断时，恢复会接着核验。用 `configure --daily-calls 3 --max-pending 2` 可以调整额度和待审上限，已发生的调用仍计入当日用量。模型额度用完后，已经复现的失败会等待下一次可用额度，队列里其他可以独立完成的离线检查仍会运行。找不到已选的编程助手时，请求提案的信号也会等待恢复，独立检查仍可完成。
- 检查可用 `cases` 引用从可复跑用例整理的验收方法，包含 `retry`、`explicit-empty`、`latency`、`form-navigation`、`empty-state`。还可以引用 `status-motion` 检查状态提醒的动效，或用 [`keyboard-motion`](examples/animate_css/README.zh-CN.md) 验证键盘播放。只有当前检查引用的案例才进入助手上下文。检查可用 `related` 指定同类入口的检查编号，某轮修复后会自动排查。给体验检查同时设置 `area` 和 `preview`，后者为在只读快照中生成离线 HTML 的命令。通过后用 `preview 1` 查看改前和候选方案，审核前暂停同一区域的新提案。在浏览器打开预览文件。两版可分别用窗口全宽查看，在相同宽度下核对布局。并排模式在窄屏上下排列。用 Tab 和方向键切换时，两版分别保留展开状态。项目脚本保持禁用。
- 后台监测以当前提交启动的试跑。原项目有后续提交时，新版本在另一工作树继续，继承可复验的回归、反馈和当日用量。待审轮次和手改会先保留，状态中列出处理原因。旧证据需要重验时，状态会列出尚待取证的检查。检查在新的已提交版本上重新通过后，即使当前轮没有改动，也会保护后续候选。显式指定历史提交可固定起点。本地后台运行时，固定提交和跟随新提交的试跑都能在启动日后的每个 UTC 日期执行一次已配置的每日检查。切换工作树会接续当天尚未完成或已完成的检查。从项目目录查看、审阅和导出时，指向当前版本的轮次。要回看历史轮次，可以用 `--state <旧试跑目录>` 指定其预览、审阅或导出。
- `host` 支持 `codex`（默认）、`pi` 和 `omp`。`model` 填已登录助手可用的模型名。三个助手都只返回文本编辑，控制器独立运行检查。用 `configure --host pi --model <模型名>` 可切换下一次提案的助手和模型。只传 `--model` 会继续使用当前助手，只换助手会采用新助手的默认模型。已有检查、评审和用量继续保留。`status --summary` 会显示下一次使用的设置。配置中的 `max_calls_per_day` 按 UTC 日限制调用次数，`agent_timeout` 限制一次提案耗时。请使用测试数据，并缩小可发给模型的源码范围。
- 已审轮次可用 `export <新目录>` 在独立副本生成逐轮提交。授权交付某个本人 GitHub 复刻时，`publish-pr <所有者/仓库> <新目录>` 在该复刻中创建合并请求。`issue <所有者/仓库> <编号>` 只读导入问题单。`release <所有者/仓库> <请求编号> <标签> --head <完整提交号>` 要求通过检查、匹配已审源码与交付凭据，并回读 GitHub 版本。自动正常合并要求单提交及服务器严格的最新分支保护；已正常合并的多提交请求可以核对后发布 GitHub 版本。
- 启动时额外指定 `start --github 所有者/仓库`，后台每五分钟只读查询该源码仓库最近更新的 30 个带 `beaverloop` 标签的开放问题和当前提交最近的 30 条失败检查。同一问题内容和同一检查尝试各入队一次。
- 已有发布网关的项目可以按应用单独授权部署。发布后从实际应用核对版本与就绪情况，遇到明确失败且发布仍归本次操作所有时，可回退并复核旧版本。接入条件见[应用发布与回退](examples/deployment/README.zh-CN.md)。

## 复跑双路径样板

从 BeaverLoop 仓库或解压后的[发行源码包](https://github.com/yuyongyan29-dev/beaverloop/releases/latest)运行离线报表重放。使用源码包时，进入解压目录运行下面最后一行。Windows 上也可用 `py -3`。

```sh
git clone https://github.com/yuyongyan29-dev/beaverloop.git
cd beaverloop
python3 examples/report/replay.py
```

脚本在临时目录逐轮重放两份已保存的改动，每次都调用实际的报表命令，检查输出和文件。第一轮修正表头，第二轮在正常导出继续通过的前提下，确认重试只返回首份报表且保持文件原样。 [原试跑记录](https://github.com/yuyongyan29-dev/beaverloop/pull/36)

**从头运行。** 让 BeaverLoop 复现错误、调用模型并重新生成两轮提案。

在 macOS 或 Linux 上登录 Codex CLI、Pi 或 OMP 后，克隆本仓库，在仓库根目录运行下面这条命令。

```sh
uv run --no-project --with . python examples/report/run_demo.py
```

默认用 Codex。用 `--host pi` 或 `--host omp` 选择助手。需要指定模型时加 `--model <已登录助手可用的模型名>`。样板会创建临时仓库和独立工作树。正常路径验证只生成一份内容正确的报表，且调用数保持不变。重试路径把实际产生的重复报表事件交给后台程序，验证同一请求只保留首份报表且不会重写它，再重跑首轮检查。运行结束会显示本地试跑地址。

## 开发

欢迎提交问题复现、文档修正、测试和代码改进。参与前请读[贡献指南](CONTRIBUTING.zh-CN.md)，了解如何验证改动，以及哪些材料适合公开。

```sh
python -m pip install . mypy ruff
python -m mypy src
python -m ruff check
python -m unittest discover -s tests -v
```

持续集成会在 macOS、Linux 和 Windows 上复验首次安装。在本机复跑时，先在开发环境安装 `uv` 和 `hatchling`，再设置 `BEAVERLOOP_UV_SMOKE=1` 运行测试。

本仓库每天在 GitHub 检查代码债务、风险改动和最近合并的验证记录。巡检遇到已提出过的同一份清理时，会在摘要里链接原请求并继续寻找下一项。在首次启动、且 Git 远端 origin 指向本仓库时，使用 `beaverloop start --github yuyongyan29-dev/beaverloop`，下一轮提案就会读到近期 PR 的结论和缺失的验证证据。如果本地试跑已在后台运行，先执行 `beaverloop stop`，等 `beaverloop status` 显示已停止，再用上述命令启动。每项清理的补丁、检查和合并依据见[维护说明](maintenance/README.md)。

使用时遇到问题，可以在 GitHub 填写[问题反馈表](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.zh-CN.yml)。提交改进时，PR 页面会提示填写改动前后的验证结果。

设计详见 [PRD](PRD.zh-CN.md)，采用 [MIT 许可证](LICENSE)。
