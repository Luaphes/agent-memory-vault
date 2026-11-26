"""日间生产（agent 侧）测试：log / propose / inbox，以及并发追加不丢行。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from memvault import config, produce, store, validate

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture()
def home(tmp_path):
    config.reset(config.Settings(config._merge(config.DEFAULTS, {"home": str(tmp_path)})))
    store.init_db()
    yield tmp_path
    config.reset(None)


def test_log_fills_defaults_validates_and_writes(home):
    assert produce.log_main(["--agent", "codex", "--scope", "infra", "--project", "home-server",
                             "--summary", "换成 restic 备份", "--fact", "NAS 只有 2TB",
                             "--decision", "备份工具=restic", "--why", "去重省空间", "--alt", "borg",
                             "--decision", "保留期=30 天",
                             "--knowledge", "rsync 不去重，增量会膨胀", "--next", "验证恢复"]) == 0
    files = list(config.settings().path("logs").glob("*.jsonl"))
    event = json.loads(files[0].read_text().splitlines()[0])
    assert event["schema_version"] == "agent_trace_v1" and event["event_id"].startswith("codex_")
    assert event["ts"].endswith(config.settings().tz_text) and event["next_actions"] == ["验证恢复"]
    assert event["facts"] == ["NAS 只有 2TB"] and event["knowledge"] == ["rsync 不去重，增量会膨胀"]
    assert event["decisions"] == [{"topic": "备份工具", "decision": "restic", "rationale": "去重省空间",
                                   "alternatives": "borg"}, {"topic": "保留期", "decision": "30 天"}]
    validate.consume(files[0].stem)                      # 系统侧随后把 next 变成提案
    assert produce.load_inbox()[0]["text"] == "验证恢复"


def test_log_rejects_invalid_and_duplicates(home, capsys):
    assert produce.log_main(["--agent", "codex", "--summary", "缺 scope 和 project"]) == 2
    assert not list(config.settings().path("logs").glob("*.jsonl"))          # 不合规：一行都不写
    event = {"agent": "a", "scope": "personal", "project": "p", "summary": "s", "event_id": "a_fixed",
             "ts": "2026-01-15T10:00:00+08:00"}
    assert produce.log_main(["--json", json.dumps(event)]) == 0
    assert produce.log_main(["--json", json.dumps(event)]) == 2
    assert "duplicate_event_id" in capsys.readouterr().err


def test_propose_and_inbox_lifecycle(home):
    item = produce.propose("codex", "下周验证一次完整恢复", "P1", "infra", "home-server")
    produce.propose("assistant", "整理照片", "P3", "personal")
    assert [i["status"] for i in produce.load_inbox()] == ["proposed", "proposed"]
    assert produce.inbox_main(["--accept", item["id"], "--p", "P0", "--note", "本周做"]) == 0
    accepted = [i for i in produce.load_inbox() if i["status"] == "accepted"]
    assert accepted[0]["p"] == "P0" and accepted[0]["note"] == "本周做" and "resolved_at" in accepted[0]
    assert produce.inbox_main(["--reject", "no-such-id"]) == 2
    with pytest.raises(ValueError):
        produce.propose("codex", "x", "P9")


def test_concurrent_appends_do_not_lose_lines(home):
    """20 个进程同时 log + propose，行数必须一条不少、每行都是完整 JSON。"""
    cfg = home / "config.yaml"
    cfg.write_text(f"home: {home}\n")
    env = {**os.environ, "MEMVAULT_CONFIG": str(cfg), "PYTHONPATH": str(REPO)}
    procs = []
    for i in range(10):
        procs.append(subprocess.Popen([sys.executable, "-m", "memvault", "log", "--agent", f"a{i}", "--scope",
                                       "infra", "--project", "p", "--summary", f"task {i}"], env=env,
                                      stdout=subprocess.DEVNULL))
        procs.append(subprocess.Popen([sys.executable, "-m", "memvault", "propose", "--agent", f"a{i}",
                                       f"todo {i}"], env=env, stdout=subprocess.DEVNULL))
    assert all(p.wait(timeout=60) == 0 for p in procs)
    lines = [l for f in (home / "data" / "logs").glob("*.jsonl") for l in f.read_text().splitlines()]
    inbox = (home / "todos" / "inbox.jsonl").read_text().splitlines()
    assert len(lines) == 10 and len(inbox) == 10
    assert all(json.loads(l) for l in lines + inbox)


def test_log_enforces_structured_decisions(home, capsys):
    base = {"agent": "a", "scope": "infra", "project": "p", "summary": "s"}
    assert produce.log_main(["--json", json.dumps({**base, "decisions": ["纯字符串决策"]})]) == 2
    assert "decisions_must_be_objects" in capsys.readouterr().err
    assert produce.log_main(["--json", json.dumps({**base, "decisions": [{"topic": "t"}]})]) == 2
    assert produce.log_main(["--json", json.dumps({**base, "facts": [""]})]) == 2
    with pytest.raises(SystemExit):
        produce.log_main(["--agent", "a", "--why", "没有前置决策"])
    with pytest.raises(SystemExit):
        produce.log_main(["--agent", "a", "--decision", "缺等号"])
    assert not list(config.settings().path("logs").glob("*.jsonl"))
