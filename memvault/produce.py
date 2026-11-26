"""日间生产：agent 侧的三个命令。

  memvault log      完成任务后留痕（校验通过才写，不合规直接报错，不进管线）
  memvault propose  提一条待办提案（不是正式待办）
  memvault inbox    总控 / 人收口提案：列出、接受、驳回；接受的提案就是正式待办

本机或远程都一样用：ssh <记忆主机> '<repo>/bin/memvault log --agent codex ...'
"""
import json
import secrets
import sys
from datetime import datetime

from .config import settings
from .fsutil import append_jsonl, dir_lock, rewrite_jsonl
from .schema import normalize_and_validate

PRIORITIES = ("P0", "P1", "P2", "P3")


def _now():
    return datetime.now(settings().tz)


def new_id(agent, when=None):
    when = when or _now()
    safe = "".join(c for c in agent if c.isalnum() or c in "-_") or "agent"
    return f"{safe}_{when.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"


# ── log ─────────────────────────────────────────────────

def build_event(fields):
    """补齐默认值：schema_version / event_id / ts / status / 各列表字段。"""
    event = dict(fields)
    now = _now()
    event.setdefault("schema_version", "agent_trace_v1")
    event.setdefault("ts", now.isoformat(timespec="seconds"))
    event.setdefault("status", "completed")
    event.setdefault("type", "completed")
    if event.get("agent") and not event.get("event_id"):
        event["event_id"] = new_id(event["agent"], now)
    for key in ("details", "decisions", "artifacts", "todo_refs", "next_actions"):
        event.setdefault(key, [])
    return event


def write_event(event):
    """校验后追加到 logs/<ts 的日期>.jsonl；返回 (ok, event_id 或失败原因)。"""
    normalized, reason = normalize_and_validate(event)
    if normalized is None:
        return False, reason
    logs = settings().path("logs")
    path = logs / f"{normalized['ts'][:10]}.jsonl"
    with dir_lock(logs):
        if path.exists():
            for line in path.read_text().splitlines():
                try:
                    if json.loads(line).get("event_id") == normalized["event_id"]:
                        return False, f"duplicate_event_id:{normalized['event_id']}"
                except (json.JSONDecodeError, AttributeError):
                    continue
        append_jsonl(path, [normalized], locked=True)
    return True, normalized["event_id"]


def log_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault log", description="agent 完成任务后留痕")
    p.add_argument("--agent", help="agent 名，也是 event_id 前缀")
    p.add_argument("--scope", choices=["infra", "business", "personal"])
    p.add_argument("--project")
    p.add_argument("--summary", help="一句话概述做了什么")
    p.add_argument("--detail", action="append", default=[], help="可重复")
    p.add_argument("--decision", action="append", default=[], help="可重复")
    p.add_argument("--artifact", action="append", default=[], help="产物路径，可重复")
    p.add_argument("--next", dest="next_actions", action="append", default=[], help="下一步，可重复（会变成待办提案）")
    p.add_argument("--todo-ref", dest="todo_refs", action="append", default=[])
    p.add_argument("--status", default="completed")
    p.add_argument("--reportable", action="store_true", help="infra 事件也进 changelog")
    p.add_argument("--json", help="直接给一整条事件 JSON；用 - 从 stdin 读")
    a = p.parse_args(argv)
    if a.json:
        try:
            fields = json.loads(sys.stdin.read() if a.json == "-" else a.json)
        except json.JSONDecodeError as e:
            print(f"❌ invalid JSON: {e}", file=sys.stderr)
            return 2
    else:
        fields = {k: v for k, v in {"agent": a.agent, "scope": a.scope, "project": a.project,
                                    "summary": a.summary, "status": a.status}.items() if v}
        fields.update({"details": a.detail, "decisions": a.decision, "next_actions": a.next_actions,
                       "todo_refs": a.todo_refs,
                       "artifacts": [{"kind": "file", "path": x} for x in a.artifact]})
        if a.reportable:
            fields["reportable"] = True
    ok, info = write_event(build_event(fields))
    if not ok:
        print(f"❌ rejected: {info}", file=sys.stderr)
        return 2
    print(info)
    return 0


# ── propose ─────────────────────────────────────────────

def propose(agent, text, priority="P2", scope="business", project="", source="manual"):
    if priority not in PRIORITIES:
        raise ValueError(f"priority must be one of {PRIORITIES}")
    if not agent or not text.strip():
        raise ValueError("agent and text are required")
    item = {"id": new_id(agent), "agent": agent, "ts": _now().isoformat(timespec="seconds"), "p": priority,
            "text": text.strip()[:200], "source": source, "scope": scope, "project": project, "status": "proposed"}
    append_jsonl(settings().path("todo_inbox"), [item])
    return item


def propose_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault propose", description="提一条待办提案")
    p.add_argument("text")
    p.add_argument("--agent", required=True)
    p.add_argument("--p", dest="priority", default="P2", choices=PRIORITIES)
    p.add_argument("--scope", default="business", choices=["infra", "business", "personal"])
    p.add_argument("--project", default="")
    p.add_argument("--source", default="manual")
    a = p.parse_args(argv)
    print(propose(a.agent, a.text, a.priority, a.scope, a.project, a.source)["id"])
    return 0


# ── inbox ───────────────────────────────────────────────

def load_inbox():
    path = settings().path("todo_inbox")
    items = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                items.append(item)
    return items


def resolve(item_id, status, note=None, priority=None):
    """接受 / 驳回 / 完成一条提案。持锁原子改写，不会和并发追加冲突。"""
    path = settings().path("todo_inbox")
    with dir_lock(path.parent):
        items = load_inbox()
        hits = [i for i in items if i.get("id") == item_id]
        if not hits:
            raise KeyError(item_id)
        for item in hits:
            item["status"] = status
            item["resolved_at"] = _now().isoformat(timespec="seconds")
            if note:
                item["note"] = note
            if priority:
                item["p"] = priority
        rewrite_jsonl(path, items)
    return hits[0]


def inbox_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault inbox", description="收口待办提案；accepted 即正式待办")
    p.add_argument("--status", default="proposed", choices=["proposed", "accepted", "rejected", "done", "all"])
    p.add_argument("--accept", metavar="ID")
    p.add_argument("--reject", metavar="ID")
    p.add_argument("--done", metavar="ID")
    p.add_argument("--p", dest="priority", choices=PRIORITIES, help="接受时调整优先级")
    p.add_argument("--note")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    for flag, status in ((a.accept, "accepted"), (a.reject, "rejected"), (a.done, "done")):
        if flag:
            try:
                item = resolve(flag, status, a.note, a.priority)
            except KeyError:
                print(f"❌ no such proposal: {flag}", file=sys.stderr)
                return 2
            print(f"✅ {item['id']} → {status}")
            return 0
    items = [i for i in load_inbox() if a.status == "all" or i.get("status") == a.status]
    items.sort(key=lambda i: (i.get("p", "P9"), i.get("ts", "")))
    if a.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return 0
    if not items:
        print(f"📭 no {a.status} items")
    for i in items:
        print(f"[{i.get('p', '?')}] {i.get('text', '')}  ({i.get('agent', '?')} · {i.get('project') or '-'}"
              f" · {i.get('status')})\n      id: {i.get('id')}")
    return 0
