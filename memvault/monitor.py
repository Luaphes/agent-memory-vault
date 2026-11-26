"""monitor — 夜间管线健康检查（建议每天早上跑一次）。

读取 run-job.sh 写的 pipeline 日志，对每个夜间环节判断：
  - 今天没跑 → 未执行
  - 有 START 无 END → 疑似卡死
  - END rc != 0 → 失败（附错误尾部摘要）
  - extract rc=0 但没有提交记录 / 没有产出标记 → 异常（防「假成功」）
全部正常时静默退出；有异常才通过 notify 推送一次。

  memvault monitor            # 检查并在异常时推送
  memvault monitor --dry-run  # 只打印判定
  memvault monitor --test     # 发一条测试通知，验证通道
"""
import re
import sqlite3
import sys
from datetime import datetime, timedelta

from . import notify, store
from .config import settings

TS = r"(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)?"
START_RE = re.compile(rf"=== {TS} START (\S+) ===")
END_RE = re.compile(rf"=== {TS} END (\S+) rc=(\d+) ===")

# 各环节在日志里「确实处理了目标日期」的标记
TARGET_MARKERS = {
    "raw-to-log": "events for {target}",
    "extract": "Processing vault extract for: {target}",
    "embed-logs": "for {target}",
}


def read_tail(path, max_chars=100000):
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return data[-max_chars:]


def completed_target_run(target):
    try:
        conn = store.connect(readonly=True)
        try:
            return conn.execute("SELECT 1 FROM vault_extract_runs WHERE target_date = ?", (target,)).fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def check_job(name, today):
    log = read_tail(settings().path("pipeline_logs") / f"{name}.log")
    today_str, target = today.isoformat(), (today - timedelta(days=1)).isoformat()
    starts = [m for m in START_RE.finditer(log) if m.group(1) == today_str and m.group(2) == name]
    if not starts:
        return False, "未执行", f"今天 {today_str} 没有 {name} 的 START 记录"
    segments = [log[m.start():starts[i + 1].start() if i + 1 < len(starts) else len(log)]
                for i, m in enumerate(starts)]
    marker = TARGET_MARKERS.get(name)
    if marker:
        segments = [s for s in segments if marker.format(target=target) in s]
        if not segments:
            return False, "目标日期未处理", f"今天的 {name} 日志未见 {target} 的执行结果"
    seg = segments[-1]
    ends = [m for m in END_RE.finditer(seg) if m.group(1) == today_str and m.group(2) == name]
    if not ends:
        return False, "疑似卡死", f"{target} 的 START 后无 END"
    rc = ends[-1].group(3)
    if rc != "0":
        tail = [l for l in seg[max(0, ends[-1].start() - 600):ends[-1].start()].splitlines()
                if l.strip() and "START" not in l][-2:]
        return False, f"失败 rc={rc}", " | ".join(l[:110] for l in tail) or "无错误详情"
    if name == "extract":
        if settings()["monitor"].get("require_run_record", True) and not completed_target_run(target):
            return False, "无提交记录", f"{target} 缺少 vault_extract_runs 成功记录"
        m = re.search(r"✅ (\d+) vault entries", seg)
        if m:
            return True, f"ok（{m.group(1)} entries）", ""
        for mark, label in (("No log events", "无源数据"), ("No eligible events", "无源数据"),
                            ("No extractable entries", "LLM 成功但无可提取内容"), ("Already processed", "已处理")):
            if mark in seg:
                return True, f"ok（{label}）", ""
        return False, "rc=0 但无产出", "日志未见产出 / 无源数据标记"
    return True, "ok", ""


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="memvault monitor", description="夜间管线健康检查")
    p.add_argument("--test", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    today = datetime.now(settings().tz).date()
    if a.test:
        notify.send("🟢 Vault 管线监控 · 测试", "green", "监控通道测试：收到即代表夜间管线异常时能正常推送。",
                    f"测试时间 {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        return 0
    jobs = settings()["monitor"]["jobs"]
    results = [check_job(j, today) for j in jobs]
    if all(ok for ok, _, _ in results):
        if a.dry_run:
            print("[DRY-RUN] 管线正常: " + ", ".join(f"{j}={s}" for j, (_, s, _) in zip(jobs, results)))
        return 0
    bad = [(j, s, d) for j, (ok, s, d) in zip(jobs, results) if not ok]
    if a.dry_run:
        print(f"[DRY-RUN] 异常 {len(bad)} 项:\n" + "\n".join(f"  {j}: {s} {d[:120]}" for j, s, d in bad))
        return 0
    body = "夜间 Vault 管线有环节异常：\n\n" + "\n\n".join(f"**{j}**: {s}" + (f"\n{d[:200]}" if d else "")
                                                       for j, s, d in bad)
    body += f"\n\n排查：`{settings().path('pipeline_logs')}/<环节>.log`"
    notify.send(f"🔴 Vault 管线异常 · {today.isoformat()}", "red", body,
                f"{len(bad)}/{len(jobs)} 环节异常 · {today.isoformat()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
