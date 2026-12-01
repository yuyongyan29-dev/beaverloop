# 重跑 Linkding 归档、恢复与旧库升级

Linkding 的归档与恢复接口会在重复请求时刷新同一条书签的修改时间。按修改时间增量同步的调用方因此会再次拿到这条书签。试点先由 BeaverLoop 用 Sol 在独立工作树修复单条归档和恢复。收到重复取消归档的反馈后，它在当前候选上复查通过，未增加模型调用。 [Linkding 固定版本](https://github.com/sissbruecker/linkding/tree/27b7303baf41bb28babc610ac8eaa486e1ddfab5)

下一阶段以上一轮成果为起点，增加网页批量操作作为失败检查。Sol 把四处写入逻辑收成两处，单条归档和恢复共用一个方法，批量归档和恢复共用另一个。批量混合选择中，只给实际改变状态的书签更新时间，整批仍只执行一条书签更新语句，也不会更新其他用户的书签。单条入口继续使用原来的保存方式。

这份脚本比较三个阶段。每个阶段都把两条有标签的书签写入迁移 0045 的 SQLite 旧库，备份后升级到固定版本的最新表结构，核对标识、归属、标签、网址、归档状态和时间，并检查新字段已补齐。随后用实际接口和网页操作的请求入口验证归档、恢复与增量查询。每个阶段都会恢复旧库备份，再执行一次升级和相同检查。

## 在本机重跑

需要 Git、uv 和 Python 3.13。从 BeaverLoop 仓库根目录运行。第一次准备 Linkding 依赖需要联网，验收只使用临时 SQLite 和本地 Django 测试客户端。重跑无需模型账户或真实项目数据。

```bash
example="$PWD/examples/linkding_archive"
trial="$(mktemp -d)"
revision=27b7303baf41bb28babc610ac8eaa486e1ddfab5
git clone --no-checkout https://github.com/sissbruecker/linkding.git "$trial/source"
for phase in baseline single batch; do
  git -C "$trial/source" worktree add --detach "$trial/$phase" "$revision"
done
git -C "$trial/single" apply "$example/reviewed.patch"
git -C "$trial/batch" apply "$example/reviewed.patch"
git -C "$trial/batch" apply --unidiff-zero "$example/next-round.patch"
(cd "$trial/baseline" && uv sync --locked --python 3.13)
runner="$trial/baseline/.venv/bin/python"
"$runner" -I "$example/check.py" "$trial/baseline" baseline &&
"$runner" -I "$example/check.py" "$trial/single" single &&
"$runner" -I "$example/check.py" "$trial/batch" batch
```

三个阶段的 `bookmarks` 均为 2，`restored_backup_replayed` 均为 `true`。改前两项重试检查均为 `false`，首轮仅 `retry_preserves_timestamp` 为 `true`，加上第二阶段的补丁后两项均为 `true`。补丁只在本地验证。 [Linkding 许可证](LICENSE-linkding.txt)
