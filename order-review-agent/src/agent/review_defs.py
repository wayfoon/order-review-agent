# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-14
# ============================================================

"""锋卫 AI 审单 · 审单主干共享定义
=====================================================

状态结构、常量、节点显示名、场景归一、演示材料桩。
被 review_nodes.py（主节点）与 review_graph.py（图主干）共同依赖，
放在最底层以避免循环引用。

红线：此模块不 import review_nodes / review_graph / review_subnodes。
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


FIELD_MIN_CONFIDENCE = 0.80        # 单字段置信度下限


KEY_FIELDS = ("amount", "trade_date", "counterparty")   # 任一缺失即补件


# 账期合理区间（天）：账期 = 合同到期日 − 签订日。
# 用户 2026-11-26 定：按默认值，不逐单讨论。
# 账期过短没有回款空间，过长超出产品覆盖能力。
TENOR_MIN_DAYS = 30
TENOR_MAX_DAYS = 180


ELEMENT_LABELS = {        # 理解层抽取出的要素 → 中文名（会话里展示用）
    "amount": "应收账款金额",
    "trade_date": "交易日期",
    "counterparty": "交易对手",
    "invoice_no": "发票号码",
    "contract_no": "合同编号",
}


FACT_LABELS = {           # 取证事项 → 中文名
    "zhongdeng": "中登登记状态",
    "credit": "企业征信",
}


ACTION_LABELS = {         # 执行动作 → 中文名
    "zhongdeng_register": "中登登记",
    "archive": "归档落库",
    # 本图不碰资金：只生成移交单交给放款编排，动作名里就写清楚，避免被读成"已放款"
    "disburse": "放款移交（非放款）",
    "handoff": "放款移交（非放款）",
}


# 结论标识：三态结论与齐套结论都要「一眼可辨」。
# Markdown 消息用图形符号打头；前端卡片用同色 lucide 图标 + 同色语义底。
# 两处语义必须同源——改这里，别在节点或组件里另写一套。
# 结论正文只写中文（通过 / 驳回 / 未审结），不再带 PASS/FAIL 码：
# 审单员看的是业务结论，英文码只在 state 与 trace 里出现。
VERDICT_LABELS = {
    "PASS": "通过",
    "FAIL": "驳回",
    "UNREVIEWED": "未审结",
}
VERDICT_ICONS = {
    "PASS": "✅",       # 绿勾：唯一表示「可放行」
    "FAIL": "❌",       # 红叉：驳回
    "UNREVIEWED": "⚠️",  # 橙警：未审结，绝不等于通过
}
COMPLETENESS_ICONS = {"齐套": "✅", "不齐套": "⚠️"}


def _verdict_md(verdict: str) -> str:
    """结论单行：图标打头 + 中文结论，如 `✅ **通过**`。"""
    return f"{VERDICT_ICONS.get(verdict, '•')} **{VERDICT_LABELS.get(verdict, verdict)}**"


def _verdict_head(verdict: str) -> str:
    """节点标题里的结论括注：`✅ 通过`。"""
    return f"{VERDICT_ICONS.get(verdict, '•')} {VERDICT_LABELS.get(verdict, verdict)}"


def _completeness_head(status: str) -> str:
    """齐套结论括注：`✅ 齐套` / `⚠️ 不齐套`。"""
    return f"{COMPLETENESS_ICONS.get(status, '•')} {status}"


GAP_LABELS = {            # 回补缺口类型 → 中文名
    "EVIDENCE": "外部事实",
    "FIELD": "单据字段",
    "QUALITY": "影像质量",
    "MATERIAL": "材料缺失",
}


WRITE_ACTIONS = ("zhongdeng_register", "disburse")      # 需过审批门的动作


RULEBASE_VERSION = "RB-2026.11.3"  # 启动时冻结的规则库版本


OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")


NODE_LABELS = {
    "intake": "受理", "perceive": "感知", "understand": "理解",
    "fetch": "取证", "decide": "决策", "repair": "回补", "gate": "审批门",
    "execute": "执行", "archive": "归档", "supplement": "补件",
    "manual": "转人工", "attach": "附件",
    # 齐套确认不是主图节点（它在感知子图里），这里登记是为了让 _node_title("confirm")
    # 能拼出「↳ 齐套确认」——感知子图要用同一套标题口径，又不能反向 import review_nodes。
    "confirm": "齐套确认",
}


# 主链序号：只给「审单主干」编号，让人一眼知道现在走到第几步。
# 补件 / 转人工 / 附件回显不占主链号——它们是中断态或问答，用 ↳ 表示「从主链分出去」，
# 给它们编 ⑪⑫ 会让人误以为流程还有下文。
# 齐套确认同理：它是感知子图的二级节点（③ 已取消），标 ↳ 表示属于上一个主节点。
NODE_SEQ = {
    "intake": "①", "perceive": "②", "understand": "③",
    "fetch": "④", "decide": "⑤", "repair": "⑥", "gate": "⑦",
    "execute": "⑧", "archive": "⑨",
    "supplement": "↳", "manual": "↳", "attach": "↳",
    "confirm": "↳",
}


def _node_title(name: str) -> str:
    """节点播报标题：序号 + 中文名，如 `⑥ 决策`、`↳ 补件`。"""
    seq = NODE_SEQ.get(name, "")
    return f"{seq} {NODE_LABELS[name]}".strip()


def _nid(name: str) -> str:
    """英文节点名 → 注册用的显示名，如 fetch → 取证fetch。"""
    return f"{NODE_LABELS[name]}{name}"


# ============================================================================
# 会话播报渲染（Markdown 助手）
# ============================================================================
# 每个大节点都要在会话里留下一段可读输出，审单员才能看出「这单走到哪一步、
# 这一步拿到了什么」。感知层输出齐套表，其余节点按同样的视觉层次组织：
#   **节点名**（状态）  →  要点列表 / 小表格
# 格式统一走 _step_md，保证会话里各节点的排版一致。
#
# 放在本文件是因为感知子图（review_subnodes/perceive.py）与主图节点
# （review_nodes.py）都要用，且感知子图不能反向 import review_nodes。

def _md_esc(v) -> str:
    """表格单元格转义：竖线会破表，换行会截行。"""
    if v is None or v == "":
        return "—"
    return str(v).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _md_table(headers: list[str], rows: list[list]) -> str:
    """渲染 Markdown 表格；无数据行时返回空串。"""
    if not rows:
        return ""
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(_md_esc(x) for x in r) + " |")
    return "\n".join(out)


def _md_bullets(items: list[str]) -> str:
    """渲染要点列表。以 4 个空格开头的条目视为嵌套子项。

    嵌套必须 4 空格：2 空格在 Markdown 里不构成嵌套，会被拍平成同级列表。
    """
    out = []
    for it in items:
        if it.startswith("    "):
            out.append("    - " + it.strip())
        else:
            out.append("- " + it)
    return "\n".join(out)


def _now_stamp() -> str:
    """会话播报时间戳（年-月-日 时:分:秒，本地时区）。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _time_md() -> str:
    """节点处理时间：Markdown 不能上色，用 #fw-time 锚点承载，前端渲染成灰字。"""
    return f"[{_now_stamp()}](#fw-time)"


