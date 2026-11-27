# order-review-ui · Agent Chat UI 前端

本目录是「锋卫 AI 审单」的 **Agent Chat UI 前端**，基于 `create-agent-chat-app` 脚手架生成，技术栈 Next.js + TypeScript + Tailwind + `@langchain/langgraph-sdk`。

职责：

- 会话列表（Thread History）与多会话切换；
- 消息流渲染，含 Markdown、工具调用、审批卡；
- Agent Inbox 交互卡：Accept / Ignore 真正驱动后端分支；
- 完成态回执展示；
- Open in Studio 深链：审批卡、顶栏、历史记录三处入口；
- 通过 `?assistantId=` 切换 `agent` 对话图与 `order_review` 审单图。

## 一、脚手架与依赖安装

脚手架初始化时的选项：

![create-agent-chat-app 初始化](docs/images/create-agent-chat-app-init.png)

依赖安装过程：

![pnpm 安装依赖](docs/images/pnpm-install.png)

审单图运行界面：

![审单图聊天与回执](docs/images/order-review-chat.png)

## 二、目录说明

| 路径 | 作用 |
|---|---|
| `apps/web/` | Next.js 应用，端口 3000 |
| `apps/web/.env.local` | 前端连接后端的环境变量 |
| `apps/web/src/components/thread/` | 会话、消息、审批卡、历史记录 |
| `apps/web/src/components/thread/agent-inbox/` | Agent Inbox 适配与 Studio 按钮 |
| `package.json` | pnpm workspace 根脚本 |
| `pnpm-lock.yaml` | 依赖锁文件 |
| `启动.txt` | 日常启动命令备忘 |

## 三、安装

环境：Windows + Node.js + pnpm 10.6.3。

```powershell
Set-Location D:\work\aiwork\order-review\order-review-ui
pnpm install
```

若换机器或 pnpm store 漂移，显式固定 store：

```powershell
pnpm config set store-dir D:\work\aiwork\.pnpm-store
```

配置 `apps/web/.env.local`：

```dotenv
NEXT_PUBLIC_API_URL=http://127.0.0.1:2024
NEXT_PUBLIC_ASSISTANT_ID=agent
```

必须是 `127.0.0.1`，不能写 `localhost`；否则某些环境下 SDK 连接会失败。

## 四、启动

**先启动后端**，再启动前端。

```powershell
pnpm --filter web dev
```

直接打开 `http://localhost:3000/` 进入首页选择 Agent；也可跳过首页直达工作台：

```text
http://localhost:3000?assistantId=order_review
```

对话 Agent：

```text
http://localhost:3000?assistantId=agent
```

注意：**不要运行根目录 `pnpm dev`**。根脚本会同时启动 agents server，抢占后端 2024 端口。日常只用 `pnpm --filter web dev`。

## 五、使用

### 1. 切换图

| URL 参数 | 图 | 说明 |
|---|---|---|
| `?assistantId=agent` | 对话 Agent | DeepSeek + 会话持久化 |
| `?assistantId=order_review` | 审单图 | 五步感知、齐套闸门、HITL、回执 |

两个标签页可以同时打开，thread 按 graph_id 过滤。

### 2. 输入场景

在审单图输入框输入：

```text
normal
missing          （miss / 缺失 / 补件 均可）
lowconf          （低置信）
invalid          （无效）
overdue          （逾期）
blurry
field_gap
no_evidence
```

`normal` 会走到审批门；`missing` 会直接落补件终态。

### 3. 审批

审批卡出现后：

- **Accept** → 放行写操作，继续执行、归档、生成回执；
- **Ignore** → `verdict=UNREVIEWED`，按未审归档，不执行写操作。

审批通过后聊天窗口会看到「审单完成」与回执列表。

### 4. Studio 入口

右上角或审批卡上的 **Open in Studio** 会打开深链，参数包含：

```text
baseUrl + render=interact + mode=graph + assistantId(UUID) + threadId
```

入口位置：

- 审批卡内；
- 会话页顶栏；
- Thread History 每条历史记录。

`assistantId` 必须是 `/assistants/search` 查到的 UUID，不是 `agent` / `order_review` 这种图名。

### 5. 会话历史

左侧 Thread History 列出的会话，是前端拿 `apiUrl` 去后端 `threads.search` 拉来的，**不是浏览器本地存储**。如果列表为空，先查后端 2024 是否已启动、`.env.local` 的 apiUrl 是否正确。

## 六、前端验收

| 序号 | 检查项 | 预期 |
|---|---|---|
| 1 | 打开 `?assistantId=order_review` | 审单图可发消息 |
| 2 | 输入 `normal` | 出现审批卡 |
| 3 | Accept | 出现「审单完成」与回执 |
| 4 | Ignore | 落未审，无写操作回执 |
| 5 | 新建会话再切回 | 历史消息还在 |
| 6 | 重启后端再打开 | 会话列表仍在 |
| 7 | Studio 按钮 | 能打开图视图并定位 thread |

## 七、拖拽上传与齐套清单

文件拖进输入框（或点回形针选择）即上传到后端登记，附件卡片下方立即出现**齐套清单**：

