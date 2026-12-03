# 复现四组对照

[English](README.md) · 简体中文

对同一段项目历史回放一份固定的信号序列，使用同一个指定模型、Codex 沙箱、可编辑范围、单次时限、调用次数和待审上限。每组独立工作，原仓库只读。每次评测须在新的外部目录运行，产出独立的结果和源码工作区。

## 运行

在 BeaverLoop 仓库根目录执行。需要 Python 3.11 及以上、Git、支持项目只读核验的 macOS 或 Linux（Linux 试跑需从当前源码安装并通过启动隔离检查），以及已登录的 Codex 命令行。把下面的模型值换成自己账户可以使用的明确模型名，四组都使用这个模型。

```bash
export PYTHONPATH="$PWD/src"
export BENCH_MODEL='你的模型名'
export BENCH_DIR="$(mktemp -d)"
python3 -m benchmarks.compare --model "$BENCH_MODEL" --budget 4 --output "$BENCH_DIR/report"
```

默认任务从 BeaverLoop 提交 `78d09ed592488af0bdc264e8bef6ef5ef13697bf` 取出报表样板及配置。第一个信号要求检查初始版本，接着经历一个没有信号的时隙、一次报表重试、再一个没有信号的时隙。独立检查实际生成的文件、记录和重试回执。

**自项目。** 使用同一固定提交的 BeaverLoop 作为被测项目，检查历史回归保护和紧急信号排序。

```bash
python3 examples/self_host/config.py > "$BENCH_DIR/self-config.json"
python3 -m benchmarks.compare --model "$BENCH_MODEL" --budget 4 --output "$BENCH_DIR/self" \
  --repo . --revision 78d09ed592488af0bdc264e8bef6ef5ef13697bf \
  --config "$BENCH_DIR/self-config.json" --signals benchmarks/self-signals.json
```

**公开复刻项目。** 在 Mistune 的固定版本上检查显式空值处理和不含制表符的普通 Markdown 在制表符处理步骤上的开销。

```bash
git clone https://github.com/yuyongyan29-dev/mistune.git "$BENCH_DIR/mistune-input"
python3 examples/mistune/config.py > "$BENCH_DIR/mistune-config.json"
python3 -m benchmarks.compare --model "$BENCH_MODEL" --budget 4 --output "$BENCH_DIR/mistune" \
  --repo "$BENCH_DIR/mistune-input" --revision f7ec702edfc1ad5579a76f881238841af266d93c \
  --config "$BENCH_DIR/mistune-config.json" --signals benchmarks/mistune-signals.json
```

**同一函数的两次上游修复。** humanize 的负带分数符号与整数进位分别由启动和后续独立事件触发。三次固定预算的四组回放、源码补丁和上游测试复核见 [humanize 复现说明](../examples/humanize/README.zh-CN.md)。

