# 复跑 decamelize 分隔符的两轮修复

[English](README.md) · 简体中文

试跑在 decamelize 的临时副本中加入两处受控回归，从已提交的 `index.js` 入口开始。自动发现列出了上游测试文件，并指出其中的 `process` 命中了排除规则。加入第一项验收后，同一工作树接着处理原反馈。

两轮各用一次模型提案。第一轮修好默认分隔符。第二轮保留自定义分隔符原样，并重跑首轮冻结的检查。审核后的本地导出恢复到了固定的上游实现。 [固定的 decamelize 源码](https://github.com/sindresorhus/decamelize/tree/48866469ca1793e1f163a964fc77e839f5038a3f)

| 阶段 | 默认分隔符 | 自定义分隔符 `X` | 上游测试通过数 |
| --- | --- | --- | --- |
| 受控基线 | `hello~world` | `helloxworld` | 13/32 |
| 第一轮 | `hello_world` | `helloxworld` | 26/32 |
| 第二轮 | `hello_world` | `helloXworld` | 32/32 |

## 无需模型的复跑

从 BeaverLoop 工作区或解包后的源码发行包运行以下命令。需要 Git、Node.js 22 或更新版本，以及 Python 3.11 或更新版本。下面的命令可在 Bash 或 Zsh 中执行。在 Windows 上，把仓库克隆到临时目录，再把路径传给 `py -3 examples/decamelize/replay.py`。

```sh
pilot=$(mktemp -d)
git clone --no-checkout https://github.com/sindresorhus/decamelize.git "$pilot/source"
python3 examples/decamelize/replay.py "$pilot/source"
```

也可以传入已有的本地仓库，只要其中包含固定提交。脚本读取三个已提交文件，全程在临时副本执行。每个阶段都会核对两种分隔符的实际输出，并重跑上游原有的 32 项测试。第二轮只有保住第一轮的修复才算通过。

上游测试包含耗时断言。如果耗时断言失败，请等其他高负载任务结束后再复跑。
