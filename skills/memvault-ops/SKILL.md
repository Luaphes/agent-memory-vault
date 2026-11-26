---
name: memvault-ops
description: memvault 管线运维与排障。monitor 报警、某个夜间环节失败、知识库当天没有新增、要切换模型或改夜间任务时使用。
---

# 管线运维与排障

## 先确认真实状态，再下结论

- 看运行日志的完整段落，不要只 grep 一个词：`tail -50 <pipeline_logs>/<环节>.log`，读最近 3–5 个 `START … END rc=N` 段，照抄里面真实的关键字，再去 grep。
  曾经因为 grep 的关键字和真实输出不一致，把「跑了」误判成「没跑」。
- `memvault monitor --dry-run`：逐环节判定（未执行 / 疑似卡死 / 失败 rc / 无提交记录 / 无产出）。
- 「夜间消费」专指 03:00 起的那条链：raw-to-log → extract → embed-logs → embed-vault → refresh-memory；不要和白天的 collect / validate 混为一谈。

## 常见根因

| 症状 | 根因 | 处理 |
|---|---|---|
| extract 报 404 / `model_not_found`，报错里出现别家的模型名 | 模型配置被别处改了（管线跟着其他 agent 的默认模型漂移） | 管线只读 config 里的 `llm` 段，检查它和 `MEMVAULT_LLM_API_KEY`；不要让管线复用别处的默认模型或 key |
| `ReadTimeout` / 连接错误 | 模型服务或网络波动 | 等恢复后重跑当天：`memvault extract --date YYYY-MM-DD` |
| `invalid LLM output` / JSON 解析失败 | 输出被截断，或格式偏离 | 确认 `llm.extra_body` 关闭了思考、没有设 `max_tokens`；必要时调小 `llm.batch_size` |
| `unknown trace_id` | 模型编造或改写了来源 ID | 整批按设计拒绝；换更稳的模型，或调小批次 |
| `Input or extractor version changed after completion` | 当天日志在提取完成后又被追加或修改，或者提取器升级了 | 人工确认确实需要重放，再处理；不要删运行记录图省事 |
| LLM 成功但当天 0 条 | 当天确实没有可提取内容；或者采集进来的全是机器人自己的定时任务噪音 | 看当天日志各 agent 的事件数；检查 `sources.chat_db.skip_session_prefixes` |
| embed 批次失败 | embedding 接口失败 | 重跑 `memvault embed-vault`（幂等，不会重复计费） |
| 共享记忆有重复行 | 同一知识被多天重复提取 | refresh-memory 已去重；旧文件下次刷新会自动变干净 |

## 数据层快速判断

```bash
memvault grep "" --days 1 --limit 200      # 今天各 agent 写了什么
ls <logs>/quarantine/                      # 被隔离的坏事件和原因
sqlite3 <home>/vault.db "select target_date, event_count, item_count, extractor_version from vault_extract_runs order by target_date desc limit 7"
```

## 切换模型 / 改夜间任务之前

1. 列出真正调用模型的地方：只有 `extract`（chat）和 embedding（embed-*、query、refresh-memory）。
2. 换 embedding 模型 = 向量空间变了：要清空 ChromaDB、重跑 `embed-vault` 和 `embed-logs --reconcile`，**并重新校准 `query.similarity_threshold`**（用几十条相关、无关的查询各测一遍）。
3. 换 chat 模型后，先在一个历史日期上 dry run（复制一份 home 目录试跑），确认输出格式稳定，再上线。
4. 改了提示词或提取逻辑，要升级 `EXTRACTOR_VERSION`，这样已处理的日期不会被悄悄重跑。

## 例行维护

- 每月 `deploy/vacuum.sh` 回收 SQLite 空闲页。
- 检查 `quarantine/` 里有没有某个 agent 持续写出坏格式，有的话修那个 agent 的留痕方式（见 memvault-trace）。