其他项目传入本地 Git 仓库、完整提交号、引擎支持的检查配置和信号文件。信号文件是 JSON 数组，程序自动加入首轮 `startup`。`null` 表示无新信号的一个时隙，其余条目填写唯一 `id`、`kind` 和 `message`。信号正文只在对应时隙到达。引擎会提示同一编辑范围里的其他检查名。若要检验尚未告知的问题，使用中性编号，并核对首轮提示没有透露后续输入、答案或修复方向。使用自定义 `--repo` 时，可在信号上加 `revision`，填入同一历史的后继 Git 提交完整编号。提交只可修改获准编辑的实现。四组在这个时隙使用同一源码树，保留旧工作区，并沿用各组总预算。完整组走控制器接续并复验旧行为，去记忆组重建控制器。冻结检查的 `on` 要匹配该信号的 `kind`，使提示词组也能看到同一问题。[Linkding 换版样板](../examples/linkding_archive/README.zh-CN.md#用同一个模型做四组换版对照)

## 每组怎样运行

| 组别 | 模型何时工作 | 保留的信息 |
| --- | --- | --- |
| `full` | 生产引擎按信号执行，在本时隙内继续到等待或达上限 | 完整引擎状态，含已通过的回归、失败记录和已有反馈 |
| `once` | 在启动时收到一次强提示 | 获得当前相关检查、观测和可编辑源码，之后持续评估同一工作区 |
| `scheduled` | 每个时隙重复同一条强提示，含无新信号时隙 | 每次读当前源码、信号和相关检查的实际输出，无聊天历史。无信号时复查启动范围 |
| `no_memory` | 从完整组第一次通过核验的源码继续走相同引擎 | 共享首轮以前的实际调用及首轮修复。之后每次尝试后用当前源码重建引擎，丢弃回归、失败与反馈历史，保留实验层的预算、信号位置和待审上限 |

强提示组可以选择不修改。一旦返回编辑，仍须通过与引擎相同的文件范围、受保护检查路径及编辑数量检查，写入各自的隔离工作区；实验者的独立观测记录其实际后果。完整组与无记忆组额外执行产品自身的验收门禁。每次模型调用沿用同一只读、禁用工具的提案入口，核验由控制程序启动。

无记忆组使用首轮已验证源码的同一 Git 树。共享调用次数计入两组预算，真实执行一次。首轮未通过时会标记该组不具对照条件，整个实验返回非零状态。模型不可用、沙箱无法运行等情况也会以未完成状态退出。

## 对照单条退回原因

四组对照会为去记忆组重建控制器，结果反映多项状态变化的合并影响。Zod 配对实验保留相同的控制器状态和独立验收，只改变下一次模型调用是否读到已记录的退回原因。[配对实验](../examples/zod_json_schema/README.zh-CN.md#对照是否看到上次退回原因)

## 读取结果

`result.json` 记录起点提交和源码树、模型与 Codex 版本、实现文件校验值、配置、信号、首轮分叉树、各次调用后的每个独立检查的输出、时隙调用次数和汇总。结果目录中的工作区可供进一步复核。声明能报告“无法核实”的检查必须取得明确结果。若探针不可用或返回异常输出，评测中止，错误记录包含检查名，以及实际输出或工具无法运行的原因。该次运行不参与质量比较。先检查顶层及四组的 `status`，再比较 `metrics`。跨轮对照使用 `after_first_round_metrics`，从共同首轮通过后重新计数；每项检查须正常退出，并精确匹配配置规定的标准输出。

| 指标 | 计算方式 |
| --- | --- |
| `effective_improvements` | 当前源码版本起点失败且结束时通过的不同检查数；`improved_checks` 给出对应名称。每个任务应配置独立的行为检查 |
| `regression_transitions` | 在实际保留的源码上，逐次调用统计每个独立检查从通过变为失败的次数。引擎拦住并复位的尝试记在调用记录中 |
| `external_regression_transitions` | 计划内换版导致检查从通过变为失败的次数。`revision_epochs` 记录各版本内取得的修复 |
| `repeated_failed_attempts` | 相同可见源码和相同非空失败目标集合上，已有一次尝试未修复其中任何目标，后续仍未修复其中任何目标的调用数 |
| `calls` | 本组实际使用或首轮分叉共享的提案次数。预算单位为调用次数并设单次超时，未测量 token 或费用 |
| `human_corrections` | 需要评审者逐组确认。自动报告保留为 `null`，避免把缺少复核记作零次 |

独立评审者可按相同标准读各组的工作区与逐轮证据，记录需要人工纠正的独立事项，同一事项只记一次。在 `reviews.json` 中为 `full`、`once`、`scheduled`、`no_memory` 各提供一个列表。每个事项填写从 0 开始的 `slot` 和具体 `reason`，同一组内相同时隙与理由重复时须去重后再计分。复核过且无需纠正的组填 `[]`。执行下列命令生成带有人工判断和理由的汇总，原始报告保留。

```bash
python3 -m benchmarks.review "$BENCH_DIR/report/result.json" reviews.json
```

同一模型可能给出不同的编辑。比较稳定性时按同一设置重复整场实验，保留每次结果以及未完成原因。多个检查恰好衡量相同行为时，应在解读有效改进数时合并审视。评测脚本和协议测试本身不提供产品胜出的证据。

### 已运行的参考结果

[参考结果](reference-results.json)保存了一次实际运行的固定版本、检查实现摘要、事件序列、每组模型调用与各项得分。报表、BeaverLoop 自身和 Mistune 三项任务上，每项完整循环各修好两项、调用两次；定时强提示各修好两项、调用四次。去掉跨轮记忆的组也各修好两项，单次提示各修好一项。三项任务都观察到了空闲时减少调用。长期修复质量、实际人工介入次数和记忆带来的净收益还需更多任务验证。复跑时以 JSON 中记下的事件和实现摘要为准。

公开的三组参考结果保留实验时的实现校验值。首轮后的统计已从当时保存的逐次调用与检查结果重新计算。三个任务的完整组和去记忆组均在分叉后各调用一次、各新增一项有效修复。

### Linkding 换版对照

一次 GPT-6.2 Sol 实测中，四组首轮均修复了重叠归档请求。后继提交采纳该修复，同时重新引入批量重试刷新时间的问题。四组使用同一提交和两项冻结的业务检查。

| 组别 | 计入本组的提案 | 空闲时调用 | 换版后修复批量重试 | 结束时通过的检查 |
| --- | ---: | ---: | --- | ---: |
| `full` | 2 | 0 | 是 | 2/2 |
| `no_memory` | 2 | 0 | 是 | 2/2 |
| `once` | 1 | 0 | 否 | 1/2 |
| `scheduled` | 4 | 2 | 是 | 2/2 |

完整组与去记忆组共享首轮，整场实调八次。换版后的源码和完整组最终候选各通过 237 项上游测试，独立的批量重试检查发现了回归。本次去记忆组和完整组的结果相同，人工纠正次数待独立评审。[逐次证据](linkding-revision-results.json)保留了完成的实测，以及此前因验收条件不同而中止的探索。八份已保存提案可用锁定依赖离线重放。
