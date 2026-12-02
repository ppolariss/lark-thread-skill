---
name: lark-thread
description: >-
  Move or mirror the current conversation's wait-for-user loop into a dedicated
  Feishu P2P topic thread via lark-cli, with persisted per-conversation state
  and gap catch-up, burst-message debouncing, multimodal image/file/audio
  support, auto-.md attachment for long replies, OnIt->DONE reaction lifecycle,
  and a guard listener armed while working. Trigger ONLY when the user
  explicitly invokes `lark-thread` (e.g., `/lark-thread`) or explicitly asks to
  open/sync a Feishu P2P thread for this conversation. Do NOT trigger for
  ordinary one-off Feishu message reads/sends (use `lark-im` instead).
---

# lark-thread: P2P 话题双通道接力（轻量全功能版）

将一个本地 Agent conversation（Antigravity / Codex / Claude Code 等）绑定到飞书机器人（`--as bot`）P2P 私聊中的**一条独立话题（Thread）**，实现：
- **每会话一话题 + 状态持久化**：自动按 `$ANTIGRAVITY_CONVERSATION_ID`（或 `--session-key`）把 `root_id` / `thread_id` / 已处理游标持久化到 `~/.cache/lark-thread/sessions/`，即使 `/compact` 压缩上下文或重启恢复也不会忘话题；每次 `listen` 启动前自动查历史补漏。
- **连发多条短消息防抖合并**：`listen` 收到第 1 条消息后默认等待 `2s` 滑动防抖窗口（上限 `8s`），自动将用户连发的几条短句合并成一条输出，避免提前截断。
- **图片 / 文件 / 语音多模态收发**：收到图片、文件、语音、视频时自动下载到 `/tmp/lark-thread-media/<session>/` 并在输出 JSON 的 `resources` 字段给出 `local_path`；发送回复支持 `--attach`（正文附件区）、`--image`、`--file`、`--audio`（均自动支持绝对路径）。
- **超长输出自动转 `.md` 附件**：正文超过 `3500` 字符时自动将全文打包上传为 `.md` 附件挂在回复下方，正文展示清晰摘要（可用 `--max-chars` 调整或 `0` 关闭）。
- **表情状态流转（`OnIt` → `DONE`）**：收到用户消息约 `0.5s` 自动贴 `OnIt`（「正在做」）；发出正式回复时自动撤掉 `OnIt` 并换上 `DONE`（「已完成」）；纯进度同步（`--no-mention`）保留 `OnIt` 不提前切 `DONE`。
- **干活期间持续守门**：进入 `lark-thread` 活跃模式期间，后台始终保持恰好 **1 个** `listen` 任务在线，支持干活中途飞书插话与 CLI/飞书双端无缝接力。

## 前置依赖

- 本机已安装并初始化 `lark-cli`（`@larksuite/cli`），且当前用户的 `bot` 和 `user` 身份均为 `ready`（可用 `scripts/lark_thread.py whoami` 自检）。
- 助手脚本：[scripts/lark_thread.py](./scripts/lark_thread.py)（位于本 `SKILL.md` 同级目录下，下文用 `<SKILL_DIR>` 表示该目录）。

---

## 双端完整同步原则与提醒分级（必须遵守）

- **CLI 与飞书两边都发完整内容**：每次汇报进度、给出具体方案/选项、或提出追问时，**飞书话题正文**与**本轮 CLI 回复正文**都必须包含完整的实质内容（方案细节、关键数据、结论与待决策问题）。
- **禁止“只发一边、另一边给占位句”**：不要只在飞书发详细方案而在终端只回一句“已发到飞书请查看”，也不要只在终端写完整方案而飞书只发“请回终端看”。
- **合理做格式适配**：终端回复可保留完整本地文件链接；飞书侧超长正文会自动转 `.md` 附件，严禁发送密钥/token。
- **提醒分级与表情流转**：
  - **需要用户回复 / 本阶段交付** → 默认不加 `--no-mention`：自动 **`@` 用户**触发提醒，同时自动将已收消息的表情从 **`OnIt` 切为 `DONE`**。
  - **纯进度同步、不需要用户回复** → 显式传 **`--no-mention`**：不 `@` 用户，同时**保留 `OnIt`** 表示仍在处理中。

---

## 核心状态机不变量

- **进入/恢复 `lark-thread` 时先查状态**：不确定本会话是否已绑定话题（尤其是 `/compact` 或重启后）时，先跑 `status`；若 `bound: true` 直接复用已有 `root_id`，**不要重复 `open`**。
- **处于活跃模式期间**（干活中 + 等待中）：后台**始终保持恰好 1 个活跃的 `listen` 任务**。
- **收到飞书消息导致 `listen` 退出后**：开始干活的第一批工具调用里**立刻并行补挂下一个 `listen`**，干完活 `reply` 时直接复用该守门监听，不要重复开第二个。
- **退出飞书模式或任务彻底结束时**：**必须终止活跃的 `listen` 后台任务**（回到 `0` 个监听）。

---

## 核心工作流

### 1. 检查绑定 / 首次开话题（Status → Open）

先确认本会话是否已绑定话题：

```bash
python3 "<SKILL_DIR>/scripts/lark_thread.py" status
```

若 `bound: false`，再执行 `open` 开启独立 P2P 话题（会自动把 `root_id` 写入本会话持久化状态文件）：

```bash
# 需要用户回复（默认自动 @ 用户）
python3 "<SKILL_DIR>/scripts/lark_thread.py" open \
  --title "<简短任务标题>" \
  --body "<完整方案 / 需要用户决策的问题>"

# 仅开话题做中间进度同步、不需要用户回复（加 --no-mention）
python3 "<SKILL_DIR>/scripts/lark_thread.py" open \
  --title "<简短任务标题>" \
  --body "<当前进度同步，我将继续自动执行……>" \
  --no-mention
```

