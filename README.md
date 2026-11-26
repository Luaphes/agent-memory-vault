# agent-memory-vault

**多 agent 共享记忆管线**：所有 agent 和聊天消息统一留痕 → 每晚用 LLM 提取一次知识 → 向量索引 → 生成一份短期共享记忆。
小机器（2 核 2G）上用 cron 就能跑，不需要常驻服务。

*A shared-memory pipeline for multiple AI agents: unified event logs → one nightly LLM extraction with provenance → vector index → a small shared-memory cache. Cron-driven, runs on a 2-core / 2 GB box.*

## 解决什么问题

你同时用好几个 agent（终端里的 coding agent、聊天机器人、手机上的助手……）时，每个 agent 都只记得自己那一段。
这套管线让它们共用一份记忆：

- **白天各自干活，只管写**：完成任务追加一行留痕，发现待办写一条提案。
- **夜里统一消化**：校验、提取事实 / 决策 / 知识，每条都能追溯到原始事件。
- **第二天谁都能查**：先看本地记忆，再看共享缓存，再做语义检索，最后关键词兜底；都没有就直说没有。

## 架构

```text
agent 留痕 ─────────────┐
聊天消息 ─ collect ─ raw-to-log ─┴─▶ logs/*.jsonl ─┬─ validate ─▶ quarantine / changelog / 待办提案
                                                  ├─ embed-logs ─▶ 向量索引（事件）
                                                  └─ extract（LLM，每晚一次）
                                                        └─▶ vault.db（L1）
                                                              ├─ embed-vault ─▶ 向量索引（知识，L2）
                                                              └─ refresh-memory ─▶ shared-memory.md（L3）
```

- [docs/architecture.md](docs/architecture.md)：数据流、三层存储、夜间时间表
- [docs/protocol.md](docs/protocol.md)：agent 怎么写留痕、提待办、查记忆（接入协议 + 铁律）
- [docs/design-decisions.md](docs/design-decisions.md)：每条约束背后的真实问题

## 快速开始

```bash
git clone <this repo> && cd agent-memory-vault
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

mkdir -p ~/.memvault && cp config.example.yaml ~/.memvault/config.yaml
# 编辑 ~/.memvault/config.yaml：llm / embedding 的 base_url 与 model，聊天数据源路径（可选）
export MEMVAULT_LLM_API_KEY=...      # 提取用的 chat 模型
export MEMVAULT_EMBED_API_KEY=...    # embedding 模型

.venv/bin/python -m memvault init
```

试跑样例数据：

```bash
cp examples/events.sample.jsonl ~/.memvault/data/logs/2026-01-15.jsonl
.venv/bin/python -m memvault validate --date 2026-01-15
.venv/bin/python -m memvault extract  --date 2026-01-15
.venv/bin/python -m memvault embed-vault
.venv/bin/python -m memvault query "备份方案"
```

上线：参考 [deploy/crontab.example](deploy/crontab.example)，每个任务用 `deploy/run-job.sh` 包一层（monitor 依赖它写的运行标记）。

## 命令

| 命令 | 频率 | 作用 |
|---|---|---|
| `init` | 一次 | 建目录和数据库 |
| `collect` | 每 30 分钟 | 聊天机器人消息库 → raw-input |
| `validate` | 每 30 分钟 | 日志校验、隔离、changelog、待办提案 |
| `raw-to-log` | 每晚 | raw-input → 统一事件 |
| `extract` | 每晚 | 事件 → 知识条目（LLM） |
| `embed-logs` / `embed-vault` | 每晚 | 建向量索引（幂等） |
| `refresh-memory` | 每晚 | 生成 shared-memory.md |
| `query` | 随时 | 语义检索，自动降级关键词 |
| `monitor` | 每天早上 | 检查夜间环节，异常才推送（stdout 或飞书卡片） |

## 接入一个新数据源

下游只认 `logs/*.jsonl` 里的 `agent_trace_v1` 事件。接新来源有两种方式：

1. 让 agent 直接按 [protocol.md](docs/protocol.md) 的格式追加事件（最简单）。
2. 写一个采集器，把原始数据转成 `raw-input/YYYY-MM-DD/*.md` 或直接转成事件，参考 `memvault/collect.py`。它适配的是把消息存在 `messages(+sessions)` 表里的聊天机器人 SQLite，比如 Hermes Agent 的 profile 数据库。

## 依赖与模型

- Python 3.10+，`pyyaml`、`requests`、`chromadb`
- 任意 OpenAI 兼容的 chat 接口（提取）和 `/embeddings` 接口（向量化，原部署用 bge-m3）
- 密钥只从环境变量读取，配置文件里只写环境变量名

## 测试

```bash
.venv/bin/pip install pytest && .venv/bin/python -m pytest -q
```

离线测试覆盖：事件校验、raw-to-log 的确定性 ID、validate 的隔离 / changelog / 提案、
extract 的来源绑定与幂等、编造来源时整批拒绝，以及 monitor 的日志解析。

## 来历

这套管线最早长在一个个人的多 agent 环境里：Hermes Agent 做主脑，配合几个 coding agent，再加飞书消息作为输入，
从 2026 年 7 月开始在一台 2 核 2G 的云主机上每天运行。这里是把它从原环境剥离出来、去掉个人数据和环境细节后的抽象版本。
