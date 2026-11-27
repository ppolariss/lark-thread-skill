# lark-thread

一个轻量级的 **飞书 P2P 话题双通道接力 Skill**，适用于 Antigravity CLI (`agy`)、Codex CLI、Claude Code 等支持后台任务异步唤醒的本地编码 Agent。

通过官方 `lark-cli` 的 WebSocket 长连接事件能力（**无需公网域名、无需自建 Webhook 服务器、无需常驻守护进程**），将每个 Agent 会话绑定到飞书机器人 P2P 私聊中的一条独立话题抽屉（Thread）：

- **每会话一话题（Thread-per-Session）**：同机并发多个 conversation，按各自 `root_id` / `thread_id` 精准隔离，互不串台；
- **CLI / 飞书双端竞态**：挂起等待后，你在终端 CLI 或手机飞书话题**任意一边回复**，Agent 都会立刻继续往下执行，并自动取消另一边的等待；
- **双端完整输出**：方案、结果与追问同时完整呈现在终端和飞书话题里，在哪边看都能直接决策；
- **提醒分级不打扰**：需要你回复时自动在话题内 `@你` 触发提醒；纯阶段进度同步传 `--no-mention` 静默归档，不刷屏主聊天流。

---

## 目录结构

```text
lark-thread/
├── SKILL.md                 # Skill 规则与双端竞态工作流定义
├── README.md                # 本文档
└── scripts/
    └── lark_thread.py       # 零第三方依赖的 Python 助手脚本（封装 open/reply/listen/history/whoami）
```

---

## 前置条件

> **重要安全提醒**：请每位使用者使用**自己的飞书自建应用与个人授权**，切勿与他人共用同一个飞书 App ID / App Secret（同 App 跨机器连接 WebSocket 会互相抢事件）。

1. **Python 3.10+** 与 **官方 `lark-cli`**（支持 `lark-cli event consume` 和 `im +messages-reply --reply-in-thread`）。
2. **完成 `lark-cli` 初始化与授权**：
   ```bash
   lark-cli config init          # 绑定你自己的飞书自建应用
   lark-cli auth login           # 完成本人用户身份 OAuth 授权（用于自动解析你的 open_id 和姓名）
   ```
3. **飞书开放平台应用后台配置**：
   - **事件与回调**：订阅方式选择 **「使用长连接接收事件」**，并添加事件 **`im.message.receive_v1`**；
   - **应用权限（Bot / Tenant 权限）**：开通 `im:message:send_as_bot`、`im:message.p2p_msg:readonly`、`im:message:readonly`；
   - **发布与可见范围**：发布应用版本，并确保你自己在应用可用范围内。

---

## 安装方式

将整个仓库（或 `lark-thread/` 目录）放到你的 Agent Skill 目录即可：

### 方式 1：Antigravity CLI (`agy`)

```bash
git clone git@github.com:ppolariss/lark-thread-skill.git ~/.gemini/config/skills/lark-thread
```

### 方式 2：Codex CLI（或被 `skills.json` 挂载的共享目录）

```bash
git clone git@github.com:ppolariss/lark-thread-skill.git ~/.codex/skills/lark-thread
```

### 方式 3：项目级安装（所有支持 `.agents/skills` 的 Agent 通用）

```bash
git clone git@github.com:ppolariss/lark-thread-skill.git .agents/skills/lark-thread
```

---

## 快速自检

安装完成后，运行一次只读自检（不会发送任何消息）：

```bash
python3 scripts/lark_thread.py whoami
```

看到类似输出即表示环境就绪：

```json
{
  "ok": true,
  "app_id": "cli_xxxxxxxxxxxxxxxx",
  "bot_status": "ready",
  "user_status": "ready",
  "user_id": "ou_xxxxxxxxxxxxxxxx",
  "user_name": "你的名字"
}
```

---

## 使用方法

在任意新会话中显式调用本 Skill（例如输入 `/lark-thread` 或说「用 `lark-thread` 把这个任务切到飞书话题等我回复」）：

1. Agent 会在你的机器人私聊里创建一条带任务标题的根消息，并立即用 `--reply-in-thread` 开启话题抽屉；
2. Agent 同时在终端和飞书话题里输出完整方案/问题，并在后台静默挂起 `lark-cli event consume`（默认无超时、等待期间不消耗 LLM token）；
3. 你可以在 **终端 CLI** 或 **飞书话题抽屉** 任意一边回复：
   - 在飞书话题回复 → 后台监听瞬间捕获（实测延迟约 0.3~0.5s）并唤醒 Agent 继续执行；
   - 在终端 CLI 回复 → Agent 第一时间停掉旧的飞书监听，直接按你的 CLI 指令往下走。

---

## 助手脚本命令速查

```bash
# 1. 自检身份与配置
python3 scripts/lark_thread.py whoami

# 2. 为当前会话开启 P2P 话题（需要回复时默认自动 @你；纯进度同步加 --no-mention）
python3 scripts/lark_thread.py open --title "任务标题" --body "完整内容或问题"

# 3. 在同一话题内继续回复（支持 --body-file - 从 stdin 读入多行 Markdown）
python3 scripts/lark_thread.py reply --root-id om_xxx --body "后续方案/结论"
python3 scripts/lark_thread.py reply --root-id om_xxx --body "阶段进度同步" --no-mention

# 4. 挂起监听下一条来自你本人且属于该话题的 P2P 回复（默认 --max-events 1，无超时）
python3 scripts/lark_thread.py listen --root-id om_xxx --extra-reply-id om_yyy

# 5. 异常断档时拉取话题最近消息补漏
python3 scripts/lark_thread.py history --thread-id omt_xxx --limit 10
```

---

## 使用注意事项

- **飞书回复尽量合并为一条发送**：默认 `--max-events 1` 在收到第一条回复后即立刻唤醒 Agent；连续拆成多条短句发送时，后续短句可能落入下一轮监听启动前的间隙。
- **单机单 App 原则**：同一台机器可同时开多个 conversation 并发监听（共享本地 `lark-cli` 事件总线广播）；若在多台开发机同时使用，请为每台机器分别创建独立的飞书应用。
- **权限审批与高危操作**：若飞书指令触发了需要本地终端交互审批的操作，手机端看不到终端弹窗；涉及删库/删文件/强推等高危动作建议回到终端确认。
- **请勿在话题内发送密钥**：话题内容会留在飞书服务端，请避免输出 API Key、Token 或私钥原文。
