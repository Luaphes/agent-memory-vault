"""extract — 每天一次，从 logs 统一用 LLM 提取知识写入 vault。

读取前一天的 logs/YYYY-MM-DD.jsonl，分批调用 LLM 提取 facts / decisions / knowledge，
每条都绑定回原始事件（trace_id / agent / scope / project），一次事务写入 vault。

可靠性约束：
  - LLM 输出里的 trace_id 必须属于本批输入，否则整批作废（防编造来源）
  - 任一批失败 → 当天不写任何条目，返回失败，等人排查后重跑（不留半份数据）
  - 每个日期成功后记录输入 sha256 + 提取器版本；之后输入或版本变化，拒绝静默重放
  - 提取过程中源日志被改动 → 不写入

用法：
  memvault extract                    # 处理昨天
  memvault extract --date 2026-07-05  # 指定天
  memvault extract --backfill         # 回溯所有未处理天
"""
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timedelta
from importlib.util import find_spec

from . import store
from .config import settings
from .embed import load_tracker, save_tracker
from .llm import call_llm, clean_llm_json
from .schema import normalize_and_validate

EXTRACT_SOURCE_PREFIX = "logs_extract_"
EXTRACTOR_VERSION = "2026-11-26-v4"  # v4：使用 trace 里的 facts / decisions / knowledge

EXTRACT_PROMPT = """你是 vault 提取器。分析以下 Agent 事件日志（{date_str}），提取出有用的知识条目。

输入是结构化的事件日志，每条包含：
  - agent: 来源 Agent 名称
  - project: 所属项目
  - summary: 事件摘要
  - facts: agent 写下的事实（偏好、环境、现状）
  - decisions: 决策（topic / decision / alternatives / rationale）
  - knowledge: agent 写下的知识（根因、踩坑、为什么）
  - details: 其他细节

agent 已经写在 facts / decisions / knowledge 里的内容是强提示：优先采纳，可以合并改写得更精炼，
但不要改变原意；summary / details 里的信息，只有确实有长期价值才提取。

要求提取为三类：
1. vault_facts — 用户事实（偏好、个人信息、项目细节、环境配置）
2. vault_decisions — 明确决策（做了什么、为什么、备选方案）
3. vault_knowledge — 可复用知识（流程、架构、工程实践、规则）

每条必须包含 trace_id（原始事件的 event_id）。

规则：
- 只提取有信息量的条目，跳过纯操作记录、空事件
- 每条用中文，不超过 200 字
- 输出 JSON 格式：
  {{"facts": [{{"content": "...", "trace_id": "..."}}],
    "decisions": [{{"content": "...", "trace_id": "..."}}],
    "knowledge": [{{"content": "...", "trace_id": "..."}}]}}

输入（{date_str} 共 {count} 条事件）：
{events_json}
"""
SYSTEM = "你是 vault 提取器。只输出 JSON，不要多余文字。"


def _logs():
    return settings().path("logs")


def _tracker():
    return _logs() / ".vault_extract_tracker.json"


def input_fingerprint(date_str):
    f = _logs() / f"{date_str}.jsonl"
    return hashlib.sha256(f.read_bytes() if f.exists() else b"").hexdigest()


def completed_run(date_str):
    conn = store.connect()
    try:
        return conn.execute("SELECT input_sha256, extractor_version FROM vault_extract_runs WHERE target_date = ?",
                            (date_str,)).fetchone()
    finally:
        conn.close()


def legacy_processed(date_str):
    """兼容旧部署：tracker 里记过、或 vault 里已有该日期来源的条目，视为已处理。"""
    if date_str in set(load_tracker(_tracker()).get("processed_dates", [])):
        return True
    conn = store.connect()
    try:
        sid = f"{EXTRACT_SOURCE_PREFIX}{date_str}"
        return any(conn.execute(f"SELECT 1 FROM {t} WHERE source_session_id = ? LIMIT 1", (sid,)).fetchone()
                   for t, _, _ in store.VAULT_TABLES)
    finally:
        conn.close()


def read_logs(date_str):
    f = _logs() / f"{date_str}.jsonl"
    if not f.exists():
        return []
    events = []
    with open(f) as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in {f.name}:{line_no}: {e.msg}") from e
            if not isinstance(event, dict):
                raise ValueError(f"Expected an event object in {f.name}:{line_no}")
            events.append(event)
    return events


def eligible_events(events):
    eligible, rejected, seen = [], {}, set()
    for event in events:
        normalized, reason = normalize_and_validate(event)
        if normalized is None:
            rejected[reason] = rejected.get(reason, 0) + 1
            continue
        if normalized["event_id"] in seen:
            rejected["duplicate_event_id"] = rejected.get("duplicate_event_id", 0) + 1
            continue
        seen.add(normalized["event_id"])
        eligible.append(normalized)
    return eligible, rejected


