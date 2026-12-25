"""端到端：本地假 OpenAI 兼容服务（chat + embeddings）+ 真 ChromaDB，跑通夜间整条链和语义检索。

没装 chromadb 时自动跳过。embedding 用确定性的「字符哈希词袋」向量：
同样的字出现得越多越相似，足以验证索引、检索、阈值、降级这些行为，不依赖任何外部服务。
"""
import hashlib
import json
import math
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

chromadb = pytest.importorskip("chromadb")

from memvault import config, embed_logs, embed_vault, extract, memory, query, store  # noqa: E402

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
DIM = 64


def fake_vector(text):
    v = [0.0] * DIM
    for ch in text:
        if ch.strip():
            v[int(hashlib.md5(ch.encode()).hexdigest(), 16) % DIM] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/embeddings"):
            out = {"data": [{"embedding": fake_vector(t)} for t in body["input"]]}
        else:  # chat/completions：把输入事件里 agent 自己写的四类内容原样「提取」出来
            prompt = body["messages"][-1]["content"]
            events = json.loads(prompt[prompt.index("[\n"):])
            result = {"facts": [], "decisions": [], "knowledge": []}
            for e in events:
                result["facts"] += [{"content": f, "trace_id": e["event_id"]} for f in e.get("facts", [])]
                result["knowledge"] += [{"content": k, "trace_id": e["event_id"]} for k in e.get("knowledge", [])]
                result["decisions"] += [{"content": f"{d['topic']}：{d['decision']}（{d.get('rationale', '')}）",
                                         "trace_id": e["event_id"]} for d in e.get("decisions", [])]
            out = {"choices": [{"message": {"content": "```json\n" + json.dumps(result, ensure_ascii=False) + "\n```"}}]}
        raw = json.dumps(out, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/v1"
    monkeypatch.setenv("MEMVAULT_LLM_API_KEY", "test")
    monkeypatch.setenv("MEMVAULT_EMBED_API_KEY", "test")
    data = config._merge(config.DEFAULTS, {"home": str(tmp_path), "llm": {"base_url": base},
                                           "embedding": {"base_url": base},
                                           "memory": {"scopes": ["personal", "infra"]},
                                           "query": {"scopes": ["personal", "infra"], "similarity_threshold": 0.5}})
    config.reset(config.Settings(data))
    store.init_db()
    logs = config.settings().path("logs")
    logs.mkdir(parents=True)
    shutil.copy(EXAMPLES / "events.sample.jsonl", logs / "2026-01-15.jsonl")
    yield tmp_path
    server.shutdown()
    config.reset(None)


def test_nightly_chain_end_to_end(env, capsys):
    # extract：写入 vault，并顺手刷新向量索引和共享记忆
    assert extract.extract_day("2026-01-15") == 4      # 2 facts + 1 decision + 1 knowledge
    assert embed_vault.backfill() == 0                 # 兜底任务：幂等，不重复嵌入
    coll = embed_vault.get_chroma_collection("vault")
    assert coll.count() == 4
    assert embed_logs.process_date("2026-01-15") == 2  # 非法 scope 的那条不进索引
    assert embed_logs.process_date("2026-01-15") == 0

    shared = config.settings().path("shared_memory").read_text()
    assert "用户偏好：回复先给结论再给理由" in shared and "restic" in shared

    capsys.readouterr()
    query.main(["备份工具 restic"])
    out = capsys.readouterr().out
    assert "vault semantic" in out and "restic" in out and "id:codex_20260115_101200_a1b2c3" in out

    query.main(["备份", "--target", "logs"])
    assert "logs semantic" in capsys.readouterr().out

    query.main(["完全无关的天文学问题 xyz"])
    out = capsys.readouterr().out
    assert "low confidence" in out or "keyword" in out or "No results" in out   # 低相似度不会冒充高置信


def test_log_search_respects_configured_scopes(env, capsys):
    assert embed_logs.process_date("2026-01-15") == 2
    config.settings()["query"]["scopes"] = ["personal"]
    capsys.readouterr()
    for target in ("logs", "all"):
        assert query.main(["备份 restic", "--target", target]) == 0
        out = capsys.readouterr().out
        assert "assistant_20260115_213000_d4e5f6" in out
        assert "codex_20260115_101200_a1b2c3" not in out

    config.settings()["query"]["scopes"] = ["personal", "infra"]
    assert query.main(["备份 restic", "--target", "logs"]) == 0
    assert "codex_20260115_101200_a1b2c3" in capsys.readouterr().out


def test_diagnostic_query_uses_vault_filters(env, capsys):
    extract.extract_day("2026-01-15")
    config.settings()["query"]["scopes"] = ["personal"]
    capsys.readouterr()
    assert embed_vault.test_query("备份工具 restic") == 0
    out = capsys.readouterr().out
    assert "用户偏好" in out and "restic" not in out


def test_soft_deleted_entries_leave_recall(env, capsys):
    extract.extract_day("2026-01-15")
    conn = store.connect()
    conn.execute("UPDATE vault_decisions SET active = 0")
    conn.commit()
    conn.close()
    embed_vault.backfill()                              # 只修元数据，不重新嵌入
    memory.refresh()
    assert "restic（" not in config.settings().path("shared_memory").read_text()
