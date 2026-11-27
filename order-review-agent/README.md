# order-review-agent · LangGraph Server 后端

本目录是「锋卫 AI 审单」的 **LangGraph Server 后端**，负责：

- 审单主干状态机：受理 → 感知 → 理解 → 取证 → 决策 → 审批门 → 执行 → 归档；
- 感知层七步子图：登记 → 分类 → 解析 → 校验 → 反馈 → 齐套确认 → 确认播报；
- 齐套性闸门：齐套继续、缺失补件、无效/待确认转人工；
- 两处人工卡口：齐套确认（感知子图的二级节点，管材料齐不齐套）与审批门（主图一级节点，管写操作放不放行），均为 `interrupt`，支持 Accept / Ignore，超过 SLA 自动了结；
- 材料解析：通道降级链 + 逐通道重试 + 尝试记录；解析不出要素即判失败，不编造要素；
- 会话持久化：thread、state、checkpoint 落在本目录 `.langgraph_api/`；
- 双图注册：`agent` 对话图 + `order_review` 审单图；支持本地账号鉴权与会话归属隔离。

## 一、启动效果

后端启动日志：

![LangGraph Server 启动日志](docs/images/langgraph-dev-startup.png)

API Docs 中的 Threads 接口：

![API Docs 中的 Copy Thread](docs/images/api-docs-copy-thread.png)

## 二、目录说明

| 路径 | 作用 |
|---|---|
| `src/agent/review_graph.py` | 审单主干图骨架：路由函数、图装配、出图、demo 场景 |
| `src/agent/review_nodes.py` | 12 个主图节点（受理/理解/取证/决策/回补/审批门/执行/补件/转人工/归档/附件/感知挂载点） |
| `src/agent/review_subnodes/perceive.py` | 感知主节点的七个二级节点：登记/分类/解析/校验/反馈/齐套确认/确认播报，含齐套性闸门与人工卡口 |
| `src/agent/parser.py` | 材料解析：通道降级链（txt/csv/xml → PDF 文本层 → OCR）、逐通道重试、尝试记录 |
| `src/agent/auth.py` | LangGraph 鉴权：本地账号认证、thread 归属过滤（`langgraph.json` 里挂载） |
| `src/agent/review_defs.py` | 主干共享定义：状态结构、常量、节点显示名、场景归一 |
| `src/agent/api.py` | 材料登记/清单查询/人工改类型/卡口待办接口（`/perception/*`），挂载在 LangGraph Server 上 |
| `src/agent/db.py` | SQLite 库访问、清单模板种子、卡口待办表 |
| `src/agent/graph.py` | 原始对话 Agent 图（DeepSeek） |
| `src/agent/state.py` | 对话 Agent 的状态定义 |
| `langgraph.json` | 图注册与鉴权配置，双图都在这里 |
| `config/agent.toml` | 运行配置：登录开关、初始管理员口令，**交付客户改这个** |
| `src/agent/config.py` | 配置解析：环境变量 > `config/agent.toml` > `.env` > 默认值 |
| `start-dev.ps1` | Windows 启动脚本，纯 ASCII，已设 `PYTHONUTF8=1` |
| `scripts/gate_timeout_worker.py` | 卡口超时 worker，扫表把超时未处理的卡口自动了结（生产需常驻） |
| `.env` | 模型与 LangSmith 配置，纯 ASCII，不提交 |
| `.langgraph_api/` | 本地持久化目录，thread/checkpoint 都在这里，**不要删除** |
| `verify_local.py` | 本地无 key 验收脚本 |
| `state-viewer.html` | 单文件状态查看器，双击即用，可看图结构与 trace |
| `req.json` / `resume.json` | curl 手工调用示例 |

代码组织约定：主节点统一放 `review_nodes.py`；二级节点按主节点分文件放 `review_subnodes/`
（一个主节点的二级节点在同一文件，不同主节点的二级节点不混在一处）。

## 三、安装

环境：Windows + Python 3.11+，PowerShell。

```powershell
Set-Location D:\work\aiwork\order-review\order-review-agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.clean.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-build-isolation --no-deps
```

`colorama` 已在 `requirements.clean.txt` 中，不要省略；否则 `langgraph dev` 会抛 `ConsoleRenderer with colors=True...` 退出。

复制模型配置：

```powershell
Copy-Item .env.example .env
```

