"""query — 共享记忆读取入口：向量语义搜索，低于阈值自动降级关键词搜索。

  memvault query "<问题>"                 # 搜 vault 知识（默认）
  memvault query "<问题>" --target logs   # 搜原始事件
  memvault query "<问题>" --target all    # 合并
  echo "<问题>" | memvault query          # 也可从 stdin 读

远程 agent 用法：ssh <host> 'memvault query "<问题>"'。语义检索调用 embedding 服务，--keyword 仅查本地知识库。

检索规则：
  - top1 相似度 < query.similarity_threshold → 判为不相关，降级字面关键词搜索
    （短中文词常被分词索引漏掉，所以兜底用 instr 子串匹配而不是 FTS）
  - 关键词也没有 → 仍返回语义候选，但明确标注「低置信度，请核对来源」
  - 内容含「已废弃 / 被取代」等字样的条目，分数 ×0.2 降权但不删除
  - 都没有 → 直说没有，不编造
"""
import sqlite3
import sys
from importlib.util import find_spec

from . import store
from .config import settings
from .embed import embed_text, get_chroma_collection


def scope_where(collection_name):
    scopes = list(settings()["query"]["scopes"])
    cond = {"scope": scopes[0]} if len(scopes) == 1 else {"scope": {"$in": scopes}}
    return {"$and": [cond, {"active": 1}]} if collection_name == "vault" else cond


def keyword_search(query, limit=5):
    terms = [t for t in query.split() if t.strip()]
    if not terms:
        return []
    scopes = list(settings()["query"]["scopes"])
    conn = store.connect(readonly=True)
    conn.row_factory = sqlite3.Row
    results = []
    try:
        for table, label, col in store.VAULT_TABLES:
            preds = " OR ".join(f"instr(coalesce({col}, ''), ?) > 0" for _ in terms)
            marks = ",".join("?" * len(scopes))
            for r in conn.execute(f"""SELECT {col} AS c, source_session_id, extracted_at, trace_id, agent, scope, project
                    FROM {table} WHERE active = 1 AND scope IN ({marks}) AND ({preds})
                    ORDER BY extracted_at DESC LIMIT ?""", (*scopes, *terms, limit)):
                results.append({"content": r["c"] or "", "type": label, "source": r["source_session_id"] or "",
                                "score": 0.0, "event_id": r["trace_id"] or "", "agent": r["agent"] or "",
                                "scope": r["scope"] or "", "project": r["project"] or "",
                                "_at": r["extracted_at"] or 0})
    finally:
        conn.close()
    results.sort(key=lambda r: r["_at"], reverse=True)
    return results[:limit]


def vector_search(query, collection_name="vault", limit=5):
    try:
        collection = get_chroma_collection(collection_name)
        if collection.count() == 0:
            return None
        vec = embed_text(query)
        if not vec:
            return None
        args = {"query_embeddings": [vec], "n_results": min(limit, collection.count())}
        args["where"] = scope_where(collection_name)
        res = collection.query(**args)
    except Exception:  # noqa: BLE001
        return None
    reversal = settings()["query"]["reversal_keywords"]
    out = []
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        meta = meta or {}
        entry = {"content": doc, "score": round(1 - dist, 4), "type": meta.get("type", "?"),
                 "source": meta.get("source_session_id") or meta.get("event_id", "")}
        for k in ("agent", "scope", "project", "event_id"):
            if k in meta:
                entry[k] = meta.get(k, "")
        if meta.get("trace_id"):            # vault 条目 → 原始事件的引用桥（memvault show <id>）
            entry["event_id"] = meta["trace_id"]
        if any(kw in (doc or "") for kw in reversal):
            entry["score"] *= 0.2
        out.append(entry)
    return out


def print_results(results, method, show_source_tag=False):
    print(f"🔍 memvault query [{method}] — {len(results)} results\n")
    for i, r in enumerate(results, 1):
        tags = []
        if show_source_tag:
            tags.append(f"[{r.get('_source', '?')}]")
        if r.get("agent"):
            tags.append(f"agent:{r['agent']}")
        if r.get("event_id"):
            tags.append(f"id:{r['event_id']}")
        elif r.get("source"):
            tags.append(f"src:{r['source'][:20]}")
        short = r["content"].replace("\n", " ").strip()
        score = f" [{r['score']:.4f}]" if r.get("score") else ""
        print(f"  #{i}{score}\n   [{r.get('type', '?')}] {short[:197] + '...' if len(short) > 200 else short}")
        if tags:
            print("   " + " ".join(tags))
        print()


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault query", description="vault / logs semantic search")
    p.add_argument("query", nargs="?")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--keyword", action="store_true", help="跳过向量检索，直接关键词搜索")
    p.add_argument("--target", choices=["vault", "logs", "all"], default="vault")
    a = p.parse_args(argv)
    if a.keyword and a.target != "vault":
        p.error("--keyword only supports --target vault. Use memvault grep for local log search.")
    if a.target != "vault" and find_spec("chromadb") is None:
        p.error("Log vector search requires the [vector] extra. Use memvault grep for local log search.")
    query = a.query or sys.stdin.read().strip()
    if not query:
        print('❌ Usage: memvault query "<query>"')
        return 1
    threshold = float(settings()["query"]["similarity_threshold"])

    if a.target == "vault":
        if a.keyword:
            print_results(keyword_search(query, a.limit), "keyword (forced)")
            return 0
        semantic = vector_search(query, "vault", a.limit)
        if semantic and semantic[0]["score"] >= threshold:
            print_results(semantic, "vault semantic")
            return 0
        keyword = keyword_search(query, a.limit)
        if keyword:
            print_results(keyword, "keyword (fallback)")
        elif semantic:
            print("⚠️ 相似度低于阈值；以下仅为检索候选，请核对来源。")
            print_results(semantic, "vault semantic (low confidence)")
        else:
            print(f"❌ No results found in vault for: {query}")
    elif a.target == "logs":
        results = vector_search(query, "log_entries", a.limit)
        print_results(results, "logs semantic") if results else print(f"❌ No results found in logs for: {query}")
    else:
        merged = []
        for name, label in (("vault", "vault"), ("log_entries", "logs")):
            for r in vector_search(query, name, a.limit) or []:
                r["_source"] = label
                merged.append(r)
        merged.sort(key=lambda x: x.get("score", 0), reverse=True)
        if merged:
            print_results(merged[:a.limit], "combined (vault+logs)", show_source_tag=True)
        else:
            print(f"❌ No results found in vault or logs for: {query}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
