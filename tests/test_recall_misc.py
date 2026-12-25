"""读取侧命令、远程转发、导入、采集过滤、共享记忆去重。"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from memvault import __main__ as cli
from memvault import collect, config, memory, migrate, recall, store

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture()
def home(tmp_path):
    config.reset(config.Settings(config._merge(config.DEFAULTS, {"home": str(tmp_path)})))
    store.init_db()
    yield tmp_path
    config.reset(None)


def _seed_logs():
    logs = config.settings().path("logs")
    logs.mkdir(parents=True, exist_ok=True)
    shutil.copy(EXAMPLES / "events.sample.jsonl", logs / "2026-01-15.jsonl")


def test_show_follows_trace_id_to_full_event(home, capsys):
    _seed_logs()
    assert recall.show_main(["codex_20260115_101200_a1b2c3"]) == 0
    event = json.loads(capsys.readouterr().out)
    assert event["knowledge"] == ["rsync 不做去重，增量备份会随时间膨胀"]
    assert recall.show_main(["nope_20260115_000000_000000"]) == 1


def test_grep_and_memory_filter(home, capsys):
    _seed_logs()
    recall.grep_main(["restic"])
    out = capsys.readouterr().out
    assert "codex_20260115_101200_a1b2c3" in out and "assistant_" not in out
    config.settings().path("shared_memory").write_text(
        "# x\n\n| 类型 | 内容 |\n|------|------|\n| fact | 用户偏好先结论 |\n| decision | 备份改用 restic |\n")
    recall.memory_main(["RESTIC"])
    assert capsys.readouterr().out.strip() == "| decision | 备份改用 restic |"
    recall.memory_main(["不存在的词"])
    assert "memvault query" in capsys.readouterr().out


@pytest.mark.parametrize("target", ["logs", "all"])
def test_keyword_never_falls_through_to_semantic_search(home, target, monkeypatch):
    from memvault import query

    monkeypatch.setattr(query, "vector_search", lambda *a, **kw: pytest.fail("unexpected semantic search"))
    with pytest.raises(SystemExit) as exc:
        query.main(["example", "--keyword", "--target", target])
    assert exc.value.code == 2


def test_remote_mode_forwards_over_ssh(home, monkeypatch):
    calls = []
    monkeypatch.setenv("MEMVAULT_REMOTE", "memhost:/srv/amv/bin/memvault")
    monkeypatch.setattr(cli.subprocess, "call", lambda argv: calls.append(argv) or 0)
    assert cli.main(["log", "--agent", "codex", "--summary", "it's \"quoted\""]) == 0
    assert calls[0][:2] == ["ssh", "memhost"]
    assert calls[0][2] == "/srv/amv/bin/memvault log --agent codex --summary 'it'\"'\"'s \"quoted\"'"


def test_import_vault_is_idempotent(home, tmp_path):
    src = tmp_path / "export"
    src.mkdir()
    (src / "vault_facts.jsonl").write_text(json.dumps(
        {"id": 7, "content": "旧事实", "extracted_at": 1.0, "scope": "personal", "active": 1,
         "legacy_only_column": "ignored"}, ensure_ascii=False) + "\n")
    (src / "vault_extract_runs.jsonl").write_text(json.dumps(
        {"target_date": "2026-01-01", "input_sha256": "x", "extractor_version": "v3", "event_count": 1,
         "batch_count": 1, "item_count": 1, "completed_at": 1.0}) + "\n")
    assert migrate.import_dir(src) == {"vault_facts": {"added": 1, "skipped": 0},
                                       "vault_extract_runs": {"added": 1, "skipped": 0}}
    assert migrate.import_dir(src)["vault_facts"] == {"added": 0, "skipped": 1}
    conn = sqlite3.connect(store.db_path())
    assert conn.execute("SELECT id, content FROM vault_facts").fetchall() == [(7, "旧事实")]
    conn.close()


def test_collect_skips_bot_cron_sessions(home, tmp_path):
    db = tmp_path / "bot.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT, title TEXT, source TEXT);
        CREATE TABLE messages (session_id TEXT, role TEXT, content TEXT, timestamp REAL);
        INSERT INTO sessions VALUES ('s1', NULL, 'feishu'), ('cron_daily', NULL, 'feishu');
        INSERT INTO messages VALUES ('s1', 'user', '真实的用户消息', 1768440600),
                                    ('cron_daily', 'user', '定时任务触发词', 1768440700),
                                    ('s1', 'assistant', '机器人回复', 1768440800),
                                    ('s1', 'user', '/help', 1768440900);""")
    conn.commit()
    conn.close()
    config.settings().data["sources"]["chat_db"]["path"] = str(db)
    assert collect.run() == 0
    files = list(config.settings().path("raw_input").rglob("*.md"))
    assert len(files) == 1 and "真实的用户消息" in files[0].read_text()
    assert collect.run() == 0                                    # 游标生效，不重复归档
    assert len(list(config.settings().path("raw_input").rglob("*.md"))) == 1


def test_refresh_memory_dedupes(home, monkeypatch):
    import memvault.memory as m
    monkeypatch.setattr(m, "get_chroma_collection", lambda name: (_ for _ in ()).throw(RuntimeError("no chroma")))
    conn = sqlite3.connect(store.db_path())
    for i in range(3):
        conn.execute("INSERT INTO vault_facts(content, extracted_at, scope, active) VALUES (?, ?, 'personal', 1)",
                     ("用户偏好：先结论后理由", float(i)))
    conn.commit()
    conn.close()
    assert memory.refresh() == 0
    rows = [l for l in config.settings().path("shared_memory").read_text().splitlines() if l.startswith("| fact")]
    assert rows == ["| fact | 用户偏好：先结论后理由 |"]
