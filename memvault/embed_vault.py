"""embed-vault — vault 条目嵌入 ChromaDB（L2 长期语义记忆）。

全量幂等：已嵌入的 ID 只修元数据（例如条目被标记失效），缺失的才调用 embedding。
单批失败重试一次，仍失败则中止本次运行（不留半批）。

用法：
  memvault embed-vault                 # 全量幂等回填（夜间兜底）
  memvault embed-vault --test "查询词"  # 试一次语义查询
"""
import sys
import time

from . import store
from .embed import embed_texts, get_chroma_collection
from .query import scope_where

BATCH = 32


def load_vault_records(session_id=None):
    conn = store.connect()
    conn.row_factory = __import__("sqlite3").Row
    records = []
    try:
        for table, label, col in store.VAULT_TABLES:
            sql = (f"SELECT id, {col} AS content_val, source_session_id, extracted_at, tags, project, agent, scope,"
                   f" trace_id, active FROM {table}")
            rows = conn.execute(sql + " WHERE source_session_id = ?", (session_id,)) if session_id \
                else conn.execute(sql)
            for r in rows:
                records.append({"id": r["id"], "content": r["content_val"] or "",
                                "source_session_id": str(r["source_session_id"] or ""),
                                "extracted_at": str(r["extracted_at"] or ""), "tags": str(r["tags"] or ""),
                                "project": str(r["project"] or ""), "agent": str(r["agent"] or ""),
                                "scope": str(r["scope"] or ""), "trace_id": str(r["trace_id"] or ""),
                                "active": int(r["active"] or 0), "_type": label, "_table": table})
    finally:
        conn.close()
    return records


def build_document(rec):
    return f"[Project: {rec['project']}]\n{rec['content']}" if rec.get("project") else rec["content"]


def build_metadata(rec):
    return {"type": rec["_type"], "source_session_id": rec["source_session_id"],
            "extracted_at": rec["extracted_at"], "tags": rec["tags"], "vault_id": str(rec["id"]),
            "vault_table": rec["_table"], "project": rec.get("project") or "", "agent": rec.get("agent") or "",
            "scope": rec.get("scope") or "", "trace_id": rec.get("trace_id") or "", "active": rec["active"]}


def record_id(rec):
    return f"{rec['_type']}_{rec['id']}"


def embed_records(records, collection):
    existing = {}
    for i in range(0, len(records), BATCH):
        got = collection.get(ids=[record_id(r) for r in records[i:i + BATCH]], include=["metadatas"])
        existing.update(zip(got["ids"], got["metadatas"]))
    stale = [r for r in records if record_id(r) in existing and
             any((existing[record_id(r)] or {}).get(k) != v for k, v in build_metadata(r).items())]
    for i in range(0, len(stale), BATCH):
        b = stale[i:i + BATCH]
        collection.update(ids=[record_id(r) for r in b], metadatas=[build_metadata(r) for r in b])
    todo = [r for r in records if record_id(r) not in existing]
    print(f"    Already embedded: {len(existing)} | metadata repaired: {len(stale)} | to embed: {len(todo)}")
    total = (len(todo) + BATCH - 1) // BATCH
    for i in range(0, len(todo), BATCH):
        b, num = todo[i:i + BATCH], i // BATCH + 1
        docs = [build_document(r) for r in b]
        vectors = embed_texts(docs)
        if len(vectors) != len(b):
            print("    ❌ Batch failed, retrying...")
            time.sleep(2)
            vectors = embed_texts(docs)
            if len(vectors) != len(b):
                raise RuntimeError(f"Batch {num}/{total} failed after retry: expected {len(b)}, got {len(vectors)}")
        collection.add(ids=[record_id(r) for r in b], embeddings=vectors,
                       metadatas=[build_metadata(r) for r in b], documents=docs)
        print(f"    ✅ Batch {num}/{total} ({len(vectors)} vectors)")
    return len(todo), len(stale)


def backfill():
    print("📦 Loading vault records...")
    records = load_vault_records()
    print(f"    Found {len(records)} records total")
    if not records:
        return 0
    collection = get_chroma_collection("vault")
    embed_records(records, collection)
    print(f"✅ Backfill complete. vault collection has {collection.count()} vectors.")
    return 0


def test_query(text, n=5):
    collection = get_chroma_collection("vault")
    if collection.count() == 0:
        print("❌ Collection is empty. Run embed-vault first.")
        return 1
    vec = embed_texts([text])
    if not vec:
        print("❌ Query embedding failed")
        return 1
    res = collection.query(query_embeddings=vec, n_results=min(n, collection.count()), where=scope_where("vault"))
    for i, (doc, meta, dist) in enumerate(zip(res["documents"][0], res["metadatas"][0], res["distances"][0]), 1):
        print(f"  #{i} ({1 - dist:.4f}) [{meta['type']}] {doc[:120]}")
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault embed-vault", description="vault → ChromaDB")
    p.add_argument("--test", nargs="?", const="最近做过的关键决策")
    p.add_argument("--n-results", type=int, default=5)
    a = p.parse_args(argv)
    return test_query(a.test, a.n_results) if a.test is not None else backfill()


if __name__ == "__main__":
    sys.exit(main())
