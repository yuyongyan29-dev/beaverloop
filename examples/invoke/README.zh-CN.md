# 用 Invoke 的真实加载器验证模块解耦

[English](README.md) · 简体中文

Invoke 2.2.0 的加载器从包入口导入 `Config`。包入口又导入加载器和命令行程序，这三个模块形成一个显式导入环。示例检查实际创建加载器，核对配置类型及默认集合名 `tasks`。这些预期来自[上游原测试](https://github.com/pyinvoke/invoke/blob/07b836f2663bb073a7bcef3d6c454e1dc6b867ae/tests/loader.py#L34-L38)。

在装有 Git、uv 和 Codex 的 macOS 终端，从此分支的 BeaverLoop 仓库根目录运行。命令会为候选工具、上游源码和试跑分别创建独立目录。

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

从两个不同入口启动的新解释器中，包入口和加载器使用的 `Config` 均应与 `invoke.config.Config` 是同一对象。原配置检查应从 `Loader.__init__` 的实际调用位置进入 `Config` 的构造函数。改后加载器和包入口解除相互依赖，命令行程序与包入口仍有一个环。Python 仍会按语言规则初始化父包。

上游测试另在断网的 Debian 临时实例中复跑，使用原项目提交内的测试、配置和测试收集插件。基线和候选的加载器与配置套件各通过 129 项。完整套件依照上游入口分配伪终端、关闭输出捕获，并提供测试使用的 zsh。原版和候选各通过 968 项、跳过相同的 11 项，逐项对照没有结果变化。[上游运行说明](https://github.com/pyinvoke/invoke/blob/07b836f2663bb073a7bcef3d6c454e1dc6b867ae/tasks.py#L15-L51)

另在本地工作树演练了后续提交。采纳拆环的提交还修改了加载器中的其他文字和项目说明，下一代试跑重新验证并保留原检查。随后人为将该导入恢复为历史写法，BeaverLoop 识别了回归，又用一次新的模型调用修复了它，保留了期间新增的内容。两轮共用两次模型调用。上游仓库保持原样。
