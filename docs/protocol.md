# Agent 接入协议：写 / 消费 / 读

> 多 agent、多设备共享一份记忆。记忆放在一台中心主机上（下文称「记忆主机」），
> 各 agent 通过 SSH 读写文件，不需要数据库服务或监听端口。

## 一、写入层：agent 完成工作后怎么写

### ① logs —— 统一完成留痕

- 路径：`<home>/data/logs/YYYY-MM-DD.jsonl`，所有 agent 追加写同一个文件。
- 时机：每完成一个用户可见的任务，追加一行。
- 写法：用命令，不要手写 JSON 追加。命令会补默认值、先校验、不合规直接报错，多个 agent 同时写有文件锁：

### 写什么：固定四类

每条 trace 除了一句话 `summary`，固定按四类写，夜间提取会把它们当作强提示直接采纳：

| 类别 | 字段 | 写什么 | 命令参数 |
|---|---|---|---|
| **事实** | `facts` | 是什么：用户偏好、环境配置、项目现状 | `--fact` |
| **决策** | `decisions` | 定了什么、为什么、还考虑过什么；**必须是结构化对象** `{topic, decision, alternatives, rationale}`，纯字符串已废弃 | `--decision "主题=决策" --why "理由" --alt "备选"` |
| **知识** | `knowledge` | 根因、踩坑、为什么（why） | `--knowledge` |
| **待办** | `next_actions` | 下一步；半小时内自动变成 inbox 提案 | `--next` |

**trace 和 skill 的分界**：根因、事实、决策、踩坑和 why 写进 trace，夜里进 vault；
有明确触发条件、命令、验证步骤的**可复用 how**，写成 agent 的 skill，不要塞进 trace。拿不准时先写 trace。

```bash
memvault log --agent codex --scope infra --project home-server \
  --summary "定时备份从 rsync 改成 restic" \
  --fact "NAS 可用空间只有 2TB" \
  --decision "备份工具=restic" --why "去重后体积小" --alt "borg" \
  --knowledge "rsync 不去重，增量备份会随时间膨胀" \
  --next "下周做一次完整恢复演练"
# 或整条传入：echo '<event json>' | memvault log --json -
```

写入前会严格校验：缺必填字段、决策不是结构化对象、某一项为空，都会直接报错，一行都不写。

完整事件格式：

```json
{
  "schema_version": "agent_trace_v1",
  "event_id": "<agent>_YYYYMMDD_HHMMSS_<random6>",
  "ts": "2026-01-15T22:00:00+08:00",
  "agent": "codex",
  "scope": "infra | business | personal",
  "project": "项目名",
  "summary": "一句话概述做了什么",
  "facts": ["事实"],
  "decisions": [{"topic": "主题", "decision": "决策", "alternatives": "备选", "rationale": "理由"}],
  "knowledge": ["根因 / 踩坑 / why"],
  "details": ["其他细节"],
  "artifacts": [{"kind": "file", "path": "…", "description": "…"}],
  "todo_refs": [],
  "next_actions": ["下一步"],
  "status": "completed",
  "reportable": false
}
```

必填：`schema_version / event_id / ts / agent / scope / project / summary / status`。
`event_id` 用 agent 名作前缀，全局唯一。不合规的行会进 `quarantine/`，不会卡住管线，但也不会进知识库。

`scope` 决定哪些事件写入 changelog。默认跳过 `personal`，收录 `business`，仅在 `reportable: true` 时收录 `infra`。

三类事件都可能发给配置的模型并写入知识库。`query.scopes` 和 `memory.scopes` 分别过滤检索结果和共享摘要。`grep`、`show` 可以直接读取原始事件。需要权限隔离时，请使用独立的数据目录和系统账户。

### ② inbox —— 待办提案

- 路径：`<home>/todos/inbox.jsonl`。
- agent 发现「明天要做」「新需求」「优先级要调」时提提案：`memvault propose --agent codex --p P2 "要做的事"`。
  `validate` 也会把事件的 `next_actions` 自动转成提案。
- agent **不直接改**正式待办。由人或一个总控 agent 收口：

```bash
memvault inbox                          # 待收口的提案（按优先级）
memvault inbox --accept <id> --p P1     # 接受，可顺手调整优先级
memvault inbox --reject <id> --note "…" # 驳回
memvault inbox --done <id>              # 完成
memvault inbox --status accepted        # 正式待办清单
```

收口时持锁原子改写，不会和 agent 的并发追加冲突。

### ③ 知识产物 —— 直接落地

架构决策、设计方案、分析报告、交接文档这类轻量文本，直接写到记忆主机上约定的目录。
重型产物（工程、截图、安装包）留在本地。写前先读同名文件，避免覆盖。

## 二、消费层：夜间收口

白天各 agent 只管写；夜里管线统一消化：校验 → 提取 → 向量化 → 刷新共享记忆（见 [architecture.md](architecture.md)）。
第二天任何 agent 都能用到前一天所有 agent 的产出。

## 三、读取层：需要记忆时怎么查

**不预加载**：用户没说「查一下 / 查记忆」就不查，省 token、不污染上下文。需要时逐层往下，命中即停：

```text
① agent 自己的本地记忆（自动带在上下文里，零成本）
② agent 自己的跨会话搜索
③ 共享记忆缓存：memvault memory <关键词>          （按关键词过滤，不整份读入）
④ 语义检索：    memvault query "<问题>"          （低相似度自动降级关键词）
⑤ 原始事件：    memvault show <trace_id> / memvault grep <关键词>
都没有 → 直说「没有」，绝不编造

知识库条目是单句摘要；用户要完整经过时，拿检索结果里的 id 执行 memvault show 回溯原文。
完整规则（按意图选入口、置信度、被推翻的决策）见 skills/memvault-recall。
```

## 四、铁律

| # | 规则 | 违反的后果 |
|---|---|---|
| 1 | 写前先读：改共享文件前先读当前内容 | 覆盖他人数据 |
| 2 | 完成必留痕：每条带 event_id / summary | 别的 agent 不知道你做了什么 |
| 3 | 待办走 inbox，不直接写正式清单 | 并发写导致待办丢失 |
| 4 | 用户不说就不搜记忆 | 浪费 token、污染上下文 |
| 5 | 找不到就说没有，不编造 | 编造 = 污染知识库，比不搜更糟 |
| 6 | 轻量产物上记忆主机，重型留本地 | 小机器磁盘被占满 |
| 7 | agent 不各自推送通知，统一由 monitor 一个出口 | 用户被多个 agent 刷屏 |

## 五、新 agent 接入

对新 agent 只需要一句话：

> 「我们通过 <记忆主机> 共享记忆。先 SSH 上去读 `<home>/AGENTS.md`，按里面的规矩写留痕、提待办、需要时再查记忆。」

仓库里的 [templates/AGENTS.md](../templates/AGENTS.md) 就是这份说明的模板：把主机别名和路径填进去，放到记忆主机上即可。
