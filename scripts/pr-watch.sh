#!/usr/bin/env bash
# BeaverLoop / GitHub Actions 流水线确定性监听脚本（替代 Agent 循环 gh run view + sleep）
set -euo pipefail

usage() {
  cat <<'EOF'
pr-watch.sh — 封装 gh run watch --exit-status，失败时自动拉取失败 step 精简日志摘要

用法：
  scripts/pr-watch.sh [run-id] [options]

选项：
  --pr <number>          按 PR 编号自动定位最新一次 workflow run
  --branch <name>        按分支名自动定位最新一次 workflow run（缺省时取当前 Git 分支）
  --repo <owner/repo>    指定 GitHub 仓库（默认使用当前目录仓库）
  --interval <sec>       gh run watch 轮询间隔秒数（默认 10）
  --max-log-lines <N>    失败日志摘要最大输出行数（默认 80）
  --dry-run              仅打印将执行的命令，不实际监听
  -h, --help             显示帮助

退出码：
  0  流水线运行成功（或 --dry-run / --help）
  非0 流水线失败（自动输出失败 job/step 与精简日志摘要）或参数/前置错误
EOF
}

RUN_ID=""
PR_NUM=""
BRANCH=""
REPO=""
INTERVAL=10
MAX_LOG_LINES=80
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --pr)
      [[ $# -ge 2 ]] || { echo "pr-watch 错误：--pr 需要参数" >&2; exit 2; }
      PR_NUM="$2"
      shift 2
      ;;
    --branch)
      [[ $# -ge 2 ]] || { echo "pr-watch 错误：--branch 需要参数" >&2; exit 2; }
      BRANCH="$2"
      shift 2
      ;;
    --repo)
      [[ $# -ge 2 ]] || { echo "pr-watch 错误：--repo 需要参数" >&2; exit 2; }
      REPO="$2"
      shift 2
      ;;
    --interval)
      [[ $# -ge 2 ]] || { echo "pr-watch 错误：--interval 需要参数" >&2; exit 2; }
      INTERVAL="$2"
      shift 2
      ;;
    --max-log-lines)
      [[ $# -ge 2 ]] || { echo "pr-watch 错误：--max-log-lines 需要参数" >&2; exit 2; }
      MAX_LOG_LINES="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -*)
      echo "pr-watch 错误：未知参数 $1（运行 --help 查看用法）" >&2
      exit 2
      ;;
    *)
      if [[ -z "$RUN_ID" ]]; then
        RUN_ID="$1"
        shift
      else
        echo "pr-watch 错误：多余位置参数 $1" >&2
        exit 2
      fi
      ;;
  esac
done

if ! [[ "$INTERVAL" =~ ^[1-9][0-9]*$ ]]; then
  echo "pr-watch 错误：--interval 必须为正整数，收到：$INTERVAL" >&2
  exit 2
fi
if ! [[ "$MAX_LOG_LINES" =~ ^[1-9][0-9]*$ ]]; then
  echo "pr-watch 错误：--max-log-lines 必须为正整数，收到：$MAX_LOG_LINES" >&2
  exit 2
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "pr-watch 错误：未找到 gh CLI，请先安装 GitHub CLI" >&2
  exit 127
fi

GH_REPO_ARGS=()
if [[ -n "$REPO" ]]; then
  GH_REPO_ARGS=(-R "$REPO")
fi

resolve_run_id() {
  if [[ -n "$RUN_ID" ]]; then
    printf '%s' "$RUN_ID"
    return 0
  fi

  if [[ -n "$PR_NUM" ]]; then
    local head_sha
    head_sha="$(gh pr view "$PR_NUM" "${GH_REPO_ARGS[@]}" --json headRefOid --jq '.headRefOid')"
    [[ -n "$head_sha" ]] || { echo "pr-watch 错误：无法读取 PR #$PR_NUM 的 headRefOid" >&2; exit 1; }
    gh run list "${GH_REPO_ARGS[@]}" --commit "$head_sha" --limit 1 --json databaseId --jq '.[0].databaseId // empty'
    return 0
  fi

  local target_branch="$BRANCH"
  if [[ -z "$target_branch" ]]; then
    target_branch="$(git branch --show-current 2>/dev/null || true)"
  fi
  [[ -n "$target_branch" ]] || { echo "pr-watch 错误：请提供 run-id、--pr 或 --branch" >&2; exit 2; }
  gh run list "${GH_REPO_ARGS[@]}" --branch "$target_branch" --limit 1 --json databaseId --jq '.[0].databaseId // empty'
}

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[DRY-RUN] pr-watch 计划："
  if [[ -n "$RUN_ID" ]]; then
    echo "  1. gh run watch $RUN_ID ${GH_REPO_ARGS[*]:-} --exit-status --interval $INTERVAL --compact"
  elif [[ -n "$PR_NUM" ]]; then
    echo "  1. 解析 PR #$PR_NUM 最新 head commit 的 workflow run ID"
    echo "  2. gh run watch <run-id> ${GH_REPO_ARGS[*]:-} --exit-status --interval $INTERVAL --compact"
  else
    local_branch="${BRANCH:-$(git branch --show-current 2>/dev/null || echo '<current-branch>')}"
    echo "  1. 解析分支 $local_branch 最新 workflow run ID"
    echo "  2. gh run watch <run-id> ${GH_REPO_ARGS[*]:-} --exit-status --interval $INTERVAL --compact"
  fi
  echo "  3. 若非 0 退出，自动拉取失败 job/step 摘要及末尾 ${MAX_LOG_LINES} 行错误日志"
  exit 0
fi

TARGET_RUN_ID="$(resolve_run_id)"
if [[ -z "$TARGET_RUN_ID" ]]; then
  echo "pr-watch 错误：未找到匹配的 GitHub Actions workflow run" >&2
  exit 1
fi

echo "[pr-watch] 开始监听 workflow run #${TARGET_RUN_ID} (interval=${INTERVAL}s)..."
set +e
gh run watch "$TARGET_RUN_ID" "${GH_REPO_ARGS[@]}" --exit-status --interval "$INTERVAL" --compact
WATCH_RC=$?
set -e

if [[ "$WATCH_RC" -eq 0 ]]; then
  echo "[pr-watch] workflow run #${TARGET_RUN_ID} 全部通过。"
  exit 0
fi

echo "" >&2
echo "==================== [pr-watch] 失败摘要 (run #${TARGET_RUN_ID}) ====================" >&2
gh run view "$TARGET_RUN_ID" "${GH_REPO_ARGS[@]}" --json url,conclusion,jobs \
  --jq '"Run URL: " + (.url // "") + "\nConclusion: " + (.conclusion // "unknown") + "\nFailed jobs/steps:\n" + ([.jobs[] | select(.conclusion == "failure" or .conclusion == "cancelled" or .conclusion == "timed_out") | "  - Job: " + .name + " (" + .conclusion + ")" + (([.steps[] | select(.conclusion == "failure") | "\n      * Step: " + .name] | join("")))] | join("\n"))' >&2 || true

echo "" >&2
echo "--- 失败 step 精简日志（最多 ${MAX_LOG_LINES} 行）---" >&2
# 去除 ANSI 颜色码并截取失败日志尾部，避免淹没上下文
gh run view "$TARGET_RUN_ID" "${GH_REPO_ARGS[@]}" --log-failed 2>&1 \
  | sed -E $'s/\x1B\\[[0-9;]*[A-Za-z]//g' \
  | tail -n "$MAX_LOG_LINES" >&2 || true
echo "=========================================================================" >&2

exit "$WATCH_RC"
