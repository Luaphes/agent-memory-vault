# agent-memory-vault

**多 agent 共享记忆管线**：白天各个 agent 和聊天消息统一留痕，夜里用 LLM 提取一次知识，随时可以检索。
小机器（2 核 2G）上用 cron 就能跑，不需要常驻服务。

*A shared-memory pipeline for multiple AI agents: agents log their work and propose todos during the day; one nightly LLM pass extracts facts / decisions / knowledge with provenance; any agent can query it later. Cron-driven, runs on a 2-core / 2 GB box.*

## 解决什么问题

你同时用好几个 agent（终端里的 coding agent、聊天机器人、手机上的助手……）时，每个 agent 都只记得自己那一段。
这套管线把它们接到同一份记忆上，分成三段：

| 阶段 | 谁在做 | 命令 |
|---|---|---|
| **日间生产** | agent 完成任务就留痕，发现待办就提案 | `log` · `propose` |
| | 系统每 30 分钟采集聊天消息、校验日志、把下一步转成提案 | `collect` · `validate` |
| | 人或总控 agent 收口提案，接受的就是正式待办 | `inbox` |
| **夜间消费** | 转日志 → LLM 提取（每条绑定来源）→ 建向量索引 → 刷新共享记忆 → 早上体检 | `raw-to-log` · `extract` · `embed-logs` · `embed-vault` · `refresh-memory` · `monitor` |
| **随时读取** | 本地记忆 → 共享缓存 → 语义检索 → 原始事件回溯 → 都没有就直说没有 | `memory` · `query` · `show` · `grep` |

## 架构

```text
 日间生产                                   夜间消费                          随时读取
 ────────                                  ────────                          ────────
 agent ── memvault log ─────┐
 agent ── memvault propose ─┼─▶ todos/inbox.jsonl ◀── memvault inbox（收口）
                            │
 聊天库 ─ collect ─ raw-input ─ raw-to-log ─┐
                                           ▼
                            logs/*.jsonl（统一事件）
                              ├─ validate（每 30 分钟）─▶ quarantine / changelog / 提案
                              ├─ embed-logs ─▶ 向量索引（事件）────────────────┐
                              └─ extract（LLM，每晚一次）                       │
                                   └─▶ vault.db（L1）                          ├─▶ memvault query
                                         ├─ embed-vault ─▶ 向量索引（知识，L2）─┘
                                         └─ refresh-memory ─▶ shared-memory.md（L3）─▶ cat
```

- [docs/architecture.md](docs/architecture.md)：数据流、三层存储、夜间时间表
- [docs/protocol.md](docs/protocol.md)：agent 接入协议与铁律
- [docs/design-decisions.md](docs/design-decisions.md)：每条约束背后的真实问题
- [templates/AGENTS.md](templates/AGENTS.md)：放到记忆主机上、新 agent 一读就会用的接入说明
- [skills/](skills/)：三份可直接装进 agent 的 skill
  - `memvault-trace`：留痕怎么写（事实 / 决策 / 知识 / 待办）
  - `memvault-recall`：按层召回的 SOP（按意图选入口、知识→原文回溯、不编造）
  - `memvault-ops`：管线运维与排障

## 快速开始

```bash
git clone <this repo> && cd agent-memory-vault
python3 -m venv .venv && .venv/bin/pip install -e .    # 安装后有 memvault 命令；或 pip install -r requirements.txt

mkdir -p ~/.memvault && cp config.example.yaml ~/.memvault/config.yaml
# 编辑 ~/.memvault/config.yaml：llm / embedding 的 base_url 与 model；聊天数据源路径（可选）
export MEMVAULT_LLM_API_KEY=...      # 提取用的 chat 模型
export MEMVAULT_EMBED_API_KEY=...    # embedding 模型

bin/memvault init
```

`bin/memvault` 会自动使用仓库里的 `.venv`，从任何目录、或通过 ssh 远程都能直接调用。

### 白天：agent 留痕和提案

