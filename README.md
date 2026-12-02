# lark-thread

一个轻量级、零第三方依赖的 **飞书 P2P 话题双通道接力 Skill**，适用于 Antigravity CLI (`agy`)、Codex CLI、Claude Code 等支持后台任务异步唤醒的本地编码 Agent。

通过飞书官方 `lark-cli` 的 WebSocket 长连接事件能力（**无需公网域名、无需自建 Webhook 服务器、无需常驻守护进程**），将每个 Agent 会话绑定到飞书机器人 P2P 私聊中的一条独立话题抽屉（Thread）：

- **每会话一话题 + 状态持久化**：自动按 `$ANTIGRAVITY_CONVERSATION_ID`（或 `--session-key`）持久化 `root_id` / `thread_id` / 消息游标，`/compact` 或重启恢复绝不丢话题；每次 `listen` 启动前自动查历史补漏，零漏消息；
- **连发短消息防抖合并**：收到第 1 条消息后默认滑动等待 `2s`（上限 `8s`），把你在飞书拆成多句连发的话自动合并成一条交给 Agent，不再被提前截断；
- **图片 / 文件 / 语音多模态收发**：你在飞书话题里直接发截图、日志文件、语音或视频，监听脚本自动下载落盘并把本地路径交给 Agent；回复支持 `--image` / `--file` / `--audio` / `--attach`（直接支持绝对路径）；
- **超长回复自动转 `.md` 附件**：正文超过 `3500` 字自动把全文打包为 `.md` 附件挂在回复下方，消息本体只展示清晰摘要，手机端阅读更舒服、不超字数限制；
- **表情状态闭环（`OnIt` → `DONE`）**：收到你的消息约 `0.5s` 自动贴 `OnIt`（「正在做」）；正式回复发出时自动撤掉 `OnIt` 并换上 `DONE`（「已完成」）；纯进度同步（`--no-mention`）不打扰且保留 `OnIt`；
- **干活中途随时插话 + 双端完整输出**：工作期间保持守门监听在线，随时可插话；终端 CLI 与飞书话题双端均输出完整方案/结论，在哪边看都能直接决策。

---

## 目录结构

```text
lark-thread/
├── SKILL.md                 # Skill 规则与双端工作流定义
├── README.md                # 本文档
└── scripts/
    └── lark_thread.py       # 零第三方依赖的 Python 助手脚本（whoami / status / open / reply / ack / done / listen / history）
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
| **应用权限（Bot / Tenant，必需）** | `im:message:send_as_bot`<br>`im:message.p2p_msg:readonly`<br>`im:message:readonly` | 机器人发消息、收 P2P 回复、查历史补漏与下载收到的图片/文件 |
| **应用权限（Bot / Tenant，推荐）** | `im:message.reactions:write_only`<br>`im:resource` | 自动贴 `OnIt` → `DONE` 表情流转；上传图片/附件与超长正文自动转 `.md` 附件 |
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

1. Agent 检查当前会话持久化状态（`status`），未绑定则 `open` 开启 P2P 话题抽屉，并在终端和飞书话题同时输出完整方案/问题；
2. 后台挂起 `listen`（默认无超时、零 token 等待）；
3. 你可以在 **终端 CLI** 或 **飞书话题抽屉** 任意一边回复（支持直接发文字、截图、日志、语音，或连续发多条短句）：
   - **在飞书话题回复** → `listen` 瞬间贴 `OnIt` 表情、2 秒防抖合并连发消息、自动下载图片/文件/语音到 `/tmp/lark-thread-media/`，唤醒 Agent 并并行续挂下一轮守门监听；
   - **干活中途插话** → 守门监听捕获后在当前单个工具步骤返回间隙立刻注入循环；
   - **正式回复发出** → 自动 `@你` 提醒、正文超 3500 字自动附 `.md` 全文附件，并把你的原消息表情从 **`OnIt` 切为 `DONE`**；
   - **中间进度同步** → 加 `--no-mention` 静默发进话题，不打扰且保留 `OnIt` 表情。

---

## 助手脚本命令速查

```bash
# 1. 自检身份与配置 / 查看当前会话绑定状态
python3 scripts/lark_thread.py whoami
python3 scripts/lark_thread.py status

# 2. 为当前会话开启 P2P 话题（自动持久化 root_id；纯进度同步加 --no-mention）
python3 scripts/lark_thread.py open --title "任务标题" --body "完整内容或问题"

# 3. 在同一话题内回复（自动读取已绑定的 root_id，无需手动传 --root-id）
#    正式回复：默认 @你 + 自动把 OnIt 切为 DONE + 超 3500 字自动附 .md
python3 scripts/lark_thread.py reply --body "后续方案/结论"
#    带图片或文件附件（支持绝对路径）
python3 scripts/lark_thread.py reply --body "评测结果见图和表格" --image /abs/plot.png --attach /abs/result.csv
#    纯进度同步：不 @你、保留 OnIt
python3 scripts/lark_thread.py reply --body "阶段进度同步，继续运行中……" --no-mention

# 4. 挂起监听（自动查历史补漏 + 2s 连发防抖 + 贴 OnIt + 自动下载图片/文件/语音）
python3 scripts/lark_thread.py listen
#    自定义防抖窗口或关闭防抖：--debounce 3.0 / --debounce 0

# 5. 手动贴表情 / 手动切 DONE / 查历史
python3 scripts/lark_thread.py ack --message-id om_xxx --emoji OnIt
python3 scripts/lark_thread.py done
python3 scripts/lark_thread.py history --limit 10
```

---

## 使用注意事项

- **状态文件与媒体缓存位置**：会话状态保存在 `~/.cache/lark-thread/sessions/<session_key>.json`（可通过 `LARK_THREAD_STATE_DIR` 覆盖）；自动下载的飞书图片/文件/语音保存在 `/tmp/lark-thread-media/<session_key>/`。
- **单机单 App 原则**：同一台机器可同时开多个 conversation 并发监听（共享本地 `lark-cli` 事件总线广播）；若在多台开发机同时使用，请为每台机器分别创建独立的飞书应用。
- **权限审批与高危操作**：若飞书指令触发了需要本地终端交互审批的操作，手机端看不到终端弹窗；涉及删库/删文件/强推等高危动作建议回到终端确认。
- **请勿在话题内发送密钥**：话题内容与附件会留在飞书服务端，请避免输出 API Key、Token 或私钥原文。