def _step_md(title: str, meta: str = "", bullets: list[str] | None = None) -> str:
    """节点播报：加粗节点名 + 括注状态 + 行尾时间 + 要点列表。"""
    head = (f"**{title}**" + (f"（{meta}）" if meta else "")
            + f" {_time_md()}")
    if not bullets:
        return head
    return head + "\n\n" + _md_bullets(bullets)


def _now_iso() -> str:
    """审批留痕时间戳（秒级，本地时区）。"""
    return datetime.now().isoformat(timespec="seconds")


def _auth_field(user, key: str, default=None):
    """兼容身份对象是 dict 还是对象两种形态（langgraph-api 版本间不一致）。"""
    if isinstance(user, dict):
        return user.get(key, default)
    return getattr(user, key, default)


def current_operator(config=None, claimed: str = "") -> dict:
    """当前操作人：**身份只信认证结果，不采信 resume payload**。

    payload 里的 operator 是客户端自报的，谁都能填「张行长」；认证身份来自
    auth.py 的校验结果（config.configurable.langgraph_auth_user），伪造不了。

    返回结构直接写进 confirmations / approvals，审计要能回答三件事：
    谁批的（operator_id / name）、凭什么身份（auth_source）、什么时候（at）。

    claimed 只在**没有认证身份时**当显示名兜底，且 auth_source 标 payload / none，
    让审计一眼看出「这条记录不是真人登录批的」。
    """
    user = {}
    try:
        user = ((config or {}).get("configurable") or {}).get("langgraph_auth_user") or {}
    except Exception:                                  # noqa: BLE001
        user = {}
    uid = str(_auth_field(user, "identity", "") or "").strip()
    if uid:
        return {
            "operator_id": uid,
            "operator_name": str(_auth_field(user, "name", "") or uid),
            "role": str(_auth_field(user, "role", "") or "reviewer"),
            "auth_source": str(_auth_field(user, "auth_source", "") or "token"),
            "operator": str(_auth_field(user, "name", "") or uid),
        }
    claimed = (claimed or "").strip()
    return {
        "operator_id": "unknown",
        "operator_name": claimed or "未知操作人",
        "role": "unknown",
        "auth_source": "payload" if claimed else "none",
        "operator": claimed or "unknown",
    }