编辑 `.env` 填入 DeepSeek 或 OpenAI-compatible 端点。**`.env` 必须保持纯 ASCII**，Windows PowerShell 5.1 用 GBK 读 UTF-8 中文注释会报 `UnicodeDecodeError`。

LLM 相关稳定配置：

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_LLM_ENABLED` | `1` | 外部 LLM 总开关；设为 `0` 时一个请求都不发，理解层按缺证据降级、感知分类保持「待确认」，用于开发省 token |
| `LLM_LOG_FILE` | `logs/llm_calls.log` | 独立调用日志（JSONL），逐条记录提示词、模型原文返回、解析结果、token 用量、耗时与错误 |
| `LLM_CLASSIFY_MAX_CHARS` | `4000` | 感知层分类兜底时送入模型的正文摘录上限 |
| `ALIGN_DISABLE_LLM` | 未设 | 只关理解层语义对齐的 LLM 层，不影响感知分类与对话图 |

注意：venv 不能跨目录搬运。若目录迁移过，必须在新位置重建 venv，并按上面顺序重装；`pip freeze` 里残留的旧 `-e <path>` 要先剔除。

## 四、启动

推荐直接运行脚本：

```powershell
.\start-dev.ps1
```

脚本等价于：

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -m langgraph_cli dev --no-browser
```

启动后：

| 能力 | 地址 |
|---|---|
| API | `http://127.0.0.1:2024` |
| API Docs | `http://127.0.0.1:2024/docs` |
| Studio | `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024` |

PowerShell 里 `curl` 是别名，发请求一律写 `curl.exe`。

## 五、图注册与鉴权

`langgraph.json`：

```json
{
  "dependencies": ["."],
  "graphs": {
    "agent": "agent.graph:graph",
    "order_review": "agent.review_graph:graph"
  },
  "auth": { "path": "./src/agent/auth.py:auth" },
  "env": ".env"
}
```

`dependencies` 不能写 `[]`，必须写 `["."]`，并保证 `pyproject.toml` 存在。

前端用 `?assistantId=order_review` 或 `?assistantId=agent` 切换；两个标签页可同时打开。

鉴权模式与初始口令配置在 `config/agent.toml`（交付客户改这一个文件即可）：

```toml
[auth]
mode = "strict"
bootstrap_token = "wayfoon"
```

| 配置项 | 取值 | 行为 |
|---|---|---|
| `mode` | `strict`（默认） | 必须登录，否则 401；会话按 owner 隔离 |
| `mode` | `local` | 免登录放行，身份标为「本地操作人（本地免登录）」；仅用于本机演示 |
| `bootstrap_token` | 任意字符串 | 账号表为空时用它建管理员 `u-admin`（**交付客户前必须改这个默认值**）；之后账号在 `local_user` 表增删 |

取值优先级（高到低）：**进程环境变量 > `config/agent.toml` > `.env` > 代码默认值**。
启动脚本不再硬编码这两个值——否则脚本里的值会反过来盖掉配置文件里客户改的内容。

临时覆盖（不动文件）：

```powershell
$env:AGENT_AUTH_MODE = "local"          # 回免登录演示模式
$env:AGENT_BOOTSTRAP_TOKEN = "<自定义初始令牌>"
.\start-dev.ps1
```

改了 `config/agent.toml` 需要重启后端才生效（配置只在启动时读一次）。

会话归属：创建 thread 时写入 `owner` 元数据（`GET /threads` 可见）；`strict` 模式下读取、搜索、发起运行、改删都限定在本人的会话内。审单记录的操作人取认证身份，客户端自报的 `operator` 只作显示名兜底，消息里会括注「客户端自报，无认证」。

前端登录行为（随模式自动切换，无需配置）：

- `local` 模式：不弹登录页，与接入鉴权前体验一致；
- `strict` 模式：无有效令牌时全屏登录页，登录后顶栏显示当前身份，退出即清本机令牌；
- 顶栏「账号管理」仅 `admin` 角色可见：建号 / 停用启用 / 重置口令。明文口令只在创建或重置的当次展示，之后库里只存哈希，忘记只能重置。

首次启动时若账号表为空，会用 `AGENT_BOOTSTRAP_TOKEN` 自动创建管理员 `u-admin`；已有账号的库不会被动过。给卡口超时 worker 单独发令牌时配 `AGENT_WORKER_TOKEN`（缺省回退用引导令牌）。

## 六、场景与路由

在审单图输入框输入场景名即可驱动不同分支：

