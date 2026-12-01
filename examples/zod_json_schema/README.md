# 在 Zod 上连续修复两轮 JSON Schema 导出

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

重放使用已验证的补丁，在单独的临时副本上执行，无需模型账户。正常的失败会显示 `FAIL` 并返回 1，运行环境错误会显示 `UNCONFIRMED` 并返回 77。

```bash
cp -R "$trial/project/packages" "$trial/source/packages"
cp "$trial/project/package.json" "$trial/source/package.json"
probe "$trial/source" tuple        # FAIL
probe "$trial/source" pattern      # FAIL
git -C "$trial/source" apply "$example/round-1.patch"
probe "$trial/source" tuple        # OK
probe "$trial/source" pattern      # FAIL
git -C "$trial/source" apply "$example/round-2.patch"
probe "$trial/source" tuple        # OK
probe "$trial/source" pattern      # OK
```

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
