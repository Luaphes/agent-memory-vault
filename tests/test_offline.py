"""离线测试：不依赖网络和 ChromaDB。LLM 与向量刷新用桩函数替代。

运行：python -m pytest -q
"""
import json
import shutil
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from memvault import config, extract, raw_to_log, schema, store, validate
from memvault.llm import clean_llm_json

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
DAY = "2026-01-15"


@pytest.fixture()
def home(tmp_path):
    data = config._merge(config.DEFAULTS, {"home": str(tmp_path)})
    config.reset(config.Settings(data))
    store.init_db()
    yield tmp_path
    config.reset(None)


@pytest.mark.parametrize("source", ["argument", "environment"])
def test_missing_explicit_config_never_uses_working_directory(tmp_path, monkeypatch, source):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("home: unexpected\n")
    missing = str(tmp_path / "missing.yaml")
    monkeypatch.delenv("MEMVAULT_CONFIG", raising=False)
    if source == "environment":
        monkeypatch.setenv("MEMVAULT_CONFIG", missing)
    with pytest.raises(FileNotFoundError):
        config.load(missing if source == "argument" else None)


def test_schema_rules():
    ok = {"schema_version": "agent_trace_v1", "event_id": "x", "ts": "t", "agent": "a", "scope": "infra",
          "project": "p", "summary": "s", "status": "completed"}
    assert schema.normalize_and_validate(ok)[0] is not None
    assert schema.validate_event({**ok, "scope": "nope"}) == (False, "invalid_scope:nope")
    assert schema.validate_event({**ok, "details": "str"})[1] == "invalid_list_field:details"
    legacy = {**ok, "type": "completed"}
    legacy.pop("status")
    assert schema.normalize_and_validate(legacy)[0]["status"] == "completed"


def test_clean_llm_json():
    raw = '```json\n{"facts": [{"content": "a", "trace_id": "t"},],}\n```'
    assert json.loads(clean_llm_json(raw)) == {"facts": [{"content": "a", "trace_id": "t"}]}


def test_raw_to_log_is_deterministic_and_classifies(home):
    shutil.copytree(EXAMPLES / "raw-input", config.settings().path("raw_input"))
    assert raw_to_log.process_date(DAY) == 1
    assert raw_to_log.process_date(DAY) == 0          # 重复运行不重复写
    event = json.loads((config.settings().path("logs") / f"{DAY}.jsonl").read_text().splitlines()[0])
    assert event["scope"] == "business"               # 命中「需求」「上线」
    assert event["event_id"].startswith("lark_20260115T093005+0800_")
    assert schema.normalize_and_validate(event)[0] is not None


def test_validate_quarantine_changelog_inbox(home):
    logs = config.settings().path("logs")
    logs.mkdir(parents=True, exist_ok=True)
    shutil.copy(EXAMPLES / "events.sample.jsonl", logs / f"{DAY}.jsonl")
    validate.consume(DAY)
    q = (logs / "quarantine" / f"{DAY}.jsonl").read_text().splitlines()
    assert len(q) == 1 and "invalid_scope" in q[0]
    changelog = json.loads((config.settings().path("changelog") / f"{DAY}.json").read_text())
    assert [e["project"] for e in changelog["entries"]] == ["home-server"]   # personal 不进 changelog
    inbox = config.settings().path("todo_inbox").read_text().splitlines()
    assert len(inbox) == 1 and json.loads(inbox[0])["status"] == "proposed"
    validate.consume(DAY)                                                    # 幂等
    assert len(config.settings().path("todo_inbox").read_text().splitlines()) == 1


def _seed_logs():
    logs = config.settings().path("logs")
    logs.mkdir(parents=True, exist_ok=True)
    shutil.copy(EXAMPLES / "events.sample.jsonl", logs / f"{DAY}.jsonl")


def test_extract_binds_provenance_and_is_idempotent(home, monkeypatch):
    _seed_logs()
    reply = {"facts": [{"content": "用户偏好先结论后理由", "trace_id": "assistant_20260115_213000_d4e5f6",
                        "scope": "伪造的", "agent": "伪造的"}],
             "decisions": [{"content": "备份改用 restic", "trace_id": "codex_20260115_101200_a1b2c3"}],
             "knowledge": []}
    calls = []
    monkeypatch.setattr(extract, "call_llm", lambda p, s=None: calls.append(p) or json.dumps(reply))
    assert extract.extract_day(DAY, refresh=False) == 2
    conn = sqlite3.connect(store.db_path())
    fact = conn.execute("SELECT agent, scope, project, trace_id FROM vault_facts").fetchone()
    assert fact == ("assistant", "personal", "general", "assistant_20260115_213000_d4e5f6")  # 来源取自输入，不信模型
    assert conn.execute("SELECT event_count FROM vault_extract_runs WHERE target_date=?", (DAY,)).fetchone() == (2,)
    conn.close()
    assert extract.extract_day(DAY, refresh=False) == 0          # 同输入同版本：跳过
    with open(config.settings().path("logs") / f"{DAY}.jsonl", "a") as f:
        f.write("\n")
    assert extract.extract_day(DAY, refresh=False) == -1         # 输入变了：拒绝静默重放
    assert len(calls) == 1


