# BeaverLoop

<img src="assets/beaverloop.png" alt="BeaverLoop 的河狸吉祥物" width="144">

让软件持续自我改进。Codex 会在独立 Git 工作树里发现并处理可复现的问题。你可以离开对话，回来查看每轮改了什么、原来的问题怎样复现、哪些检查已经通过。

后台程序收到信号后先运行项目检查。稳定复现失败才调用 Codex 提出源代码改动。暂存改动后，复测目标、前几轮的回归，以及本次信号适用且改前通过的检查。通过才写进试跑工作树。成功的修复会进入下一轮基线。同一基线和失败证据连续两次未修好时，系统会暂停重试，有新证据再重新判断。没有可处理的信号时，后台程序等待，模型调用数保持不变。

默认结果是可查看、可复验的本地差异。原项目的工作区和分支保持原状，试跑器没有提交、推送、合并或发布命令。

## 安装

需要 macOS、Git、Python 3.11 或更新版本，以及已登录的 Codex CLI。检查依赖 macOS 的 `sandbox-exec`。

```sh
uv tool install git+https://github.com/yuyongyan29-dev/beaverloop
beaverloop --help
```

也可以在现有 Python 虚拟环境的仓库根目录执行 `python -m pip install .`。如果希望从 Codex 对话启动和查看试跑，可另外安装技能入口。

```sh
codex plugin marketplace add yuyongyan29-dev/beaverloop
codex plugin add beaverloop@beaverloop
```

## 在自己的项目上试跑

从 [报表配置](examples/report/config.json) 复制一份配置到项目外。设置任务目标 `goal`、允许改动的路径 `allow`，再填写 `checks`。一个检查包含独立运行的命令、预期的标准输出和可触发它的事件类型。退出码为零且标准输出与预期一致才算通过。`on` 写 `"*"` 时会在启动和后续事件上运行，目标检查通过后也会用于验证后续改动。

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

脚本会创建临时仓库、启动分离的后台进程，使用真实 Codex 调用修正常导出。正常路径会验证一个内容正确的文件，并确认模型调用数保持不变。重试路径则把实际运行产生的重复产物事件交给后台程序，验证它能独立继续、去除重复，并复跑首轮检查。运行结束会显示保留下来的本地试跑地址。

## 当前版本边界

- 首版从已配置的可执行检查和运行信号发现问题。配置需要项目有可运行的入口和客观验收。视觉探索、自动发布和第二种编程助手在后续范围。
- 运行检查时，探针读取临时源码快照，在独立临时目录写数据。网络与试跑目录之外的写入会被拦截。运行时依赖需要预先安装在允许读取的系统目录中。当前适用于可信项目的本地试跑。
- Codex 收到你圈定的文本源码、任务和测试失败摘要。使用专门的测试数据，避免把凭据或客户信息放进源码范围、回报日志和事件。`max_calls_per_day` 限制每日模型调用次数，`agent_timeout` 限制单次时间，`max_pending` 限制待审轮数。

## 开发

```sh
python -m pip install . mypy ruff
python -m mypy src
python -m ruff check
python -m unittest discover -s tests -v
```

设计详见 [PRD](PRD.md)，采用 [MIT 许可证](LICENSE)。