def _is_withdraw(answer) -> bool:
    """是否为「撤回」指令。

    撤回与忽略走同一个出口（按未审归档、不执行写操作），区别只在于留痕：
    忽略是「看过但不同意」，撤回是「我发起错了 / 客户撤单了」。
    两者在审计上必须分开——否则统计驳回率会把撤单算成风控否决。
    """
    return isinstance(answer, dict) and str(answer.get("action") or "").lower() == "withdraw"


def _parse_human_answer(answer):
    """兼容两种 resume 格式：
    - Agent Chat UI 按钮：list[dict]，type 为 accept/edit/response/ignore
      （Accept→通过，Edit/Response/Ignore→不通过）
    - 旧脚本 / curl：dict {"approved": true, "operator": "..."}
    统一返回 (approved: bool, operator: str)。
    """
    operator = "unknown"
    if isinstance(answer, list):
        kinds = [a.get("type") for a in answer if isinstance(a, dict)]
        approved = bool(kinds) and all(k in ("accept", "edit") for k in kinds)
        for a in answer:
            if isinstance(a, dict) and a.get("operator"):
                operator = a["operator"]
        return approved, operator
    if isinstance(answer, dict):
        if answer.get("operator"):
            operator = answer["operator"]
        if "approved" in answer:
            return bool(answer["approved"]), operator
        if "type" in answer:
            return answer["type"] in ("accept", "edit"), operator
    return False, operator


SCENARIO_ALIASES = {
    "miss": "missing",
    "missed": "missing",
    "missingmaterial": "missing",
    "缺件": "missing",
    "缺失": "missing",
    "补件": "missing",
    "缺确权函": "missing",
    "lowconfidence": "lowconf",
    "低置信": "lowconf",
    "低置信度": "lowconf",
    "无效": "invalid",
    "逾期": "overdue",
    "未登记": "overdue",
    "模糊": "blurry",
    "fieldgap": "field_gap",
    "字段缺口": "field_gap",
    "noevidence": "no_evidence",
    "无证据": "no_evidence",
    "正常": "normal",
}


def _explicit_scenario(raw: str | None) -> str:
    """只把「整句就是场景词」识别为演示指令，返回 DEMO_CASES 的 key；否则返回空串。

    旧实现做子串包含匹配，自然语言（如「这份合同的金额正常吗」）会被误判成
    normal 演示，凭空生成 6 份演示材料。演示入口必须是明确的场景词，
    真实业务描述一律走「无附件 → 建空任务」分支。
    """
    key = (raw or "").strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    if not key:
        return ""
    if key in SCENARIO_ALIASES:
        return SCENARIO_ALIASES[key]
    if key in DEMO_CASES:
        return key
    return ""


def _normalize_scenario(raw: str | None) -> str:
    """兼容旧调用（CLI 跑场景）：无明确场景时回落 normal。"""
    return _explicit_scenario(raw) or (raw or "").strip().lower() or "normal"


_SHOW_VERBS = ("显示", "查看", "列出", "列一下", "看下", "看一下", "看看",
               "给我", "展示", "打开", "链接", "在哪", "哪些", "什么")


_FILE_NOUNS = ("附件", "材料", "文件", "单据", "文档")

