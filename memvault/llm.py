"""OpenAI 兼容的 chat completions 调用（提取阶段专用）。

管线固定使用 config 里 llm 段的模型和端点，不跟随其他 agent 的默认模型漂移；
密钥只从 llm.api_key_env 指定的环境变量读取，避免把别家的 key 发给这个端点。
"""
import re
import sys

from .config import settings


def call_llm(prompt, system=None):
    import requests
    cfg = settings()["llm"]
    api_key = settings().secret(cfg["api_key_env"])
    if not api_key:
        raise RuntimeError(f"LLM API key is not configured (env {cfg['api_key_env']})")
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    body = {"model": cfg["model"], "messages": messages, "temperature": cfg.get("temperature", 0.1)}
    # 例如 {"reasoning_effort": "none"}：语义提取类调用关闭思考，避免思考内容挤占输出导致截断
    body.update(cfg.get("extra_body") or {})
    resp = requests.post(
        f"{settings().model_url('llm')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=body,
        allow_redirects=False,
        timeout=cfg.get("timeout", 180),
    )
    if resp.status_code != 200:
        print(f"❌ LLM API error: {resp.status_code}", file=sys.stderr)
        return None
    return resp.json()["choices"][0]["message"]["content"]


def clean_llm_json(raw):
    """json.loads 前清洗：去掉代码围栏、截取首个 {...} 块、修掉尾逗号。"""
    raw = raw.strip()
    raw = re.sub(r'^```(?:json)?\s*', '', raw)
    raw = re.sub(r'\s*```$', '', raw)
    raw = raw.strip()
    start = raw.find('{')
    end = raw.rfind('}')
    if start >= 0 and end > start:
        raw = raw[start:end + 1]
    raw = re.sub(r',\s*}', '}', raw)
    raw = re.sub(r',\s*]', ']', raw)
    return raw
