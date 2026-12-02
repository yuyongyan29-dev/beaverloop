# Verify two rounds with upstream sqlparse tests

English · [简体中文](README.zh-CN.md)

This replay reproduces historical SQL parsing issues with sqlparse's committed pytest tests. Lowercase `as` caused incorrect function grouping. A separate problem split multi-line transaction statements incorrectly. [Grouping test](https://github.com/andialbrecht/sqlparse/commit/111b35cffcfe44b16fbdd27507f165bafd52a2a1) · [Transaction test](https://github.com/andialbrecht/sqlparse/commit/5ca50a2ee9b39e9efeea33e01f132d628144fb69)

On macOS, install this BeaverLoop source and its dependencies and authenticate Codex or Pi. In a temporary worktree, retain the upstream transaction tests, restore the pre-fix implementation, and add upstream's later grouping tests.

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

Read `pytest_baseline` for case counts, failures, and results that could not be confirmed. Read `rounds` for actual changes and rechecks. Round two's `verified_checks` should include the first grouping check. In an independent Python environment with pytest, run `python -m pytest tests` in the reported `worktree` to verify the full upstream suite separately.

The baseline passed 477 ordinary cases and failed 3. After both rounds, all 480 passed. The same two expected failures and one unexpected pass remained. The repairs left upstream tests intact. New model outputs and call counts can vary.

## Verify with the upstream patches

This comparison needs no model account. Prepare a new `replay` worktree as above and stop after committing the baseline. From `$pilot` with pytest installed, the first test run shows the three expected failures.

```sh
(cd replay && python -m pytest -q tests)
git -C source diff "$grouping^" "$grouping" -- sqlparse/engine/grouping.py |
  git -C replay apply -
(cd replay && python -m pytest -q tests/test_grouping.py)
git -C source diff "$txn^" "$txn" -- sqlparse/engine/statement_splitter.py |
  git -C replay apply -
(cd replay && python -m pytest -q tests)
```

The grouping check passes first. The final line reruns it alongside the transaction checks in the full suite. Both patches affect implementation files in the temporary worktree.
