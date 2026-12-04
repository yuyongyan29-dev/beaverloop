# 如何审阅和清理 BeaverLoop

从可信上游主线启动提交和独立评审会话，按 [共享评审规则](../AGENTS.md#code-review-rules) 交付。客户端只认自己的项目入口时，Claude Code 和 Qwen Code 通过各自入口引用根规则。客户端未自动读取时，显式传入可信主线的规则，例如 Grok Build 的 `--rules`。

在 GitHub Actions 打开 [Maintenance](../.github/workflows/maintenance.yml) 查看巡检范围、代码债、运行回执和清理请求。通过 [Contribution review](../.github/workflows/contribution-review.yml) 核对单个请求。复核时把请求和问题描述当作调查线索，证据以回执对应的版本为准。请求等待 GitHub 批准检查时，先完成审批；发现部分重跑沿用了旧结果时，重跑整套检查。

结构问题先用真实入口和可信旧测试定基线。拆除循环前核实消费模块实际使用该导入。对风险调用，按源码用途和验收证据判断修复方法。需要把复杂度上限带入另一轮试跑时，从可信源码生成冻结检查，把结果放进项目外配置的 `checks`，再在原版确认通过。

```sh
python3 -I examples/self_host/complexity_check.py /path/to/project <commit> path/to/implementation.py
```

修复被退回或发现漏测时，在同一请求更新 [版本化经验](../src/self_improve/maintenance_lessons.json) 中的适用条件、验证方法和来源。可以机械判断的条件加到检查里。

## 本机开工与验收

在普通检出同步上游主线后，使用已安装 BeaverLoop 的开发环境运行这些入口。适用的平台检查见 [Checks 工作流](../.github/workflows/checks.yml)。

```sh
python -I maintenance/local_check.py check
python -I maintenance/local_check.py branch codex/repair-onboarding
python -I maintenance/local_check.py test test_architecture.py
```

涉及首次安装或自主循环的承诺，从公开入口安装，核对实际版本，然后让真实 Agent 完成同一目标的两轮改动。确认第二轮重验首轮，并记录实际停止原因。回放证据随对应样板交付。

完成本机检查和独立评审后，从可信主线提交。提供评审通过的完整基准及候选提交，说明文件只放可公开的内容。

```sh
python3 -I maintenance/submit.py --topic /path/to/candidate --base <BASE> --reviewed-head <HEAD> --title "Title" --body-file /path/to/body.md
python3 -I maintenance/gate.py <PR> --head <HEAD>
```

在获得合并授权后用 `--merge`。当前候选的敏感变更需由有写权限的另一位维护者批准。仓库所有者是唯一有写权限的维护者时，可明确授权自己的本次敏感变更，核对请求、基准和完整候选后，在所有者会话加 `--owner-authorized`。合并以门禁和 GitHub 当前结果为准。

涉及平台专用路径时，从最终候选提交安装包，先跑触及的真实平台用例，再报告本机结果。修改模拟器、共享磁盘或进程保护时，在可用的 macOS 上按 GitHub 的开关运行 `BEAVERLOOP_IOS_SMOKE=1 python -m unittest discover -s tests -p test_devices.py -v`，确认真实模拟器用例通过。修改 Linux 隔离或进程清理时，在装有 bubblewrap 的 Linux 上用非管理员账户运行 `python -I maintenance/linux_trials.py`。修改分发包、跨平台路径或文件编码时，按 GitHub 的 Windows 步骤运行触及的安装或文件用例。记录平台、提交以及对应的实际运行结果。缺少环境或用例被跳过时，标出具体缺失项并按提交规则处理。

## 工作区交接与收尾

记录候选检出、分支、差异链接、提交和已完成的验收。原始日志、凭据、私有数据和试跑状态留在项目外。

- 先复用已有请求。确认实际合入内容及独有改动、验证证据的去向，再关闭被取代的请求。
- 发布从实际合入版本构建。在发行草稿核对安装包和源码包，公开后从首页在空的 uv 工具目录核对实际版本和诊断结果。重新整合版本后，从最终分发包重跑各修复的原始验收。
- 清理前核对本地工作树、未提交内容、未跟踪及忽略文件、相关提交和开放请求。确认保全独有改动与证据后，在授权范围内删除。用 `git worktree remove` 正常移除工作树，并把远端分支删除绑定到已核对的提交号。完成后回读主线、剩余分支、发行标签和开放请求。