def test_extract_without_vector_extra_updates_sqlite_memory(home, monkeypatch):
    from memvault import query

    _seed_logs()
    reply = {"facts": [{"content": "先结论后理由", "trace_id": "assistant_20260115_213000_d4e5f6"}],
             "decisions": [], "knowledge": []}
    monkeypatch.setattr(extract, "call_llm", lambda *args: json.dumps(reply))
    monkeypatch.setitem(sys.modules, "chromadb", None)
    assert extract.extract_day(DAY) == 1
    assert "先结论后理由" in config.settings().path("shared_memory").read_text()
    assert query.keyword_search("先结论")[0]["event_id"] == "assistant_20260115_213000_d4e5f6"


def test_vector_only_commands_explain_missing_extra(home, monkeypatch, capsys):
    from memvault import __main__ as cli

    monkeypatch.delenv("MEMVAULT_REMOTE", raising=False)
    monkeypatch.setitem(sys.modules, "chromadb", None)
    for name in ("embed-vault", "embed-logs"):
        assert cli.main([name]) == 2
        assert "[vector]" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["query", "example", "--target", "logs"])
    assert "[vector]" in capsys.readouterr().err


def test_placeholder_endpoints_never_receive_data(home, monkeypatch):
    from memvault import embed, llm

    monkeypatch.setenv("MEMVAULT_LLM_API_KEY", "test")
    monkeypatch.setattr("requests.post", lambda *a, **kw: pytest.fail("unexpected model request"))
    with pytest.raises(RuntimeError, match="base_url"):
        llm.call_llm("example")
    with pytest.raises(RuntimeError, match="base_url"):
        embed.embed_text("example")


def test_model_errors_do_not_print_response_body(home, monkeypatch, capsys):
    from types import SimpleNamespace
    from memvault import embed, llm

    for section in ("llm", "embedding"):
        config.settings()[section]["base_url"] = "http://127.0.0.1"
    monkeypatch.setenv("MEMVAULT_LLM_API_KEY", "test")
    response = SimpleNamespace(status_code=400, text="private input echoed back")
    monkeypatch.setattr("requests.post", lambda *a, **kw: response)
    assert llm.call_llm("example") is None
    assert embed.embed_texts(["example"]) == []
    err = capsys.readouterr().err
    assert err.count("400") == 2 and "private input" not in err


def test_extract_rejects_unknown_trace_id_and_writes_nothing(home, monkeypatch):
    _seed_logs()
    bad = {"facts": [{"content": "编造的", "trace_id": "not_in_batch"}], "decisions": [], "knowledge": []}
    monkeypatch.setattr(extract, "call_llm", lambda p, s=None: json.dumps(bad))
    assert extract.extract_day(DAY, refresh=False) == -1
    conn = sqlite3.connect(store.db_path())
    assert conn.execute("SELECT count(*) FROM vault_facts").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM vault_extract_runs").fetchone() == (0,)
    conn.close()


def test_monitor_parses_run_job_logs(home):
    from memvault import monitor
    today = date(2026, 1, 16)
    target = (today - timedelta(days=1)).isoformat()
    logs = config.settings().path("pipeline_logs")
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "raw-to-log.log").write_text(
        f"=== {today}T03:00:01+08:00 START raw-to-log ===\n✅ 3 events for {target}\n"
        f"=== {today}T03:00:02+08:00 END raw-to-log rc=0 ===\n")
    (logs / "embed-vault.log").write_text(
        f"=== {today}T03:25:00+08:00 START embed-vault ===\nboom\n=== {today}T03:25:09+08:00 END embed-vault rc=1 ===\n")
    assert monitor.check_job("raw-to-log", today)[0] is True
    ok, status, _ = monitor.check_job("embed-vault", today)
    assert not ok and status == "失败 rc=1"
    assert monitor.check_job("refresh-memory", today)[1] == "未执行"
