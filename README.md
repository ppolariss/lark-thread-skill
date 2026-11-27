# lark-thread

一个轻量级的 **飞书 P2P 话题双通道接力 Skill**，适用于 Antigravity CLI (`agy`)、Codex CLI、Claude Code 等支持后台任务异步唤醒的本地编码 Agent。

通过飞书官方 `lark-cli` 的 WebSocket 长连接事件能力（**无需公网域名、无需自建 Webhook 服务器、无需常驻守护进程**），将每个 Agent 会话绑定到飞书机器人 P2P 私聊中的一条独立话题抽屉（Thread）：

- **每会话一话题（Thread-per-Session）**：同机并发多个 conversation，按各自 `root_id` / `thread_id` 精准隔离，互不串台；
- **干活中途也能随时插话**：收到飞书消息开始干活的同时，Agent 会立刻并行提前续挂下一轮守门监听；你在它写代码/跑步骤的中途发消息，照样 0.5s 贴 `OnIt` 并在下一个工具步骤间隙立刻注入当前循环，不漏消息；
- **CLI / 飞书双端接力**：你在终端 CLI 或手机飞书话题**任意一边回复**，Agent 都会立刻继续往下执行，不卡在等另一边；
- **即时表情回执**：收到你的飞书回复瞬间，监听脚本会自动给该消息贴上 `OnIt`（「正在做」）表情，无需等模型思考完就能看到「已收到、正在处理」；
- **双端完整输出**：方案、结果与追问同时完整呈现在终端和飞书话题里，在哪边看都能直接决策；
- **提醒分级不打扰**：需要你回复时自动在话题内 `@你` 触发提醒；纯阶段进度同步传 `--no-mention` 静默归档，不刷屏主聊天流。

---

## 目录结构

```text
lark-thread/
├── SKILL.md                 # Skill 规则与双端竞态工作流定义
├── README.md                # 本文档
└── scripts/
    └── lark_thread.py       # 零第三方依赖的 Python 助手脚本（open / reply / ack / listen / history / whoami）
```

---

## 前置依赖与安装

> **重要安全提醒**：请每位使用者配置**自己的飞书自建应用与个人授权**，切勿与他人共用同一个飞书 App ID / App Secret（同 App 跨机器连接 WebSocket 会互相抢事件）。

### 1. 运行环境

- **Node.js >= 16**（用于安装与运行官方 `lark-cli`）
- **Python 3.10+**（仅使用标准库，无需额外 `pip install`）
- 支持后台任务与 Skill 的本地编码 Agent（如 Antigravity CLI / Codex CLI / Claude Code）

### 2. 安装飞书官方 `lark-cli`

官方仓库：[larksuite/cli](https://github.com/larksuite/cli)（npm 包名 `@larksuite/cli`）：

```bash
npm install -g @larksuite/cli

# 验证安装（确保支持 event consume 子命令）
lark-cli --version
lark-cli event --help
```

> 若后续需要升级 `lark-cli`（及同步官方内置 skills），直接运行 `lark-cli update`。

### 3. 初始化 `lark-cli` 与授权

```bash
# 1) 首次初始化，按终端引导创建或绑定你自己的飞书自建应用
lark-cli config init --new

# 2) 登录你本人的飞书用户身份（用于自动解析你的 open_id 与姓名）
lark-cli auth login

# 3) 检查 bot 与 user 双身份是否均为 ready
lark-cli auth status
```

### 4. 飞书开放平台应用后台检查清单

在 [飞书开放平台开发者后台](https://open.feishu.cn/app) 打开你刚绑定的自建应用，确认以下配置已生效并**发布新版本**：

| 配置项 | 要求 | 用途 |
|---|---|---|
| **事件与回调 → 订阅方式** | 选择 **使用长连接接收事件（WebSocket）** | 免公网域名实时收消息 |
| **事件与回调 → 已添加事件** | `im.message.receive_v1`（接收消息） | 监听你在 P2P 话题里的回复 |
| **应用权限（Bot / Tenant 权限，必需）** | `im:message:send_as_bot`<br>`im:message.p2p_msg:readonly`<br>`im:message:readonly` | 机器人发消息、收 P2P 回复、查话题历史 |
| **应用权限（Bot / Tenant 权限，推荐）** | `im:message.reactions:write_only` | 收到你的回复时立刻自动贴 `OnIt`（「正在做」）表情 |
| **可用范围与发布** | 已发布版本，且你本人在应用可用范围内 | 允许机器人与你私聊收发消息 |

---

## 安装本 Skill

将本仓库克隆到你的 Agent Skill 目录即可：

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

*(如未配置 GitHub SSH，也可把上面命令中的 `git@github.com:ppolariss/lark-thread-skill.git` 替换为 `https://github.com/ppolariss/lark-thread-skill.git`。)*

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
   - **在飞书话题回复** → 监听脚本在约 `0.3~0.5s` 内捕获消息，**立刻给你的消息贴上 `OnIt` 表情表示收到正在做**，唤醒 Agent 继续执行，并在开始干活的同时提前续挂下一轮守门监听；
   - **在 Agent 干活中途去飞书插话** → 守门监听立刻捕获并贴 `OnIt`，运行时会在当前这一小步工具返回后的间隙把你的插话直接注入循环，Agent 下一步就能看到并调整（注：无法像 `Ctrl+C` 硬中断正在阻塞中的单条同步长命令，会在该命令返回瞬间处理）；
   - **在终端 CLI 回复** → Agent 直接按你的 CLI 指令往下走（不再等飞书对上一轮问题的回复）；说一句「停掉飞书」即可关闭后台守门监听。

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

# 4. 挂起监听下一条来自你本人且属于该话题的 P2P 回复
#    默认 --max-events 1、无超时、收到后自动贴 OnIt 表情（可用 --ack-emoji OK 更换，或 --no-ack 关闭）
python3 scripts/lark_thread.py listen --root-id om_xxx --extra-reply-id om_yyy

# 5. 手动给指定消息贴表情回执（默认 OnIt）
python3 scripts/lark_thread.py ack --message-id om_xxx --emoji OnIt

# 6. 异常断档时拉取话题最近消息补漏
python3 scripts/lark_thread.py history --thread-id omt_xxx --limit 10
```

---

## 使用注意事项

- **飞书回复尽量合并为一条发送**：默认 `--max-events 1` 在收到第一条回复后即立刻唤醒 Agent；连续拆成多条短句发送时，后续短句可能落入下一轮监听启动前的间隙。
- **单机单 App 原则**：同一台机器可同时开多个 conversation 并发监听（共享本地 `lark-cli` 事件总线广播）；若在多台开发机同时使用，请为每台机器分别创建独立的飞书应用。
- **权限审批与高危操作**：若飞书指令触发了需要本地终端交互审批的操作，手机端看不到终端弹窗；涉及删库/删文件/强推等高危动作建议回到终端确认。
- **请勿在话题内发送密钥**：话题内容会留在飞书服务端，请避免输出 API Key、Token 或私钥原文。