| 输入 | 感知/业务结果 | 终态 |
|---|---|---|
| `normal` | 材料齐全 | PASS，走审批门 |
| `missing` / `miss` / `缺失` | **缺发票**（必传项） | 补件，UNREVIEWED |
| `lowconf` / `低置信` | **合同分类待确认**（必传项才有这效果） | 转人工，UNREVIEWED |
| `invalid` / `无效` | 发票解析失败 | 转人工，UNREVIEWED |
| `overdue` / `逾期` | 中登未登记 | FAIL |
| `blurry` | 识别质量差 | 走质量回补环 |
| `field_gap` | 字段缺口 | 走字段回补环 |
| `no_evidence` | 取证失败 | 走缺料回补环 |

演示场景的 task_id 是 `DEMO-<场景名>`（如 `DEMO-invalid`），按场景隔离材料表，避免不同场景的解析结果互相覆盖。**仅用于演示**：同一场景多次演示复用同一任务号，材料历史会跨会话累积；真实建单必须显式指定 `task_id`，上传接口与受理节点都不接受默认任务号兜底。

别名在 `review_graph.py` 的 `SCENARIO_ALIASES` 中统一归一；同一 thread 内切换场景会重建材料包并清掉上一单的中间态。

## 七、HITL 人工卡口

主干上有两处人工卡口，都是 `interrupt`，payload 均须符合 Agent Inbox schema：

| 卡口 | 节点 | `action_request.action` | 作用 |
|---|---|---|---|
| 齐套确认 | `感知perceive:齐套确认confirm`（感知子图内，`node_confirm`） | `confirm_checklist` | 材料齐不齐套；同意进理解，忽略按未审归档 |
| 审批门 | `审批门gate`（`node_gate`） | `approve_write` | 写操作放不放行 |

```python
{
  "action_request": {
    "action": "approve_write",
    "args": {...}
  },
  "config": {
    "allow_accept": True,
    "allow_edit": False,
    "allow_respond": False,
    "allow_ignore": True
  },
  "description": "审单放行审批：写操作执行前的人工确认"
}
```

前端点 Accept → 执行登记/归档/放款移交；点 Ignore → `verdict=UNREVIEWED`，按未审归档，不执行写操作。

**齐套清单的落点**：齐套确认在感知子图内挂起，子图已写入的数据不回写父图，因此清单走**两段可见**——挂起期在确认卡片的 `checklist` 字段里（卡片内可展开逐项对照），人点同意后由子图的「确认播报」节点把同一份清单与齐套结论落回会话。材料不齐套时不挂起，校验节点直接把清单输出到会话。

命令行恢复示例：

```powershell
curl.exe -X POST "http://127.0.0.1:2024/threads/<thread_id>/runs" --data-binary "@resume.json"
```

### 卡口 SLA 与超时

卡口挂起后会计入待办表，超过 SLA 未处理的由 worker 自动了结（按「未放行」归档，不执行写操作）：

| 卡口 | 默认 SLA |
|---|---|
| 齐套确认 | 4 小时 |
| 审批门 | 8 小时 |

```powershell
# 常驻：每 5 分钟扫一次（生产建议放计划任务/守护进程）
.\.venv\Scripts\python.exe scripts\gate_timeout_worker.py --interval 300

# 只扫一次，或先看会了结哪些
.\.venv\Scripts\python.exe scripts\gate_timeout_worker.py --once
.\.venv\Scripts\python.exe scripts\gate_timeout_worker.py --once --dry-run
```

超时与人工是并发关系，靠抢占避免双推进：worker 先认领（`pending` → `processing`）再 resume，人工只取消了结 `pending` 的卡口；谁先动谁生效，另一侧会看到「该卡口已被处理」而不再推进。

恢复时三种答复都支持：`{"approved": true}` 放行、`{"approved": false}` 忽略、`{"action": "withdraw"}` 撤回（归为未审结）。

## 八、接口清单

