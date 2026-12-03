# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop 的河狸吉祥物" width="112" align="right">

[English](README.md) · 简体中文

安装 BeaverLoop 后，让你的 Agent 按一个目标持续改进你的项目。Agent 在隔离检出里提出改动，BeaverLoop 负责独立验收，并在后续轮次重验已经通过的检查。

[第一次使用](#第一次使用) · [只读诊断](#只读诊断) · [实测前后对比](#实测前后对比) · [指定自己的验收方式](#指定自己的验收方式) · [跨轮迭代与审核](#跨轮迭代与审核) · [参与贡献](#开发)

## 第一次使用

### 在编程助手里使用

**Codex 插件**

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

在 Codex 的 Hooks 设置中审阅并启用会话钩子，可在会话中接续试跑。

**通用技能**

在项目根目录安装。下例使用 Pi，Claude Code 或 Cursor 用户可将 `pi` 换成 `claude-code` 或 `cursor`，Oh My Pi 用户换成 `universal`。安装工具需要 Node.js 22.20.0 或更新版本和 npm。

```sh
npx --yes skills@1.9.1 add yuyongyan29-dev/beaverloop --skill beaverloop --agent pi --yes
```

要跨项目使用，在命令中加 `--global`。也可以直接查看[技能说明](skills/beaverloop/SKILL.md)。

### 给你的 Agent 一个目标

在目标 Git 项目里打开新会话，例如发这句话。

> 用 BeaverLoop 持续改进这个项目的报表导出。先复现重试会重复生成文件的问题，在同一个隔离检出里试改并独立验证。后续有可验证的问题就继续，并复查之前通过的检查。把每轮结果留给我审阅。

持续试跑目前支持 macOS 和 Linux，需要 Git、Python 3.11 或更新版本、uv，以及已登录的 Codex CLI、Pi 或 Oh My Pi 来生成改动。技能可以装进多个 Agent，持续试跑会调用选定的受支持助手。Agent 可按技能说明安装本地执行工具；Linux 还需要 [Bubblewrap](#让项目持续改进)。找不到合适的自动检查时，把真实业务入口或可重复的检查交给 Agent。

## 只读诊断

安装前也可以先做一次只读诊断。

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

可以直接指定已提交的入口文件，例如 `beaverloop inspect server/index.js --json`。报告用 `selected_entry` 记录指定的入口，并给出所在项目和提交号。如果报告包含 `entry_candidate_checks`，其中列出与该文件相关的候选检查。`entry_discovery_note` 说明该入口有哪些发现限制。若没有测试直接导入指定的 Python 文件，BeaverLoop 可沿短的导入链发现 pytest 候选测试。试跑会核对测试是否真的执行到指定文件，修改范围限于该文件。

**已有的离线测试在临时副本里跑。** 按报告中的 `revision` 把对应提交导出到项目外的临时目录。在副本中使用项目已有的离线测试命令，或已识别的 Python `unittest`、`pytest` 或 Node.js `node:test` 标准测试工具。如果没发现支持的检查，说清跑了零项的原因。已有检查跑不起来时，说清缺少什么条件。

没有自动检查符合条件时，诊断可列出被跳过的 Node.js 测试，以及发现的导入或语法。先在临时副本运行项目文档给出的离线命令，再[配置这项检查](#指定自己的验收方式)，供后续轮次复跑。

诊断还会列出 TypeScript 测试和类型测试，以及根目录和子包的 `package.json` 中明确指向的文件入口，包括条件导出指向的已提交文件。不依赖外部包的 TypeScript `node:test` 用例可在 Node.js 22.18 或更新版本自动运行。相对导入要写文件扩展名，语法需能由 Node.js 直接擦除类型。其他测试工具、类型检查、JSX、装饰器、路径别名和外部依赖可用项目自己的测试命令。[自定义验收](#指定自己的验收方式) · [Node.js TypeScript 支持](https://nodejs.org/docs/latest-v22.x/api/typescript.html#type-stripping)

对离线 Node.js 用例，自动发现沿已提交的相对导入查找本地实现和测试辅助文件。选择单个入口时，即使测试通过中间模块调用它，试跑也只允许修改选中的文件。全项目试跑中，每项检查只允许修改它直接导入的实现文件。测试辅助文件和断言保持只读。整条 `import type` 或 `export type` 声明不进入运行时依赖分析，运行时导入仍需满足离线发现条件。自动发现也支持 `qa/verify-total.ts` 这类已提交的独立脚本。脚本使用 `node:assert/strict` 的同步断言方法，无需外部依赖。至少一项断言实际通过才记为通过，脚本结束时没有通过任何断言则记为待确认。

**用好懂的话汇报结果。** 说清找到了什么、实际跑了哪些测试和结果如何、还有什么无法确认。

## 实测前后对比

以下试跑使用固定的起点，并独立检查候选改动。每一行都可以打开复跑步骤、结果记录或当时的源码版本。

| 案例 | 改前 | 改后 | 证据或复跑 |
| --- | --- | --- | --- |
| 报表导出与重试 | CSV 表头顺序错误，重试写了 2 份文件。 | 第一轮修好表头，重试仍重复生成文件。第二轮重试返回首份文件，没有重写，并通过首轮导出检查。 | [离线重放](#复跑双路径样板) |
| Agent 小镇会话状态 | 一个工具结束就清掉另一个工具的等待提示。结束会话还会漏计完成次数，或隐藏仍在运行的任务。 | 首轮保留等待提示。第二轮重验提示，确认完成只计一次，并保留仍在运行的任务。 | [从公开项目入口复跑](examples/agent_town/README.zh-CN.md) |
| Agent 小镇回放 | 空列表和 503 都显示同一条提示。 | 页面区分失败和空列表，支持键盘重试，加载期间重复触发只发 1 次请求。 | [浏览器重放](examples/agent_town_replay/README.zh-CN.md) · [逐组结果](examples/agent_town_replay/evidence/results.json) |
| Agent 小镇减少动效 | 开启减少动效后，等待标记仍每 0.9 秒跳动，通知仍滑动 0.3 秒。 | 标记静止，通知直接出现和消失。第二轮重查了标记，普通模式保留原动效。 | [浏览器重放](examples/agent_town_motion/README.zh-CN.md) |
| Agent 小镇报表抽屉 | Enter 打开后焦点留在工具栏，Esc 关闭后没有回到报表按钮。 | 两轮分别修复进入抽屉和回到报表按钮，补查拦住了抽屉关闭后仍抢焦点的候选。 | [浏览器复跑](examples/agent_town_replay/README.zh-CN.md#复跑报表抽屉的键盘焦点) |
| Linkding 书签归档与恢复 | 重复请求刷新时间戳。修好顺序重试后，交错的接口请求仍可能覆盖后来保存的标题。 | 单条与批量操作共用条件更新。归档和恢复均保住后来保存的内容，增量同步不会重复取得书签。四个阶段都复跑了旧 SQLite 库升级与备份恢复。 | [四阶段重放](examples/linkding_archive/README.zh-CN.md) |
| JMESPath 词法分析 | 目标函数有 22 个分支决策。 | 候选降到 17 个。改前改后各有 991 项上游测试通过，均跳过同一项。 | [固定源码](https://github.com/jmespath/jmespath.py/tree/2812594e69d43098ef60f81f4efc404c071b0418) · [试跑记录](https://github.com/yuyongyan29-dev/beaverloop/pull/4) |
| sqlparse 语句解析 | 语句分组和事务语句共有 3 项上游断言失败。 | 两轮后，480 项常规测试全部通过。第二轮重跑了首轮的分组检查。 | [用上游 pytest 测试重放](examples/sqlparse/README.zh-CN.md) |
| decamelize 分隔符 | 两处受控回归破坏了默认分隔符，并把自定义分隔符转成小写。32 项上游测试中有 13 项通过。 | 第一轮恢复默认值，26 项通过。第二轮保留自定义分隔符原样并复验默认值，32 项全部通过。 | [用上游 Node.js 测试重放](examples/decamelize/README.zh-CN.md) |
| BeaverLoop 自身 | 后续事件可能漏查已通过的回归，例行巡检可能排在运行错误之前。 | 已保存的试跑同时通过历史回归和紧急信号排序检查。 | [冻结检查](examples/self_host/config.py) · [逐组结果](benchmarks/reference-results.json) |
| BeaverLoop 离线预览 | 同一页面在 901 像素的一栏显示桌面导航，在 900 像素的一栏隐藏了导航。 | 本地试跑第一轮重放等宽修复，第二轮由 Sol 恢复高对比度下的分隔线，BeaverLoop 同时重验等宽。Chromium 和 WebKit 中两栏都显示同一布局。 | [浏览器回归测试](tests/browser/test_preview_browser.py) |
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

Linkding 还验证了项目采纳首轮修复后，在新提交中引入的批量重试回归。完整循环和去记忆组各计两次调用并修复，定时提示计四次。[四组结果与复跑](benchmarks/README.zh-CN.md#linkding-换版对照)

Zod 配对实验只改变模型能否看到上次退回原因。两对实验中两组都各用一次调用修复问题，四份候选均通过同一套 170 项上游测试。[配对结果与复跑](examples/zod_json_schema/README.zh-CN.md#对照是否看到上次退回原因)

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

从 BeaverLoop v0.3.12 起，新试跑会在原项目外检出选定提交。该浅检出无需在原项目登记附加工作树或创建分支。旧试跑可继续使用已有工作树。同一试跑最多保留三个检出。继续跟进新提交前，先归档较早的检出并保留试跑状态。再次从项目或其子目录启动会找到同一个试跑。摘要显示正在做什么、哪些检查无法确认、还有哪些轮次等你审阅。使用 `beaverloop stop` 暂停后台，`beaverloop start` 恢复。默认试跑在本机运行，生成的修改保留在隔离检出中。

如果重点是拆解难维护的 Python 函数，可在**第一次启动**时运行 `beaverloop start --focus structure`。工具从已提交源码寻找分支较多的函数，先用通过的测试核对具体执行到的源码行，再选择一项改进。试跑可使用 unittest 或 pytest 核对执行范围。验收会复核原测试、函数签名、周边定义和新增辅助函数的分支数。缺少可验证的用例时会给出原因。分支决策数统计条件、循环、短路表达式和异常分支，8 个决策起列入候选；只记录实际跑到目标函数的测试。已有试跑时可用 `beaverloop --state ~/trial-structure init . --focus structure` 新建独立试验，再用相同的状态目录启动。

当前源码的结构模式也可验证包内导入解耦。先让原有检查从消费模块实际调用包入口转出的对象，再试改一条导入并重验调用和依赖关系。可按 [Invoke 示例](examples/invoke/README.zh-CN.md) 提供自定义离线检查和限定修改范围。

项目有了新提交，试跑会重新验证已审核的结构改进。即使下一轮改的是同一文件中的另一个函数，原有行为测试仍会执行，之前改好的函数和提取出的辅助函数也继续按已验收的分支决策数检查。

默认的本机提案和独立验收共用一个运行名额并降低进程优先级。名额占用时，信号留在队列，不扣模型调用次数。临时文件所在磁盘的可用空间必须始终至少为 5 GiB，运行期间可用空间下降 2 GiB 时停止。独立 iOS 模拟器预览的冷启动上限为 4 GiB，可用空间也必须至少为 5 GiB。

### 选择先调查的方向

开启新试跑时可用 `--focus frontend`、`--focus backend`、`--focus database` 或 `--focus architecture`。已有试跑可以运行 `beaverloop configure --focus architecture`，在同一个检出调整下一份提案的优先方向。同一条命令可同时设置 `--focus`、`--model`、目标或预算。自定义检查可用 `focus` 声明适用方向。原来的修改范围和回归检查随试跑接续。

首次启动时可以直接带上业务目标，例如 `beaverloop start --focus backend --goal "重试时沿用第一次导出的文件"`。首轮提案使用这个目标。项目有新提交时，后续试跑会继承目标。需要先建立单独的试跑时，把同一个参数传给 `init`。用 `status --summary` 查看已保存的目标，需要调整时用 `configure --goal`。试改仍受原有的修改范围和独立验收约束。

使用 BeaverLoop v0.3.6 或更新版本时，运行 `beaverloop start 路径 --goal "描述要保住的行为"`，直接从一个已提交的入口文件启动。路径可以指向另一个项目。从入口所在项目运行 `beaverloop status --summary`，查看所选入口和只读原因。如果已有试跑使用了另一个入口，用 `beaverloop --state /path/to/new-trial start 路径` 指定新的状态目录，后续命令也带上同一个目录。支持入口文件的较早版本先运行 `init 路径`，再从该项目运行 `start`。

自动发现只选取与入口相关的检查，并将可修改范围限定在该文件。后继提交移除入口时，使用自动发现的试跑会保留原入口和反馈，等已提交的检查可以运行时再处理。为 `init` 提供 `--config` 时，后续版本按你明确配置的检查和编辑范围运行。后台控制器会跟随后续版本。手动从终端接续时，用 `beaverloop run` 先跟随版本，再处理反馈。

`inspect` 会列出符合提案预算的候选检查，并提示因超出预算而跳过的检查。检查独立运行后，结果才可作为验收依据。

升级 BeaverLoop 后，在原试跑运行 `start` 或 `run`。控制器会按记录的源码版本重新查找所选入口的自动检查。找到后可在同一工作树继续处理原信号。仍无检查时，用 `beaverloop configure --add-check /path/to/check.json` 为原试跑加入第一项独立检查。将检查的 `on` 设为与原排队信号匹配。指定 `edit_paths` 时要包含所选文件，并将验收脚本放在该文件之外，保持验收脚本只读。检查、目标和编辑范围会随入口接续到后续版本。需要跨文件的试跑可用 `init --config` 显式配置范围和检查。

在已登记的 BeaverLoop 试跑检出里，`status`、`signal` 和 `start` 等常用命令会接续原试跑及其当前版本。查看或审阅历史轮次时，传入对应的 `--state`。升级旧命名试跑后，用原 `--state` 启动一次即可登记该工作树。

前端提案可用 `frontend_references` 引用最多四个已有的项目设计文档、样式或组件路径。BeaverLoop 从试跑快照读取有限的摘录。引用文件与内部链接的目标均只读，缺少的参考会标为待确认。

## Codex 会话钩子

如果新助手会话找不到要用的 BeaverLoop，在安装 BeaverLoop 的终端运行 `uv tool list --show-paths`，把可执行文件的绝对路径交给助手。如果 uv 显示的是相对路径，先在同一个终端把它转换成绝对路径。

会话已绑定试跑时，当前试跑收到反馈、有符合条件的新提交，或修好安装、升级验证器后有可运行的 pytest 检查，收尾钩子可请 Codex 运行一次。队列为空时也可以验收。一次复验未确认后，后续会话会安静等待验证环境、试跑快照或 UTC 日期变化。临时故障也可通过显式运行试跑重试。原检出归档后，同一会话也能接续。钩子用当前试跑记录的 BeaverLoop 安装核对接续关系。暂停或控制器已经在运行时，信号仍留在当前队列。已因编程助手缺失、当日额度或 pytest 复验而等待的信号不会反复触发收尾提示。同一队列里可独立执行的检查仍可继续。pytest 环境改变或进入下一个 UTC 日后可重新尝试。先用 `status --summary` 查看当前检出，切换查看差异时用 `git -C <当前检出> diff`，执行 `review`、`preview`、`accept` 或 `reject` 时把该工作树的上一级目录传给 `--state`。直接运行 `git diff` 仍查看会话开启时的工作树。

如果控制器预检无法启动验收沙箱，收尾钩子会等待。通过预检后，Codex 的工具沙箱仍可能拒绝实际运行。这时 BeaverLoop 会在切换提交前报告原因，并保留队列。在原项目的普通终端执行钩子提示里的命令，就能接续同一试跑。Codex 仍可查看试跑状态。

试跑会记录 Codex 控制需要使用的 BeaverLoop 安装。 如果把 BeaverLoop 移到新的工具目录或虚拟环境，先停止控制器，再从原项目用新安装运行 `start`，沿用同一试跑状态目录。这样会更新当前试跑的安装记录，并处理原来排队的信号。已绑定的 Codex 会话仍可查看历史工作树。管理当前试跑时，它会在当前会话的 `PATH` 和 uv 工具设置所指定的绝对目录中查找已记录的安装。若仍找不到，回到原项目，用可执行文件的完整路径和同一个 `--state` 目录继续。

## 指定自己的验收方式

自动发现支持离线 Python 标准库单测、独立 Node 内置测试，以及带表单和页内链接的静态 HTML 项目。页内链接的检查会核对目标及其外层是否隐藏。需要浏览器计算样式才能确定的情形会跳过，已冻结的旧试跑继续使用原检查。其他项目可提供自己的验收配置。

BeaverLoop 还可接入常见的离线 pytest 测试。`inspect` 列出候选，启动试跑后才在只读快照内运行测试准备代码和参数化用例。Linux 使用发行版的 `/usr/bin/python3` 和冻结的 pytest 运行代码。`beaverloop status` 的 `pytest_baseline` 按文件记录收集的用例数和结果。之后每轮都必须跑完同一批用例，并保留基线实际读取的测试输入。跳过、缺依赖和执行中断会记录具体原因。32 条上限按支持的检查计算。项目需要自有环境或缩小验收范围时，可使用下方的配置。

如果启动时报告 pytest 依赖不可用，请[将安装包装到独立环境](#让项目持续改进)，然后从原项目使用同一状态目录运行 `beaverloop run`。如果修复试跑里的所有检查都是因安装问题而未收集到用例的 pytest 检查，BeaverLoop 会在原检出冻结首批用例并重试原信号。已有冻结用例清单时，沿用常规复验流程。如果只有部分检查仍未收集到用例，保留原试跑，并用新状态目录单独配置和运行这些检查。如果结构试跑未能建立结构检查，用新状态目录运行 `start --focus structure`。

安装环境里的 Python 或 pytest 验证器发生变化后，运行原试跑会复验同一批已冻结的用例和输入，保留已审核轮次与允许修改的范围。状态会列出待确认的检查。用例集合改变，或原先通过的检查在新验证器下失败时，相关信号继续留在队列。 用例集合的差异一旦确认，重启后在同一个 UTC 日期内沿用这次结果。验证器或试跑源码发生变化时会提前复验。临时故障可通过重启控制器重试。旧回归等待复验时，先完成其他可独立运行的检查，等旧回归可用后再请求新提案。中断的提案会保留，验收条件变化后会重跑检查。

自定义流程可从 [报表配置](examples/report/config.json) 复制一份配置到项目外。设置任务目标 `goal`、允许改动的路径 `allow`，再填写 `checks`。一个检查包含独立运行的命令、预期的标准输出和可触发它的事件类型。退出码为零且完整标准输出与预期逐字一致才算通过，末尾换行也需要匹配。`on` 写 `"*"` 时会在启动和后续事件上运行，目标检查通过后也会用于验证后续改动。

如果验收可能遇到缺失的运行条件，在该项检查设置 `"inconclusive_exit": 77`，按下表输出：

| 结果 | 命令如何返回 |
| --- | --- |
| 通过 | 配置 `"stdout": "PASS\n"` 时，向标准输出打印 `PASS` 和一个换行，退出码为 0。额外日志写到标准错误，避免影响输出匹配。 |
| 行为失败 | 标准输出必须以 `FAIL ` 开头，后接稳定的断言信息，退出码为 1。标准输出和标准错误都应省去时间戳等每次变化的值，便于复验确认是同一个错误。 |
| 待确认 | 缺少测试数据、依赖或其他运行条件时，把原因写到标准错误，退出码为 77。发起提案前，用 `beaverloop status` 查看记录的结果。 |

如果验收命令会启动本机模拟 HTTP 服务，在该项检查设置 `"requires_loopback": true`，并在 Linux 的同一项检查中运行服务与客户端。Bubblewrap 为每次命令建立独立网络空间，使用其内部回环地址。输出规则相同。环境不具备隔离回环能力时，包括 macOS，检查记为待确认。模拟服务使用测试数据。[Bubblewrap 的网络隔离实现](https://github.com/containers/bubblewrap/blob/main/bubblewrap.c)

用实际任务入口验证文件、状态或输出。可在每项检查填写 `edit_paths`，将该轮的修改限制在项目 `allow` 和当前检查都允许的文件里。检查及其依赖的辅助文件应放在允许修改的范围之外，直接出现在检查命令中的源码文件也会被控制器保护。测试启动及写入使用测试数据与临时目录 `TMPDIR`。 自定义命令检查的 `edit_paths` 只填一个确切路径时，可对已有的 UTF-8 文本文件提案，上限为 250,000 字节。项目授权和冻结验收照常生效，其他提案范围沿用原有大小限制。

验收快照可保留解析后仍位于快照内的已提交相对符号链接。链接本身只读，检查直接引用链接时也会保护链接目标。链接指向快照外或目标无法解析时，验收会停止并报告链接路径。

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app --config ~/my-app-trial.json
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
```

如果**从项目目录启动的试跑**仍在只读检查，用 `beaverloop --state ~/trial-my-app configure --initial-config ~/my-app-trial.json` 加入首次验收配置。后台控制器会接着处理。控制器已停止时，用 `beaverloop --state ~/trial-my-app run` 继续。应用前核对 `allow` 允许修改的文件。路径和匹配规则从项目根目录写起。至少有一项检查要关联 `allow` 中可读取、允许试改的源码文件。需要创建文件时，明确写出目录下的新文件路径。文件名本身含通配符时需转义，例如用 `app/[[]id]/page.tsx` 表示 `app/[id]/page.tsx`。把各项检查的 `on` 对应到要验收的排队信号。原检出、排队信号和已明确设置的目标都会保留。运行设置沿用原值，配置中明确填写的新值会生效。选定单个文件启动时，沿用上文的文件入口说明。

启动会自动检查选定的 Git 版本。测试程序或应用观察到异常后，可以把事件交给已经运行的控制器。每个真实事件用一个稳定编号。同一试跑跨提交接续时会保留已收编号，从原会话或当前检出重发都会沿用第一次提交。新的事件请用新编号。旧版试跑可从仍可访问的前代试跑目录恢复编号。

```sh
beaverloop --state ~/trial-my-app signal export-284 report.retry '同一次重试产生了两份文件'
```

`status` 会给出隔离检出地址、已核验的检查、待审轮次和模型调用数。使用 BeaverLoop v0.3.5 或更新版本时，用上例的 `beaverloop --state ~/trial-my-app review 1` 读取第一轮保存的改前改后文件、触发信号和检查输出。它读取该轮自己的证据，并保留审核状态。从 v0.3.6 起，新轮次的 `proposer` 字段记录当时调用的助手和配置的模型。模型为 `null` 表示使用助手默认模型，整个字段为 `null` 表示未记录来源。使用 v0.3.4 时，用 `status` 查看已记录的结果，并到试跑检出查看当前改动。`accept 1` 会标记第一轮已审，`reject 1 --reason '原因'` 会移除该轮并在重放时保护当时适用、在新基线上仍通过的检查。`stop` 会在当前尝试结束后停下，你可以用 `start` 在后台恢复，或用 `watch` 在前台恢复。升级时可继续使用原来的试跑状态目录。

如果重放无法确认原先通过的检查，退回会在更新轮次和文件前暂停，并报告检查名称和具体原因。待原检查可以运行时，再重试退回。

不同轮次改了同一个文本文件时，退回会先在临时快照尝试重放。后续改动无冲突且通过原验收时会保留，差异和视觉预览随核验结果更新。已审预览中任一项目快照变化时，重新采纳后才能导出。BeaverLoop 的预览控件升级时，两个项目快照都相同即可保留审核。

视觉方案的设计取舍得到明确确认后，可用 `accept 1 --reason '原因'` 记下。视觉轮的采纳和退回理由会在 `status` 的 `review_feedback` 中保留原提交、轮次、检查和区域。换模型或项目有新提交后，理由也只会提供给同一 `area` 的后续提案。

## 跨轮迭代与审核

- 如果旧版每日检查曾挡住当前试跑里的普通反馈，控制器会用原编号和内容恢复一次。升级后继续使用原来的状态目录即可。
- 发现新的待验行为时，可以把一个与 `checks` 条目同格式的检查保存为 JSON，再运行 `beaverloop configure --add-check /path/to/check.json`。给它取一个新编号，再发送与 `on` 匹配的信号。原生 pytest 检查先以已提交版本冻结用例和输入。此前的已审核轮次、冻结检查和已获授权的编辑范围会继续接续。
- `status` 展示各轮的文件、改前证据、通过的检查和验证结果。即使没有产生改动，`status --summary` 也会逐项显示最近结果、触发信号和缺少的证据。待审默认最多三轮。同一失败的验收证据未变时，两次试改失败后进入冷却。连续试改在重叠文件上破坏原有检查会暂停。 再次尝试修复同一个问题时，下一轮会收到上次失败原因。如果上一轮有提案或跑到了失败的独立检查，也会附上提案摘要或限量的检查输出。 长日志保留首尾。验收输出发生变化时，新的证据可以重新发起验证。重放受阻时，`status --summary` 会指出变化的文件或失败的检查，`status` 的 `replay_failure` 保留实际结果。审阅原因后可以用 `resume` 解除暂停。提案返回后，控制器先保存，再核对编辑范围。中断恢复后继续核验同一份已保存的提案，不再请求模型重做。用 `configure --daily-calls 3 --max-pending 2` 可以调整额度和待审上限，已发生的调用仍计入当日用量。模型额度用完后，已经复现的失败会等待下一次可用额度，队列里其他可以独立完成的离线检查仍会运行。找不到已选的编程助手时，请求提案的信号也会等待恢复，独立检查仍可完成。重启后仍保留已确认的失败，直到额度或助手条件发生变化。
- 检查可用 `cases` 引用从可复跑用例整理的验收方法，包含 `retry`、`explicit-empty`、`latency`、`form-navigation`、`empty-state`。还可以引用 `status-motion` 检查状态提醒的动效，或用 [`keyboard-motion`](examples/animate_css/README.zh-CN.md) 验证键盘播放。只有当前检查引用的案例才进入助手上下文。检查可用 `related` 指定同类入口的检查编号，某轮修复后会自动排查。给体验检查同时设置 `area` 和 `preview`，后者为在只读快照中生成离线 HTML 的命令。通过后用 `preview 1 --language zh-CN` 查看改前和候选方案（默认控件为英文，项目快照保留原语言），审核前暂停同一区域的新提案。在浏览器打开预览文件。两版可分别用窗口全宽查看，在相同宽度下核对布局。并排模式在窄屏上下排列。用 Tab 和方向键切换时，两版分别保留展开状态。项目脚本保持禁用。
- 后台监测以当前提交启动的试跑。原项目有后续提交时，新版本在另一隔离检出继续，继承可复验的回归、反馈和当日用量。若两个提交的项目文件完全相同，会先在私有快照复验已审改动，再恢复到新检出。只有编辑范围、冻结用例和输入、已审预览仍一致时才沿用审核。任一复验失败时，改动和审核继续留在上一个检出。旧版试跑若只保存了截短的失败报告，可能需要重新取证和审核。用 `status --summary` 查看结果。待审轮次和手改会先保留，状态中列出处理原因。新提交上已经通过的检查，可供该次接续的两个自动信号共用。新反馈和仍缺证据的检查按各自的验收条件执行。旧证据需要重验时，状态会列出尚待取证的检查。明确变更的验收条件在新检查通过后仍可查看。接续时发现的初次失败与仍待复现的检查分别记录。在已提交版本上实际通过的检查会保护后续不同信号触发的提案，即使通过时没有产生改动。显式指定历史提交可固定起点。本地后台运行时，固定提交和跟随新提交的试跑都能在启动日后的每个 UTC 日期执行一次已配置的每日检查。切换检出会接续当天尚未完成或已完成的检查。从项目目录查看、审阅和导出时，指向当前版本的轮次。使用自定义试跑目录时，用 `beaverloop --state <初始试跑目录> status` 读取当前的 `state_directory`。预览、审阅和导出当前轮次时传入这个目录。处理历史轮次时传入对应的历史目录。
- `host` 支持 `codex`（默认）、`pi` 和 `omp`。`model` 填已登录助手可用的模型名。三个助手都只返回文本编辑，控制器独立运行检查。用 `configure --host pi --model <模型名>` 可切换下一次提案的助手和模型。只传 `--model` 会继续使用当前助手，只换助手会采用新助手的默认模型。已有检查、评审和用量继续保留。`status --summary` 会显示下一次使用的设置。配置中的 `max_calls_per_day` 按 UTC 日限制调用次数，`agent_timeout` 限制一次提案耗时。请使用测试数据，并缩小可发给模型的源码范围。
- 已审轮次可用 `export <新目录>` 在独立副本生成逐轮提交。授权交付某个本人 GitHub 复刻时，`publish-pr <所有者/仓库> <新目录>` 在该复刻中创建合并请求。更新请求里的验收证据后，会回读正文和已验提交，再记录交付成功。`issue <所有者/仓库> <编号>` 只读导入问题单。`release <所有者/仓库> <请求编号> <标签> --head <完整提交号>` 要求通过检查、匹配已审源码与交付凭据，并回读 GitHub 版本。自动正常合并要求单提交及服务器严格的最新分支保护；已正常合并的多提交请求可以核对后发布 GitHub 版本。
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

默认用 Codex。用 `--host pi` 或 `--host omp` 选择助手。需要指定模型时加 `--model <已登录助手可用的模型名>`。样板会创建临时仓库和隔离检出。正常路径验证只生成一份内容正确的报表，且调用数保持不变。重试路径把实际产生的重复报表事件交给后台程序，验证同一请求只保留首份报表且不会重写它，再重跑首轮检查。运行结束会显示本地试跑地址。

## 开发

欢迎提交问题复现、文档修正、测试和代码改进。参与前请读[贡献指南](CONTRIBUTING.zh-CN.md)，了解如何验证改动，以及哪些材料适合公开。

日常修改复用同一个普通检出和虚拟环境。分支数量见[本地开发规则](AGENTS.md#local-development)。首次安装后，改源码直接运行受影响的测试，无需重新构建或安装。下面以架构检查为例。

```sh
uv venv --python 3.11
uv pip install -e . mypy ruff hatchling
uv run --no-sync ruff check
uv run --no-sync mypy src
uv run --no-sync python -I maintenance/local_check.py test test_architecture.py
```

提交前运行适用的本机专项检查。GitHub 在 macOS 跑全量测试和模拟器，在 Linux 和 Windows 跑选定用例与安装验收。Linux 另外跑隔离试跑和浏览器。具体范围见[本机开工与验收](maintenance/README.md#本机开工与验收)。

本仓库每天在 GitHub 检查代码债务、风险改动和最近合并的验证记录。巡检遇到已提出过的同一份清理时，会在摘要里链接原请求并继续寻找下一项。在首次启动、且 Git 远端 origin 指向本仓库时，使用 `beaverloop start --github yuyongyan29-dev/beaverloop`，下一轮提案就会读到近期 PR 的结论和缺失的验证证据。如果本地试跑已在后台运行，先执行 `beaverloop stop`，等 `beaverloop status` 显示已停止，再用上述命令启动。每项清理的补丁、检查和合并依据见[维护说明](maintenance/README.md)。

使用时遇到问题，可以在 GitHub 填写[问题反馈表](https://github.com/yuyongyan29-dev/beaverloop/issues/new?template=usage-problem.zh-CN.yml)。提交改进时，PR 页面会提示填写改动前后的验证结果。

设计详见 [PRD](PRD.zh-CN.md)，采用 [MIT 许可证](LICENSE)。
