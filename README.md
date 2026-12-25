# agent-memory-vault

**换一个 agent，还能查到上次为什么这么决定吗？**

比如，昨天的编程助手把备份工具从 rsync 换成了 restic。今天接手的助手可以查到当时的理由、备选方案和待办，还能沿着 `trace_id` 找回原始记录。

*Shared memory for AI agents. Log a decision in one session, find it in another, and follow the result back to the original event.*

## 先试一次，无需 API Key

在 macOS 或 Linux 上使用 Python 3.10+。以下示例只安装命令行演示需要的 PyYAML，用临时目录写入一条模拟记录，不连接聊天库或模型。

```bash
git clone https://github.com/Luaphes/agent-memory-vault.git
cd agent-memory-vault
python3 -m venv .venv
.venv/bin/python -m pip install 'pyyaml>=6'

(
  set -e
  unset MEMVAULT_REMOTE
  demo=$(mktemp -d)
  export MEMVAULT_CONFIG="$demo/config.yaml"
  printf 'home: "%s"\n' "$demo" > "$MEMVAULT_CONFIG"
  bin/memvault init
  id=$(bin/memvault log --agent builder --scope personal --project demo \
    --summary "备份工具从 rsync 换成 restic" \
    --decision "备份工具=restic" --why "减少重复存储" --alt "继续使用 rsync" \
    --next "做一次恢复演练")
  bin/memvault grep restic
  bin/memvault show "$id"
)
```

`grep` 会列出摘要和事件 ID，`show` 会显示完整记录，其中包含理由「减少重复存储」。退出括号里的子 shell 后，临时配置不再生效。想试语义检索，可以直接运行下方的端到端测试。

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

## 接入自己的数据

以下步骤从仓库根目录开始，沿用上面的虚拟环境。默认安装支持记录、待办、聊天模型提取、SQLite 关键词搜索和共享摘要。

```bash
.venv/bin/python -m pip install -e .

mkdir -p -m 700 ~/.memvault
export MEMVAULT_CONFIG="$HOME/.memvault/config.yaml"
test -e "$MEMVAULT_CONFIG" || cp config.example.yaml "$MEMVAULT_CONFIG"
bin/memvault init
```

`bin/memvault` 自动使用仓库里的 `.venv`。要运行 `extract`，先在配置里设置可信的 `llm.base_url` 和 `llm.model`，通过环境变量 `MEMVAULT_LLM_API_KEY` 提供密钥。示例中的占位地址不会收到请求。

### 可选的本地向量索引

默认不安装 ChromaDB。安装前请查阅 [ChromaDB 服务端安全公告](https://github.com/advisories/GHSA-f4j7-r4q5-qw2c) 和 [orjson 安全公告](https://github.com/advisories/GHSA-x24x-6cph-g679)。本项目使用本机 `PersistentClient`，无需启动 Chroma 服务。仅使用自己创建的索引和可信数据，不要将服务暴露到网络。

```bash
.venv/bin/python -m pip install --prefer-binary -e '.[vector]'
```

配置 `embedding.base_url`、`embedding.model` 和环境变量 `MEMVAULT_EMBED_API_KEY`。语义检索会把查询交给这个端点。要完全留在本机，请使用本地模型或下方的关键词检索。

### 数据会去哪里

- **本地存储**。默认数据目录为 `~/.memvault`。使用同一目录的 agent 应相互信任。`query.scopes` 和 `memory.scopes` 控制检索与摘要，不能提供用户之间的权限隔离。`grep` 和 `show` 直接读取原始日志。
- **外部调用**。`extract` 会把合规事件的摘要、详情等发给配置的聊天模型。向量化和语义检索会把相应文本或查询发给 embedding 服务。接入真实消息前先确认授权、端点和服务商的数据保留方式。仅做本地查询时，使用 `query --keyword` 搜知识库，使用 `grep` 搜原始事件。
- **配置与清理**。用 `MEMVAULT_CONFIG` 指向可信配置。指定的文件缺失时，程序会停止。未指定时会优先读取当前目录的 `config.yaml`。停用知识条目只影响后续召回，删除数据还需核对原始输入、事件、待办、SQLite、向量库、共享摘要和备份。

### 白天：agent 留痕和提案

```bash
bin/memvault log --agent codex --scope personal --project home-server \
  --summary "定时备份从 rsync 改成 restic" \
  --fact "NAS 可用空间只有 2TB" \
  --decision "备份工具=restic" --why "去重后体积小" --alt "borg" \
  --knowledge "rsync 不去重，增量备份会随时间膨胀" \
  --next "下周验证一次完整恢复"

proposal=$(bin/memvault propose --agent codex --p P1 --scope personal --project home-server "补一个恢复演练脚本")

bin/memvault inbox                         # 看待收口的提案
bin/memvault inbox --accept "$proposal" --p P0  # 接受刚才的提案
```

每条 trace 固定写四类：**事实** `--fact`、**决策** `--decision 主题=决策`（附 `--why` 理由、`--alt` 备选）、
**知识** `--knowledge`（根因、踩坑、why）、**待办** `--next`。夜间提取把它们当强提示直接采纳。
`log` 写入前严格校验，不合规直接报错、不写入；多个 agent 同时写有文件锁保护。

### 夜里：cron 跑消费链

默认处理昨天的日志。提取成功后会刷新共享摘要。如果安装了向量依赖，还会更新知识库索引。

```bash
bin/memvault extract
```

[定时任务样例](deploy/crontab.example) 包含向量索引任务。使用基础版时，跳过 `embed-logs` 和 `embed-vault`，同时从配置的 `monitor.jobs` 中移除这两项。保留 `deploy/run-job.sh`，监控会读取它写的运行标记。

### 随时：查记忆

```bash
bin/memvault memory 备份                   # L3：共享缓存按关键词过滤
bin/memvault query --keyword "restic"      # 本地查知识库
bin/memvault query "备份方案"              # 安装向量依赖后使用语义检索，默认回退到关键词
# bin/memvault show "替换为上一步返回的事件 ID"  # 回溯原始完整事件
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

- Python 3.10+，`pyyaml`、`requests`，向量检索另需 `chromadb`
- 任意 OpenAI 兼容的 chat 接口（提取）和 `/embeddings` 接口（向量化，原部署用 bge-m3）
- 密钥通过环境变量或本机私有的 `env_file` 提供，配置文件里只写环境变量名和文件路径

## 测试

```bash
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest -q
```

要同时跑向量检索测试，先按上方说明安装 `.[vector]`。端到端测试使用本地模拟的 OpenAI 兼容服务和真实的 ChromaDB，不需要 API 密钥。未安装 ChromaDB 时，pytest 会跳过该测试模块。

其余离线测试覆盖：事件校验；`log` 的默认值填充、拒绝不合规和重复事件；提案的收口流程；
多进程并发追加不丢行；raw-to-log 的确定性 ID；validate 的隔离 / changelog / 提案；
extract 的来源绑定与幂等，以及编造来源时整批拒绝；monitor 的日志解析。

## 来历

这套管线最早长在一个个人的多 agent 环境里：Hermes Agent 做主脑，配合几个 coding agent，再加飞书消息作为输入，
从 2026 年 7 月开始在一台 2 核 2G 的云主机上每天运行。这里是把它从原环境剥离出来、去掉个人数据和环境细节后的抽象版本。

## License

[MIT](LICENSE)
