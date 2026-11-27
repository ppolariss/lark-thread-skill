---
name: lark-thread
description: >-
  Move or mirror the current conversation's wait-for-user loop into a dedicated
  Feishu P2P topic thread via lark-cli, keeping a background listener armed even
  while working so mid-task Feishu follow-ups are received immediately, and
  accepting replies from either local CLI or Feishu. Trigger ONLY when the user
  explicitly invokes `lark-thread` (e.g., `/lark-thread`) or explicitly asks to
  open/sync a Feishu P2P thread for this conversation. Do NOT trigger for
  ordinary one-off Feishu message reads/sends (use `lark-im` instead).
---

# lark-thread: P2P 话题双通道接力（支持干活中途插话 + CLI / 飞书双端响应）

将一个本地 Agent conversation（Antigravity / Codex / Claude Code 等）绑定到飞书机器人（`--as bot`）P2P 私聊中的**一条独立话题（Thread）**，实现：
- **每会话一话题**：多个并发 conversation 通过各自 `root_id` / `thread_id` 完全隔离，互不串台。
- **干活期间持续守门（支持中途插话）**：进入 `lark-thread` 模式后，后台始终保持 **1 个** 轻量的 `listen` 任务在线；即使 Agent 正在执行多步工具调用，你在飞书话题里随时插话也能在约 `0.5s` 内贴上 `OnIt` 表情并在下一个步骤间隙立刻注入当前循环。
- **双端无缝接力**：你在 **CLI** 或 **飞书话题** 任意一边回复，Agent 都立刻继续往下走，不卡在等另一边。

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
  - **需要用户回复**（提问、方案拍板、确认审批、任务完结等待下一步指令、或即将结束本轮等待回复）→ **必须 `@` 用户**（默认行为，不加 `--no-mention`）。
  - **纯进度同步、不需要用户回复**（中间阶段状态汇报、里程碑同步、Agent 将继续自动执行后续步骤）→ **不要 `@` 用户**（显式传 `--no-mention`）。

---

## 核心状态机不变量

- **处于 `lark-thread` 活跃模式期间**（无论是正在干活还是等待回复）：本会话后台**始终保持恰好 1 个活跃的 `listen` 任务**。
- **收到飞书消息导致 `listen` 退出后**：在开始干活的第一批工具调用里，**立刻并行补挂下一个 `listen`**，确保干活全程可随时接收飞书插话、且干完活发完 `reply` 时无缝衔接待命（**不要**重复再开第二个 `listen`）。
- **退出 `lark-thread` 模式或整个任务彻底结束不再需要飞书交互时**：**必须立刻终止活跃的 `listen` 后台任务**（回到 `0` 个监听），避免后续旧话题误唤醒。

---

## 核心工作流

### 1. 本会话首次切入飞书话题（Open + 启动守门监听）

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

### 2. 启动 / 续挂后台飞书监听（无超时阻塞，零 token 等待）

当后台当前没有活跃 `listen` 时，用后台命令工具启动监听（例如 Antigravity 的 `run_command` 设 `WaitMsBeforeAsync: 3500`，**不要设置 `NotificationTimeoutSeconds`**，避免等待期间无意义催报）：

```bash
python3 "<SKILL_DIR>/scripts/lark_thread.py" listen \
  --root-id "<root_id>" \
  --extra-reply-id "<starter_reply_id>" \
  --thread-id "<omt_xxx（已知后传入）>"
```

- 默认带 `--max-events 1` 且**不设 `--timeout`**（仅当用户明确要求限时等待时再传 `--timeout 30m` 等）。
- 记住返回的后台任务 ID（`guard_task_id`）。
- 仅在需要等用户回复时，在本轮 **CLI 回复中同样输出完整的方案 / 进度 / 追问正文**，末尾附一行同步状态提示（如：「已同步到飞书话题『`<标题>`』(`root_id`)，你在 **CLI 或飞书话题任意一边回复** 都可以，我会立刻继续」），然后结束本轮进入等待。

### 3. 双端事件与中途插话处理规则

