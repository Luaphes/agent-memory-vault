#!/bin/bash
# 用法：run-job.sh <job-name> <command...>
# 给每次运行加 START / END rc 标记并追加到 <pipeline_logs>/<job-name>.log，monitor 依赖这些标记。
set -u

name="$1"
shift

log_dir="${MEMVAULT_PIPELINE_LOGS:-${HOME}/.memvault/data/logs/pipeline}"
mkdir -p "$log_dir"
chmod 700 "$log_dir"
log_file="$log_dir/${name}.log"

{
  echo "=== $(date -Is) START ${name} ==="
  "$@"
  rc=$?
  echo "=== $(date -Is) END ${name} rc=${rc} ==="
} >> "$log_file" 2>&1
chmod 600 "$log_file"
exit "$rc"
