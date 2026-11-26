"""collect — 从聊天机器人的 SQLite 消息库归档新的用户消息到 raw-input/。

数据源适配器：适用于把消息存成 messages(+sessions) 两张表的机器人
（例如 Hermes Agent 的 profile state.db）。换成别的数据源时，只需另写一个
同样产出 raw-input/YYYY-MM-DD/*.md 的采集器，下游完全不用改。

数据流：chat db → raw-input/YYYY-MM-DD/HHMM-SS-<source>-msg-<id>.md
建议 cron：每 30 分钟一次。
"""
import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .config import settings


def _paths():
    s = settings()
    raw = s.path("raw_input")
    return raw, raw / ".archive_cursor.json"


def save_cursor(msg_id, msg_time):
    raw, cursor = _paths()
    cursor.parent.mkdir(parents=True, exist_ok=True)
    with open(cursor, "w") as f:
        json.dump({"schema_version": "archive_cursor_v1", "last_id": msg_id, "last_time": msg_time,
                   "updated_at": datetime.now().isoformat()}, f, ensure_ascii=False)
    os.chmod(cursor, 0o600)


def recover_cursor():
    """游标文件丢失时，从已归档文件里恢复最大 msg_id / 时间。"""
    raw, _ = _paths()
    max_id, max_time = 0, 0.0
    if raw.is_dir():
        for path in raw.rglob("*.md"):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = re.search(r"^- msg_id:\s*(\d+)\s*$", text, re.MULTILINE)
            if m:
                max_id = max(max_id, int(m.group(1)))
            t = re.search(r"^时间:\s*(.+?)\s*$", text, re.MULTILINE)
            if t:
                try:
                    max_time = max(max_time, datetime.strptime(t.group(1), "%Y-%m-%d %H:%M:%S").timestamp())
                except ValueError:
                    pass
    if max_id or max_time:
        save_cursor(max_id, max_time)
    return {"last_id": max_id, "last_time": max_time}


def load_cursor():
    _, cursor = _paths()
    if cursor.exists():
        try:
            data = json.loads(cursor.read_text())
            return {"last_id": int(data.get("last_id", 0)), "last_time": float(data.get("last_time", 0.0))}
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return recover_cursor()


def archive_message(row):
    """写一条用户消息；返回是否新写入。只归档 user 消息，跳过命令和空内容。"""
    msg_id, session_id, role, content, timestamp, source = row[:6]
    content = content or ""
    skip = settings()["sources"]["chat_db"].get("skip_session_prefixes") or []
    if any(str(session_id or "").startswith(prefix) for prefix in skip):
        return False
    timestamp = timestamp or time.time()
    source = source or settings()["sources"]["chat_db"].get("source_label", "chat")
    if role != "user" or content.startswith("/") or not content.strip():
        return False
    when = datetime.fromtimestamp(timestamp)
    safe_source = "".join(c for c in str(source)[:8] if c.isalnum() or c in "_-") or "chat"
    raw, _ = _paths()
    day_dir = raw / when.strftime("%Y-%m-%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    path = day_dir / f"{when.strftime('%H%M-%S')}-{safe_source}-msg-{msg_id}.md"
    if path.exists():
        return False
    path.write_text(f"""# 原始输入
时间: {when.strftime('%Y-%m-%d %H:%M:%S')}
来源: {source}
会话: {session_id}

## 内容
{content}

## 元数据
- msg_id: {msg_id}
- role: {role}
""", encoding="utf-8")
    return True


def run(limit=50):
    src = settings()["sources"]["chat_db"]
    db = src.get("path")
    if not db or not Path(os.path.expanduser(db)).exists():
        print(f"❌ chat db 不存在或未配置（sources.chat_db.path）: {db}")
        return 1
    state = load_cursor()
    last_id, last_time = state["last_id"], state["last_time"]
    conn = sqlite3.connect(f"file:{os.path.expanduser(db)}?mode=ro", uri=True)
    try:
        cols = [c[1] for c in conn.execute("PRAGMA table_info(messages)").fetchall()]
        session_col = "session_id" if "session_id" in cols else "id"
        role_col = "role" if "role" in cols else "sender"
        content_col = "content" if "content" in cols else "text"
        time_col = "timestamp" if "timestamp" in cols else "created_at"
        label = src.get("source_label", "chat")
        rows = conn.execute(f"""
            SELECT m.rowid, m.{session_col}, m.{role_col}, m.{content_col}, m.{time_col},
                   COALESCE(s.title, s.source, ?)
            FROM messages m LEFT JOIN sessions s ON m.{session_col} = s.id
            WHERE m.rowid > ? AND m.{role_col} = 'user'
            ORDER BY m.rowid ASC LIMIT ?""", (label, last_id, limit)).fetchall()
    except sqlite3.OperationalError as e:
        print(f"❌ 查询失败: {e}")
        return 1
    finally:
        conn.close()

    archived, max_id, max_time = 0, last_id, last_time
    for row in rows:
        if archive_message(row):
            archived += 1
        max_id = max(max_id, row[0])
        if isinstance(row[4], (int, float)):
            max_time = max(max_time, row[4])
    save_cursor(max_id, max_time)
    print(f"✅ 归档 {archived} 条新消息 (last_id={max_id})" if archived else f"📭 无新消息 (last_id={max_id})")
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault collect", description="chat db → raw-input")
    p.add_argument("--limit", type=int, default=50)
    return run(p.parse_args(argv).limit)
