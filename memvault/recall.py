"""读取侧的轻量命令（召回链路的 L3 / L5）。

  memvault memory [关键词...]        L3：在 shared-memory.md 里按关键词过滤（不把整份缓存塞进上下文）
  memvault show <trace_id>          L4→L5 引用桥：知识条目里的 trace_id → 原始完整事件
  memvault grep <关键词> [--days N]  L5：跨日在原始事件日志里搜关键词

L4 语义检索是 memvault query。完整召回顺序与规则见 skills/memvault-recall/SKILL.md。
"""
import json
import re
import sys
from datetime import datetime, timedelta

from .config import settings


def memory_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault memory", description="L3：共享记忆缓存关键词过滤")
    p.add_argument("keywords", nargs="*")
    p.add_argument("--all", action="store_true", help="输出整份缓存（慎用：会占上下文）")
    a = p.parse_args(argv)
    path = settings().path("shared_memory")
    if not path.exists():
        print(f"❌ {path} 不存在（refresh-memory 还没跑过）")
        return 1
    rows = [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("| ") and "|------" not in l
            and not l.startswith("| 类型")]
    if a.all:
        print("\n".join(rows))
        return 0
    if not a.keywords:
        print(f"共 {len(rows)} 条。用法：memvault memory <关键词...>（任一命中即输出），或 --all")
        return 0
    hits = [r for r in rows if any(k.lower() in r.lower() for k in a.keywords)]
    print("\n".join(hits) if hits else f"📭 shared-memory 里没有：{' '.join(a.keywords)}（下一步：memvault query）")
    return 0


def _log_files(days=None):
    files = sorted(settings().path("logs").glob("*.jsonl"), reverse=True)
    files = [f for f in files if re.match(r"^\d{4}-\d{2}-\d{2}\.jsonl$", f.name)]
    if days:
        since = (datetime.now(settings().tz).date() - timedelta(days=days)).isoformat()
        files = [f for f in files if f.stem >= since]
    return files


def find_event(trace_id):
    """按 event_id 找原始事件；event_id 里带日期时先查那一天，再全量兜底。"""
    files = _log_files()
    m = re.search(r"_(\d{4})(\d{2})(\d{2})(?:T|_)", trace_id)
    if m:
        day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        files.sort(key=lambda f: f.stem != day)
    for f in files:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if trace_id not in line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("event_id") == trace_id:
                return event
    return None


def show_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault show", description="L4→L5：trace_id → 原始完整事件")
    p.add_argument("trace_id")
    a = p.parse_args(argv)
    event = find_event(a.trace_id)
    if not event:
        print(f"❌ 没找到事件 {a.trace_id}")
        return 1
    print(json.dumps(event, ensure_ascii=False, indent=2))
    return 0


def grep_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault grep", description="L5：原始事件日志关键词搜索")
    p.add_argument("keyword")
    p.add_argument("--days", type=int, help="只搜最近 N 天")
    p.add_argument("--limit", type=int, default=20)
    a = p.parse_args(argv)
    shown = 0
    for f in _log_files(a.days):
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if a.keyword.lower() not in line.lower():
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(e, dict):
                continue
            print(f"{e.get('ts', '')[:16]}  [{e.get('agent', '?')}/{e.get('scope', '?')}] {e.get('summary', '')[:120]}"
                  f"\n    id: {e.get('event_id', '')}")
            shown += 1
            if shown >= a.limit:
                print(f"…（达到 --limit {a.limit}）")
                return 0
    if not shown:
        print(f"📭 日志里没有：{a.keyword}")
    return 0


if __name__ == "__main__":
    sys.exit(show_main())
