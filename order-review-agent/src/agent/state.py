# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-02
# ============================================================

"""State 定义。

两个 State 并存：
    ChatState   —— 最小对话图用，只验证「前端能连上、能流式回复」
    ReviewState —— 审单图用，在业务字段之外补一个 messages

Agent Chat UI 只渲染 messages 键，所以任何要给 UI 看的图都必须有这个键。
"""

import operator
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class ChatState(TypedDict):
    """最小对话状态。"""

    # 必须是 add_messages 而不是普通 list：它按 id 去重、按序追加。
    # 换成 list 的后果是每轮覆盖历史，表现为「聊两句前面的对话就没了」。
    messages: Annotated[list[AnyMessage], add_messages]


class ReviewState(TypedDict, total=False):
    """审单状态：业务字段 + messages。

    与 代码/langgraph_order_review.py 里的 GraphState 相比，只多了一行 messages，
    其余字段原样保留，因此原有的路由函数与节点实现不需要改。
    """

    # ── 给 UI 用（新增，唯一改动）
    messages: Annotated[list[AnyMessage], add_messages]

    # ── 标识
    run_id: str
    org_id: str
    flow_version: str
    rulebase_version: str

    # ── 输入
    docs: list[dict]

    # ── 感知
    ocr: dict

    # ── 理解
    fields: dict
    external_facts: Annotated[list[dict], operator.add]   # 中登 / 征信取证结果

    # ── 决策
    decision: dict
    verdict: str                                          # PASS / FAIL / UNREVIEWED
    pending_actions: list[dict]

    # ── 回补环
    gaps: list[dict]
    loops: dict
    repair_round: int
    repair_target: str
    degrade_reason: str

    # ── 审批与执行
    approvals: Annotated[list[dict], operator.add]
    receipts: Annotated[list[dict], operator.add]

    # ── 归档
    evidence_snapshot: dict
    trace: Annotated[list[str], operator.add]
