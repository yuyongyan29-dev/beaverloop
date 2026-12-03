# 用键盘播放 Animate.css 的动画

[English](README.md) · 简体中文

这个用例取自 Animate.css 官网的演示页。原页面可以用鼠标播放 `bounce`，用 Tab 却无法选中它。验收同时要求保留原来的 97 个动画名称、顺序和独立复制按钮。浏览器会从页面入口按 Tab，用回车、空格和鼠标分别播放同一项动画，再读取实际播放时长。[固定源版本](https://github.com/animate-css/animate.css/tree/3f8ab233dbbd9d2fe577528d2296382954be3d1a)

在 BeaverLoop 仓库根目录运行下面的命令。试跑需要 macOS、Git、Node.js 和已登录的编程助手。下面选择 OMP，也可以把 `omp` 换成 `codex` 或 `pi`。

```sh
RECIPE="$PWD/examples/animate_css"
LAB=$(mktemp -d)
REV=3f8ab233dbbd9d2fe577528d2296382954be3d1a
git init --bare "$LAB/source.git"
git -C "$LAB/source.git" fetch --depth 1 https://github.com/animate-css/animate.css.git "$REV"
git -C "$LAB/source.git" worktree add --detach "$LAB/original" FETCH_HEAD
python3 "$RECIPE/config.py" > "$LAB/config.json"
beaverloop --state "$LAB/trial" init "$LAB/original" --revision "$REV" --config "$LAB/config.json" --host omp
beaverloop --state "$LAB/trial" run
beaverloop --state "$LAB/trial" status --summary
```

出现待审轮次后，`beaverloop --state "$LAB/trial" preview 1 --language zh-CN` 会给出改前、改后的离线 HTML。要验证动态播放，复制两份源码，用项目原有构建程序生成真正的页面。下面只在临时目录安装构建和浏览器依赖。

```sh
npm install --ignore-scripts --no-audit --no-fund --prefix "$LAB/build" markdown-it@12.3.2
uv venv --python 3.11 "$LAB/browser"
uv pip install --python "$LAB/browser/bin/python" playwright
"$LAB/browser/bin/python" -m playwright install chromium
for side in before after; do
  src="$LAB/original"
  if [ "$side" = after ]; then src="$LAB/trial/worktree"; fi
  python3 -c 'import shutil,sys; shutil.copytree(sys.argv[1],sys.argv[2],ignore=shutil.ignore_patterns(".git"))' "$src" "$LAB/$side"
  (cd "$LAB/$side" && NODE_PATH="$LAB/build/node_modules" node docsSource/index.js)
done
"$LAB/browser/bin/python" "$RECIPE/browser.py" "$LAB/before"
"$LAB/browser/bin/python" "$RECIPE/browser.py" "$LAB/after"
```

原版的键盘路径会返回失败。候选版本需要在 390 和 1280 像素宽度下都通过，键盘有可见焦点，三种操作在普通模式均播放 1000 毫秒，开启“减少动态效果”后均播放 1 毫秒。其他带动效的页面可引用 `keyboard-motion`，并使用自己页面上可观察的入口、目标和结果。
