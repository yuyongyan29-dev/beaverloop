处理 BeaverLoop 仓库的合并请求时，从当前干净的主分支运行 `python3 -I maintenance/gate.py <PR编号> --head <完整提交号>`。自动合并使用同一命令加 `--merge`，提交变动后重新检查。日常巡检、清理和经验更新见 [维护说明](maintenance/README.md)。

## Code Review Rules

Before submitting a change, run the applicable checks in [CONTRIBUTING.md](CONTRIBUTING.md). Give a fresh reviewer the user's goal, the exact diff and the observed results. Recheck subsequent edits against the original findings and affected behavior.

- Trace each reported success to a completed check for the version being reviewed. Identify the user-visible claim when missing, skipped or earlier evidence is presented as current.
- Check that a repair preserves earlier verified behavior and stays within the trial's authorized edit scope.
- Follow changed public instructions from the documented starting point, including first installation and the applicable language or platform. Report a location, trigger and consequence for each finding, or state that no actionable issue was found.
