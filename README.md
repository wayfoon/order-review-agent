# 锋卫 AI 审单Agent · 金融级智能审单系统

本目录是「锋卫 AI 审单Agent」的源码包，前后端分离两部分组成：

- **后端** `order-review-agent`：LangGraph Server，承载审单状态机、审批门、会话持久化。
- **前端** `order-review-ui`：Agent Chat UI，承载会话列表、消息渲染、审批卡和 Studio 深链。

后端注册了双图：

| 图名             | 用途                           | 前端切换方式                      |
| -------------- | ---------------------------- | --------------------------- |
| `agent`        | 对话 Agent（DeepSeek + 会话持久化） | `?assistantId=agent`        |
| `order_review` | 锋卫智能审单Agent                  | `?assistantId=order_review` |

## 一、目录结构

| 路径                    | 作用                  | 说明                         |
| --------------------- | ------------------- | -------------------------- |
| `order-review-agent/` | LangGraph Server 后端 | 审单图、感知子图、HITL、卡口超时 worker    |
| `order-review-ui/`    | Agent Chat UI 前端    | Next.js 会话界面、审批卡、Studio 入口 |
| `附件/`                | 素材目录                | 验证Agent功能的附件    |
| `docs/images/`        | 根目录配图               | 总览截图                       |

## 二、环境准备

| 项             | 要求                   | 建议                     |
| ------------- | -------------------- | ---------------------- |
| Node.js       | ≥ 18.18（Next.js 硬要求） | 22.22.2 ✅              |
| pnpm          | ≥ 9                  | 12.21.0 ✅              |
| Python        | 3.11+（官方）            | 3.13 实测可装可跑 ✅          |
| langgraph-cli | 最新                   | 装到 0.4.43 ✅            |
| langgraph-api | 随 cli 拉取             | 0.18.3 ✅               |
| colorama      | **Windows 必装**       | 可能 `langgraph dev` 起不来 |

开跑前建议先核对一遍版本：

```powershell
node -v          # ≥ v18.18
pnpm -v          # ≥ 9
python --version # ≥ 3.11
langgraph --version
```

## 三、项目特色与难点

本项目不是“聊天机器人套壳”，而是把应收账款融资审单拆成可执行、可审计的 Agent 工作流；难点集中在**业务转换、规则与模型分工、人机协同**三处。

| 维度 | 设计与难点 |
|---|---|
| 项目定位 | **金融级 AI Agent 应用**：以 LangGraph 状态机编排受理 → 感知 → 理解 → 取证 → 决策 → 审批门 → 执行 → 归档，全链路可回放、可审计。 |
| 业务转换 | **摒弃“表单搬家”**：不是把线下表单做成网页，而是把审单业务转成 Agent 可执行的判断链——齐套判断、主体对齐、金额/日期/账期核验、冲突裁决、补件与审批动作。 |
| 模型边界 | **规则兜底、模型增强**：C1~C5 硬规则由确定性规则引擎判定；LLM 只做分类兜底、跨单据关系推理和表达优化，不改字段值、不判数值对错、不掌握路由。 |
| LLM 工程 | **至少 5 处 LLM 调用**：对话、感知分类、理解层关系推理、决策结论解读、补件建议；统一走 `llm_client._invoke()`，逐条写入固定日志 `logs/llm_calls.log`，记录提示词、原文返回、token、耗时与错误。 |
| 人机卡点 / HITL | **3 处人工卡口**：齐套确认、语义对齐复核、审批门，均为 `interrupt`；Accept / Ignore 驱动不同分支，超时按“未放行”处理，写操作不自动执行。 |

## 四、效果预览

访问地址：

```text
http://localhost:3000/
```

打开后先进入首页，在这里选择进入「对话 Agent」或「审单 Agent」：

![新首页](docs/images/home-entry.png)

后端默认以 `strict` 模式运行，首次打开会进入授权登录界面：

![授权登录界面](docs/images/auth-login.png)

### 1. 审单 Agent

进入审单工作台后，上传合同、发票等材料，系统按感知 → 理解 → 取证 → 决策 → 审批门 → 执行 → 归档的顺序推进：

![审单 Agent 工作台](docs/images/review-chat.png)


一组真实上传材料的完整过程如下。

只上传一个附件，支持 PDF 解析：

![只上传一个附件](docs/images/review-upload-single.png)

不齐套时逐项提示缺少的材料：

![不齐套提示](docs/images/review-checklist-missing.png)

再补传一份后重新核对，提示齐套：

![补件后齐套](docs/images/review-checklist-ready.png)

齐套确认后进入下一环节：

![进入下一环节](docs/images/review-next-stage.png)

进入理解层：

![理解层](docs/images/review-understand.png)

自动进入外部取证和决策层（属自动通过的用例）：

![外部取证与决策层](docs/images/review-decision.png)

规则引擎拦截的用例：

![规则引擎拦截](docs/images/review-rule-block.png)

无拦截时进入审批和执行层：

![审批与执行层](docs/images/review-approval.png)

完结后可发起下一轮：

![完结与发起下一轮](docs/images/review-done.png)

对话框支持多个附件：

![对话框多附件](docs/images/review-multi-attachments.png)

### 2. 对话 Agent应用

![对话 Agent](docs/images/chat-agent.png)


## 五、流程图 Studio

审单图与对话图都注册在 LangGraph Server 上，可在 LangSmith Studio 中查看拓扑、展开子图、定位中断节点；本地也提供 `state-viewer.html` 做离线看图。

### 1. 审单主图（一级主流程节点）

通过官方 LangSmith Studio 查看 `order_review` 主图，可见一级主流程节点与中断标记：

![Studio 审单主图](docs/images/studio-main-graph.png)

### 2. 感知层二级子图

感知 `perceive` 展开后的二级子图，按「登记 → 分类 → 解析 → 校验 → 反馈 → 齐套确认 → 确认播报」推进：

![Studio 感知层二级子图](docs/images/studio-perceive-subgraph.png)

### 3. 本地静态看图 `state-viewer.html`

不依赖 LangSmith key，双击 `order-review-agent/state-viewer.html` 即可查看图结构；图数据实时读取 `/assistants/{id}/graph?xray=1`，不落盘。

![state-viewer 图结构](docs/images/state-viewer-graph.png)

开启「高亮当前会话路径」后，可按 `values.trace` 与 `next` 叠加显示当前会话走过的节点：

![state-viewer 执行轨迹](docs/images/state-viewer-highlight.png)

### 4. 审单完整流程图

审单主图的完整走向，包含条件边、齐套确认、补件、转人工、审批门、执行与归档分支：

![审单完整流程图](docs/images/mermaid-graph.png)

### 5. 对话 Agent 图-最简单的应用

对话 Agent 的 Studio 图只有一个 `chat` 节点，用于验证统一 LLM 客户端、会话持久化与鉴权链路：

![Studio 对话图](docs/images/studio-chat-graph.png)

> Studio 图用于查看拓扑与中断位置；具体执行路径以 `/threads/{thread_id}/history` 的 `next` 序列为准。

## 六、子项目文档

- 后端安装、配置、图注册、HITL、接口、真实材料验收 → [order-review-agent/README.md](order-review-agent/README.md)
- 前端安装、配置、上传操作、Studio 入口、验收 → [order-review-ui/README.md](order-review-ui/README.md)

## 七、联系

联系方式：wayfoon

其他开源项目：
- [机眸智价 PhoneSnap AI Quote](https://github.com/wayfoon/phone-snap-ai-quote.git)
