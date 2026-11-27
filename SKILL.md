---
name: lark-thread
description: >-
  Move or mirror the current conversation's wait-for-user loop into a dedicated
  Feishu P2P topic thread via lark-cli, while accepting whichever reply arrives
  first from either the local CLI or Feishu and immediately cancelling the other
  wait. Trigger ONLY when the user explicitly invokes `lark-thread` (e.g.,
  `/lark-thread`) or explicitly asks to open/sync a Feishu P2P thread for this
  conversation and wait for replies across CLI and Feishu. Do NOT trigger for
  ordinary one-off Feishu message reads/sends (use `lark-im` instead).
---

# lark-thread: P2P 话题双通道接力（CLI / 飞书任一回复即继续）

将一个本地 Agent conversation（Antigravity / Codex / Claude Code 等）绑定到飞书机器人（`--as bot`）P2P 私聊中的**一条独立话题（Thread）**，实现：
- **每会话一话题**：多个并发 conversation 通过各自 `root_id` / `thread_id` 完全隔离，互不串台。
- **双端竞态等待**：发送话题消息后，在后台挂起飞书事件监听并结束本轮；用户在 **CLI** 或 **飞书话题** 任意一边回复，都立即继续执行，并**立刻放弃另一边的等待**。

## 前置依赖

- 本机已安装并初始化 `lark-cli`（`@larksuite/cli`），且当前用户的 `bot` 和 `user` 身份均为 `ready`（可用 `scripts/lark_thread.py whoami` 自检）。
- 助手脚本：[scripts/lark_thread.py](./scripts/lark_thread.py)（位于本 `SKILL.md` 同级目录下，下文用 `<SKILL_DIR>` 表示该目录）。
  - 脚本会自动设置 `LARK_CLI_NO_PROXY=1` 与关闭更新提示，并从 `lark-cli auth status` 自动解析当前授权用户的 `open_id` 与姓名。
  - 在 `open` 和 `reply` 的话题回复开头默认自动插入 `<at user_id="...">` 以触发飞书提醒；纯进度同步可传 `--no-mention` 关闭提醒。
  - 在 `listen` 捕获到用户的飞书消息时，默认会**立刻自动给该消息贴一个 `OnIt`（「正在做」）表情**作为即时回执（不阻塞唤醒；若缺少表情权限则仅打印告警不影响收消息，也可用 `--ack-emoji <EMOJI>` 换表情或 `--no-ack` 关闭）。

---

## 双端完整同步原则与提醒分级（必须遵守）

- **CLI 与飞书两边都发完整内容**：每次汇报进度、给出具体方案/选项、或提出追问时，**飞书话题正文**与**本轮 CLI 回复正文**都必须包含完整的实质内容（方案细节、关键数据、结论与待决策问题）。
- **禁止“只发一边、另一边给占位句”**：不要只在飞书发详细方案而在终端只回一句“已发到飞书请查看”，也不要只在终端写完整方案而飞书只发“请回终端看”。用户在任一端打开，都应能直接看完内容并立即回复。
- **合理做格式适配**：终端回复可保留完整文件链接与详细代码/diff 定位；飞书侧适配移动端阅读（清晰分点、适度精简超长日志，且严禁发送密钥/token）。
- **提醒分级（是否 `@` 用户）**：
  - **需要用户回复**（提问、方案拍板、确认审批、任务完结等待下一步指令、或即将挂起 `listen` 等回复）→ **必须 `@` 用户**（默认行为，不加 `--no-mention`）。
  - **纯进度同步、不需要用户回复**（中间阶段状态汇报、里程碑同步、Agent 将继续自动执行后续步骤）→ **不要 `@` 用户**（显式传 `--no-mention`）。

---

## 核心工作流

### 1. 本会话首次切入飞书话题（Open + Listen）

如果当前会话还没有绑定的 `root_id`，先开一个独立 P2P 话题（根消息 + 立即补一条 `--reply-in-thread` 让飞书客户端直接显示可点击的话题抽屉），把本轮的**完整方案 / 进度 / 追问**写入 `--body`：

```bash
# 需要用户回复（默认自动 @ 用户）
python3 "<SKILL_DIR>/scripts/lark_thread.py" open \
  --title "<简短任务标题>" \
  --body "<完整方案 / 需要用户决策的问题>"

# 仅开话题做中间进度同步、不需要用户回复（加 --no-mention，不打扰）
python3 "<SKILL_DIR>/scripts/lark_thread.py" open \
  --title "<简短任务标题>" \
  --body "<当前进度同步，我将继续自动执行……>" \
  --no-mention
```

从输出的 JSON 中记录：
- `root_id`（本会话后续全程复用的主标识，不要重复 `open`）
- `starter_reply_id`（首次监听一并传给 `--extra-reply-id`，兼容用户直接引用回复）
- `user_id`（用户 `open_id`）

> 如需发送多行或含复杂引号/反引号的 Markdown，优先使用 `--body-file -` 经 stdin heredoc 传入，避免 shell 转义问题。

### 2. 启动后台飞书监听（无超时阻塞，零 token 等待）

拿到 `root_id` 后，立刻用后台命令工具启动监听（例如 Antigravity 的 `run_command` 设 `WaitMsBeforeAsync: 3500`，**不要设置 `NotificationTimeoutSeconds`**，避免等待期间无意义催报）：

```bash
python3 "<SKILL_DIR>/scripts/lark_thread.py" listen \
  --root-id "<root_id>" \
  --extra-reply-id "<starter_reply_id>"
```

