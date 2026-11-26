---
name: memvault-trace
description: 完成一个用户可见的任务后，把事实 / 决策 / 知识 / 待办写进共享记忆（memvault log），发现待办时提提案（memvault propose）。任何需求级交付结束时使用。
---

# 共享记忆留痕

## 什么时候写

- 每完成一个**用户能看到结果**的任务（需求级交付），写一条 trace。纯读文件、查资料、闲聊不写。
- 发现「之后要做」「新需求」「优先级要调」时，提一条待办提案。

## 写什么：固定四类

先想清楚这四类各有没有内容，有就写，没有就不写：

| 类别 | 参数 | 写什么 | 例子 |
|---|---|---|---|
| 事实 | `--fact` | 是什么：用户偏好、环境配置、项目现状 | `NAS 可用空间只有 2TB` |
| 决策 | `--decision "主题=决策"` + `--why` + `--alt` | 定了什么、为什么、还考虑过什么 | `备份工具=restic` / 去重省空间 / borg |
| 知识 | `--knowledge` | 根因、踩坑、为什么 | `rsync 不去重，增量会膨胀` |
| 待办 | `--next` | 下一步（会自动变成提案） | `下周做一次恢复演练` |

```bash
memvault log --agent <你的名字> --scope infra|business|personal --project "<项目>" \
  --summary "<一句话：做了什么>" \
  --fact "<事实>" \
  --decision "<主题>=<决策>" --why "<理由>" --alt "<备选>" \
  --knowledge "<根因 / 踩坑 / why>" \
  --next "<下一步>"
```

- `--scope`：和用户本人有关的偏好、习惯、个人事务用 `personal`（不进工作 changelog）；对外 / 工作交付用 `business`；内部工程用 `infra`（加 `--reportable` 才进 changelog）。
- 成功打印 event_id；失败会说明原因，**一行都不会写入**，按提示改完重试。
- 推翻了之前的决策时，在 `--decision` 或 `--why` 里写明「推翻 / 废弃了 XX」。检索时会给被推翻的旧决策降权。

## trace 和 skill 的分界

- 根因、事实、决策、踩坑、why → 写进 trace，夜里进入共享知识库。
- 有明确触发条件、命令、验证步骤的**可复用 how** → 写成 skill，不要塞进 trace。
- 拿不准时，先写 trace。

## 提待办提案

```bash
memvault propose --agent <你的名字> --p P0|P1|P2|P3 --project "<项目>" "<要做的事>"
```

**不要直接改正式待办。** 提案由用户或总控 agent 用 `memvault inbox` 收口，被接受（accepted）的才是正式待办。

## 不要做

- 不要手写 JSON 追加到日志文件（没有校验，也没有并发锁）；确实要整条写时，用 `memvault log --json -` 从 stdin 传入。
- 决策不要写成纯字符串：必须是「主题=决策」，最好带上 `--why`。
- 不要自己推送通知：异常提醒统一由 monitor 发。
