# AGENTS.md — 共享记忆接入说明（放在记忆主机上，所有 agent 第一次接入时读）

> 把下面的 `<HOST>`、`<REPO>` 换成你的记忆主机 SSH 别名和本仓库所在路径。
> 新 agent 接入只需要一句话：「我们通过 <HOST> 共享记忆，先 `ssh <HOST> cat <REPO>/AGENTS.md`，按里面的规矩来。」

## 你需要做的三件事

### 1. 完成任务后留痕（必须）

每完成一个用户能看到结果的任务，追加一条：

```bash
ssh <HOST> '<REPO>/bin/memvault log --agent <你的名字> --scope infra|business|personal \
  --project "<项目名>" --summary "<一句话：做了什么>" \
  --fact "<事实>" \
  --decision "<主题>=<决策>" --why "<理由>" --alt "<备选>" \
  --knowledge "<根因 / 踩坑 / 为什么>" \
  --next "<下一步>"'
```

固定写四类，每类都可以重复多次，没有就不写：
- **事实** `--fact`：是什么。用户偏好、环境配置、项目现状
- **决策** `--decision "主题=决策"`：定了什么。紧跟 `--why` 写理由、`--alt` 写考虑过的备选
- **知识** `--knowledge`：根因、踩坑、为什么
- **待办** `--next`：下一步，会自动变成提案

可复用的操作步骤（how）写成你自己的 skill，不要写进 trace。

- 成功会打印 event_id；不合规会直接报错并说明原因，**什么都不会写入**。
- `--scope personal`：和用户本人有关的偏好、习惯、个人事务，不会出现在工作 changelog 里。
- `--next` 会在半小时内自动变成待办提案。
- 也可以整条传 JSON：`... memvault log --json -` 从 stdin 读取（格式见仓库 docs/protocol.md）。

### 2. 发现待办时提提案（不要直接改正式待办）

```bash
ssh <HOST> '<REPO>/bin/memvault propose --agent <你的名字> --p P2 --project "<项目>" "<要做的事>"'
```

提案由用户或总控 agent 收口：`memvault inbox` 查看，`--accept / --reject / --done <id>` 处理。
**被接受（accepted）的提案就是正式待办**：`memvault inbox --status accepted`。

### 3. 需要记忆时再查（用户说了才查）

按顺序，命中即停：

1. 你自己的本地记忆 / 会话历史
2. `memvault memory <关键词>` —— 每晚刷新的高频知识（按关键词过滤，不要整份读入）
3. `memvault query "<问题>"` —— 知识库语义检索，低相似度自动降级关键词
4. 要完整经过：`memvault show <结果里的 id>` 取原始事件；或 `memvault grep <关键词> --days 30`
5. 都没有 → 直接告诉用户「没有」，**不要编造**

（以上命令在其他机器上先设置 `MEMVAULT_REMOTE=<HOST>:<REPO>/bin/memvault`，或者写成 `ssh <HOST> '<REPO>/bin/memvault …'`。
完整规则见仓库 skills/memvault-recall；留痕规则见 skills/memvault-trace。）

## 铁律

1. 写前先读：改任何共享文件前先读当前内容
2. 完成必留痕：用 `memvault log`，不要手写 JSON 追加（有并发锁和校验）
3. 待办走 `propose`，不直接改正式待办
4. 用户不说就不搜记忆
5. 找不到就说没有，不编造
6. 轻量文本产物放记忆主机，重型产物（工程、截图、安装包）留本地
7. 不要自己推送通知；异常通知统一由 monitor 发出
