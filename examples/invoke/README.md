# Verify import decoupling with the real Invoke loader

English · [简体中文](README.zh-CN.md)

The Invoke 2.2.0 loader imports `Config` from the package entry point, which also imports the loader and command-line program. The three modules form an explicit import cycle. The example creates the real loader and checks its configuration type and default `tasks` collection. The expectations come from the [upstream tests](https://github.com/pyinvoke/invoke/blob/07b836f2663bb073a7bcef3d6c454e1dc6b867ae/tests/loader.py#L34-L38).

Run from this BeaverLoop checkout on macOS with Git, uv, and Codex. The command creates separate directories for the candidate tool, upstream source, and trial.

```sh
config="$PWD/examples/invoke/structure.json"
case_dir="$(mktemp -d)"
uv venv --python 3.11 "$case_dir/tool"
uv pip install --python "$case_dir/tool/bin/python" .
runner="$case_dir/tool/bin/beaverloop"
git clone --branch 2.2.0 https://github.com/pyinvoke/invoke.git "$case_dir/invoke"
git -C "$case_dir/invoke" checkout --detach 07b836f2663bb073a7bcef3d6c454e1dc6b867ae
"$runner" --state "$case_dir/trial" init "$case_dir/invoke" --focus structure --config "$config"
"$runner" --state "$case_dir/trial" run
"$runner" --state "$case_dir/trial" status --summary
git -C "$case_dir/trial/worktree" diff -- invoke/loader.py
```

In fresh interpreters started from two entry points, the package-level and loader uses of `Config` should be the same object as `invoke.config.Config`. The original config check must reach the constructor from the real call in `Loader.__init__`. After the change, the loader leaves the package cycle. The command-line program and package still form a cycle, and Python still initializes the parent package according to its import rules.

The upstream checks also ran in an offline temporary Debian instance using tests, configuration, and discovery plugins from the pinned project. The baseline and candidate passed 129 loader and configuration cases each. For the full suite, both used the upstream pseudo-terminal setup with output capture disabled and the zsh binary required by the tests. Both passed 968 cases and skipped the same 11, with matching results case by case. [Upstream test command](https://github.com/pyinvoke/invoke/blob/07b836f2663bb073a7bcef3d6c454e1dc6b867ae/tasks.py#L15-L51)

A later revision was exercised in a local worktree. The commit that adopted the direct import also changed other loader wording and documentation. The next trial rechecked and retained the existing contract. When the old import was reintroduced, BeaverLoop detected and repaired it in one further model call and preserved the intervening work. Both rounds used two calls total. The upstream repository was unchanged.
