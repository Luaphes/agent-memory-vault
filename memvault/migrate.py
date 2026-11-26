"""import-vault — 把旧部署导出的知识库导入当前 vault.db。

输入目录里放每张表一个 JSONL（每行一个 dict，字段名与 memvault/schema.sql 一致）：
  vault_facts.jsonl / vault_decisions.jsonl / vault_knowledge.jsonl / vault_extract_runs.jsonl
只导入目标表存在的列，多余字段忽略；保留原 id，已存在的 id / 日期跳过（可重复执行）。
导入后跑一次 memvault embed-vault 重建向量索引。

  memvault import-vault /path/to/export-dir [--dry-run]
"""
import json
import sys
from pathlib import Path

from . import store

TABLES = ("vault_facts", "vault_decisions", "vault_knowledge", "vault_extract_runs")


def import_dir(src, dry_run=False):
    src = Path(src)
    store.init_db()
    conn = store.connect()
    report = {}
    try:
        for table in TABLES:
            f = src / f"{table}.jsonl"
            if not f.exists():
                continue
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            added = skipped = 0
            for line_no, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as e:
                    raise ValueError(f"{f.name}:{line_no}: {e.msg}") from e
                data = {k: v for k, v in row.items() if k in cols}
                if not data:
                    skipped += 1
                    continue
                marks = ",".join("?" * len(data))
                cur = conn.execute(f"INSERT OR IGNORE INTO {table} ({','.join(data)}) VALUES ({marks})",
                                   tuple(data.values()))
                added += cur.rowcount > 0
                skipped += cur.rowcount == 0
            report[table] = {"added": added, "skipped": skipped}
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    finally:
        conn.close()
    return report


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault import-vault", description="导入旧知识库 JSONL 导出")
    p.add_argument("src")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    report = import_dir(a.src, a.dry_run)
    for table, r in report.items():
        print(f"{'[dry-run] ' if a.dry_run else ''}{table}: +{r['added']} (skipped {r['skipped']})")
    if not report:
        print("❌ 目录里没有 vault_*.jsonl")
        return 1
    if not a.dry_run:
        print("下一步：memvault embed-vault 重建向量索引")
    return 0


if __name__ == "__main__":
    sys.exit(main())