# 材料名词 + 状态/存在性询问：「这些单据齐了吗」「材料传了几份」
_ATTACH_STATE_RE = re.compile(
    r"(?:附件|材料|文件|单据|文档).{0,8}"
    r"(?:齐|齐全|全不全|缺|有哪些|有什么|多少份|几份|在哪|哪里|下载|链接"
    r"|传到哪|传了没|收到没|有吗|有没有)"
)

# 出现这些动作词就是在发起审单，不能被问句模式吞掉
_REVIEW_ACTIONS = ("上传", "提交", "开始", "新建", "申新", "补件", "重新",
                   "审一下", "审单", "审批", "受理", "发起", "重跑", "重审")


def _is_show_attachments(text: str) -> bool:
    """判断是否在问已登记材料（回显/齐套状态），而非发起审单。

    辅助问答，不用 LLM：动词+名词 + 名词+状态问句 + 指代+疑问语气三层规则。
    「上传/提交/新建」等动作词优先排除，避免把受理请求误判成问答。
    """
    t = (text or "").strip()
    if not t:
        return False
    if "刚才上传" in t or "刚才的" in t:
        return True
    if any(w in t for w in _REVIEW_ACTIONS):
        return False
    if not any(w in t for w in _FILE_NOUNS):
        return False
    if any(w in t for w in _SHOW_VERBS) or _ATTACH_STATE_RE.search(t):
        return True
    if any(w in t for w in ("这些", "那几", "本次", "已有", "已传", "上面")) \
            and any(w in t for w in ("?", "？", "吗", "呢")):
        return True
    return False


MATERIAL_LABELS = {
    "contract": "合同", "invoice": "发票", "oa_approval": "OA审批单",
    "confirmation": "确权函", "zhongdeng": "中登查询结果", "credit_report": "企业征信报告",
    "customs": "报关单", "logistics": "物流单",
}


# ============================================================================
# 语义对齐层：理解层的角色白名单与要素字段定义
# ============================================================================
# 理解层的职责边界（用户 2026-11-26 定稿）：
#   把感知层输出的、已经结构化的各单据字段，**对齐到同一笔业务的同一个语义基准上**，
#   并识别跨单据的语义冲突或等价关系。
#   它**不判断「对不对」**，只回答「它们说的是不是同一件事，差在哪里」。
#   业务对错仍由规则引擎判（Drools），理解层只产事实。
#
# 角色白名单：模型只允许把要素绑定到这些角色上，不允许自造角色。
# 越界 = 非法输出，裁决器直接丢弃。
BUSINESS_ROLES = {
    "applicant":              "申请人（融资申请方）",
    "counterparty_buyer":     "交易买方（债务人 / 付款方）",
    "counterparty_seller":    "交易卖方（出让人 / 转让方）",
    "guarantor":              "担保方",
    "this_transaction_invoice": "本交易发票",
    "unknown":                "角色待定",
}

# 角色互斥组：同组内的两个角色**不得**归并为同一实体。
# 「申请人不可能和担保方自动合并」是业务硬约束，不是相似度问题。
#
# **buyer / seller 互斥是风控红线**：应收账款融资里，出让人（卖方）与
# 债务人（买方）必须是两家企业。归并成一家 = 自融（自己给自己融资），
# 是最典型的虚假贸易手法。命中这条要立刻交人工，不能自动放行。
ROLE_EXCLUSIVE_GROUPS = [
    ("applicant", "guarantor"),
    ("applicant", "counterparty_buyer"),
    ("guarantor", "counterparty_buyer"),
    ("counterparty_buyer", "counterparty_seller"),
]

# 哪些材料类型、哪些字段是**主体类**字段（承载企业/个人名称，可参与实体归并）。
# 非主体字段（金额、日期、编号）不参与实体对齐，只做逐字段核对。
SUBJECT_FIELDS = {
    "contract": ["counterparty"],
    "invoice": ["seller", "buyer"],
    "oa_approval": ["applicant"],
    "confirmation": ["promisor"],
    "logistics": ["receiver", "shipper"],
    "customs": ["receiver", "consignor"],
}