> 发送多行或含复杂引号/反引号的 Markdown 时，优先用 `--body-file -` 经 stdin heredoc 传入。

### 2. 启动 / 续挂后台飞书监听（自动补漏 + 防抖 + 自动下载附件）

当后台当前没有活跃 `listen` 时，用后台命令工具启动监听（例如 Antigravity 的 `run_command` 设 `WaitMsBeforeAsync: 3500`，**不要设置 `NotificationTimeoutSeconds`**）：

```bash
# 已持久化状态，无需重复传 --root-id / --thread-id
python3 "<SKILL_DIR>/scripts/lark_thread.py" listen
```

- 启动时会自动检查断档期间是否已有漏收的用户消息（若有会立刻吐出并退出 `0`）；
- 收到首条消息后立刻贴 `OnIt` 表情，并默认等待 `2s` 防抖窗口合并连发短句；
- 若消息含图片/文件/语音/视频，自动下载到 `/tmp/lark-thread-media/<session>/` 并在输出 JSON 的 `.resources[].local_path` 给出本地路径；
- 记住返回的后台任务 ID（`guard_task_id`）；需要等用户回复时，在 CLI 同样输出完整正文并在末尾附一行同步提示后结束本轮。

### 3. 双端事件与多模态处理规则

#### 分支 A：收到「飞书话题」消息（空闲唤醒 / 断档补漏 / 干活中途插话）
- 后台 `listen` 已自动贴上 `OnIt` 表情并退出（`exit 0`），此时活跃监听数为 `0`。
- 解析输出 JSON：
  - `.content`：消息正文（若是连发多条已自动按 `\n` 合并，`.merged_count` 显示条数）；
  - `.resources`：若非空，立即用文件/多模态读取工具查看 `local_path` 中的截图、日志、文档或语音文件。
- **第一步（关键）**：若用户没有说退出飞书模式，**立刻在开始执行任务的同时（同一批并行调用里）补挂下一轮 `listen`**，记下新的 `guard_task_id`。
- 执行完本阶段任务后：
  1. 用 `reply` 回发到同一话题（自动从持久化状态读取 `root_id`）：
     ```bash
     # 正式回复 / 追问（默认 @ 用户 + 自动把用户消息从 OnIt 切为 DONE + 超 3500 字自动转 .md 附件）
     python3 "<SKILL_DIR>/scripts/lark_thread.py" reply \
       --body "<完整执行结果 / 具体方案 / 下一轮追问>"

     # 附带图片或附件一并发送（支持绝对路径）
     python3 "<SKILL_DIR>/scripts/lark_thread.py" reply \
       --body "<分析结论>" \
       --image "/abs/path/to/plot.png" \
       --attach "/abs/path/to/report.csv"

     # 纯进度同步，无需回复（不 @ 用户，同时保留 OnIt 表情表示还在干活）
     python3 "<SKILL_DIR>/scripts/lark_thread.py" reply \
       --body "<阶段进度同步，继续执行中……>" \
       --no-mention
     ```
  2. **复用刚才已提前挂好的 `guard_task_id`**（不要重复起第二个 `listen`）；若任务已彻底结束或用户要求退出飞书模式，主动终止 `guard_task_id`。
  3. **同时在本轮 CLI 回复中完整输出本次收到的飞书指令、执行结果 / 具体方案与下一轮追问**。

#### 分支 B：用户先在「CLI」回复（或中途在 CLI 说话）
- 系统因 CLI 消息直接驱动当前会话，**不再等待飞书对上一轮问题的回复**，直接按 CLI 指令执行。
- 若用户在 CLI 说退出飞书同步（如「停掉飞书」「回 CLI 聊就行」）：**第一步立刻终止 `guard_task_id`**（如 `manage_task(Action="kill", ...)`），之后仅在 CLI 输出完整回复。
- 若仍处于 `lark-thread` 模式：保持现有的 `guard_task_id` 在后台守门即可（不要重复开第二个监听）；本阶段完成后把**完整正文**同步 `reply` 到同一话题并在 CLI 同样完整输出；若任务彻底结束不再需要飞书交互，终止 `guard_task_id`。

#### 分支 C：监听意外退出（超时或异常断开）
- **若因 `--timeout` 正常退出（`reason: timeout`）**：按用户事先约定决定结束等待或续挂。
- **若因网络/总线异常非零退出**：直接重新执行 `listen` 即可——内置的断档自动补漏会先从 `history` 捞回断连期间的用户消息，不会漏单。

---

## 安全与约束

1. **严格白名单**：`listen` 强制校验 `chat_type == "p2p"`、`sender_id == 当前授权用户 open_id` 且匹配本会话 `root_id`/`thread_id`，绝不响应他人或其他会话。
2. **仅使用 `--as bot` 收发**：通信层统一用 bot 身份；若业务需要查用户个人飞书文档/多维表格/日历，仍按对应 `lark-*` skill 使用 `--as user`。
3. **显式触发原则**：首次建话题前须由用户显式调用本 skill 或同意切飞书；已绑定的会话后续沿用同一 `root_id`。
4. **最多 1 个活跃监听**：同一会话任何时刻最多保留 1 个活跃 `listen` 任务。
5. **非硬中断边界**：飞书插话会在当前单个工具步骤返回后立即注入下一步思考，无法像 `Ctrl+C` 硬打断阻塞中的单条同步长命令。
6. **跨机器限制**：同一飞书 App 仅在同一台开发机并发使用；跨多台机器请各建独立飞书 App。
