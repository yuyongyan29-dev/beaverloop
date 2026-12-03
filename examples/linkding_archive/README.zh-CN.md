# 重跑 Linkding 归档、恢复与旧库升级

[English](README.md) · 简体中文

Linkding 的归档与恢复接口会在重复请求时刷新同一条书签的修改时间。按修改时间增量同步的调用方因此会再次拿到这条书签。试点先由 BeaverLoop 用 Sol 在独立工作树修复单条归档和恢复。收到重复取消归档的反馈后，它在当前候选上复查通过，未增加模型调用。 [Linkding 固定版本](https://github.com/sissbruecker/linkding/tree/27b7303baf41bb28babc610ac8eaa486e1ddfab5)

下一阶段以上一轮成果为起点，增加网页批量操作作为失败检查。Sol 把四处写入逻辑收成两处，单条归档和恢复共用一个方法，批量归档和恢复共用另一个。批量混合选择中，只给实际改变状态的书签更新时间，整批仍只执行一条书签更新语句，也不会更新其他用户的书签。单条入口继续使用原来的保存方式。

第三轮在接口读到书签后暂停请求，等网页批量操作完成，再通过接口保存新标题，然后让原请求继续。只修过顺序重试的版本仍会覆盖新标题和修改时间，增量查询也会再返回同一书签。第三轮让两个入口共用一处数据库条件更新。归档和恢复都保留后来保存的标题和时间，增量查询不会再返回这条记录。

四个阶段都从迁移 0045 的 SQLite 旧库升级，用真实 Django 请求处理程序验收。每个阶段还会恢复旧库备份，重新升级并复跑相同检查，核对标识、归属、标签、网址、状态、时间和新字段。

## 在本机重跑

从 BeaverLoop 仓库根目录运行。需要 Git、uv 和 Python 3.13。第一次准备 Linkding 依赖需要联网，验收只使用临时 SQLite 和本地 Django 测试客户端。重跑无需模型账户或真实项目数据。

```bash
(
set -eu
example="$PWD/examples/linkding_archive"
trial="$(mktemp -d)"
revision=27b7303baf41bb28babc610ac8eaa486e1ddfab5
git clone --no-checkout https://github.com/sissbruecker/linkding.git "$trial/source"
for phase in baseline single batch overlap; do
  git -C "$trial/source" worktree add --detach "$trial/$phase" "$revision"
done
git -C "$trial/single" apply "$example/reviewed.patch"
for phase in batch overlap; do
  git -C "$trial/$phase" apply "$example/reviewed.patch"
  git -C "$trial/$phase" apply --unidiff-zero "$example/next-round.patch"
done
git -C "$trial/overlap" apply "$example/overlap-round.patch"
(cd "$trial/baseline" && uv sync --locked --python 3.13)
runner="$trial/baseline/.venv/bin/python"
for phase in baseline single batch overlap; do
  "$runner" -I -B "$example/check.py" "$trial/$phase" "$phase"
done
)
```

| 阶段 | 单条重试 | 批量重试 | 保留并发修改 |
| --- | --- | --- | --- |
| `baseline` | 失败 | 失败 | 未运行 |
| `single` | 通过 | 失败 | 未运行 |
| `batch` | 通过 | 通过 | 归档和恢复均失败 |
| `overlap` | 通过 | 通过 | 归档和恢复均通过 |

每个阶段的 `bookmarks` 为 2，`restored_backup_replayed` 为 `true`。两条重叠请求路径分别核对最终状态、标题、编辑时间以及增量查询是否重复取得书签。补丁仅用于独立复跑。[Linkding 许可证](LICENSE-linkding.txt)

## 用同一个模型做四组换版对照

从已通过顺序和批量重试的版本开始。启动时，接口与网页重叠会覆盖修改时间和标题。第二个有信号的时隙给四组同一个本地后继提交。该版本采用已知的重叠请求修复，同时重新引入批量重试刷新时间的问题。两个检查分别通过真实请求和临时 SQLite 核对写入结果，不依赖实现函数的命名。报告保留各时隙的提案次数、验收回执和新提交起点。

以下命令从 BeaverLoop 根目录运行。在 macOS 使用核验沙箱能找到的 `python3`，需要 Python 3.13 或更新版本。依赖按本机核验解释器安装。准备阶段需要联网获取公开依赖。试跑不会访问生产库或打开上游合并请求。

```bash
export PYTHONPATH="$PWD/src"
trial="$(mktemp -d)"
runtime="$(command -v python3)"
git clone https://github.com/sissbruecker/linkding.git "$trial/linkding"
git -C "$trial/linkding" checkout --detach 27b7303baf41bb28babc610ac8eaa486e1ddfab5
(cd "$trial/linkding" && uv export --locked --no-dev --no-emit-project \
  --no-emit-package uwsgi --no-emit-package supervisor \
  --output-file "$trial/linkding-requirements.txt")
uv pip install --python "$runtime" --target "$trial/vendor" --require-hashes \
  -r "$trial/linkding-requirements.txt"
uv pip install --python "$runtime" --target "$trial/vendor" --no-deps 'tzdata==2025.3'
"$runtime" -c 'from shutil import make_archive; import sys; make_archive(sys.argv[1], "zip", root_dir=sys.argv[2])' \
  "$trial/deps" "$trial/vendor"
initial="$("$runtime" examples/linkding_archive/prepare_benchmark.py "$trial/linkding" \
  "$trial/deps.zip" "$trial/prepared")"
model='自己账户可用的明确模型名'
"$runtime" -m benchmarks.compare --repo "$trial/prepared/source" --revision "$initial" \
  --config "$trial/prepared/config.json" --signals "$trial/prepared/signals.json" \
  --model "$model" --budget 4 --output "$trial/result"
```

程序将依赖、检查和两份源码固定在外部试跑目录。各组共享相同的首次提交和换版提交。查看 `result.json` 的每组 `status` 和 `revision_epochs`，以及 `timeline` 中无新信号时的请求次数。设置与评分规则见[四组对照说明](../../benchmarks/README.zh-CN.md)。