# 要素类型：主体名 / 标识号 / 金额 / 日期 / 其他。
# 归一化按类型走不同管道（主体名要归一、金额要解析数字、日期要解析日期）。
ELEMENT_KIND = {
    "counterparty": "subject", "seller": "subject", "buyer": "subject",
    "applicant": "subject", "promisor": "subject", "receiver": "subject",
    "shipper": "subject", "consignor": "subject",
    "contract_no": "identifier", "invoice_no": "identifier",
    "approval_no": "identifier", "confirm_no": "identifier",
    "query_no": "identifier", "report_no": "identifier",
    "customs_no": "identifier", "waybill_no": "identifier",
    "uscc": "identifier", "reg_no": "identifier",
    "amount": "amount", "tax_total": "amount", "credit_balance": "amount",
    "overdue": "amount", "total_usd": "amount", "freight": "amount",
    "sign_date": "date", "due_date": "date", "issue_date": "date",
    "apply_date": "date", "confirm_date": "date", "promise_date": "date",
    "query_date": "date", "declare_date": "date", "ship_date": "date",
}

# 理解层不消费全部要素。按用户口径（2026-11-26）：**保持少量关键要素，不要太复杂**。
# 这里只放「参与语义对齐的主体与标识字段」——它们是对齐的输入，不是业务判断字段。
# 金额、日期等业务判断要素继续走原来的 _cross_check 口径，不动。
ALIGN_INPUT_FIELDS = sorted({
    f for fields in SUBJECT_FIELDS.values() for f in fields
} | {"contract_no", "invoice_no", "uscc"})

# 金额与日期类要素：喂给 LLM 做**跨单据关系推理**（分期/汇总/拆分），
# 不是让它判数值对错 —— 对错由 _cross_check 的确定性规则判。
AMOUNT_DATE_FIELDS = {
    "amount", "tax_total", "credit_balance", "overdue", "total_usd", "freight",
    "sign_date", "due_date", "issue_date", "apply_date", "confirm_date",
    "promise_date", "query_date", "declare_date", "ship_date",
}

# 口径等价字段组：**同一张单据里描述同一笔金额的不同口径**。
#
# 组的含义是「组内两个字段天生就不相等，不构成矛盾」：
#   · invoice.amount    = 不含税金额
#   · invoice.tax_total = 价税合计（含税）
# 380万 不含税 ↔ 429.4万 含税，**这是正常发票结构，不是数据冲突**。
#
# 为什么必须显式声明：LLM 看到两个数不一样就会报 field_mismatch，
# 而「发票金额与价税合计不一致」这种误报挂到人工卡口上，是在浪费审单员时间。
# 同理，各单据的 amount 字段虽然都叫 amount，但口径不同（合同=应收账款本金、
# 发票=不含税金额、确权函=债权确认金额、OA=申请金额），
# 跨材料比它们是**业务关系**（分期？汇总？），由 LLM 判关系、由 C1~C5 判超没超限。
FIELD_CALIBER_GROUPS = [
    # 同一张发票内的两个口径
    {"material_type": "invoice", "fields": ("amount", "tax_total")},
    # 征信报告内的两个口径
    {"material_type": "credit_report", "fields": ("credit_balance", "overdue")},
]

# 口径等价字段对（跨材料同类名不同口径的组合，也标出来便于 LLM 理解）
# 「invoice.amount vs contract.amount」这类不是矛盾，是待判的关系。
CROSS_CALIBER_PAIRS = [
    ("contract", "amount", "invoice", "amount"),
    ("contract", "amount", "confirmation", "amount"),
    ("contract", "amount", "oa_approval", "amount"),
    ("invoice", "amount", "oa_approval", "amount"),
]

# 证据来源标记（裁决器据此融合打分）
EVIDENCE_RULE = "rule_match"
EVIDENCE_EMBEDDING = "semantic_embedding"
EVIDENCE_LLM = "llm_reasoning"
EVIDENCE_SOURCES = (EVIDENCE_RULE, EVIDENCE_EMBEDDING, EVIDENCE_LLM)

# 各证据层的基准置信分与权重（裁决器融合用）
EVIDENCE_BASE_CONFIDENCE = {
    EVIDENCE_RULE: 0.90,
    EVIDENCE_EMBEDDING: 0.72,      # 0.6~0.85 区间的中心
    EVIDENCE_LLM: 0.75,
}
# 多路证据一致时的加成（每多一路一致证据 +0.08，封顶 0.98）
EVIDENCE_AGREE_BONUS = 0.08
EVIDENCE_MAX_CONFIDENCE = 0.98

