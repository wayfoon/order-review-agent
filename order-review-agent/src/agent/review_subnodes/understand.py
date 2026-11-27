# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-08
# ============================================================

"""锋卫 AI 审单 · 理解层子图（语义对齐）
=====================================================

**理解层的职责边界**（用户 2026-11-26 定稿）：
    把感知层输出的、已经结构化（原始中性）的各单据字段，
    **对齐到同一笔业务的同一个语义基准上**，并识别跨单据的语义冲突或等价关系。
    它**不判断「对不对」** —— 金额超没超、日期过没过、风险高低，
    那是下游规则引擎（Drools）的事。理解层只回答：
    「它们说的是不是同一件事，差在哪里。」

**数据分层红线**：
    感知层解析入库 = 「原始识别结果层」（`parsed_field`），装的是**原文写了什么**，
    是证据，**永久保留只读**。
    理解层的归一化是**推断**，写入独立的「归一化/对齐层」
    （`biz_entity` / `element_binding` / `align_conflict`）。
    **绝不回写 parsed_field** —— 改写它就再也分不清「模型看到的」与「原文写的」。

**四层混合架构**（金融业务不能纯靠大模型瞎猜：规则兜底，模型处理模糊文本）：
    ① 规则硬约束    确定性规则对齐，配置化、低成本、可审计
    ② 向量语义匹配  解决名称不一致（可插拔 embedding，缺端点时本地降级）
    ③ LLM 关系推理  复杂业务语义关系，结构化输出
    ④ 冲突裁决      证据融合打分，不直接采信模型

**为什么 HITL 放在父图不在子图**：
    LangGraph 的硬约束是「子图内部 interrupt 时，子图已写入的 channel 不回写父图」。
    裁决结果（冲突清单、待确认项）写在中层节点里，挂起期父图看不到 →
    人工复核卡片就拿不到要给人看的东西。
    所以：**子图只跑四层推理（无中断），父图的 understand 薄壳拿到裁决结果后再挂起**。
    这样挂起期父图能正常拿到冲突清单，resume 后再整段回写。
    （与感知子图的「齐套确认在子图内」不同，原因是清单落点不同：齐套清单走
    payload + 确认后播报两段可见，而这里的冲突清单由父图直接消费。）

目录约定：一个主节点的二级节点放同一个文件 —— 本文件 = 理解understand 的二级节点。
"""
from __future__ import annotations

import os
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command

from agent import align, db
from agent.review_defs import (
    BUSINESS_ROLES,
    ELEMENT_LABELS,
    _md_table,
    _now_iso,
    current_operator,
    _ResetList,
)

# ============================================================================
# 0. 节点显示名与参数
# ============================================================================

NODE_LABELS = {
    "load": "装载", "rules": "规则对齐", "semantic": "语义匹配",
    "llm": "关系推理", "adjudicate": "裁决",
}

# LLM 层开关：客户内网无模型端点时可关掉，只跑规则+语义。
# 环境变量 ALIGN_DISABLE_LLM=1 关闭（测试要可复现，就靠它）。
LLM_LAYER_ENABLED = os.getenv("ALIGN_DISABLE_LLM", "") not in ("1", "true", "True")

# 人工复核卡口的 SLA（小时）
REVIEW_SLA_HOURS = 4


def _nid(name: str) -> str:
    return f"{NODE_LABELS[name]}{name}"


# ============================================================================
# 1. 子图状态
# ============================================================================

class UnderstandState(TypedDict, total=False):
    # 输入（父图 → 子图）
    run_id: str                          # 任务号
    materials: list[dict]                # 感知层回写的材料表（用于定位材料类型）

    # 装载
    align_input: dict                    # 理解层输入集合（上下文 + 全部要素 + 角色白名单）
    elements: list[dict]                 # 全部感知要素（要素ID + 值 + 来源材料）

    # 四层候选
    rule_candidates: list[dict]
    semantic_candidates: list[dict]
    llm_candidates: list[dict]
    candidates: list[dict]               # 汇总后的候选（裁决器的输入）

    # 裁决
    align_result: dict                   # 裁决结果：entities / bindings / conflicts / pending
    align_stats: dict                    # 统计

    # 回写父图
    entities: list[dict]                 # 业务实体表
    bindings: list[dict]                 # 要素归属映射表
    align_conflicts: list[dict]          # 语义冲突表（待人工裁决）
    align_pending: list[dict]            # 证据不足待确认
    align_relations: list[dict]          # 跨单据字段关系事实（分期/汇总/拆分）
    messages: Annotated[list[AnyMessage], add_messages]
    trace: Annotated[list[str], _append]


def _append(current: list | None, incoming: list | None) -> list:
    return list(current or []) + list(incoming or [])


class UnderstandInput(TypedDict, total=False):
    """父图 → 理解子图的入参。

    **故意不含 messages**：父图整段历史进子图 messages 通道，resume 后回写会重复。
    """

    run_id: str
    materials: list[dict]


class UnderstandOutput(TypedDict, total=False):
    """子图 → 父图的回写键。output_schema 限定，超出这些键不外传。"""

    entities: list[dict]
    bindings: list[dict]
    align_conflicts: list[dict]
    align_pending: list[dict]
    align_relations: list[dict]
    align_stats: dict
    messages: Annotated[list[AnyMessage], add_messages]
    trace: Annotated[list[str], _append]


# ============================================================================
# 2. 五个二级节点
# ============================================================================

