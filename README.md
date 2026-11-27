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
| `order-review-agent/` | LangGraph Server 后端 | 审单图、感知子图、HITL、本地验证脚本       |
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

## 三、效果预览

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

Studio 中的审单图与中断节点：

![Studio 审单图](docs/images/review-studio.png)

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

### 2. 对话 Agent

![对话 Agent](docs/images/chat-agent.png)

Studio 中的对话图：

![Studio 对话图](docs/images/chat-studio.png)

## 四、子项目文档

- 后端安装、配置、图注册、HITL、接口、真实材料验收 → [order-review-agent/README.md](order-review-agent/README.md)
- 前端安装、配置、上传操作、Studio 入口、验收 → [order-review-ui/README.md](order-review-ui/README.md)

## 五、联系

联系方式：wayfoon
