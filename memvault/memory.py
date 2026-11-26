"""refresh-memory — 从向量索引取 top-N 写成 shared-memory.md（L3 短期缓存）。

每晚全量覆盖是设计意图：它只是高频知识快照，跌出 top-N 的条目仍可通过 query 的
语义检索 / 关键词兜底找回，不会丢失。ChromaDB 不可用时退回 SQLite 最近条目。
只收录 memory.scopes 里的 scope（默认仅 personal）且仍有效（active=1）的条目。
"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime

from . import store
from .config import settings
from .embed import embed_text, get_chroma_collection

HEADER = """# shared-memory.md — 共享记忆（自动刷新）

> 由 memvault refresh-memory 每日刷新，仅收录仍有效的 {scopes} 记录。
> 更新于：{timestamp}

"""


def _where(scopes):
    scope_cond = {"scope": scopes[0]} if len(scopes) == 1 else {"scope": {"$in": scopes}}
    return {"$and": [scope_cond, {"active": 1}]}


def refresh():
    cfg = settings()["memory"]
    scopes, max_entries = list(cfg["scopes"]), int(cfg["max_entries"])
    where = _where(scopes)
    try:
        collection = get_chroma_collection("vault")
        available = len(collection.get(where=where, include=[], limit=max_entries)["ids"])
    except Exception:  # noqa: BLE001
        collection, available = None, 0

    if available:
        vec = embed_text(cfg["seed_query"])
        if vec:
            res = collection.query(query_embeddings=[vec], n_results=min(max_entries, available), where=where)
            docs, metas = res["documents"][0], res["metadatas"][0]
        else:
            got = collection.get(where=where, include=["documents", "metadatas"], limit=min(max_entries, available))
            docs, metas = got["documents"], got["metadatas"]
        method = "vector"
    else:
        conn = store.connect()
        conn.row_factory = sqlite3.Row
        marks = ",".join("?" * len(scopes))
        rows = []
        try:
            for table, label, col in store.VAULT_TABLES:
                for r in conn.execute(f"SELECT {col} AS c FROM {table} WHERE active = 1 AND scope IN ({marks})"
                                      f" ORDER BY extracted_at DESC LIMIT 50", scopes):
                    rows.append((r["c"] or "", label))
        finally:
            conn.close()
        if not rows:
            print("❌ Nothing to write to shared-memory.md (vault empty)")
            return 0
        docs, metas = [d for d, _ in rows[:max_entries]], [{"type": t} for _, t in rows[:max_entries]]
        method = "sqlite fallback"

    seen, unique = set(), []
    for doc, meta in zip(docs, metas):          # 同一知识跨多天重复提取时只保留一条
        key = " ".join(doc.split())
        if key not in seen:
            seen.add(key)
            unique.append((doc, meta))
    docs, metas = [d for d, _ in unique], [m for _, m in unique]
    lines = [HEADER.format(scopes="/".join(scopes), timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
             "| 类型 | 内容 |\n|------|------|\n"]
    for doc, meta in zip(docs, metas):
        short = doc.replace("\n", " ").strip()
        lines.append(f"| {meta.get('type', '?')[:12]} | {short[:147] + '…' if len(short) > 150 else short} |\n")

    target = settings().path("shared_memory")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".shared-memory-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(f"✅ shared-memory.md refreshed: {len(docs)} entries ({method}) → {target}")
    return 0


def main(argv=None):
    return refresh()


if __name__ == "__main__":
    sys.exit(main())