def node_load(state: UnderstandState) -> dict:
    """装载：拉任务上下文 + 全部感知要素 + 角色白名单。

    **只传要素 ID + 值**，原文与版式坐标留在感知层表，需要审计时再关联查。
    """
    task_id = state.get("run_id") or ""
    inp = align.load_align_input(task_id)
    elements = inp.elements
    ctx = inp.context
    body = [
        f"### 装载完成\n",
        f"任务 `{task_id}`｜产品 `{ctx.get('product') or '—'}`"
        f"｜结构 `{ctx.get('structure') or '—'}`"
        f"｜标签 {'、'.join(ctx.get('tags') or []) or '无'}",
        "",
        f"感知要素 **{len(elements)}** 条，其中参与语义对齐的 "
        f"**{len(inp.alignable())}** 条（主体类 + 标识类）。",
    ]
    return {
        "align_input": {
            "task_id": task_id,
            "context": ctx,
            "roles": inp.roles,
        },
        "elements": elements,
        "trace": [f"{_nid('load')}:{len(elements)}"],
        "messages": [],
    }


def node_rules(state: UnderstandState) -> dict:
    """第一层：确定性规则对齐。规则来自配置表，产候选不终审。"""
    inp = _rebuild_input(state)
    cands = align.run_rule_layer(inp)
    return {
        "rule_candidates": [c.as_dict() for c in cands],
        "candidates": [c.as_dict() for c in cands],
        "trace": [f"{_nid('rules')}:{len(cands)}"],
        "messages": [],
    }


def node_semantic(state: UnderstandState) -> dict:
    """第二层：向量语义匹配（无 embedding 端点时本地降级）。"""
    inp = _rebuild_input(state)
    existing = [align.Candidate(**c) for c in (state.get("rule_candidates") or [])]
    cands = align.run_semantic_layer(inp, existing=existing)
    return {
        "semantic_candidates": [c.as_dict() for c in cands],
        "candidates": list(state.get("candidates") or []) + [c.as_dict() for c in cands],
        "trace": [f"{_nid('semantic')}:{len(cands)}"],
        "messages": [],
    }


def node_llm(state: UnderstandState) -> dict:
    """第三层：LLM 跨文档关系推理。只做关系推理，不改字段值、不判业务对错。"""
    if not LLM_LAYER_ENABLED:
        return {"llm_candidates": [], "trace": [f"{_nid('llm')}:skipped"], "messages": []}
    inp = _rebuild_input(state)
    cands = align.run_llm_layer(inp)
    return {
        "llm_candidates": [c.as_dict() for c in cands],
        "candidates": list(state.get("candidates") or []) + [c.as_dict() for c in cands],
        "trace": [f"{_nid('llm')}:{len(cands)}"],
        "messages": [],
    }


def node_adjudicate(state: UnderstandState) -> dict:
    """第四层：裁决。融合三路证据，判冲突与待确认，落归一化/对齐层。"""
    task_id = state.get("run_id") or ""
    inp = _rebuild_input(state)
    cands = [align.Candidate(**c) for c in (state.get("candidates") or [])]
    result = align.adjudicate(cands, inp)
    align.persist_alignment(task_id, result)

    entities = db.list_entities(task_id)
    bindings = db.list_bindings(task_id)
    conflicts = db.list_conflicts(task_id, only_open=True)   # 只取真冲突
    # 置信不足的项单独走 pending 通道：它不进冲突表（不需人裁决），可以降级继续
    pending = [c for c in db.list_conflicts(task_id)
               if c.get("status") == "pending"]
    # 字段关系事实（分期/汇总/拆分）：不是矛盾，是模型判出的跨单据关系
    relations = [c for c in db.list_conflicts(task_id)
                 if c.get("conflict_type") == "field_relation"]

    return {
        "align_result": {
            "ok": result.ok,
            "stats": result.stats,
            "pending": result.pending,
            "relations": result.relations,
        },
        "align_stats": result.stats,
        "entities": entities,
        "bindings": bindings,
        "align_conflicts": conflicts,
        "align_pending": result.pending,
        "align_relations": relations,
        "trace": [f"{_nid('adjudicate')}:"
                  f"{len(entities)}e/{len(bindings)}b/{len(conflicts)}c"],
        "messages": [],
    }


def _rebuild_input(state: UnderstandState) -> align.AlignInput:
    """从 state 重建 AlignInput。

    子图节点之间只传 state（LangGraph 的规矩），所以这里把装载好的输入
    从 state 里取出来重新组装，而不是重新查库 —— 查库只发生在 load 节点。
    """
    ai = state.get("align_input") or {}
    return align.AlignInput(
        task_id=ai.get("task_id") or state.get("run_id") or "",
        context=ai.get("context") or {},
        elements=state.get("elements") or [],
        roles=ai.get("roles") or list(BUSINESS_ROLES.keys()),
    )


# ============================================================================
# 3. 子图装配
# ============================================================================

def build_understand_subgraph():
    """四层语义对齐子图。

    拓扑：装载 → 规则对齐 → 语义匹配 → 关系推理 → 裁决 → END
    **全程无 interrupt** —— 人工复核卡口放在父图 understand 薄壳里，
    原因见文件头：子图内 interrupt 时挂起期父图看不到子图写入。
    """
    g = StateGraph(UnderstandState, output_schema=UnderstandOutput)

    g.add_node(_nid("load"), node_load)
    g.add_node(_nid("rules"), node_rules)
    g.add_node(_nid("semantic"), node_semantic)
    g.add_node(_nid("llm"), node_llm)
    g.add_node(_nid("adjudicate"), node_adjudicate)

    g.add_edge(START, _nid("load"))
    g.add_edge(_nid("load"), _nid("rules"))
    g.add_edge(_nid("rules"), _nid("semantic"))
    g.add_edge(_nid("semantic"), _nid("llm"))
    g.add_edge(_nid("llm"), _nid("adjudicate"))
    g.add_edge(_nid("adjudicate"), END)

    return g.compile()
