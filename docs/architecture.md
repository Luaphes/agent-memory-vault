# 架构：统一留痕 → 夜间提取 → 三层存储

## 一句话

所有数据源（agent 工作留痕、聊天消息、未来的任何来源）先统一成同一种事件格式写进 `logs/`，
每天夜里**只做一次** LLM 提取，产出带来源引用的知识条目；再分别建向量索引、刷新共享记忆。

## 为什么要「先统一成日志」

早期版本有三条各自为政的写入路径：agent 留痕、飞书消息、对话 session 各自调用一次 LLM 提取，
prompt 不同、来源字段缺失、搜索时还得猜「该搜知识库还是翻日志」。统一之后：

| 维度 | 统一前 | 统一后 |
|---|---|---|
| 写入路径 | 3 条 | 1 条：全部写 `logs/YYYY-MM-DD.jsonl` |
| LLM 提取 | 3 次（不同时间、不同 prompt） | 每天 1 次离线批处理 |
| 知识来源 | 模糊 | 每条都带 `trace_id / agent / scope / project` |
| 搜索 | 先搜知识库，搜不到凭猜测翻日志 | 知识搜 vault，事件搜 log_entries，场景分明 |

## 数据流

```text
 数据源                    统一事件层                    知识层
 ─────────                ───────────                  ───────
 agent 完成任务 ─ memvault log ─┐
                         ├──▶ logs/YYYY-MM-DD.jsonl ──┬──▶ embed-logs ──▶ 向量索引 log_entries
 聊天机器人消息库         │      (agent_trace_v1)       │                   （按事件语义回溯）
   └─ collect ─▶ raw-input/ ─ raw-to-log ─┘            │
                                                       ├──▶ validate（每 30 分钟）
                                                       │     ├─ 不合规 → quarantine/
                                                       │     ├─ business/可上报 → changelog/
                                                       │     └─ next_actions → todos/inbox.jsonl（提案）
                                                       │
                                                       └──▶ extract（每晚，LLM 一次）
                                                              └─▶ vault 三表（L1）
                                                                    ├─ embed-vault ──▶ 向量索引 vault（L2）
                                                                    └─ refresh-memory ─▶ shared-memory.md（L3）

 引用桥：vault 条目 ──trace_id──▶ logs 原始事件 ──agent/ts/scope──▶ 谁、何时、哪个领域
```

## 三层存储

| 层 | 存储 | 内容 | 更新 | 定位 |
|---|---|---|---|---|
| L1 | SQLite `vault.db` | 全部知识条目（facts / decisions / knowledge）+ 提取运行记录 | 每晚提取 | 全量库，唯一事实来源 |
| L2 | ChromaDB | L1 条目的语义向量；另有 log_entries 存事件向量 | 每晚幂等回填 | 长期语义记忆 |
| L3 | `shared-memory.md` | 高频知识 top-N 快照 | 每晚全量覆盖 | 短期缓存，agent 低成本读取 |

L3 每晚全量覆盖是有意为之：它只是缓存。跌出 top-N 的条目仍能被 L2 语义检索或 L1 关键词兜底找回。
真正不可丢的东西（用户偏好、关键决策）应固化在各 agent 自己的长期记忆里。

## 夜间时间表（默认）

| 时间 | 环节 | 说明 |
|---|---|---|
| 每 30 分钟 | collect | 聊天库 → raw-input |
| 每 30 分钟 | validate | 日志校验、隔离、changelog、待办提案 |
| 03:00 | raw-to-log | 前一天的 raw-input → logs |
| 03:05 | extract | 前一天的 logs → vault（成功后顺手刷新 L2/L3） |
| 03:15 | embed-logs | 前一天的事件 → log_entries |
| 03:25 | embed-vault | **兜底**：全量幂等回填 L2 |
| 03:30 | refresh-memory | **兜底**：刷新 L3 |
| 07:00 | monitor | 检查上面的夜间环节，异常才推送 |

03:25 / 03:30 是兜底，不是主刷新：extract 写入后会立即刷新；如果那次刷新因网络失败、
或者某天没有新条目跳过了刷新，兜底任务保证当天的知识最晚第二天早上能被检索到。
