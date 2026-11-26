"""validate — 日志校验 + 隔离（quarantine）+ changelog + 待办提案 inbox。

读取 logs/YYYY-MM-DD.jsonl：
  - 不合规事件进 quarantine，管道继续往下走，不被单条坏数据卡住
  - business 事件、以及标记 reportable 的 infra 事件写入当天 changelog
  - personal 事件不进 changelog（隐私隔离）
  - next_actions 转成待办「提案」写 inbox（不是确认的待办，需人/总控收口）
不写 vault —— vault 由夜间 extract 统一处理。

建议 cron：每 30 分钟一次（默认处理今天 + 昨天）。
"""
import json
import os
from datetime import datetime, timedelta

from .config import settings
from .schema import normalize_and_validate


def _p():
    s = settings()
    logs = s.path("logs")
    return {"logs": logs, "changelog": s.path("changelog"), "inbox": s.path("todo_inbox"),
            "processed": logs / ".processed.json", "quarantine": logs / "quarantine"}


def load_processed():
    f = _p()["processed"]
    if f.exists():
        try:
            return set(json.loads(f.read_text()).get("processed_event_ids", []))
        except (json.JSONDecodeError, KeyError):
            print(f"[WARN] {f} 损坏，重新初始化")
    return set()


def save_processed(ids):
    f = _p()["processed"]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"processed_event_ids": sorted(ids),
                             "updated_at": datetime.now().astimezone().isoformat()}, indent=2, ensure_ascii=False))
    os.chmod(f, 0o600)


def quarantine_event(date_str, reason, event=None, raw=None, line_no=None):
    q = _p()["quarantine"]
    q.mkdir(parents=True, exist_ok=True)
    payload = {"ts": datetime.now().astimezone().isoformat(), "reason": reason, "line_no": line_no}
    if event is not None:
        payload["event"] = event
    if raw is not None:
        payload["raw"] = raw[:2000]
    qf = q / f"{date_str}.jsonl"
    with open(qf, "a") as f:
        f.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.chmod(qf, 0o600)


def read_agent_log(date_str):
    log_file = _p()["logs"] / f"{date_str}.jsonl"
    if not log_file.exists():
        return []
    events = []
    with open(log_file) as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as e:
                print(f"[WARN] {date_str}.jsonl line {line_no}: {e}")
                quarantine_event(date_str, f"json_decode:{e}", raw=line, line_no=line_no)
    return events


def event_to_changelog_entry(event):
    summary = event.get("summary", "")
    if event.get("reportable") and event.get("report_hint"):
        summary = event["report_hint"]
    ts = event.get("ts", "")
    time_part = ts.split("T")[1][:5] if "T" in ts else ""
    event_id = event.get("event_id", "")
    next_actions = event.get("next_actions") or []
    return {"time": time_part, "source": "agent-trace", "project": event.get("project", ""),
            "summary": summary, "result": event.get("status", "completed"), "risk": None,
            "next_action": next_actions[0] if next_actions else None, "owner": event.get("agent", "unknown"),
            "link": None, "raw_ref": f"logs/{ts[:10]}.jsonl#{event_id}", "scope": event.get("scope", "infra")}


def event_to_inbox_items(event, date_str):
    scope, agent = event.get("scope", "infra"), event.get("agent", "unknown")
    return [{"id": f"{agent}_{date_str}_{event.get('event_id', 'unknown')[-8:]}_{i}", "agent": agent,
             "ts": datetime.now().astimezone().isoformat(), "p": "P2" if scope == "business" else "P3",
             "text": action[:60], "source": f"{agent}-trace:{event.get('event_id', '')}", "scope": scope,
             "project": event.get("project", ""), "status": "proposed"}
            for i, action in enumerate(event.get("next_actions") or [])]


def append_inbox(items):
    inbox = _p()["inbox"]
    if not items:
        return 0
    inbox.parent.mkdir(parents=True, exist_ok=True)
    existing = set()
    if inbox.exists():
        for line in inbox.read_text().splitlines():
            try:
                existing.add(json.loads(line).get("id"))
            except (json.JSONDecodeError, AttributeError):
                pass
    written = 0
    with open(inbox, "a") as f:
        for item in items:
            if item["id"] not in existing:
                f.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
                existing.add(item["id"])
                written += 1
    os.chmod(inbox, 0o600)
    return written


def consume(date_str):
    processed = load_processed()
    events = read_agent_log(date_str)
    valid, invalid_ids = [], set()
    for line_no, event in enumerate(events, 1):
        eid = event.get("event_id") if isinstance(event, dict) else None
        eid = eid if isinstance(eid, str) else None
        if eid in processed:
            continue
        normalized, reason = normalize_and_validate(event)
        if normalized is None:
            quarantine_event(date_str, reason, event=event, line_no=line_no)
            if eid:
                invalid_ids.add(eid)
            continue
        valid.append(normalized)

    new = [e for e in valid if e.get("event_id") not in processed]
    if not new:
        if invalid_ids:
            processed.update(invalid_ids)
            save_processed(processed)
            print(f"[QUARANTINE] 隔离 {len(invalid_ids)} 条不合规事件")
        print(f"[OK] {date_str}: 无新合规事件 (共 {len(events)} 条)")
        return

    print(f"[INFO] {date_str}: {len(new)}/{len(events)} 条合规未处理")
    cl_file = _p()["changelog"] / f"{date_str}.json"
    changelog = {"date": date_str, "entries": []}
    if cl_file.exists():
        try:
            changelog = json.loads(cl_file.read_text())
        except json.JSONDecodeError:
            print(f"[WARN] {cl_file} 损坏，重新创建")
    refs = {e.get("raw_ref", "") for e in changelog["entries"]}
    added = []
    for event in new:
        scope = event.get("scope", "infra")
        if scope == "personal" or (scope == "infra" and not event.get("reportable", False)):
            continue
        entry = event_to_changelog_entry(event)
        if entry["raw_ref"] not in refs:
            added.append(entry)
            refs.add(entry["raw_ref"])
    if added:
        changelog["entries"].extend(added)
        cl_file.parent.mkdir(parents=True, exist_ok=True)
        cl_file.write_text(json.dumps(changelog, indent=2, ensure_ascii=False))
        os.chmod(cl_file, 0o600)
    print(f"[CHANGELOG] 新增 {len(added)} 条")

    items = [i for e in new for i in event_to_inbox_items(e, date_str)]
    print(f"[INBOX] 新增 {append_inbox(items)} 条待办提案")

    processed.update(e["event_id"] for e in new)
    processed.update(invalid_ids)
    save_processed(processed)
    counts = {k: sum(1 for e in new if e.get("scope") == k) for k in ("business", "infra", "personal")}
    print(f"[SUMMARY] {date_str}: business={counts['business']} infra={counts['infra']} personal={counts['personal']}")


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault validate", description="logs 校验 + changelog + inbox")
    p.add_argument("--date")
    p.add_argument("--yesterday", action="store_true")
    a = p.parse_args(argv)
    today = datetime.now(settings().tz).date()
    if a.date or a.yesterday:
        consume(a.date or (today - timedelta(days=1)).isoformat())
    else:
        consume(today.isoformat())
        consume((today - timedelta(days=1)).isoformat())
    return 0