# 裁决阈值：低于此值 → 待人工确认，不向下送风险审核
ALIGN_CONFIRM_THRESHOLD = 0.80

# 语义相似度阈值：超过则候选为「同一实体」（第二层）
SIMILARITY_THRESHOLD = 0.82

# 本地降级相似度阈值（未配 embedding 端点时用字符级相似度）
LOCAL_SIMILARITY_THRESHOLD = 0.85


def _fmt_size(size: int | None) -> str:
    n = float(size or 0)
    if n <= 0:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


class _ResetList(list):
    """标记一次「整表替换」写入，而不是追加。"""


def _append_or_reset(current: list | None, incoming: list | _ResetList) -> list:
    if isinstance(incoming, _ResetList):
        return list(incoming)
    return list(current or []) + list(incoming or [])


class Evidence(TypedDict, total=False):
    """证据指针：原文在哪一页、哪个框、哪份文件。"""
    doc_id: str
    page: int
    bbox: list[float]
    data_hash: str


class Field(TypedDict, total=False):
    """单个抽取字段：值 + 置信度 + 证据指针。"""
    value: str | None
    confidence: float
    evidence: Evidence


class GraphState(TypedDict, total=False):
    """审单任务全量状态。list 字段用 _append_or_reset 做增量合并。"""
    messages: Annotated[list[AnyMessage], add_messages]   # 给 Agent Chat UI 渲染用
    # 标识
    run_id: str
    # 前端显式指定的新任务号：同一 thread 内开新任务时用。
    # 与 checkpoint 里的 run_id 不同 → intake 判定为新任务并全量 reset；
    # 续办/HITL resume 不带此字段，保持原 run_id 不变。
    requested_task_id: str
    org_id: str
    flow_version: str
    rulebase_version: str

    # 输入
    docs: list[dict]
    uploads: list[dict]                                    # 前端拖拽上传的登记结果（/perception/upload 返回）
    scenario: str                                          # 整单模拟场景（overdue/blurry/...）
    intent: str                                            # review（走审单）/ attach（回显附件）

    # 感知（感知子图作为主图节点「感知perceive」运行）
    # 子图写出的每一个键都必须在父图 state 里声明，否则 LangGraph 会按
    # "unknown channel" 丢弃（并打 warning）。新增子图字段时两边同步。
    ocr: dict
    materials: list[dict]                                  # 登记结果（upload_material 行）
    perception: dict                                       # 感知层汇总：齐套状态 + 逐条清单
    report: dict                                           # 齐套表（清单项 × 状态/原因/建议）
    completeness: dict                                     # 整体齐套结论
    checklist: list[dict]                                  # 本任务适用的材料清单模板
    check_result: list[dict]                               # 校验结果表（整表替换）
    check_round: int                                       # 第几轮校验
    material_fields: dict                                  # 感知层抽到的要素（按材料分桶）
    parse_skipped: list[str]                               # 命中增量幂等键、跳过重解析的材料
    classify_rounds: dict                                  # 分类重试计数
    confirm_request: dict                                  # 齐套确认卡片 payload（子图内确认节点产出）

    # 理解
    fields: dict[str, Field]
    consistency: list[dict]                                # 跨单据一致性核对结果（理解层产出，随事实送规则引擎）
    external_facts: Annotated[list[dict], _append_or_reset]   # 中登 / 征信取证结果
    # 理解层语义对齐（归一化/对齐层）
    entities: list[dict]                    # 业务实体表（归一后的主体）
    bindings: list[dict]                    # 要素归属映射表
    align_conflicts: list[dict]             # 语义冲突表（待人工裁决）
    align_pending: list[dict]               # 证据不足待确认
    align_relations: list[dict]             # 跨单据字段关系事实（分期/汇总/拆分）
    align_stats: dict                       # 对齐统计
    align_reviewed: bool                    # 人工复核是否已执行
    align_review_ok: bool                   # 人工复核是否通过（不通过则不向下走）

    # 决策
    decision: dict
    verdict: str                                          # PASS / FAIL / UNREVIEWED
    pending_actions: list[dict]

    # 回补环（决定「料不够时回到哪、还能回几次」）
    gaps: list[dict]                 # 当前缺口：type / code / hint
    loops: dict                      # 各节点自己的重试计数，单环上限 2
    repair_round: int                # 全局回补轮次，上限 2
    repair_target: str               # 本轮回哪个节点
    degrade_reason: str              # 为什么落「未审」，审计与排障用

    # 审批与执行
    confirmations: Annotated[list[dict], _append_or_reset]   # 感知齐套确认（进理解前）
    approvals: Annotated[list[dict], _append_or_reset]
    receipts: Annotated[list[dict], _append_or_reset]

    # 归档
    evidence_snapshot: dict
    rerun_trigger: str                             # 本轮触发原因 initial/supplement/rerun（写快照）
    rerun_reason: str                              # rerun 的触发说明（写快照）
    trace: Annotated[list[str], _append_or_reset]


