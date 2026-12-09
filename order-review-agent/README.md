# order-review-agent · LangGraph Server 后端

面向应收账款融资审单的 LangGraph Server 后端。核心不是“把材料丢给大模型”，而是用状态机、确定性规则和人工卡口把审单过程管住：

- **双图注册**：`agent` 对话图 + `order_review` 审单图；
- **三处 HITL**：齐套确认、语义对齐复核、审批门，全部 `interrupt`；
- **五处 LLM 调用**：分类兜底、关系推理、结论解读、补件建议、对话，全部统一日志；
- **按轮留档**：`task → round → thread → snapshot` 分离，归档后不可续办。

## 一、核心设计

| 能力 | 实现 |
|---|---|
| 审单主干 | 受理 → 感知 → 理解 → 取证 → 决策 → 审批门 → 执行 → 归档 |
| 感知子图 | 登记 → 分类 → 解析 → 校验 → 反馈 → 齐套确认 → 确认播报 |
| 理解四层 | 规则对齐（0.90）→ 向量语义 / 本地降级 → LLM 关系推理（0.75）→ 裁决器 |

## 二、流程图 Studio

审单图与对话图都注册在 LangGraph Server 上，可在 LangSmith Studio 中查看拓扑、展开子图、定位中断节点；本地也提供 `state-viewer.html` 做离线看图。

### 1. 审单主图（一级主流程节点）

通过官方 LangSmith Studio 查看 `order_review` 主图，可见一级主流程节点与中断标记：

![Studio 审单主图](../docs/images/studio-main-graph.png)

### 2. 感知层二级子图

感知 `perceive` 展开后的二级子图，按「登记 → 分类 → 解析 → 校验 → 反馈 → 齐套确认 → 确认播报」推进：

![Studio 感知层二级子图](../docs/images/studio-perceive-subgraph.png)

### 3. 本地静态看图 `state-viewer.html`

不依赖 LangSmith key，双击 `state-viewer.html` 即可查看图结构；图数据实时读取 `/assistants/{id}/graph?xray=1`，不落盘。

![state-viewer 图结构](../docs/images/state-viewer-graph.png)

开启「高亮当前会话路径」后，可按 `values.trace` 与 `next` 叠加显示当前会话走过的节点：

![state-viewer 执行轨迹](../docs/images/state-viewer-highlight.png)

### 4. 审单完整流程图

审单主图的完整走向，包含条件边、齐套确认、补件、转人工、审批门、执行与归档分支：

![审单完整流程图](../docs/images/mermaid-graph.png)

### 5. 对话 Agent 图-最简单的应用

对话 Agent 的 Studio 图只有一个 `chat` 节点，用于验证统一 LLM 客户端、会话持久化与鉴权链路：

![Studio 对话图](../docs/images/studio-chat-graph.png)

> Studio 图用于查看拓扑与中断位置；具体执行路径以 `/threads/{thread_id}/history` 的 `next` 序列为准。

## 三、快速启动

环境：Windows + Python 3.11+ + PowerShell。

```powershell
Set-Location D:\work\aiwork\order-review\order-review-agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.clean.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-build-isolation --no-deps
Copy-Item .env.example .env
.\start-dev.ps1
```


### LLM 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_LLM_ENABLED` | `1` | 总开关；设为 `0` 时五处调用都只写 `skipped` 日志，不发请求 |
| `LLM_PROVIDER` | `auto` | `deepseek/openai/qwen/glm/doubao/kimi/gemini/groq/mistral/claude/openrouter/ollama/azure/custom/auto` |
| `LLM_LOG_FILE` | `logs/llm_calls.log` | JSONL 全量日志：kind、provider、模型、提示词、原文返回、token、耗时与错误 |
| `ALIGN_DISABLE_LLM` | 未设 | 只关理解层 LLM，不影响感知分类、对话图与解释类调用 |

### 五处 LLM 调用

| # | 调用点 | `kind` |
|---|---|---|
| 1 | 对话图 | `graph.chat` |
| 2 | 感知分类兜底 | `classify_document` |
| 3 | 理解层关系推理 | `chat_json` |
| 4 | 决策结论解读 | `decision_explain` |
| 5 | 补件建议 | `supplement_advice` |

五处全部走 `llm_client._invoke()`，受 `AGENT_LLM_ENABLED` 控制，逐条写 `logs/llm_calls.log`；token 用量、耗时与错误均可追溯。

### 启动后地址

| 能力 | 地址 |
|---|---|
| API | `http://127.0.0.1:2024` |
| API Docs | `http://127.0.0.1:2024/docs` |
| Studio | `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024` |

![LangGraph Server 启动日志](docs/images/langgraph-dev-startup.png)

> 鉴权模式在 `config/agent.toml`：`strict`（默认，按 owner 隔离会话）或 `local`（本机演示免登录）。账号表为空时用 `bootstrap_token` 创建管理员；正式交付按客户安全规范处理。

## 四、目录与关键文件

| 路径 | 作用 |
|---|---|
| `src/agent/review_graph.py` | 主图装配、路由函数、demo 场景 |
| `src/agent/review_nodes.py` | 12 个主图节点：受理/理解/取证/决策/回补/审批门/执行/补件/转人工/归档/附件/感知挂载点 |
| `src/agent/review_subnodes/perceive.py` | 感知层 7 个二级节点与齐套闸门 |
| `src/agent/review_subnodes/understand.py` | 理解层 5 个二级节点：装载/规则/语义/关系推理/裁决 |
| `src/agent/align.py` | 四层语义对齐、候选归并、冲突裁决 |
| `src/agent/parser.py` | 解析降级链：txt/csv/xml → PDF 文本层 → OCR，逐通道重试并留痕 |
| `src/agent/llm_client.py` | 多厂商 LLM 客户端、总开关、JSONL 日志、解释类调用 |
| `src/agent/api.py` | `/perception/*` 材料与卡口接口、`/auth/*` 登录接口 |
| `src/agent/db.py` | SQLite 访问、任务/轮次/快照、卡口待办、清单模板 |
| `src/agent/auth.py` | 本地账号认证与 thread 归属过滤 |
| `config/agent.toml` | 鉴权模式与引导令牌 |
| `scripts/gate_timeout_worker.py` | 卡口超时 worker |
| `state-viewer.html` | 单文件离线状态查看器 |

代码组织：主节点统一放 `review_nodes.py`；二级节点按主节点分文件放 `review_subnodes/`。

## 五、联系方式

联系方式：wayfoon
