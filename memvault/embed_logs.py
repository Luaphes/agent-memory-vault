"""embed-logs — 把 agent 事件日志嵌入 ChromaDB 的 log_entries 集合（按事件语义搜索原始留痕）。

只收录通过 schema 校验、未被隔离、不重复的事件；以 Chroma 里已有的 ID 为准做增量。

用法：
  memvault embed-logs                    # 处理昨天
  memvault embed-logs --date 2026-07-05
  memvault embed-logs --backfill         # 回溯所有未处理天（不含今天）
  memvault embed-logs --reconcile        # 逐日核对所有日志，只补未索引的 ID
"""
import json
import re
import sys
import time
from datetime import datetime, timedelta

from .config import settings
from .embed import embed_texts, get_chroma_collection, load_tracker, save_tracker
from .schema import normalize_and_validate

COLLECTION = "log_entries"
BATCH = 16


def _logs():
    return settings().path("logs")


def _tracker():
    return _logs() / ".logs_embed_processed.json"


def load_quarantined_ids(date_str):
    """历史隔离的事件不进索引；但「仅缺 status/project」且现在规则能补齐的旧事件放行。"""
    path = _logs() / "quarantine" / f"{date_str}.jsonl"
    ids = set()
    if not path.exists():
        return ids
    for line_no, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid quarantine JSON at {path}:{line_no}") from exc
        event = record.get("event") if isinstance(record, dict) else None
        if isinstance(event, dict) and isinstance(event.get("event_id"), str):
            if record.get("reason") in {"missing_fields:status", "missing_fields:project,status"} \
                    and normalize_and_validate(event)[0] is not None:
                continue
            ids.add(event["event_id"])
    return ids


def _texts(items, key=None):
    out = []
    for d in items:
        if isinstance(d, str):
            out.append(d)
        elif isinstance(d, dict) and key:
            out.append(next((d[k] for k in key if isinstance(d.get(k), str)), None)
                       or json.dumps(d, ensure_ascii=False))
        else:
            out.append(json.dumps(d, ensure_ascii=False))
    return out


def build_document(event):
    """summary + 决策 + 事实 + 知识 + 细节。decisions 兼容旧的字符串列表与结构化对象。"""
    parts = [event["summary"]]
    if isinstance(event.get("decisions"), list) and event["decisions"]:
        parts.append("决策: " + "; ".join(_texts(event["decisions"], ("decision", "topic"))))
    for field, label in (("facts", "事实"), ("knowledge", "知识")):
        if isinstance(event.get(field), list) and event[field]:
            parts.append(f"{label}: " + "; ".join(_texts(event[field])))
    if isinstance(event.get("details"), list) and event["details"]:
        parts.append("细节: " + "; ".join(_texts(event["details"])))
    return "\n".join(parts)


def build_metadata(event):
    return {k: event.get(k) if isinstance(event.get(k), str) else "" for k in
            ("event_id", "agent", "scope", "project", "ts", "type")}


def process_date(date_str):
    f = _logs() / f"{date_str}.jsonl"
    if not f.exists():
        raise FileNotFoundError(f"No logs for {date_str}")
    quarantined, seen, events, rejected = load_quarantined_ids(date_str), set(), [], 0
    for line in f.read_text().splitlines():
        if not line.strip():
            continue
        try:
            normalized, _ = normalize_and_validate(json.loads(line))
        except json.JSONDecodeError:
            normalized = None
        if normalized is None or normalized["event_id"] in quarantined or normalized["event_id"] in seen:
            rejected += 1
            continue
        seen.add(normalized["event_id"])
        events.append(normalized)
    if rejected:
        print(f"    ⚠️  Skipped {rejected} invalid, quarantined, or duplicate rows for {date_str}")
    if not events:
        print(f"    ℹ️  No meaningful events for {date_str}")
        return 0
    collection = get_chroma_collection(COLLECTION)
    count = collection.count()
    existing = set(collection.get(limit=count, include=[])["ids"]) if count else set()
    if len(existing) != count:
        raise RuntimeError(f"Incomplete Chroma ID read: {len(existing)}/{count}")
    todo = [e for e in events if e["event_id"] not in existing]
    if not todo:
        print(f"    ℹ️  All {len(events)} events already embedded for {date_str}")
        return 0
    total = 0
    for i in range(0, len(todo), BATCH):
        b, num = todo[i:i + BATCH], i // BATCH + 1
        docs, ids = [build_document(e) for e in b], [e["event_id"] for e in b]
        vectors = None
        for attempt in (1, 2):
            try:
                got = embed_texts(docs)
                if got and len(got) == len(b) and all(got):
                    vectors = got
                    break
                print(f"    ❌ Batch {num} returned {len(got) if got else 0} vectors for {len(b)} events")
            except Exception as exc:  # noqa: BLE001
                print(f"    ❌ Batch {num} embedding error: {type(exc).__name__}")
            if attempt == 1:
                time.sleep(2)
        if vectors is None:
            raise RuntimeError(f"Batch {num} embedding failed twice")
        collection.add(ids=ids, embeddings=vectors, metadatas=[build_metadata(e) for e in b], documents=docs)
        if set(collection.get(ids=ids, include=[])["ids"]) != set(ids):
            raise RuntimeError(f"Batch {num} has unpersisted IDs")
        total += len(b)
    print(f"    ✅ Total {total} vectors embedded for {date_str}")
    return total


def backfill(reconcile=False):
    processed = set(load_tracker(_tracker()).get("processed_dates", []))
    today = datetime.now(settings().tz).date().isoformat()
    total = 0
    for f in sorted(_logs().glob("*.jsonl")):
        if not re.match(r"^\d{4}-\d{2}-\d{2}\.jsonl$", f.name) or f.stem >= today:
            continue
        if f.stem in processed and not reconcile:
            continue
        print(f"📦 Processing logs embed: {f.stem}")
        total += process_date(f.stem)
        processed.add(f.stem)
        save_tracker(_tracker(), list(processed))
    print(f"\n✅ Backfill complete. {total} vectors added.")
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault embed-logs", description="logs → ChromaDB log_entries")
    p.add_argument("--date")
    p.add_argument("--backfill", action="store_true")
    p.add_argument("--reconcile", action="store_true")
    a = p.parse_args(argv)
    if a.backfill or a.reconcile:
        return backfill(reconcile=a.reconcile)
    day = a.date or (datetime.now(settings().tz).date() - timedelta(days=1)).isoformat()
    process_date(day)
    processed = set(load_tracker(_tracker()).get("processed_dates", []))
    processed.add(day)
    save_tracker(_tracker(), list(processed))
    print(f"✅ Done for {day}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