DEMO_CASES = {
    "normal":  "normal",      # 材料齐全 → 齐套 → 走完整链路
    "missing": "missing",     # 缺发票（必传项）→ 齐套闸门 → 补件
    "lowconf": "lowconf",     # 征信分类待确认 → 闸门 → 转人工
    "invalid": "invalid",     # 发票解析失败 → 闸门 → 转人工
    "overdue": "overdue",     # 材料齐全 → 齐套 → 中登未登记 → FAIL
    # 三个回补场景：分别演示质量环 / 字段环 / 缺料环（材料均齐全）
    "blurry":  "blurry",
    "field_gap": "field_gap",
    "no_evidence": "no_evidence",
}


_DEMO_FILENAMES = {
    "contract": "合同_应收账款转让合同（演示）.txt",
    "invoice": "发票_增值税专用发票（演示）.txt",
    "oa_approval": "OA审批单（演示）.txt",
    "confirmation": "确权函（演示）.txt",
    "zhongdeng": "中登查询结果（演示）.txt",
    "credit_report": "企业征信报告（演示）.txt",
}


def _demo_material_bundle(kind: str) -> list[dict]:
    """按 demo 场景构造材料包（感知层桩输入）。

    · normal / overdue / field_gap / blurry / no_evidence → 材料齐全（齐套，继续后续链路）
    · missing → **缺发票**（合同、发票是 11.3 起的两个必传项）→ 齐套闸门 → 补件
    · lowconf → 征信分类待确认（闸门 → 转人工）
    · 另设 invalid → 发票解析失败（闸门 → 转人工）

    注意：桩里造 6 类材料，比当前模板的 2 个必传项多——多出来的 4 类正是「可选」项，
    传了照样校验、照样算齐套。真正决定是否补件的只有必传项。
    """
    kind = _normalize_scenario(kind)   # 兼容 miss / 缺失 / 补件 等别名
    required = ["contract", "invoice", "oa_approval", "confirmation", "zhongdeng", "credit_report"]

    def mk(t: str, demo: str = "normal") -> dict:
        # doc_id 带场景前缀：演示桩按 doc_id 造稳定哈希，两个场景若共用同一个 doc_id，
        # 会被增量幂等（sha256 全局查）当成同一份文件复用解析结果，场景之间互相污染。
        # filename 给中文名：界面上的齐套清单与证据来源要能让审单员对上文件，
        # 不能把 normal-contract-1 这类内部 ID 铺到界面上。
        return {"doc_id": f"{kind}-{t}-1", "type": t, "demo": demo,
                "filename": _DEMO_FILENAMES.get(t, f"{t}（演示）.txt")}

    if kind == "missing":
        # 缺发票：必须拿必传项做缺口，缺可选项不会被判缺失（11.3 起确权函已改为可选）
        return [mk(t) for t in required if t != "invoice"]
    if kind == "lowconf":
        # 合同（必传项）分类待确认 → 闸门 → 转人工。
        # 这里必须用必传项：可选项的分类待确认不阻塞齐套，走不到转人工。
        # doc_id 故意不含类型关键字、也不预设 type，让分类落到「模型兜底」桩上，
        # 否则文件名命中规则会直接给出类型，ambiguous 永远不生效。
        docs = [mk(t) for t in required]
        docs[0] = {"doc_id": f"{kind}-doc1", "type": None, "demo": "ambiguous"}
        return docs
    if kind == "invalid":
        # 发票解析失败 → 无效
        docs = [mk(t) for t in required]
        docs[1]["demo"] = "parse_fail"   # invoice 解析失败
        return docs
    # 默认：材料齐全
    return [mk(t) for t in required]
