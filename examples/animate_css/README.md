# Play Animate.css animations with a keyboard

English · [简体中文](README.zh-CN.md)

This case uses the Animate.css demo page. The original can play `bounce` with a mouse, but Tab cannot reach it. The check also preserves all 97 animation names and their order and separate copy controls. The browser starts at the page entry point, uses Tab, plays the same animation with Enter, Space, and the pointer, then reads its actual duration. [Pinned source](https://github.com/animate-css/animate.css/tree/3f8ab233dbbd9d2fe577528d2296382954be3d1a)

Run from the BeaverLoop repository root on macOS with Git, Node.js, and an authenticated coding assistant. The commands select OMP. You can use `codex` or `pi` in place of `omp`.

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

When a round is ready for review, `beaverloop --state "$LAB/trial" preview 1` generates the offline before-and-after HTML. To verify live playback, copy both source versions and build each with the project's own commands. Build and browser dependencies stay in the temporary directory.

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

The baseline fails the keyboard path. A passing candidate works at widths of 390 and 1280 pixels with visible keyboard focus. All three actions animate for 1000 ms in standard motion and 1 ms with reduced motion enabled. To use `keyboard-motion` on another page, name an observable entry action, a target, and the expected result for that page.
