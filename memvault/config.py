"""配置加载：所有路径、模型端点、关键词都来自 config.yaml，密钥只从环境变量读取。

查找顺序：
  1. 环境变量 MEMVAULT_CONFIG 指定的文件
  2. 当前目录 ./config.yaml
  3. ~/.memvault/config.yaml
未指定路径且找不到默认配置时使用内置默认值。显式指定的文件缺失时停止。
"""
import copy
import os
from datetime import timedelta, timezone
from pathlib import Path

import yaml

DEFAULTS = {
    "home": "~/.memvault",
    "timezone": "+08:00",
    "env_file": None,
    "paths": {
        "db": "vault.db",
        "logs": "data/logs",
        "raw_input": "data/raw-input",
        "changelog": "data/changelog",
        "chroma": "data/chromadb",
        "todo_inbox": "todos/inbox.jsonl",
        "shared_memory": "shared-memory.md",
        "pipeline_logs": "data/logs/pipeline",
    },
    "sources": {
        "chat_db": {
            "path": None,
            "source_label": "feishu",
            "agent": "lark",
            # 机器人自己定时任务产生的会话不是用户消息，归档进来只会变成噪音（曾导致整天 0 条可提取、监控误报）
            "skip_session_prefixes": ["cron_"],
        },
    },
    "llm": {
        "base_url": "https://api.example.com/v1",
        "model": "your-chat-model",
        "api_key_env": "MEMVAULT_LLM_API_KEY",
        "temperature": 0.1,
        "timeout": 180,
        "batch_size": 25,
        "extra_body": {},
    },
    "embedding": {
        "base_url": "https://api.example.com/v1",
        "model": "bge-m3",
        "api_key_env": "MEMVAULT_EMBED_API_KEY",
        "timeout": 30,
    },
    "classify": {
        "default_scope": "personal",
        "business_scope": "business",
        "business_keywords": ["需求", "项目", "团队", "方案", "产品", "上线", "反馈", "审批"],
        "ignore_contents": ["reaction:added:THUMBSUP", "-"],
    },
    "memory": {
        "scopes": ["personal"],
        "max_entries": 100,
        "seed_query": "用户习惯 架构设计 关键决策 知识",
    },
    "query": {
        "scopes": ["personal"],
        "similarity_threshold": 0.56,
        "reversal_keywords": [
            "此决定推翻", "该方案已废弃", "已不再适用", "替代方案", "已被取代", "不再推荐",
            "此方案已废弃", "推翻之前的", "废弃了", "superseded", "deprecated", "replaced by",
        ],
    },
    "notify": {
        "kind": "stdout",
        "feishu": {
            "app_id_env": "FEISHU_APP_ID",
            "app_secret_env": "FEISHU_APP_SECRET",
            "chat_id_env": "FEISHU_CHAT_ID",
            "base_url": "https://open.feishu.cn",
        },
    },
    "monitor": {
        "jobs": ["raw-to-log", "extract", "embed-logs", "embed-vault", "refresh-memory"],
        "require_run_record": True,
    },
}


def _merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _parse_offset(text):
    sign = -1 if text.startswith("-") else 1
    hours, minutes = text.lstrip("+-").split(":")
    return timezone(sign * timedelta(hours=int(hours), minutes=int(minutes)))


class Settings:
    def __init__(self, data, source=None):
        self.data = data
        self.source = source
        self.home = Path(os.path.expanduser(data["home"]))
        self.tz_text = data["timezone"]
        self.tz = _parse_offset(self.tz_text)
        self._env = {}
        env_file = data.get("env_file")
        if env_file:
            path = Path(os.path.expanduser(env_file))
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        self._env[k.strip()] = v.strip()

    def __getitem__(self, key):
        return self.data[key]

    def model_url(self, section):
        url = (self[section].get("base_url") or "").strip().rstrip("/")
        if not url or url == DEFAULTS[section]["base_url"]:
            raise RuntimeError(f"Configure {section}.base_url before sending model requests")
        return url

    def path(self, name):
        """config 里 paths.<name> 解析成绝对路径（相对路径基于 home）。"""
        value = Path(os.path.expanduser(self.data["paths"][name]))
        return value if value.is_absolute() else self.home / value

    def secret(self, env_name):
        """密钥只来自环境变量或 env_file，绝不写进 config.yaml。"""
        if not env_name:
            return ""
        return os.environ.get(env_name) or self._env.get(env_name, "")


_settings = None


def load(path=None):
    explicit = path or os.environ.get("MEMVAULT_CONFIG")
    candidates = [explicit] if explicit else ["config.yaml", os.path.expanduser("~/.memvault/config.yaml")]
    for candidate in candidates:
        if explicit or Path(candidate).exists():
            with open(candidate, encoding="utf-8") as f:
                return Settings(_merge(DEFAULTS, yaml.safe_load(f) or {}), source=str(candidate))
    return Settings(copy.deepcopy(DEFAULTS))


def settings():
    global _settings
    if _settings is None:
        _settings = load()
    return _settings


def reset(new=None):
    """测试用：替换全局配置。"""
    global _settings
    _settings = new