```bash
bin/memvault log --agent codex --scope infra --project home-server \
  --summary "定时备份从 rsync 改成 restic" \
  --fact "NAS 可用空间只有 2TB" \
  --decision "备份工具=restic" --why "去重后体积小" --alt "borg" \
  --knowledge "rsync 不去重，增量备份会随时间膨胀" \
  --next "下周验证一次完整恢复"

bin/memvault propose --agent codex --p P1 --project home-server "补一个恢复演练脚本"

bin/memvault inbox                         # 看待收口的提案
bin/memvault inbox --accept <id> --p P0    # 接受（正式待办：inbox --status accepted）
```

每条 trace 固定写四类：**事实** `--fact`、**决策** `--decision 主题=决策`（附 `--why` 理由、`--alt` 备选）、
**知识** `--knowledge`（根因、踩坑、why）、**待办** `--next`。夜间提取把它们当强提示直接采纳。
`log` 写入前严格校验，不合规直接报错、不写入；多个 agent 同时写有文件锁保护。

### 夜里：cron 跑消费链

参考 [deploy/crontab.example](deploy/crontab.example)，每个任务用 `deploy/run-job.sh` 包一层（monitor 依赖它写的运行标记）。手动试跑：

```bash
bin/memvault extract --date 2026-01-15 && bin/memvault embed-vault && bin/memvault refresh-memory
```

### 随时：查记忆

```bash
bin/memvault memory 备份                   # L3：共享缓存按关键词过滤
bin/memvault query "备份方案"              # L4：知识库语义检索（结果带 id:<trace_id>）
bin/memvault show <trace_id>               # L4→L5：回溯原始完整事件
bin/memvault grep restic --days 30         # L5：原始事件关键词搜索
```

完整召回规则见 [skills/memvault-recall](skills/memvault-recall/SKILL.md)。

### 其他机器上的 agent

```bash
export MEMVAULT_REMOTE=memhost:/home/you/agent-memory-vault/bin/memvault
memvault log --agent codex ...      # 和本地用法完全一样，自动经 ssh 在记忆主机执行
```

### 从旧部署迁移

把旧库每张表导出成 JSONL（`vault_facts.jsonl` 等，字段同名），然后：

```bash
bin/memvault import-vault /path/to/export --dry-run && bin/memvault import-vault /path/to/export
bin/memvault embed-vault            # 重建向量索引
```

## 接入新 agent / 新数据源

- **新 agent**：把 [templates/AGENTS.md](templates/AGENTS.md) 填好放到记忆主机上，对 agent 说一句「先读它」。
- **新数据源**：下游只认 `logs/*.jsonl` 里的 `agent_trace_v1` 事件。可以用 `memvault log --json -` 直接写入；
  也可以写一个采集器产出 `raw-input/YYYY-MM-DD/*.md`，参考 `memvault/collect.py`。它适配的是把消息存在
  `messages(+sessions)` 表里的聊天机器人 SQLite，比如 Hermes Agent 的 profile 数据库。

## 依赖与模型

- Python 3.10+，`pyyaml`、`requests`、`chromadb`
- 任意 OpenAI 兼容的 chat 接口（提取）和 `/embeddings` 接口（向量化，原部署用 bge-m3）
- 密钥只从环境变量读取，配置文件里只写环境变量名

## 测试

```bash
.venv/bin/pip install pytest && .venv/bin/python -m pytest -q
```

端到端测试会起一个本地假的 OpenAI 兼容服务，配合真实的 ChromaDB 跑通整条夜间链和语义检索（没装 chromadb 时自动跳过）。
其余离线测试覆盖：事件校验；`log` 的默认值填充、拒绝不合规和重复事件；提案的收口流程；
多进程并发追加不丢行；raw-to-log 的确定性 ID；validate 的隔离 / changelog / 提案；
extract 的来源绑定与幂等，以及编造来源时整批拒绝；monitor 的日志解析。

## 来历

这套管线最早长在一个个人的多 agent 环境里：Hermes Agent 做主脑，配合几个 coding agent，再加飞书消息作为输入，
从 2026 年 7 月开始在一台 2 核 2G 的云主机上每天运行。这里是把它从原环境剥离出来、去掉个人数据和环境细节后的抽象版本。

## License

[MIT](LICENSE)
