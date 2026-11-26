#!/bin/bash
# 月度 VACUUM vault 数据库，回收删除/更新留下的空闲页。安排在夜间管线跑完之后。
set -e
DB="${MEMVAULT_DB:-${HOME}/.memvault/vault.db}"
before=$(stat -c %s "$DB" 2>/dev/null || stat -f %z "$DB")
sqlite3 "$DB" "VACUUM;"
after=$(stat -c %s "$DB" 2>/dev/null || stat -f %z "$DB")
echo "VACUUM ${DB}: ${before} → ${after} bytes, saved ~$(( (before - after) / 1048576 ))MB"