- 刚上传、还没审单 → 逐项显示「未校验」，合同/发票标红「必传」，先看清还差什么。
- 点 Send 触发审单后 → 齐套清单改由**感知节点在会话消息里单独成条输出**（响应界面直接看到逐项结论的表格），输入框上方的清单面板收起，避免同屏重复。
- 同一会话补传文件再审 → 感知节点重新输出第 2 轮结论；失败/缺失项红色，无需额外操作。

上传阶段的清单数据来自 `GET /perception/tasks/{taskId}/check-results`。**taskId 一旦确定全程复用**（首轮 threadId 未生成时用临时号，之后不再改），否则补件会落到另一个任务、把之前传的文件丢掉。切到另一个非空 thread 时才清空清单。

> 注意：要用 `?assistantId=order_review` 才是审单图。默认 `agent` 是普通对话图，上传后只会得到通用回复，清单不会更新。

## 八、常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 前端连不上后端 | `.env.local` 写 `localhost` 或后端没起 | 改 `127.0.0.1:2024`，先启后端 |
| 侧边栏空 | nuqs `defaultValue` 未统一 | 三处 `useQueryState` 都要给 env 默认值，代码已修 |
| Studio Page not found | assistantId 传了图名 | 必须传 `/assistants/search` 返回的 UUID |
| Studio 看不到图 | 缺 `render=interact` / `mode=graph` | 深链参数要齐 |
| 页面 500 | `next build` 覆盖了 dev 的 `.next` | 停进程，改名 `.next.stale`，重启 dev |
| 审批卡只有表格没按钮 | 中断 payload 不符合 HumanInterrupt schema | 后端 `node_gate` 四个 `allow_*` 必须齐 |
| 完成后聊天窗口没变化 | 终态没写 `messages` | 后端 `node_archive` 需补 AIMessage |

## 九、快速试用（上传真实材料）

本节由根目录 README 下沉而来，是最接近生产的一条路径：把真实的合同、发票、确权函传进去，系统走**感知 → 理解 → 决策 → 审批门**全流程，材料缺没缺、要素对不对、能不能放款，全部由实际内容算出来，不是写死的场景。

`附件/` 目录已备好一套可直接上传的素材：9 份分类文本材料（`01_`~`09_`，合同／发票／审批单／确权函／中登／征信／报关单／物流单）、1 份残缺样本（`附件一_合同.txt`，44 字节）、3 份 PDF 反例。素材在 `../附件/`，相对于本目录。

### 1. 上传材料

打开 `http://localhost:3000/` 进入首页，选择「审单 Agent」（strict 模式需先用引导令牌登录），然后：

- 点输入框左下角的蓝色 **「上传材料」** 胶囊选择文件，可多选；
- 或直接把文件**拖进输入框**（拖入时提示「松开即登记到本次审单」）；
- 附件区显示「本次材料 N 份」，每份一个文件名胶囊，可单独移除或「全部清空」；
- 点 **发送**。输入框留空时系统会自动带上「上传材料 N 份，请登记并核验齐套性」。

支持可上传 14 种格式（PDF / OFD / XML / 图片 / Office / TXT / CSV），单份不超过 20 MB。但**解析通道目前只覆盖 txt / csv / xml / PDF / 图片**——OFD 与 Office 文件能收下来，却抽不出要素，会判解析失败转人工。

### 2. 两道人工卡口

| 卡口 | 出现时机 | 卡片内容 | 按钮含义 |
|---|---|---|---|
| **齐套确认** | 感知层解析完、进入理解层之前 | 8 项材料的齐套清单（齐套／缺失／无效／待确认／不适用） | 同意 = 进入要素理解；忽略 = 按未审归档 |
| **审批门** | 决策给出结论、写操作执行之前 | 结论 + 关键要素 + 3 个待执行动作 | 同意 = 执行写操作；忽略 = 按未审归档，不执行 |

审批门上的写操作是：**中登登记**（API）、**归档落库**（台账＋凭证＋影像）、**放款移交（非放款）**。

### 3. 只想快速看结论时

不传文件、直接在聊天框输入场景名，也能跑通全流程（走的是内置演示数据，不做真实解析）：

| 输入 | 结果 |
| --- | --- |
| `normal` | 材料齐全 → 审批门 → 执行 → 归档，结论通过 |
| `missing` / `miss` / `缺失` | 缺确权函 → 补件，结论未审结 |
| `lowconf` / `低置信` | 分类待确认 → 转人工，结论未审结 |
| `invalid` / `无效` | 发票解析失败 → 转人工 |
| `overdue` / `逾期` | 中登未登记 → 驳回 |
| `blurry` / `field_gap` / `no_evidence` | 分别演示质量环、字段环、缺料环 |

审批卡点 **Accept** 继续放行，点 **Ignore** 按未审归档。

### 4. 会话与验收补充

- 历史会话按时间倒序，Studio 入口常显；左侧「开启新会话」新建会话，标题点击用于重命名。
- 上传后若清单不刷新，先确认地址带 `?assistantId=order_review`，且后端 2024 已启动。
