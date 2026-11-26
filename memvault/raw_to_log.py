"""raw-to-log — 把 raw-input/YYYY-MM-DD/*.md 转成 agent_trace_v1 事件，追加到 logs/YYYY-MM-DD.jsonl。

让聊天消息和 agent 工作留痕走同一条管道（统一格式、统一提取、统一追溯）。

用法：
  memvault raw-to-log                    # 处理今天
  memvault raw-to-log --date 2026-07-01  # 指定天
  memvault raw-to-log --backfill         # 回溯所有未处理天
"""
import hashlib
import json
import os
import re
from datetime import datetime

from .config import settings
from .fsutil import append_jsonl, dir_lock

SCHEMA_VERSION = "agent_trace_v1"


def _tracker():
    return settings().path("logs") / ".raw_to_log_processed.json"


def build_event_id(prefix, ts_str, content_snippet):
    """时间戳 + 内容哈希 → 确定性 event_id（重复运行不会产生重复事件）。

    格式与早期部署保持一致（如 lark_20260701T100000+0800_ab12cd），迁移旧数据时不会重复。
    """
    base = ts_str.replace(" ", "").replace(":", "").replace("-", "")
    h = hashlib.md5(content_snippet.encode()).hexdigest()[:6]
    return f"{prefix}_{base}_{h}"


def read_raw_file(path):
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    s = settings()
    agent = s["sources"]["chat_db"].get("agent", "lark")
    cls = s["classify"]
    ts, session, in_content, lines = "", "", False, []
    for line in text.split("\n"):
        if line.startswith("时间:"):
            ts = line[3:].strip()
        elif line.startswith("会话:"):
            session = line[3:].strip()
        elif line.startswith("## 内容"):
            in_content = True
            continue
        elif line.startswith("## 元数据"):
            in_content = False
            continue
        if in_content and line.strip():
            lines.append(line.strip())
    content = "\n".join(lines)
    if not content or content in cls["ignore_contents"]:
        return None

    scope = cls["default_scope"]
    if any(kw in content or kw in path.name for kw in cls["business_keywords"]):
        scope = cls["business_scope"]

    summary = content[:120].replace("\n", " ").strip() + ("…" if len(content) > 120 else "")
    try:
        iso_ts = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%dT%H:%M:%S") + s.tz_text
    except (ValueError, TypeError):
        iso_ts = datetime.now(s.tz).isoformat(timespec="seconds")
    details = [f"来自会话: {session}"] if session else []
    if len(content) > 120:
        details.append(f"原始消息: {content[:200]}…")
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": build_event_id(agent, iso_ts, content[:200]),
        "ts": iso_ts, "agent": agent, "type": "message", "scope": scope, "project": "general",
        "summary": summary, "details": details, "decisions": [], "artifacts": [], "todo_refs": [],
        "next_actions": [], "status": "completed", "reportable": False,
    }


def process_date(date_str):
    s = settings()
    day_dir = s.path("raw_input") / date_str
    if not day_dir.exists():
        print(f"    ℹ️  No raw-input dir for {date_str}")
        return 0
    logs_file = s.path("logs") / f"{date_str}.jsonl"
    logs_file.parent.mkdir(parents=True, exist_ok=True)
    agent = s["sources"]["chat_db"].get("agent", "lark")
    with dir_lock(logs_file.parent):          # agent 可能正在同时 memvault log
        existing = set()
        if logs_file.exists():
            for line in logs_file.read_text().splitlines():
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(e, dict) and e.get("agent") == agent:
                    existing.add(e.get("event_id", ""))
        new_events = []
        for f in sorted(day_dir.iterdir()):
            if not f.name.endswith(".md"):
                continue
            event = read_raw_file(f)
            if event and event["event_id"] not in existing:
                new_events.append(event)
                existing.add(event["event_id"])
        append_jsonl(logs_file, new_events, locked=True)
    print(f"    ✅ {len(new_events)} events written to {logs_file}")
    return len(new_events)


def _save_tracker(last, processed):
    t = _tracker()
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text(json.dumps({"schema_version": "raw_to_log_v1", "last_processed_date": last,
                             "processed_dates": sorted(set(processed)),
                             "updated_at": datetime.now().isoformat()}, ensure_ascii=False, indent=2))
    os.chmod(t, 0o600)


def backfill():
    raw = settings().path("raw_input")
    t = _tracker()
    processed = set(json.loads(t.read_text()).get("processed_dates", [])) if t.exists() else set()
    total = 0
    for d in sorted(p.name for p in raw.iterdir() if p.is_dir() and re.match(r"^\d{4}-\d{2}-\d{2}$", p.name)):
        if d in processed:
            continue
        print(f"📦 Processing raw-input: {d}")
        total += process_date(d)
        processed.add(d)
        _save_tracker(d, processed)
    print(f"\n✅ Backfill complete. {total} events across {len(processed)} days.")
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault raw-to-log", description="raw-input → logs")
    p.add_argument("--date")
    p.add_argument("--backfill", action="store_true")
    a = p.parse_args(argv)
    if a.backfill:
        return backfill()
    day = a.date or datetime.now(settings().tz).strftime("%Y-%m-%d")
    n = process_date(day)
    print(f"✅ {n} events for {day}")
    return 0