#### 分支 A：收到「飞书话题」消息（空闲唤醒 **或** 干活中途插话注入）
- 后台 `listen` 捕获匹配 `root_id`/`thread_id` 的用户消息后，已自动贴上 `OnIt` 表情并退出（`exit 0`），此时后台活跃监听数变为 `0`。
- 从输出最后一条 JSON 提取 `.content`（已预解码为可读文本，**不要**对非卡片消息做 `fromjson`）及 `.thread_id`（`omt_xxx`）。
- **第一步（关键）**：若用户没有说退出飞书模式，**立刻在开始执行任务的同时（同一批并行调用里）补挂下一轮 `listen`**，记下新的 `guard_task_id`！
  - 这样在接下来的全部干活步骤中，用户随时在飞书再次插话都能立刻被捕获并注入当前循环；
  - 若本次消息本身就是**干活中途的插话**，立即按新指示调整原计划、停止不再需要的后台命令或先简短回应。
- 执行完本阶段任务后：
  1. 用 `reply` 把**完整执行结果 / 具体方案 / 下一轮追问**回发到同一飞书话题（需要用户回复时默认带 `@`；若仅为中间进度同步且无需回复则加 `--no-mention`）：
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
  2. **复用刚才已经提前挂好的 `guard_task_id`**（不要重复再起一个 `listen`！）；仅当整个任务已彻底结束或用户要求停止飞书同步时，才主动终止 `guard_task_id`。
  3. **同时在本轮 CLI 回复中完整输出本次收到的飞书指令、执行结果 / 具体方案与下一轮追问**（不要省略正文）。

#### 分支 B：用户先在「CLI」回复（或中途在 CLI 说话）
- 系统因新的 CLI 用户消息立刻驱动当前会话，**不再等待飞书对上一轮问题的回复**，直接按 CLI 指令继续执行。
- 判断是否继续保持飞书双通道：
  - **若用户在 CLI 明确说退出飞书同步**（如「停掉飞书」「回 CLI 聊就行」「取消飞书监听」）：**第一步立刻终止 `guard_task_id`**（如 Antigravity 的 `manage_task(Action="kill", TaskId=...)`），之后仅在 CLI 输出完整回复，不再发飞书也不再挂监听。
  - **若仍处于 `lark-thread` 模式**：保持现有的 `guard_task_id` 在后台继续守门即可（不要重复再开第二个监听；如果 `guard_task_id` 此前已退出则按需补挂 1 个）。执行完本阶段后，把**完整结论 / 具体方案 / 新问题**同步 `reply` 到同一个 `root_id` 话题，并在 CLI 同样输出完整正文；若任务已彻底完结不再需要飞书交互，终止 `guard_task_id`。

#### 分支 C：监听意外退出（超时或异常断开）
- **若因 `--timeout` 正常退出（`reason: timeout`，`received 0 event(s)`）**：按用户事先约定决定是结束等待（在话题里发一句超时暂停提示）还是自动续挂。
- **若因网络/总线异常非零退出**：先运行 `history` 检查断档期间是否已有新回复，再决定处理新消息或重挂监听：
  ```bash
  python3 "<SKILL_DIR>/scripts/lark_thread.py" history \
    --thread-id "<omt_xxx>" --limit 10
  ```

---

## 安全与约束

1. **严格白名单**：`listen` 强制校验 `chat_type == "p2p"`、`sender_id == 当前授权用户 open_id` 且匹配当前会话的 `root_id`/`thread_id`，绝不响应其他会话或他人消息；机器人自己发送的回复不会误触发 `listen`。
2. **仅使用 `--as bot` 收发**：通信层统一用 bot 身份；若后续任务涉及读用户个人飞书文档/多维表格/日历，仍按对应 `lark-*` skill 规则使用 `--as user`。
3. **显式触发原则**：首次发消息建话题前，需由用户显式调用本 skill 或明确同意切到飞书；一旦本会话已进入 `lark-thread` 话题，后续同一话题内的状态汇报与追问直接沿用该 `root_id`，无需每轮重复询问“要不要发飞书”。
4. **最多 1 个活跃监听**：同一会话任何时刻**最多只保留 1 个活跃的飞书监听后台任务**；绝不重复并发启动两个监听同一个 `root_id`。
5. **非硬中断边界**：飞书插话会在当前单个工具步骤返回后立即注入下一步思考，但无法像 `Ctrl+C` 那样强行打断正在阻塞执行的单条同步长命令。
6. **跨机器限制**：同一飞书 App 在**同一台开发机**上支持多个 conversation 并发监听（共享本地 bus 广播）；跨多台机器不要同时对同一 App 开启长连接。
