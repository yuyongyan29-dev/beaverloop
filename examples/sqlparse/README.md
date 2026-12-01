# 用 sqlparse 的原项目测试连续验收两次修复

这是一次普通 SQL 解析问题的历史重放。验收来自 sqlparse 自己提交的 pytest 测试。第一处是小写 `as` 导致函数分组出错，第二处是事务语句跨行时切分出错。[分组用例](https://github.com/andialbrecht/sqlparse/commit/111b35cffcfe44b16fbdd27507f165bafd52a2a1) · [事务用例](https://github.com/andialbrecht/sqlparse/commit/5ca50a2ee9b39e9efeea33e01f132d628144fb69)

在 macOS 安装这一版 BeaverLoop 源码及依赖，并登录 Codex 或 Pi。在新的临时目录里创建独立工作树，保留事务的上游测试、取回修复前的实现，再加入上游后来提交的分组测试。

```sh
pilot=$(mktemp -d)
cd "$pilot"
git clone https://github.com/andialbrecht/sqlparse.git source
txn=5ca50a2ee9b39e9efeea33e01f132d628144fb69
grouping=111b35cffcfe44b16fbdd27507f165bafd52a2a1
git -C source worktree add --detach "$pilot/replay" "$txn"
git -C replay restore --source "$txn^" -- sqlparse/engine/statement_splitter.py
git -C source diff "$grouping^" "$grouping" -- tests/test_grouping.py > "$pilot/grouping.patch"
git -C replay apply "$pilot/grouping.patch"
git -C replay -c user.name=BeaverLoop -c user.email=trial@invalid commit -am "Replay upstream grouping and transaction cases"
beaverloop --state "$pilot/trial" init "$pilot/replay"
beaverloop --state "$pilot/trial" run
beaverloop --state "$pilot/trial" status
```

在 `pytest_baseline` 里查看每个文件收集了多少用例、哪些失败、哪些无法确认。在 `rounds` 里查看真实改动和复跑结果。第二轮的 `verified_checks` 应当包含第一轮的分组检查。要独立核对候选，可把状态列出的 `worktree` 的内容复制到另一个临时目录，排除 `.git`，再运行 `python -m pytest tests`。pytest 生成的文件应留在复验副本里，试跑的工作树才能继续审阅和接续。

本次重放的基线有 3 项失败、477 项通过。两轮修复后，480 项通过，原有 2 项预期失败和 1 项意外通过保持原状。原项目的测试文件没有随修复改变。模型每次给出的修改和调用次数可能不同。

## 用上游补丁复验

这个对照无需模型账户。按上面的步骤准备一份新的 `replay`，执行到提交基线为止。使用安装了 pytest 的 Python 环境，从 `$pilot` 运行。第一次测试会显示预期的 3 项失败。

```sh
(cd replay && python -m pytest -q tests)
git -C source diff "$grouping^" "$grouping" -- sqlparse/engine/grouping.py |
  git -C replay apply -
(cd replay && python -m pytest -q tests/test_grouping.py)
git -C source diff "$txn^" "$txn" -- sqlparse/engine/statement_splitter.py |
  git -C replay apply -
(cd replay && python -m pytest -q tests)
```

分组检查先通过，最后一行再把它与事务语句检查放在整套测试里复跑。两份补丁只改临时工作树的实现文件。
