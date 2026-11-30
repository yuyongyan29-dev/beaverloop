处理 BeaverLoop 仓库的合并请求时，从当前干净的主分支运行 `python3 -I maintenance/gate.py <PR编号> --head <完整提交号>`。自动合并使用同一命令加 `--merge`，提交变动后重新检查。日常巡检、清理和经验更新见 [维护说明](maintenance/README.md)。
