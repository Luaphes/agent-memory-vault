"""管线共享：ChromaDB 客户端 + OpenAI 兼容 embedding + JSON 进度文件。

被 embed-vault / embed-logs / query / refresh-memory 复用。
  - get_chroma_collection: get → create 兜底（cosine 空间）
  - embed_texts: 非 200 打印 stderr 并返回 []（调用方负责重试/降级）
  - tracker: JSON 文件读写，0o600 权限
"""
import json
import os
import sys
from datetime import datetime

from .config import settings


def get_chroma_collection(name="vault"):
    """获取集合，不存在则创建（cosine 空间）。"""
    import chromadb
    from chromadb.config import Settings as ChromaSettings
    client = chromadb.PersistentClient(
        path=str(settings().path("chroma")),
        settings=ChromaSettings(anonymized_telemetry=False),
    )
    try:
        return client.get_collection(name)
    except Exception:
        return client.create_collection(name=name, metadata={"hnsw:space": "cosine"})


def embed_texts(texts):
    """批量嵌入；API 失败时打印错误并返回 []。"""
    if not texts:
        return []
    import requests
    cfg = settings()["embedding"]
    resp = requests.post(
        f"{settings().model_url('embedding')}/embeddings",
        headers={"Authorization": f"Bearer {settings().secret(cfg['api_key_env'])}",
                 "Content-Type": "application/json"},
        json={"model": cfg["model"], "input": texts, "encoding_format": "float"},
        allow_redirects=False,
        timeout=cfg.get("timeout", 30),
    )
    if resp.status_code != 200:
        print(f"❌ Embedding API error: {resp.status_code}", file=sys.stderr)
        return []
    return [d["embedding"] for d in resp.json()["data"]]


def embed_text(text):
    """单条嵌入（查询用）；失败返回 None。"""
    vecs = embed_texts([text])
    return vecs[0] if vecs else None


def load_tracker(tracker_file):
    """读取 JSON 进度文件；缺失/损坏时返回空结构。"""
    if tracker_file.exists():
        try:
            data = json.loads(tracker_file.read_text())
            if isinstance(data, dict):
                data.setdefault("processed_dates", [])
                return data
        except (json.JSONDecodeError, KeyError):
            pass
    return {"processed_dates": []}


def save_tracker(tracker_file, processed_dates, extra=None):
    tracker_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "v1",
        "processed_dates": sorted(set(processed_dates)),
        "updated_at": datetime.now().isoformat(),
    }
    if extra:
        payload.update(extra)
    with open(tracker_file, "w") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.chmod(tracker_file, 0o600)
