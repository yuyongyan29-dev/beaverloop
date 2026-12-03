# 在 Zod 上连续修复两轮 JSON Schema 导出

[English](README.md) · 简体中文

这一试跑从 Zod 的固定提交开始。第一轮修复空元组在四种目标格式中的导出，包括允许剩余项的元组和覆盖回调读到的路径。第一轮通过后，从候选源码重新调用公开接口，发现字符串匹配仍会输出内部格式名。第二轮修复这个问题，保留 URL、邮箱等格式，并复查空元组。两轮均由 Codex 调用 GPT‑6.2 Sol 生成，各调用一次，只改同一份 TypeScript 实现文件。 [试跑基线](https://github.com/colinhacks/zod/tree/19c40d2072288b4cafec851e9d056a72a88e5973)

| 阶段 | 空元组 | 字符串匹配 | Zod 原测试通过数 |
| --- | --- | --- | --- |
| 原版 | 失败 | 失败 | 166 / 170 |
| 第一轮 | 通过 | 失败 | 169 / 170 |
| 第二轮 | 通过 | 通过 | 170 / 170 |

最后一列使用 Zod 在固定参考版本中的原始测试文件，Vitest 独立执行。同一份测试对照了原版、两轮候选和参考版本，参考版本也通过全部 170 项。 [上游测试文件](https://github.com/colinhacks/zod/blob/fef16cba0cf6668eb25ecc32fdfe2ce0a46f6f80/packages/zod/src/v4/classic/tests/to-json-schema.test.ts)

## 准备独立源码副本

从 BeaverLoop 仓库根目录运行，需要 Git、Python 3.11 及 Node.js 24.16.0。取源码时需要联网。试跑材料只包含固定提交的 Zod 源码和许可证，辅以一份用于加载 TypeScript 的模块声明。源码在临时 Git 仓库中，BeaverLoop 会从这里创建独立工作树。 [Node.js TypeScript 支持](https://nodejs.org/download/release/v24.16.0/docs/api/typescript.html)

```bash
example="$PWD/examples/zod_json_schema"
trial="$(mktemp -d)"
revision=19c40d2072288b4cafec851e9d056a72a88e5973
mkdir "$trial/source" "$trial/project"
git -C "$trial/source" init --quiet
git -C "$trial/source" fetch --quiet --depth 1 https://github.com/colinhacks/zod.git "$revision"
git -C "$trial/source" archive FETCH_HEAD packages/zod/src LICENSE | tar -x -C "$trial/project"
printf '%s\n' '{"type":"module","private":true}' > "$trial/project/package.json"
git -C "$trial/project" init --quiet
git -C "$trial/project" add .
git -C "$trial/project" -c user.name=Trial -c user.email=trial@example.invalid \
  -c commit.gpgsign=false commit --quiet -m 'Isolated Zod source'

probe() {
  (cd "$1" && node --experimental-transform-types --disable-warning=ExperimentalWarning \
    --input-type=module - "$2" < "$example/probe.mjs")
}
```

## 重放两轮结果

从仓库根目录执行。控制器用已保存的补丁重放，无需模型账户。脚本另外提交一份只修字符串匹配的反例，确认它会被首轮的空元组检查拦住，并验证原工作树仍保留首轮修复。通过的两轮会导出为本地提交，导出后再次调用 Zod 公开接口。脚本结束时移除本次临时副本。

```bash
uv run --no-project --with . python examples/zod_json_schema/replay.py "$trial/source"
```

输出应包含 `Pattern-only proposal | tuple: FAIL`、`After rejection | tuple: OK`，以及 `Export` 的两条 `OK`。如果本机缺少 Node 或隔离环境无法运行检查，脚本会报出当前阶段，退出时不给通过结论。

## 从原版重新试跑

在 macOS 上使用已登录的 Codex CLI 和 uv。以下步骤从准备好的临时项目提案，改动留在本机独立工作树。第二轮信号取自第一轮候选的实际输出。

```bash
loop() { uv run --no-project --with . beaverloop "$@"; }
state="$trial/state"
python3 "$example/config.py" > "$trial/config.json"
loop --state "$state" init "$trial/project" --config "$trial/config.json" --host codex
loop --state "$state" run
loop --state "$state" status --summary
probe "$state/worktree" tuple
```

第一轮通过后，在同一个试跑中继续。遇到 `UNCONFIRMED` 时先修复运行条件。只有读到字符串匹配的实际失败才投递信号。

```bash
rc=0
observed="$(probe "$state/worktree" pattern)" || rc=$?
if [ "$rc" -eq 1 ]; then
  loop --state "$state" accept 1 &&
  loop --state "$state" signal observed-pattern schema.pattern "$observed" &&
  loop --state "$state" run &&
  loop --state "$state" status --summary &&
  probe "$state/worktree" tuple &&
  probe "$state/worktree" pattern
fi
```

[Zod 源码许可证](LICENSE-zod)

## 对照是否看到上次退回原因

复用同一份固定 Zod 源码、Node.js 以及已登录的 Codex CLI。明确指定账户可用的同一个模型。两组先重放空元组修复，再重放被独立验收退回的字符串模式补丁。这两步使用已有改动。然后每组各实际调用模型一次。两组都保留原审阅、失败次数、修改范围和元组验收。程序把两份提案输入中的 `previous_failure` 换成 `null` 后逐项核对，确认其余输入相同。只有实验组实际收到原退回原因。

```sh
python3 -m examples.zod_json_schema.failure_feedback "$trial/source" \
  --model "$BENCH_MODEL" --output "$trial/feedback-first"
python3 -m examples.zod_json_schema.failure_feedback "$trial/source" \
  --model "$BENCH_MODEL" --output "$trial/feedback-second" --reverse
```

安装此版本后，从 BeaverLoop 根目录执行。第二条命令交换两组的执行顺序。两份结果目录都放在源码仓库之外。查看状态为 `complete` 的结果，再对照 `accepted` 和 `pattern_fixed`。程序通过真实 Zod 接口重新核对每组保留下来的元组和字符串模式。原始提案随各次实验保留。这项试验衡量显示一次退回原因对下一次提案的影响。

GPT-6.2 Sol 的两对记录中，两组各先跑一次。四份提案均一次通过元组与字符串模式验收，四份候选也各自通过同一上游文件的 170 项测试。这两对未测出显示上次退回原因的额外收益。人工纠正尚未独立评估。[对照记录](../../benchmarks/zod-failure-feedback-results.json)