def bind_extracted_items(extracted, source_events):
    """校验模型输出，并从可信的输入批次补上来源字段（不信任模型自己填的 agent/scope/project）。"""
    if not isinstance(extracted, dict):
        raise ValueError("LLM output must be an object")
    by_id = {e["event_id"]: e for e in source_events}
    bound = {"facts": [], "decisions": [], "knowledge": []}
    for kind in bound:
        items = extracted.get(kind, [])
        if not isinstance(items, list):
            raise ValueError(f"LLM {kind} must be an array")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"LLM {kind} contains a non-object")
            trace_id, content = item.get("trace_id"), item.get("content")
            if not isinstance(trace_id, str) or trace_id not in by_id:
                raise ValueError(f"LLM {kind} has an unknown trace_id")
            if not isinstance(content, str) or not content.strip():
                raise ValueError(f"LLM {kind} has empty content")
            src = by_id[trace_id]
            bound[kind].append({"content": content.strip(), "trace_id": trace_id, "agent": src["agent"],
                                "scope": src["scope"], "project": src["project"]})
    return bound


def write_to_vault(extracted, date_str, input_sha256=None, event_count=0, batch_count=0):
    conn = store.connect()
    try:
        return _write_tx(conn, extracted, date_str, input_sha256, event_count, batch_count)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _write_tx(conn, extracted, date_str, input_sha256, event_count, batch_count):
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("BEGIN IMMEDIATE")
    cur, now, count = conn.cursor(), time.time(), 0
    sid = f"{EXTRACT_SOURCE_PREFIX}{date_str}"
    if input_sha256 is not None:
        prior = cur.execute("SELECT input_sha256, extractor_version FROM vault_extract_runs WHERE target_date = ?",
                            (date_str,)).fetchone()
        if prior:
            conn.rollback()
            if prior == (input_sha256, EXTRACTOR_VERSION):
                return 0
            raise RuntimeError(f"Source or extractor version changed for completed date {date_str}")

    def f(item, key, default, limit):
        return str(item.get(key) or default)[:limit]

    for x in extracted.get("facts", []):
        agent = f(x, "agent", "unknown", 50)
        cur.execute("""INSERT OR IGNORE INTO vault_facts (content, category, source_session_id, source_profile,
            extracted_at, tags, active, trace_id, agent, scope, project) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                    (f(x, "content", "", 500), "log_extract", sid, "logs", now, f"log_extract,{agent}",
                     f(x, "trace_id", "", 100), agent, f(x, "scope", "general", 50), f(x, "project", "", 200)))
        count += cur.rowcount > 0
    for x in extracted.get("decisions", []):
        agent, content = f(x, "agent", "unknown", 50), f(x, "content", "", 500)
        cur.execute("""INSERT OR IGNORE INTO vault_decisions (topic, decision, source_session_id, source_profile,
            extracted_at, tags, active, trace_id, agent, scope, project) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                    (content[:200], content, sid, "logs", now, f"log_extract,{agent}",
                     f(x, "trace_id", "", 100), agent, f(x, "scope", "general", 50), f(x, "project", "", 200)))
        count += cur.rowcount > 0
    for x in extracted.get("knowledge", []):
        agent, project, scope = f(x, "agent", "unknown", 50), f(x, "project", "", 200), f(x, "scope", "general", 50)
        cur.execute("""INSERT OR IGNORE INTO vault_knowledge (topic, content, domain, source_session_id,
            source_profile, extracted_at, tags, active, trace_id, agent, scope, project)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                    (project or "通用知识", f(x, "content", "", 500), scope, sid, "logs", now,
                     f"log_extract,{agent}", f(x, "trace_id", "", 100), agent, scope, project))
        count += cur.rowcount > 0
    if input_sha256 is not None:
        cur.execute("""INSERT INTO vault_extract_runs (target_date, input_sha256, extractor_version, event_count,
            batch_count, item_count, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (date_str, input_sha256, EXTRACTOR_VERSION, event_count, batch_count, count, now))
    conn.commit()
    return count


def trigger_refresh():
    """提取完成后刷新向量索引 + 共享记忆（失败不影响已写入的 vault，夜间兜底任务会重试）。"""
    from . import embed_vault, memory
    steps = [("refresh-memory", memory.refresh)]
    if find_spec("chromadb") is not None:
        steps.insert(0, ("embed-vault", embed_vault.backfill))
    for label, fn in steps:
        try:
            fn()
            print(f"    ✅ {label} done")
        except Exception as e:  # noqa: BLE001
            print(f"    ❌ {label} failed: {e}")
            return False
    return True


def extract_day(date_str, refresh=True):
    print(f"\n📦 Processing vault extract for: {date_str}")
    sha = input_fingerprint(date_str)
    prior = completed_run(date_str)
    if prior:
        if prior == (sha, EXTRACTOR_VERSION):
            print(f"    ℹ️  Already processed unchanged input for {date_str}")
            return 0
        print(f"    ❌ Input or extractor version changed after completion for {date_str}; review before replay")
        return -1
    if legacy_processed(date_str):
        print(f"    ℹ️  Legacy extraction already recorded for {date_str}; skipping to avoid duplicate entries")
        return 0

    empty = {"facts": [], "decisions": [], "knowledge": []}
    events = read_logs(date_str)
    if not events:
        print(f"    ℹ️  No log events for {date_str}")
        write_to_vault(empty, date_str, sha)
        return 0
    meaningful, rejected = eligible_events(events)
    if rejected:
        print(f"    ⚠️  Rejected {sum(rejected.values())} ineligible source event(s): {rejected}")
    if not meaningful:
        print("    ℹ️  No eligible events")
        write_to_vault(empty, date_str, sha)
        return 0

    size = int(settings()["llm"].get("batch_size", 25))
    acc = {"facts": [], "decisions": [], "knowledge": []}
    total_batches = (len(meaningful) + size - 1) // size
    ok_batches = fail_batches = total_new = 0
    for start in range(0, len(meaningful), size):
        batch, num = meaningful[start:start + size], start // size + 1
        events_json = json.dumps([{k: e.get(k) for k in ("event_id", "agent", "project", "scope", "summary",
                                                         "facts", "decisions", "knowledge", "details")
                                   if e.get(k)} for e in batch],
                                 ensure_ascii=False, indent=2)
        try:
            result = call_llm(EXTRACT_PROMPT.format(date_str=date_str, count=len(batch), events_json=events_json),
                              SYSTEM)
        except Exception as e:  # noqa: BLE001
            print(f"    ⚠️  Batch {num}/{total_batches} LLM call exception: {e}")
            fail_batches += 1
            continue
        if not result:
            print(f"    ⚠️  Batch {num}/{total_batches} LLM call failed")
            fail_batches += 1
            continue
        cleaned = clean_llm_json(result)
        try:
            bound = bind_extracted_items(json.loads(cleaned), batch)
        except (json.JSONDecodeError, ValueError) as e:
            print(f"    ⚠️  Batch {num}/{total_batches} invalid LLM output: {e}")
            fail_batches += 1
            continue
        ok_batches += 1
        for k in acc:
            acc[k].extend(bound[k])
        n = sum(len(v) for v in bound.values())
        total_new += n
        print(f"    ✅ Batch {num}/{total_batches}: {n} entries (events {start + 1}-{start + len(batch)})")

    if fail_batches:
        print(f"    ❌ {fail_batches}/{total_batches} batch(es) failed — no vault entries written for {date_str}")
        return -1
    if input_fingerprint(date_str) != sha:
        print(f"    ❌ Source log changed during extraction for {date_str}; no entries written")
        return -1
    if total_new == 0:
        print(f"    ℹ️  No extractable entries — LLM ok ({ok_batches} batch(es)) but 0 knowledge items for {date_str}")
        write_to_vault(acc, date_str, sha, len(meaningful), total_batches)
        return 0
    written = write_to_vault(acc, date_str, sha, len(meaningful), total_batches)
    print(f"    ✅ {written} vault entries ({len(acc['facts'])} facts + {len(acc['decisions'])} decisions"
          f" + {len(acc['knowledge'])} knowledge)")
    if written > 0 and refresh:
        if not trigger_refresh():
            print("    ❌ Refresh failed. Check the configured refresh jobs.")
    return written


def _mark(date_str):
    t = _tracker()
    processed = set(load_tracker(t).get("processed_dates", []))
    processed.add(date_str)
    save_tracker(t, list(processed), extra={"last_processed_date": date_str})


def backfill():
    processed = set(load_tracker(_tracker()).get("processed_dates", []))
    total = 0
    for f in sorted(_logs().glob("*.jsonl")):
        if not re.match(r"^\d{4}-\d{2}-\d{2}\.jsonl$", f.name) or f.stem in processed:
            continue
        n = extract_day(f.stem)
        if n < 0:
            print(f"    ❌ Stop backfill at failed day: {f.stem}")
            return 1
        total += n
        _mark(f.stem)
    print(f"\n✅ Backfill complete. {total} vault entries.")
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault extract", description="logs → vault (LLM)")
    p.add_argument("--date")
    p.add_argument("--backfill", action="store_true")
    a = p.parse_args(argv)
    store.init_db()
    if a.backfill:
        return backfill()
    day = a.date or (datetime.now(settings().tz).date() - timedelta(days=1)).isoformat()
    if extract_day(day) < 0:
        return 1
    _mark(day)
    print(f"✅ Done for {day}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