`/perception/*` 挂在 LangGraph Server 上（默认 `http://127.0.0.1:2024`），供前端材料面板使用。

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/perception/upload` | 上传并登记材料（multipart，可带 `task_id` / 强制类型） |
| GET | `/perception/tasks/{task_id}/materials` | 该任务已登记材料（含类型、状态、解析尝试记录） |
| GET | `/perception/tasks/{task_id}/checklist` | 该任务适用的齐套清单（模板视角） |
| GET | `/perception/tasks/{task_id}/check-results` | 最新一轮校验结论（哪个在、哪个缺） |
| PATCH | `/perception/materials/{material_id}` | **人工纠正材料类型**，作废该材料旧要素并留痕 |
| POST | `/perception/materials/{material_id}/reparse` | 单份重新解析（走通道降级链，不跑整图） |
| GET | `/perception/gates` | 卡口待办（`?status=pending` / `?task_id=` / `?thread_id=`），带剩余时长与是否超期 |
| GET | `/auth/mode` | 当前鉴权模式（前端据此决定是否弹登录页） |
| POST | `/auth/login` | 令牌换身份（登录） |
| GET | `/auth/me` | 校验令牌有效性并返回当前用户 |
| GET / POST | `/auth/users`、`/auth/users/create` | 账号清单 / 建号（仅 admin） |
| PATCH | `/auth/users/{user_id}` | 改姓名/角色、停用启用、重置口令（仅 admin） |

## 九、真实材料验收

本节由根目录 README 下沉而来，记录上传真实材料后的实测结论与必须遵守的口径。

### 1. 实测结论对照表

以下均为上传真实文件后跑出的结果（`附件/` 里的素材）：

| 上传组合 | 感知层结果 | 最终结论 |
| --- | --- | --- |
| `01_合同` + `02_发票` + `05_确权函` | 齐套 3、缺失 0、不适用 5 | 齐套卡口 → 审批门 → **通过（PASS）**，C1~C5 五条硬性规则全过 |
| 上表 ＋ `04_审批单` `06_中登` `07_征信` | 齐套 6、不适用 2 | 同上 **通过（PASS）**，报关单／物流单未打场景标签，判「不适用」 |
| 只传 `01_合同` | 发票缺失 | **未审结**，转补件挂起，提示「缺失 · 发票未上传」 |
| 只传 `01_合同` + `02_发票` | 齐套 2 | 确权函是可选项，不影响齐套，照样走到审批门 |
| `发票.pdf` + `电子回单.pdf` | 分类待确认 → 转人工 | **未审结**，提示「材料分类待确认，需人工指定类型（1 份）」 |
| 只传 `发票.pdf` | 解析失败 | **未审结**，转人工，提示「无效 · 最新一份发票解析失败」 |
| 只传 `附件一_合同.txt` | 解析失败 | **未审结**，转人工，提示「无效 · 最新一份合同解析失败 · 文本通道：读到文字但未匹配到关键要素」 |

通过的用例里，系统从合同与发票里解析出：应收账款金额 **3,800,000.00 元**、交易日期 **2026-11-02**、交易对手 **广州某某电子制造有限公司**；五条一致性规则分别为——发票金额不超合同、合同到期日未届满（2027-05-01，剩余 155 天）、确权函金额等于合同金额、账期 180 天在 30~180 区间内、发票号未被重复融资。

### 2. 三个必须先知道的规则

**① 文件名决定材料类型。** 系统按文件名关键词自动分类：合同／发票／审批／确权／中登／征信／报关／物流。文件名里带不出关键词的材料会判「待确认」，**整单直接转人工**——此时同一单里的其他材料连解析都不会执行。所以请按 `类型_名称.扩展名` 命名，例如 `合同_某某应收账款转让合同.txt`。

**② 解析失败是诚实失败，不会编假要素。** 真实文件读不出要素就判失败并说明原因（PDF 会先读文本层，再退 OCR），绝不用假数据把单子放过去。`附件/` 里的 3 个 PDF 是**反例素材**：其中 `发票.pdf`、`合同.pdf` 的文件名与内容不符，实际都是银行付款回单，按发票／合同类型去抽自然抽不到要素，用它们可以稳定复现解析失败与转人工。

**③ 任务归档后不能改类型、不能重解析。** 材料要素在归档时已固化进快照。发现类型判错了，请在**归档前**用材料面板的类型下拉改类型并重新解析，或直接发起新申请。

### 3. 验收清单

| 序号 | 验收项 | 方法 |
| -- | --- | --- |
| 1 | 后端 API 可用 | 打开 `http://127.0.0.1:2024/docs` |
| 2 | 双图都注册 | `curl.exe http://127.0.0.1:2024/assistants` |
| 3 | 本地无 key 看状态 | 用 `verify_local.py` + `state-viewer.html` |
| 4 | Studio 云端视图 | 用 Studio 深链，需 key；无 key 可跳过 |
| 5 | 上传链路跑通 | 上传 `附件/01_合同`+`02_发票`+`05_确权函`，过齐套卡口与审批门，结论应为「通过」 |