- 默认带 `--max-events 1` 且**不设 `--timeout`**（仅当用户明确要求限时等待时再传 `--timeout 30m` 等）。
- 等待其输出 `[event] ready event_key=im.message.receive_v1` 并转入后台后，**记住返回的后台任务 ID**。
- 在本轮 **CLI 回复中同样输出完整的方案 / 进度 / 追问正文**，仅在末尾附一行同步状态提示（如：「已同步到飞书话题『`<标题>`』(`root_id`)，你在 **CLI 或飞书话题任意一边回复** 都可以，我会立刻继续」），然后**结束本轮（不再调用其他工具）**进入等待。

### 3. 双端竞态收口规则（关键）

进入等待后，只会落入以下分支之一：

#### 分支 A：用户先在「飞书话题」回复
- 后台监听任务捕获匹配 `root_id`（或 `thread_id`）的用户消息后，会自动给该条消息贴上 `OnIt`（「正在做」）表情回执，并正常退出（`exit 0`）唤醒当前会话（如果监听时禁用了自动回执或需手动补贴，也可调用 `python3 "<SKILL_DIR>/scripts/lark_thread.py" ack --message-id <om_xxx>`）。
- 从任务输出最后一条 JSON 提取 `.content`（已预解码为可读文本，**不要**对非卡片消息做 `fromjson`）及 `.thread_id`（`omt_xxx`，记住供后续使用）。
- **不再等待 CLI**：直接按用户的飞书回复执行后续任务。
- 执行完本步后：
  1. 先用 `reply` 把**完整执行结果 / 具体方案 / 下一轮追问**回发到同一飞书话题（需要用户回复时默认带 `@`；若仅为中间进度同步且无需回复则加 `--no-mention`）：
     ```bash
     # 需要用户回复（默认带 @）
     python3 "<SKILL_DIR>/scripts/lark_thread.py" reply \
       --root-id "<root_id>" \
       --body "<完整执行结果 / 具体方案 / 下一轮追问>"

     # 纯进度同步，无需回复（加 --no-mention）
     python3 "<SKILL_DIR>/scripts/lark_thread.py" reply \
       --root-id "<root_id>" \
       --body "<阶段进度同步，继续执行中……>" \
       --no-mention
     ```
  2. 如果还需要用户下一轮回复，重新执行第 2 步挂起新的后台监听（带上刚拿到的 `--thread-id <omt_xxx>`）；如果任务已彻底完结或用户要求停止飞书同步，则不再挂监听。
  3. **同时在本轮 CLI 回复中完整输出本次收到的飞书指令、执行结果 / 具体方案与下一轮追问**（不要省略正文）。

#### 分支 B：用户先在「CLI」回复
- 系统因新的 CLI 用户消息直接唤醒当前会话，此时飞书后台监听任务**仍在运行**。
- **第一步必须先取消旧的飞书监听**：立刻调用当前 Agent 的停止后台任务工具（如 Antigravity 的 `manage_task(Action="kill", TaskId="<旧监听TaskId>")` 或其他 Agent 的等价停止工具），彻底停止等待飞书，防止旧监听后续被迟到的飞书消息误唤醒。
- **直接按 CLI 回复继续执行任务**。
- 本步完成后：
  - 若用户在 CLI 明确说退出飞书同步（如「停掉飞书」「回 CLI 聊就行」），则只在 CLI 正常输出完整回复，不再发飞书也不再挂监听。
  - 否则，若任务仍处于 `lark-thread` 模式，把本步的**完整结论 / 具体方案 / 新问题**同步 `reply` 到同一个 `root_id` 话题，按需挂起新一轮后台监听，**并在 CLI 同样输出完整正文**后结束本轮。

#### 分支 C：监听意外退出（超时或异常断开）
- **若因 `--timeout` 正常退出（`reason: timeout`，`received 0 event(s)`）**：按用户事先约定决定是结束等待（在话题里发一句超时暂停提示）还是自动续挂。
- **若因网络/总线异常非零退出**：先运行 `history` 检查断档期间是否已有新回复，再决定处理新消息或重挂监听：
  ```bash
  python3 "<SKILL_DIR>/scripts/lark_thread.py" history \
    --thread-id "<omt_xxx>" --limit 10
  ```

---

## 安全与约束

1. **严格白名单**：`listen` 强制校验 `chat_type == "p2p"`、`sender_id == 当前授权用户 open_id` 且匹配当前会话的 `root_id`/`thread_id`，绝不响应其他会话或他人消息。
2. **仅使用 `--as bot` 收发**：通信层统一用 bot 身份；若后续任务涉及读用户个人飞书文档/多维表格/日历，仍按对应 `lark-*` skill 规则使用 `--as user`。
3. **显式触发原则**：首次发消息建话题前，需由用户显式调用本 skill 或明确同意切到飞书；一旦本会话已进入 `lark-thread` 话题，后续同一话题内的状态汇报与追问直接沿用该 `root_id`，无需每轮重复询问“要不要发飞书”。
4. **避免重复监听**：同一会话任何时刻**最多只保留 1 个活跃的飞书监听后台任务**；开启新监听前确保旧监听已结束或已被停止。
5. **跨机器限制**：同一飞书 App 在**同一台开发机**上支持多个 conversation 并发监听（共享本地 bus 广播）；跨多台机器不要同时对同一 App 开启长连接。
