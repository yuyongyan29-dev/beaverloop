# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop 的河狸吉祥物" width="144">

让软件持续自我改进。Codex 会在独立 Git 工作树里发现并处理可复现的问题。你可以离开对话，回来查看每轮改了什么、原来的问题怎样复现、哪些检查已经通过。

支持 Codex 和 Pi。试跑会先复现问题，冻结验收，再请助手提出编辑。只有新行为和先前守住的行为都通过独立验证，改动才会写入试跑工作树。跨轮保留源码、检查结果、失败记录和退回理由。没有新信号时不调用模型。

结果默认是独立工作树里的本地差异。每轮可以分别审核和撤回。要生成提交时，显式导出已审轮次到全新副本。创建合并请求与发布 GitHub 版本分别有独立入口。

## 安装

需要 macOS、Git、Python 3.11 或更新版本，以及已登录的 Codex CLI 或 Pi。检查依赖 macOS 的 `sandbox-exec`。

```sh
uv tool install git+https://github.com/yuyongyan29-dev/beaverloop
beaverloop --help
```

也可以在现有 Python 虚拟环境的仓库根目录执行 `python -m pip install .`。如果希望从 Codex 对话启动和查看试跑，可另外安装插件。在 Codex 的 Hooks 设置中审阅并信任钩子后，试跑会话能显示历史进度、限制工具写入并在有待办时提示续跑。

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

## 在自己的项目上试跑

已有 Python 标准库单测、独立 Node 内置测试，或带表单和页内链接的静态 HTML 项目，可以直接给入口。静态入口会核对字段名称和链接目标，即使项目尚未写测试，也可以生成一份待审预览。它按固定 Git 提交扫描已有测试，只开放测试直接使用的实现文件。遇到不支持的框架或缺少运行条件，会显示具体原因，进入只读检查或等待。在这个模式下不会向助手申请修复。下面的命令创建独立工作树并开启后台巡检。

```sh
beaverloop --state ~/trial-my-app init ~/code/my-app
beaverloop --state ~/trial-my-app start
beaverloop --state ~/trial-my-app status
```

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

在仓库根目录用安装了本项目的 Python 运行下方命令。

```sh
python examples/report/run_demo.py
```

脚本会创建临时仓库、启动分离的后台进程，使用真实 Codex 调用修复正常导出。正常路径会验证一个内容正确的文件，并确认模型调用数保持不变。重试路径则把实际运行产生的重复产物事件交给后台程序，验证它能独立继续、去除重复，并复跑首轮检查。运行结束会显示保留下来的本地试跑地址。

## 跨轮迭代与审核

- `status` 展示各轮的文件、改前证据、通过的检查和验证结果。待审默认最多三轮。同一失败两次进入冷却，连续试改在重叠文件上破坏原有检查会暂停。审阅原因后可以用 `resume` 解除暂停。已返回的提案在核验中被中断时，恢复会接着核验。用 `configure --daily-calls 3 --max-pending 2` 可以调整额度和待审上限，已发生的调用仍计入当日用量。
- 检查可用 `cases` 引用从可复跑用例整理的验收方法，包含 `retry`、`explicit-empty`、`latency`、`form-navigation`、`empty-state`。只有当前检查引用的案例才进入助手上下文。检查可用 `related` 指定同类入口的检查编号，某轮修复后会自动排查。给体验检查同时设置 `area` 和 `preview`，后者为在只读快照中生成离线 HTML 的命令。通过后用 `preview 1` 查看改前和候选方案，审核前暂停同一区域的新提案。预览支持原生 HTML 交互，禁止运行项目脚本。
- 后台监测以当前提交启动的试跑。原项目有后续提交时，新版本在另一工作树继续，继承可复验的回归、反馈和当日用量。待审轮次和手改会先保留，状态中列出处理原因。显式指定历史提交可固定起点。后继目录见状态；旧轮次的预览、审阅和导出仍使用旧目录。
- `host` 支持 `codex`（默认）和 `pi`，`model` 填已登录宿主可用的模型名。两种宿主都只返回文本编辑，控制器独立运行检查。配置中的 `max_calls_per_day` 按 UTC 日限制调用次数，`agent_timeout` 限制一次提案耗时。请使用测试数据，并缩小可发给模型的源码范围。
- 已审轮次可用 `export <新目录>` 在独立副本生成逐轮提交。授权交付某个本人 GitHub 复刻时，`publish-pr <所有者/仓库> <新目录>` 在该复刻中创建合并请求。`issue <所有者/仓库> <编号>` 只读导入问题单。`release <所有者/仓库> <请求编号> <标签> --head <完整提交号>` 要求通过检查、匹配已审源码与交付凭据，并回读 GitHub 版本。自动正常合并要求单提交及服务器严格的最新分支保护；已正常合并的多提交请求可以核对后发布 GitHub 版本。
- 启动时额外指定 `start --github 所有者/仓库`，后台每五分钟只读查询该源码仓库最近更新的 30 个带 `beaverloop` 标签的开放问题和当前提交最近的 30 条失败检查。同一问题内容和同一检查尝试各入队一次。
- 已有发布网关的项目可以按应用单独授权部署。发布后从实际应用核对版本与就绪情况，遇到明确失败且发布仍归本次操作所有时，可回退并复核旧版本。接入条件见[应用发布与回退](examples/deployment/README.md)。

## 已运行的用例

| 项目 | 验收内容 |
| --- | --- |
| [BeaverLoop 自身](examples/self_host/config.py) | 在旧版本上复现换事件时遗漏历史回归、运行错误排在巡检后，逐轮改进控制器 |
| [Mistune 开源复刻](examples/mistune/config.py) | 修复显式空参数被管道内容替换，优化普通 Markdown 的制表符处理；按固定输入重复采样 |
| [报表双路径](examples/report/config.json) | 正常路径保持安静，重复导出触发第二轮，第一轮结果持续通过 |
| [扩展弹窗](examples/extension/README.md)与[桌面窗口](examples/platforms/README.md) | 在临时测试浏览器核对静态扩展的实际文字；在 macOS 原生窗口点击控件、读取状态和耗时 |
| [小程序模板与手机预览](examples/devices/) | 微信开发者工具离线编译并渲染绑定数据；iOS 独立模拟器已回读本地静态页面元素。微信模拟器另有专用游客实例的计数点击验收入口 |

[四组对照评测](benchmarks/README.md)对同一代码、模型、权限、预算和事件流比较有效修复与代价。出厂的自动发现覆盖可识别的离线测试和静态页面入口，其他业务流程需提供验收。平台的本地试跑与 GitHub 的版本发布都可以在不接入生产数据的情况下使用。

## 开发

```sh
python -m pip install . mypy ruff
python -m mypy src
python -m ruff check
python -m unittest discover -s tests -v
```

设计详见 [PRD](PRD.md)，采用 [MIT 许可证](LICENSE)。
