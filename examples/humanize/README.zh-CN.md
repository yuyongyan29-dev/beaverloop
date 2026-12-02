# 同一个格式化函数，连续修两次

[English](README.md) · 简体中文

humanize 的公共函数 `fractional` 曾把负带分数显示为 `-2 -1/2`，也曾把接近整数的数显示为 `2 1/1`。这两项先后由上游独立修复。评测从第一次修复的父提交开始，以启动、空闲、进位反馈、空闲的顺序回放。两项检查各自只适用于一个事件，后续反馈由外部日程提供。两项都只能改动同一个数字格式源码文件。[负带分数修复](https://github.com/python-humanize/humanize/pull/320) · [整数进位修复](https://github.com/python-humanize/humanize/pull/354)

首批三场试跑发现，首轮的关联检查名 `whole-rounding` 暗示了后续问题。下表使用修正后的三场复验。检查编号由配置统一生成，四组的开场目标都给出相同的两个中性编号。复验时核对了实际发给模型的首轮上下文，其中没有后续反馈正文、旧检查名和特征小数输入。首批试跑及其逐次记录也一并保留。[首批试跑索引](../../benchmarks/humanize/pilot/index.json)

选择项目和用例时要求它未参加先前三个任务，两个行为均有历史提交和上游用例，且修改同一个函数。运行前固定重复三次、每组最多四次调用、同一模型和每次 180 秒的时限。完整组与去记忆组共享第一轮修复和调用，从同一源码树开始第二轮。[固定设置与上游三个提交的实测输出](../../benchmarks/humanize/index.json)

| 策略 | 每次最终修好的问题 | 每次计入预算的调用 | 最终通过上游分数用例 |
| --- | ---: | ---: | ---: |
| 完整循环 | 2 | 2 | 25 / 25 |
| 去记忆 | 2 | 2 | 25 / 25 |
| 一次强提示 | 1 | 1 | 20 / 25 |
| 定时重复强提示 | 2 | 4 | 25 / 25 |

三次回放的组间结果相同。完整组和去记忆组分叉后各调用一次，都修好进位并保住负带分数。四组的所有最终源码都通过了基线的 219 个数字格式用例。另用上游第二次修复提交里的 25 个分数用例复核，初始源码失败 7 个，单次提示后仍失败 5 个。这两套用例有重叠，分别计数。实验测到了空闲时节省调用，跨轮记忆的额外质量收益仍待验证。三次回放使用同一模型与项目，没有人工评审打分，也没有引入项目外部的新提交。[第一次逐次记录](../../benchmarks/humanize/run-1.json) · [第二次](../../benchmarks/humanize/run-2.json) · [第三次](../../benchmarks/humanize/run-3.json)

## 重新运行四组对照

从 BeaverLoop 仓库根目录运行。环境要求见[四组评测说明](../../benchmarks/README.zh-CN.md)。本次在调用模型前，已用三个上游提交分别确认两项都失败、仅首项通过、两项都通过。检查在只读源码里调用真实公共函数，注入的版本字符串只补充构建时生成的元数据。

```bash
export PYTHONPATH="$PWD/src"
bench_dir="$(mktemp -d)"
git clone https://github.com/python-humanize/humanize.git "$bench_dir/upstream"
python3 examples/humanize/config.py > "$bench_dir/config.json"
for trial in 1 2 3; do
  python3 -m benchmarks.compare --model gpt-6.2-sol --budget 4 \
    --repo "$bench_dir/upstream" --revision 976484a655df046aa6849f440a4f0cd44fc4918c \
    --config "$bench_dir/config.json" --signals benchmarks/humanize-signals.json \
    --output "$bench_dir/run-$trial" || break
done
```

## 无模型复核已有结果

首批和复验中出现的三个不同候选源码都保存了补丁。结果索引按完整文件的 SHA-256 关联回放、组别和补丁。下面从 BeaverLoop 仓库根目录复核第一场完整组的产物。在新建临时工作树中安装 humanize，构建工具会生成真正的版本模块。需要 Python 3.11 及以上、Git，以及安装测试依赖的网络连接。

```bash
archive="$PWD/benchmarks/humanize"
scratch="$(mktemp -d)"
git clone https://github.com/python-humanize/humanize.git "$scratch/upstream"
git -C "$scratch/upstream" worktree add --detach "$scratch/candidate" 976484a655df046aa6849f440a4f0cd44fc4918c
git -C "$scratch/candidate" apply "$archive/6fbff98f3094.patch"
git -C "$scratch/upstream" show 08cf2c3026cfd7c553e397e1d91ea069eb2a4978:tests/test_number.py > "$scratch/test_later_number.py"
python3 -m venv "$scratch/venv"
"$scratch/venv/bin/python" -m pip install "$scratch/candidate" 'pytest>=9,<10'
"$scratch/venv/bin/python" -m pytest -q -c /dev/null "$scratch/candidate/tests/test_number.py"
"$scratch/venv/bin/python" -m pytest -q -c /dev/null "$scratch/test_later_number.py::test_fractional"
```
