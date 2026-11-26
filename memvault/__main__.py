"""memvault 命令入口：python -m memvault <command> [args]"""
import importlib
import sys

COMMANDS = {
    "init": None,
    "log": "produce:log_main",
    "propose": "produce:propose_main",
    "inbox": "produce:inbox_main",
    "collect": "collect",
    "raw-to-log": "raw_to_log",
    "validate": "validate",
    "extract": "extract",
    "embed-logs": "embed_logs",
    "embed-vault": "embed_vault",
    "refresh-memory": "memory",
    "query": "query",
    "monitor": "monitor",
}

USAGE = """usage: python -m memvault <command> [args]

  init            创建数据目录和 vault 数据库

  日间生产（agent 侧）
  log             完成任务后留痕（校验通过才写入）
  propose         提一条待办提案
  inbox           收口提案：列出 / --accept / --reject / --done

  日间生产（系统侧）与夜间消费
  collect         聊天库 → raw-input/（每 30 分钟）
  validate        logs 校验 + changelog + 待办提案（每 30 分钟）
  raw-to-log      raw-input → logs（每晚）
  extract         logs → vault，LLM 提取（每晚）
  embed-logs      logs → 向量索引 log_entries（每晚）
  embed-vault     vault → 向量索引 vault（每晚，幂等兜底）
  refresh-memory  向量索引 top-N → shared-memory.md（每晚）
  query           语义搜索（随时）
  monitor         夜间管线健康检查（每天早上）

配置：MEMVAULT_CONFIG=/path/to/config.yaml（默认 ./config.yaml 或 ~/.memvault/config.yaml）
"""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help") or argv[0] not in COMMANDS:
        print(USAGE)
        return 0 if argv and argv[0] in ("-h", "--help") else 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "init":
        from . import store
        from .config import settings
        for name in ("logs", "raw_input", "changelog", "chroma", "pipeline_logs"):
            settings().path(name).mkdir(parents=True, exist_ok=True, mode=0o700)
        print(f"✅ vault db ready: {store.init_db()} (config: {settings().source or 'built-in defaults'})")
        return 0
    module_name, _, func = COMMANDS[cmd].partition(":")
    module = importlib.import_module(f"memvault.{module_name}")
    return getattr(module, func or "main")(rest) or 0


if __name__ == "__main__":
    sys.exit(main())
