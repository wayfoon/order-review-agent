# order-review-ui · Agent Chat UI 前端

「锋卫 AI 审单」的 Agent Chat UI 前端，基于 Next.js + TypeScript + Tailwind + `@langchain/langgraph-sdk`，承载审单会话、材料上传、齐套清单、Agent Inbox 审批卡与 Studio 深链。

## 一、核心能力

| 能力 | 说明 |
|---|---|
| 双图切换 | `?assistantId=agent` 对话 Agent，`?assistantId=order_review` 审单图 |
| 会话历史 | 左侧 Thread History 从后端 `threads.search` 拉取，按 `graph_id` 过滤 |
| 材料上传 | 输入框拖拽或回形针上传，附件卡片下方实时展示齐套清单 |
| HITL 卡片 | 齐套确认、语义对齐复核、审批门三类卡片，Accept / Ignore 真正驱动后端分支 |
| Studio 深链 | 审批卡、顶栏、历史记录三处入口，按 thread 定位图视图 |
| 鉴权 | strict 模式登录、令牌本机保存、账号管理仅 admin 可见 |

## 二、快速启动

环境：Windows + Node.js + pnpm。

```powershell
Set-Location D:\work\aiwork\order-review\order-review-ui
pnpm install
pnpm --filter web dev
```

配置 `apps/web/.env.local`：

```dotenv
NEXT_PUBLIC_API_URL=http://127.0.0.1:2024
NEXT_PUBLIC_ASSISTANT_ID=agent
```

必须是 `127.0.0.1`，不能写 `localhost`。**不要运行根目录 `pnpm dev`**：它会同时拉起 agents server，抢占后端 2024 端口。

打开 `http://localhost:3000/`，先进入首页，在这里选择进入「对话 Agent」或「审单 Agent」：

![新首页](../docs/images/home-entry.png)

后端默认以 `strict` 模式运行，首次打开会进入授权登录界面：

![授权登录界面](../docs/images/auth-login.png)

也可直达审单工作台：

```text
http://localhost:3000?assistantId=order_review
```

![审单图聊天与回执](docs/images/order-review-chat.png)

## 三、目录说明

| 路径 | 作用 |
|---|---|
| `apps/web/` | Next.js 应用，端口 3000 |
| `apps/web/.env.local` | 后端地址与默认图 |
| `apps/web/src/components/thread/` | 会话、消息、审批卡、历史记录 |
| `apps/web/src/components/thread/agent-inbox/` | Agent Inbox 适配、Studio 按钮 |
| `package.json` / `pnpm-lock.yaml` | workspace 脚本与依赖锁 |
| `start-dev.ps1` | 日常启动脚本 |

## 四、使用要点

### 1. 切换图

| URL 参数 | 图 | 说明 |
|---|---|---|
| `?assistantId=agent` | 对话 Agent | 对话 + 会话持久化 |
| `?assistantId=order_review` | 审单图 | 七步感知、齐套闸门、三处 HITL、回执 |

两个标签页可同时打开，thread 按 `graph_id` 过滤。

### 2. 审批

- **Accept**：放行写操作，继续执行、归档、生成回执；
- **Ignore**：`verdict=UNREVIEWED`，按未审归档，不执行写操作。

### 3. 上传与齐套清单

文件拖入输入框即上传到后端登记，附件卡片下方按“未校验 / 已齐套 / 缺失”展示清单；点 Send 后由感知节点在会话消息里输出逐项结论，输入框上方面板收起，避免同屏重复。

`taskId` 一旦确定全程复用；否则补件会落到另一个任务，把之前上传的文件丢掉。只有切到另一个非空 thread 时才清空清单。

### 4. Studio 入口

审批卡、会话页顶栏、Thread History 三处均可打开 Studio 深链：

```text
baseUrl + render=interact + mode=graph + assistantId(UUID) + threadId
```

`assistantId` 必须是 `/assistants/search` 返回的 UUID，不是 `agent` / `order_review` 这种图名。

## 五、联系方式

联系方式：wayfoon

