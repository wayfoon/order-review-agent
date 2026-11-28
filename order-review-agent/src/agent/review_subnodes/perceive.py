# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-20
# ============================================================

"""
锋卫 AI 审单 · 感知perceive 主节点的二级节点
=====================================================

**归属：感知perceive 主节点的二级节点集合，全部在本文件。**
按目录约定（见 review_subnodes/__init__.py），同一主节点的二级节点必须在同一文件，
不同主节点的二级节点不能混在一处。将来其他主节点要拆子图，各建各的文件。

把原「感知 perceive」单节点升级为**七步流水线**，末端插一道「齐套性确认闸门」。

七步（对应材料清单模板 → 原始结构化数据 → 人工放行）：
    1. 登记   register   —— 文件入上传材料表，哈希去重；原始文件进对象存储，库内只存路径+元数据
    2. 分类   classify   —— 判「这是什么附件」：人工指定 > 文件名规则 > 分类模型兜底
    3. 解析   parse      —— 按附件类型走对应解析通道，结果落结构化要素表，带原文位置
    4. 校验   validate   —— 实际材料 vs 材料清单模板逐项比对，结论五态，这是齐套性闸门
    5. 反馈   report     —— 汇总逐条齐套表（清单项 × 状态/原因/建议动作/依据材料）
    6. 齐套确认 confirm  —— **人工卡口**：清单塞进确认卡片，人点同意才放行
    7. 确认播报 announce —— 确认后把齐套清单落到会话，附结论与确认人

为什么「确认」在感知子图里，以及挂起期怎么让人看到清单
----------------------------------------------------
齐套确认判定的对象就是感知层产出的齐套表，放在感知下面语义才闭合；
主图一级节点留给跨阶段的关口（审批门 gate 管写操作）。

但子图内 interrupt 有一条硬机制（已实测）：**挂起时父图 channel 里还没有子图写的数据**，
要等子图整体结束才落地。所以挂起期间写进 messages 的清单，响应界面看不到。
对策是「两段可见」：
    · 挂起期 → 清单改由**确认卡片 payload 自带**（checklist 字段），人在卡片里逐项核对；
    · 恢复后 → 由 confirm 之后的 announce 节点把同一份清单落到会话，可回溯、可对照。

真子图带来的两条硬约束（均已实测）
--------------------------------
（一）父图的 state 会整体传给子图。若父图的 messages 进了子图的 messages 通道，
子图 resume 完成后回写父图时，整段历史消息会被重复追加一遍。
因此感知子图只接收 run_id + docs 两个入参（PerceptionInput），
子图自己的 messages 只装感知层新产出的播报。

（二）子图内 interrupt 挂起时，父图 channel 里还没有子图先前写的数据。
所以**挂起前不要写需要被人看到的 messages**（写了也看不到，resume 后还会与
announce 的清单重复）；齐套时 report 只写 state 不发消息，等 announce 统一落会话。
不齐套时子图不挂起，report 的消息能正常回写，所以照常发。
另：任务号 run_id 仍由父图「受理」节点产出，子图只读不生成——
否则挂起时父图没有任务号，清单面板与归档回查都会失效。

三条口径（已拍板，不要改回去）
------------------------------
（一）**材料状态只描述这份材料自己，不承载齐套结论。**
    状态只有：已上传 / 已分类 / 已解析 / 解析失败 / 待确认。
    「缺不缺」是校验结果表的事。模板要发票、你传了发票，材料状态就是「已解析」，
    至于模板要不要它、还差几份，那是 check_result 的结论。
（二）**清单项 item 就是附件类型。**
    模板配「要传发票」，分类结果也产出 invoice，两边同一编码，校验直接相等比对。
（三）**多份同类，以最新上传的那份为准。**
    同一类型传了三版，审核看的是最后一份；旧版本不删除、留在登记表并标「已失效」，
    结论与「依据材料」都指向最新那份，旧版不进齐套表。
    「已失效」是材料自己的生命周期态（被顶替），区别于结论表的「无效」（本身不合格）。

设计原则（与方案口径一致）
----------------------------
- **不是每个业务步骤都要是图节点**。判定标准：这个步骤是否需要
  ① 单独中断人工（HITL）② 单独重试 ③ 单独分支路由 ④ 单独在 Studio 追踪快照。
- 因此：
    · 登记（哈希去重短路）、分类（低置信/冲突→待确认）、校验（缺件/无效→分支）→ 图节点
    · 解析 → 图节点（要在 Studio 追踪快照；失败不阻塞，置「解析失败」进反馈清单）
    · 反馈 → 图节点（流水线收口、输出齐套表，单独追踪有意义）
    · 确认 → 图节点（人工卡口，必须在 Studio 里能看到挂起与放行）
    · **要素入库（纯 DB 写）→ 内部函数 _persist_fields()，不占图节点**

本模块对人可演示：真实上传的 .txt 会被真读、真抽字段、真落库；
没有原件（demo://）的演示材料走桩。生产上把 PDF/OCR 通道换成真实客户端即可。
"""

from __future__ import annotations

import hashlib
import json
import operator
import pathlib
import re
import time
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from agent import db
from agent.llm_client import classify_material_type, llm_enabled
from agent.review_defs import (
    MATERIAL_LABELS,
    _completeness_head,
    _md_table,
    _is_withdraw,
    _node_title,
    _now_iso,
    _parse_human_answer,
    _step_md,
    current_operator,
)

# ============================================================================
# 0. 可调参数
# ============================================================================

CLASSIFY_MIN_CONFIDENCE = 0.60    # 分类置信度下限，低于此值 → 待确认
CHECKLIST_VERSION = db.CHECKLIST_VERSION

# 节点显示名（沿用 review_graph.py 的「中文标签 + 英文原名」约定）
# 本表只登记**感知子图**的二级节点；主图节点的显示名在 review_defs.py。
NODE_LABELS = {
    "register": "登记", "classify": "分类", "parse": "解析",
    "validate": "校验", "report": "反馈", "confirm": "齐套确认",
    "announce": "确认播报",
}

# 齐套表「结论」列的视觉标识：逐项也能一眼分辨，不用读文字。
# 语义与 review_defs 的三态结论一致——绿=可放行，红=硬缺口，橙=待定。
CONCLUSION_ICONS = {
    db.CONCL_OK: "✅",
    db.CONCL_MISSING: "❌",
    db.CONCL_INVALID: "⚠️",
    db.CONCL_UNCERTAIN: "⚠️",
    db.CONCL_NA: "➖",
}


def _nid(name: str) -> str:
    return f"{NODE_LABELS[name]}{name}"


# ============================================================================
# 1. 感知层状态（子图内用，字段从主图 GraphState 读入/写回）
# ============================================================================

class PerceptionState(TypedDict, total=False):
    # 输入（父图 → 子图，只传这两个，见 PerceptionInput）
    run_id: str                     # 任务号（= 主图 run_id），登记落库的外键
    docs: list[dict]                # 待处理材料（每个 dict 一份文件）
    # 登记
    # 注意：这里必须是「整表替换」而不是 operator.add。每个节点回写的是完整材料表，
    # 用 add 会指数级翻倍（3 份 → 6 → 12），登记结果就脏了。
    materials: list[dict]           # 上传材料表行
    # 分类
    classify_rounds: dict           # 分类重试计数
    # 解析
    material_fields: dict           # 结构化要素表（材料ID → 字段名 → 值/证据）
    parse_skipped: list[str]        # 命中增量幂等键、跳过重解析的材料
    # 校验（齐套性闸门）
    checklist: list[dict]           # 材料清单模板（按任务三元组解析后）
    check_result: list[dict]        # 校验结果表行（同样整表替换）
    completeness: dict              # 整体齐套结论：status + 逐项明细
    check_round: int                # 第几轮校验（落库用）
    # 反馈
    report: dict                    # 齐套表（清单项 → 状态/原因/建议动作）
    gaps: list[dict]                # 材料缺口（缺失/无效/待确认），供主图分流
    perception: dict                # 感知层汇总（齐套状态 + 登记份数）
    # 齐套确认（子图内唯一的人工卡口；清单走卡片 payload 与确认后播报两段可见）
    confirm_request: dict            # 确认卡片 payload（清单行结构 + 齐套状态）
    confirmations: list[dict]        # [{"approved": bool, "operator": str}]，父图据此放行/未审归档
    # 回写主图
    ocr: dict                       # 兼容主图 route_after_perceive 读取
    messages: Annotated[list[AnyMessage], add_messages]      # 感知层播报
    trace: Annotated[list[str], operator.add]


class PerceptionInput(TypedDict, total=False):
    """父图 → 感知子图的入参。

    **故意不含 messages**：父图整段历史一旦进子图的 messages 通道，
    子图 resume 后回写父图会把历史消息再追加一遍（实测会重复）。
    """

    run_id: str
    docs: list[dict]


class PerceptionOutput(TypedDict, total=False):
    """感知子图 → 父图的回写键（output_schema 限定，超出这些键不外传）。

    每个键都必须在主图 GraphState 里声明，否则父图按 unknown channel 丢弃。
    """

    materials: list[dict]
    ocr: dict
    report: dict
    completeness: dict
    checklist: list[dict]
    check_result: list[dict]
    check_round: int
    material_fields: dict
    parse_skipped: list[str]
    classify_rounds: dict
    perception: dict
    gaps: list[dict]
    confirm_request: dict
    confirmations: list[dict]
    messages: Annotated[list[AnyMessage], add_messages]
    trace: Annotated[list[str], operator.add]



# ============================================================================
# 2. 附件类型表（与 db.SEED_ITEMS 的 item 编码一一对应）
# ============================================================================

# 文件名先验关键字：登记/分类两级都靠它。这是「人工标注」的最轻形态——
# 不改文件内容、不做前端标注页，把文件名起对就等于标注对了。
_TYPE_KEYWORDS = (
    ("contract",      ("合同", "contract", "协议")),
    ("invoice",       ("发票", "invoice")),
    ("oa_approval",   ("审批", "oa", "申请单")),
    ("confirmation",  ("确权", "confirm", "付款确认")),
    ("zhongdeng",     ("中登", "登记公示", "公示")),
    ("credit_report", ("征信", "信用报告", "credit")),
    ("customs",       ("报关", "customs")),
    ("logistics",     ("物流", "运单", "logistics", "waybill")),
)

TYPE_LABELS = {it: lb for (it, lb, *_rest) in db.SEED_ITEMS}

# 兜底清单：库不可用时仍能跑通子图（生产上不应发生，此处只为不让主流程挂死）
_FALLBACK_REASONS = {1: "固定必传项", 2: "可选项（非必传，上传则校验）"}
_FALLBACK_CHECKLIST = [
    {"item": it, "label": lb, "required": bool(req),
     # required 三值：1 必传 / 2 可选 / 0 条件必传。兜底里条件项一律按「未触发」处理，
     # 宁可少挡一次，也不要在库挂了的时候凭空多出一条必传要求。
     "required_kind": "must" if req == 1 else ("optional" if req == 2 else "conditional"),
     "min_count": cnt,
     "applicable": req != 0,
     "must_upload": req == 1,
     "trigger_reason": _FALLBACK_REASONS.get(
         req, "条件未触发" + (
             f"（仅 {'/'.join(db.tag_labels(tags))} 需要）" if tags else "")),
     "trigger_tags": json.loads(tags) if tags else [],
     "sort_no": sort, "version": CHECKLIST_VERSION}
    for (it, lb, _p, _s, _st, req, cnt, tags, sort) in db.SEED_ITEMS
]


def _load_checklist(task_id: str | None = None) -> list[dict]:
    """材料清单模板表：按任务锁定的版本 + 三元组/tags 解析，避免新规则重判历史订单。

    这是完整性判断的唯一依据。带版本号，历史任务回溯当时口径。
    """
    try:
        rows = db.get_task_checklist(task_id) if task_id else db.resolve_checklist()
    except Exception:                                  # noqa: BLE001 - 降级不抛
        rows = []
    return rows or list(_FALLBACK_CHECKLIST)


# ============================================================================
# 3. 外部依赖桩（生产上替换为真实客户端）
# ============================================================================

def _hash_text(text: str) -> str:
    """稳定哈希：演示材料无真实文件时，用 doc_id/文件名派生，保证同材料同哈希。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _guess_type(filename: str | None) -> str | None:
    """文件名先验：能定的类型先定，定不了交给分类节点裁决。

    只做关键字匹配，不猜业务结论；匹配不到返回 None，由分类节点置「待确认」。
    """
    name = (filename or "").lower()
    for mtype, keys in _TYPE_KEYWORDS:
        if any(k in name for k in keys):
            return mtype
    return None


# ===========================================================================
# 6. 解析（已抽到 agent/parser.py，本文件只调用）
# ===========================================================================
# 解析通道是基础设施，不放图里：图节点只负责「什么时候解」，
# 「怎么解、失败怎么降级、留痕怎么记」全在 parser 层。
from agent.parser import (                       # noqa: E402
    CHANNEL_LABELS as _CHANNEL_LABELS,
    ENGINE_VERSION,
    channel_chain as _channel_chain,
    parse_material,
    read_text_preview,
)



def _persist_fields(material_id: str, fields: dict, channel: str) -> None:
    """要素入库（纯 DB 写，内部函数，不占图节点）。

    结构化要素表：材料ID + 字段名 + 字段值 + 原文位置 + 解析通道 + 引擎版本。
    """
    try:
        db.save_fields(material_id, fields, channel=channel,
                       engine_version=ENGINE_VERSION)
    except Exception:                                  # noqa: BLE001 - 落库失败不阻断审单
        pass


# 身份来源 → 播报里的括注。本地免登录与客户端自报都不是「真人已登录」，
# 在会话里显形，审计才知道这条确认的可信度有多高。
_AUTH_SOURCE_HINTS = {
    "local-default": "（本地免登录）",
    "payload": "（客户端自报，无认证）",
    "none": "（无认证信息）",
}


# ============================================================================
# 4. 五步节点实现
# ============================================================================

def node_register(state: PerceptionState) -> dict:
    """第 1 步 · 登记：文件入上传材料表，哈希去重，状态保持「已上传」。

    两条来源，走同一张表：
      · source=upload —— 文件已由 POST /perception/upload 落盘并写库，
        本节点校验记录存在性（库被清过则按手上元数据补登记），不改状态
      · source=demo   —— 演示材料没有真实文件，按 doc_id 造稳定哈希写库，
        好处是演示也能在 SQL 里查到行，不用为演示另建一套内存结构

    注意：这里**不推进到「已登记」**。没有「已登记」这个状态——
    材料一入库就是「已上传」，之后由分类/解析推着走，见文件头口径（一）。
    """
    task_id = state.get("run_id") or "TASK-UNKNOWN"
    try:
        db.ensure_task(task_id)
    except Exception:                                  # noqa: BLE001 - 库不可用不阻断审单
        pass

    materials: list[dict] = []
    seen: set[str] = set()

    for seq, doc in enumerate(state.get("docs") or []):
        filename = doc.get("filename") or doc.get("doc_id") or "unnamed"
        source = doc.get("source") or ("upload" if doc.get("material_id") else "demo")

        if source == "upload" and doc.get("material_id"):
            row = db.get_material(doc["material_id"])
            if row is None:
                # 上传记录被清理（如手工删库）：按手上的元数据补登记，不丢材料
                row = db.insert_material(
                    task_id=task_id, filename=filename,
                    sha256=doc.get("sha256") or _hash_text(filename),
                    size_bytes=doc.get("size") or 0,
                    storage_path=doc.get("storage_path") or "",
                    material_type=doc.get("type"), source="upload",
                )
        else:
            sha = doc.get("sha256") or _hash_text(doc.get("doc_id") or filename)
            row = db.insert_material(
                task_id=task_id, filename=filename, sha256=sha, size_bytes=0,
                storage_path=f"demo://{doc.get('doc_id') or filename}",
                source="demo", material_type=doc.get("type"),
            )

        sha = row["sha256"]
        if sha in seen:                                # 同批重复上传，只登记一份
            continue
        seen.add(sha)

        # 类型先验：登记时能定的先定（人工指定 > 文件名），定不了交给分类节点。
        # 同时记下来源——置信度不同（人工 1.0 / 文件名 0.90），不能一律写 1.0。
        row_type = row.get("material_type")
        mtype = row_type or _guess_type(filename)
        type_source = "manual" if row_type else ("filename" if mtype else None)

        materials.append({
            "material_id": row["material_id"],
            "file_id": row["material_id"],             # 下游统一按 file_id 取
            "task_id": task_id,
            "filename": filename,
            "storage_path": row.get("storage_path"),
            "hash": f"sha256:{sha}",
            "sha256": sha,
            "size": row.get("size_bytes") or 0,
            "uploader": row.get("uploader"),
            "uploaded_at": row.get("uploaded_at"),
            "seq": seq,                                # 批次内顺序，作「最新」的同秒兜底
            "source": row.get("source", source),
            # 已分类过的（如增量重跑）保留原类型，否则用文件名先验兜一次
            "material_type": mtype,
            "type_source": type_source,
            "confidence": row.get("confidence"),
            "status": row.get("status") or db.ST_UPLOADED,
            "demo": doc.get("demo", "normal"),         # 桩：透传 demo 供后续步骤模拟
        })

    return {"materials": materials, "trace": [_nid("register")]}


def node_classify(state: PerceptionState) -> dict:
    """第 2 步 · 分类：判「这是什么附件」，三档信源，逐档降级。

      ① 人工指定（上传时 material_type 非空）—— 置信度 1.0，最可靠
      ② 文件名规则（_guess_type）—— 置信度 0.90；「人工标注」在本系统里就是
         把文件名起对，不做单独的标注前端
      ③ 分类模型兜底 —— 文件名识别不出时，真读附件正文（txt/PDF/OCR）交给 LLM
         判类型，置信度由模型给，低于下限一律「待确认」；总开关关闭或正文
         不可读时直接「待确认」，绝不编造类型

    低置信度不强行归类：错分类比不分类更危险，会让校验结论错。
    状态只前进不后退：已解析的材料再次进分类，不会被改回「已分类」。
    """
    classify_rounds = dict(state.get("classify_rounds") or {})
    n = classify_rounds.get("classify", 0)
    classify_rounds["classify"] = n + 1

    updated = list(state.get("materials") or [])
    llm_fallback = 0
    for i, mat in enumerate(updated):
        # 已经确定过类型的（增量重跑）不重复分类，也不让状态倒退
        if mat.get("material_type") and mat["material_type"] not in ("待确认", "unknown"):
            src = mat.get("type_source")
            conf = mat.get("confidence")
            if conf is None:
                conf = 1.0 if src == "manual" else 0.90
            updated[i]["confidence"] = conf
            cur = mat.get("status")
            if cur in (db.ST_PARSED, db.ST_PARSE_FAILED):
                continue                               # 下游已推进，不回退也不再写留痕
            updated[i]["status"] = db.ST_CLASSIFIED
            if cur != db.ST_CLASSIFIED:                # 首次分类才留痕，重跑不刷日志
                why0 = "人工标注" if src == "manual" else f"文件名命中「{mat.get('filename')}」"
                try:
                    db.set_material_status(mat["material_id"], db.ST_CLASSIFIED,
                                           material_type=mat["material_type"],
                                           confidence=conf, reason=why0)
                except Exception:                  # noqa: BLE001
                    pass
            continue

        manual = mat.get("manual_type")                # ① 人工指定
        by_name = _guess_type(mat.get("filename"))     # ② 文件名
        if manual:
            mtype, conf, why = manual, 1.0, "人工标注"
        elif by_name:
            mtype, conf, why = by_name, 0.90, f"文件名命中「{mat.get('filename')}」"
        elif mat.get("demo") == "ambiguous":            # 演示桩：模拟模型置信度不足
            mtype, conf, why = "待确认", 0.45, "分类模型置信度不足"
        elif not llm_enabled():                         # 总开关关闭：省 token，不发请求
            mtype, conf, why = "待确认", 0.50, "文件名无关键字，LLM 调用已关闭（AGENT_LLM_ENABLED=0）"
        else:
            # ③ 真·模型兜底：先真读原件正文，再让模型只在类型编码里选一个。
            # 正文读不到就保持「待确认」——分类错了会让齐套校验全错。
            preview, read_reason = read_text_preview(
                mat.get("storage_path"), max_chars=12000)
            if not preview:
                mtype, conf, why = "待确认", 0.50, f"文件名无关键字，{read_reason or '正文不可读'}"
            else:
                guess = classify_material_type(
                    preview, str(mat.get("filename") or ""), TYPE_LABELS)
                if guess and guess["confidence"] >= CLASSIFY_MIN_CONFIDENCE:
                    mtype = guess["material_type"]
                    conf = guess["confidence"]
                    why = f"LLM 按正文识别：{guess['reason'] or mtype}"
                    llm_fallback += 1
                else:
                    detail = (guess or {}).get("reason") or read_reason or "模型未给出可用结论"
                    mtype, conf, why = "待确认", 0.50, f"文件名无关键字，LLM 兜底未决（{detail}）"

        if conf < CLASSIFY_MIN_CONFIDENCE and mtype != "待确认":
            mtype, why = "待确认", why + "（低于置信度下限）"

        updated[i]["material_type"] = mtype
        updated[i]["confidence"] = conf
        updated[i]["status"] = db.ST_UNCERTAIN if mtype == "待确认" else db.ST_CLASSIFIED
        try:
            db.set_material_status(mat["material_id"], updated[i]["status"],
                                   material_type=mtype, confidence=conf, reason=why)
        except Exception:                              # noqa: BLE001
            pass

    # 分类放弃（仍待确认）时，子图不再提前结束——照常走 parse/validate/report
    # 出完整齐套表；这里把「类型未决」写成缺口，主图据此引导客户补传/规范命名，
    # 不再让客户看到「转人工 → 流程结束」却不知道该补什么。
    pending = [m for m in updated if m.get("material_type") == "待确认"]
    gaps = []
    if pending:
        gaps = [{
            "type": "MATERIAL", "code": "CLASSIFY",
            "hint": f"材料分类待确认，需人工指定类型（{len(pending)} 份）",
        }]

    trace = [f"{_nid('classify')}#{classify_rounds['classify']}"]
    if llm_fallback:
        trace.append(f"分类LLM兜底×{llm_fallback}")
    return {
        "materials": updated,
        "classify_rounds": classify_rounds,
        "gaps": gaps,
        "trace": trace,
    }


def node_parse(state: PerceptionState) -> dict:
    """第 3 步 · 解析：把材料变成结构化要素。

    按附件类型走不同解析通道。结果落结构化要素表，带原文位置便于审计。
    增量幂等：同一 sha256 + 同一引擎版本已有解析结果，直接跳过（补件重跑不重解）。
    解析失败不阻塞流程，状态置「解析失败」，进反馈清单——「尽力解析、不假装成功」。
    """
    material_fields = {}
    skipped: list[str] = []
    updated = list(state.get("materials") or [])

    superseded: list[str] = []
    for i, mat in enumerate(updated):
        # 已失效的旧版本不重解析：state 里可能是「已解析」（旧 checkpoint 或
        # 本轮被新版本取代前留下的），库里的状态才作数。重跑会把留痕刷成
        # 「已失效 → 已解析 → 已失效」，份数与齐套依据跟着失真。
        if mat.get("status") == db.ST_SUPERSEDED or _db_status(
                mat.get("material_id") or "") == db.ST_SUPERSEDED:
            updated[i]["status"] = db.ST_SUPERSEDED
            superseded.append(mat.get("material_id") or "")
            continue

        mtype = mat.get("material_type") or ""
        if not mtype or mtype == "待确认":
            # 类型都没定，解析出来也归不到清单项上，等人工确认后再说
            updated[i]["status"] = db.ST_UNCERTAIN
            continue

        # 增量幂等键：(sha256, engine_version, 通道)。
        # 命中不是「跳过就算」——必须把源材料的要素搬过来、把状态推到「已解析」写进库，
        # 否则这份材料会卡在「已分类」，校验时看起来没毛病，实际字段是空的。
        # 通道也必须限定：能力弱的旧通道（没 OCR 时代的失败结果）不能被当成可复用结果。
        chain = _channel_chain(
            pathlib.PurePosixPath(str(mat.get("storage_path") or "")).suffix.lower())
        src_id = None
        try:
            src_id = db.find_parsed_source(mat["sha256"], ENGINE_VERSION, channels=chain)
        except Exception:                          # noqa: BLE001
            pass
        if src_id:
            reused: dict[str, dict] = {}
            chan = ""
            try:
                for r in db.list_fields(src_id):
                    reused[r["field_name"]] = {
                        "value": r["field_value"],
                        "confidence": r["confidence"],
                        # 复用的是「同内容文件」的解析结果，证据要指向**本份材料**，
                        # 否则理解层的证据来源会空成「—」，审计断链
                        "evidence": {"doc_id": mat.get("file_id"),
                                     "page": r["page"],
                                     "bbox": json.loads(r["bbox"]) if r["bbox"] else None},
                    }
                    chan = chan or (r.get("channel") or "")
            except Exception:                      # noqa: BLE001
                pass
            if reused:
                material_fields[mat["file_id"]] = reused
                _persist_fields(mat["material_id"], reused, chan)
                updated[i]["status"] = db.ST_PARSED
                updated[i]["parse_ok"] = True
                updated[i]["channel"] = chan
                updated[i]["field_count"] = len(reused)
                skipped.append(mat["material_id"])
                try:
                    db.set_material_status(
                        mat["material_id"], db.ST_PARSED,
                        reason=f"复用同内容文件的解析结果（sha {mat['sha256'][:8]}，"
                               f"{len(reused)} 个要素）")
                except Exception:                  # noqa: BLE001
                    pass
                continue

        doc = {"doc_id": mat.get("file_id"), "demo": mat.get("demo", "normal"),
               "type": mtype, "storage_path": mat.get("storage_path")}
        parsed, channel, attempts, fail_reason = parse_material(doc, mtype)
        if attempts:
            try:
                db.set_parse_attempts(mat["material_id"], attempts)
            except Exception:                      # noqa: BLE001 - 留痕失败不影响判定
                pass
        if not parsed:
            updated[i]["status"] = db.ST_PARSE_FAILED
            updated[i]["parse_attempts"] = attempts
            # 原因写人话：是格式没通道、OCR 没装、还是读到了字但没匹配上要素
            why = fail_reason or "解析未产出任何要素"
            try:
                db.set_material_status(mat["material_id"], db.ST_PARSE_FAILED,
                                       reason=why)
            except Exception:                      # noqa: BLE001
                pass
            continue

        material_fields[mat["file_id"]] = parsed
        _persist_fields(mat["material_id"], parsed, channel)   # 要素入库（内部函数）
        updated[i]["status"] = db.ST_PARSED
        updated[i]["parse_ok"] = True
        updated[i]["channel"] = channel
        updated[i]["field_count"] = len(parsed)
        updated[i]["parse_attempts"] = attempts
        try:
            db.set_material_status(mat["material_id"], db.ST_PARSED,
                                   reason=f"{_CHANNEL_LABELS.get(channel, channel)}"
                                          f"抽出 {len(parsed)} 个要素")
        except Exception:                          # noqa: BLE001
            pass

    return {
        "materials": updated,
        "material_fields": material_fields,
        "parse_skipped": skipped,
        "trace": [f"{_nid('parse')}"
                  + (f"(复用{len(skipped)})" if skipped else "")
                  + (f"(失效{len(superseded)})" if superseded else "")],
    }


def _db_status(material_id: str) -> str:
    """材料在库里的当前状态；查不到返回空串（库不可用不阻断解析）。"""
    if not material_id:
        return ""
    try:
        row = db.get_material(material_id)
        return (row or {}).get("status") or ""
    except Exception:                        # noqa: BLE001
        return ""


def _lead_of(mats: list[dict]) -> dict:
    """多份同类取最新：按上传时间倒序，同秒用批次内顺序兜底。"""
    return sorted(mats, key=lambda m: (m.get("uploaded_at") or "", m.get("seq") or 0),
                  reverse=True)[0]


def _supersede_others(task_id: str, mats: list[dict], lead: dict, label: str) -> list[str]:
    """同类多份：把除最新那份外的材料标「已失效」，留档但不作齐套依据。

    - 只写库（upload_material.status + 留痕），不改 state 里的 materials：
      state 只承载本轮参与判定的材料，report 走 completeness.detail 也只指向 lead；
    - 已经是「已失效」的不重复写（set_material_status 内部按 old==status 跳过日志）；
    - 演示桩材料 source=demo 也照此标记（演示同样遵循「以最新为准」）。
    """
    lead_mid = lead.get("material_id") or lead.get("file_id")
    done: list[str] = []
    for m in mats:
        mid = m.get("material_id") or m.get("file_id")
        if not mid or mid == lead_mid:
            continue
        try:
            db.set_material_status(
                mid, db.ST_SUPERSEDED, task_id=task_id,
                reason=f"被更新的同类{label}（{lead_mid}）取代，以最新一份为准",
            )
            done.append(mid)
        except Exception:                              # noqa: BLE001 - 失效标记失败不影响判定
            pass
    return done


def _field_values(fields_state: dict, material_id: str) -> dict[str, str]:
    """取一份材料已抽到的要素值；state 的 key 就是 material_id。"""
    bag = fields_state.get(material_id) or {}
    return {k: str((v or {}).get("value") or "").strip()
            for k, v in bag.items() if (v or {}).get("value")}


def _norm_name(name: str) -> str:
    return re.sub(r"[\s（）()·、,，.。]", "", name or "")


def _same_entity(a: str, b: str) -> bool:
    """主体比对：分层判定，不再是「互为子串即一致」。

    旧口径（子串即一致）有两个问题：
      · **过松**：「深圳某某新能源科技有限公司」与「深圳某某新能源科技」
        判为一致 —— 前者可能是「深圳市某某新能源科技有限公司」，
        后者可能是「深圳某某新能源科技（个体户）」，其实是两家。
      · **过松的代价不对称**：主体不符是虚假贸易的入口，漏判比误判危险得多。

    新口径分三层，从严到宽：
      1. **归一后完全相等** → 一致（最硬的证据）
      2. **归一后一方是另一方的完整前缀，且长度差不超过 4 字** → 一致
         （截断写法：「ABC供应链公司」vs「ABC供应链」）
      3. **去地域前缀后核心词相等** → 一致
         （「深圳市ABC供应链」vs「ABC供应链」）
      4. 其余情况（含「一方是另一方的子串但差得多」）→ **判为不一致**

    第 4 条是关键：旧口径把「子串」一律当一致，现在只有**前缀且长度接近**
    才算截断。像「深圳某某新能源科技有限公司」vs「深圳某某新能源科技」
    这种差 2 字的仍算一致（属于截断写法，误伤风险小），
    但「某某新能源科技」vs「某某新能源科技有限公司深圳分公司」这类跨地域、
    跨主体的写法不再被放过。

    模糊匹配的完整能力在理解层的语义层（向量 + LLM），
    感知层这里只做「明显不符」的粗判，不越界做精细归并。
    """
    from agent.align import core_name, local_similarity, normalize_name

    if not str(a or "").strip() or not str(b or "").strip():
        return True                    # 任一侧没抽到，不据此判无效
    x, y = normalize_name(a), normalize_name(b)
    if not x or not y:
        return True

    # ① 完全相等
    if x == y:
        return True
    # ② 截断写法：一方是另一方的完整前缀，且长度差 ≤ 4 字
    short, long = (x, y) if len(x) <= len(y) else (y, x)
    if long.startswith(short) and (len(long) - len(short)) <= 4:
        return True
    # ③ 去地域前缀后核心词相等
    if core_name(x) and core_name(x) == core_name(y):
        return True
    # ④ 兜底：高相似度也算一致（覆盖标点差异等书写噪声）
    if local_similarity(a, b) >= 0.95:
        return True
    # 其余判为不一致
    return False


def _parse_fail_reason(material_id: str) -> str:
    """取最近一次「解析失败」留痕原因的第一段（如「PDF 通道未接入」）。

    齐套表里只放这一小段，完整原因留在材料状态留痕里；取不到就返回空，
    表格退化为「解析失败」四个字，不因查日志失败而影响判定。
    """
    try:
        logs = db.list_status_log(material_id)
    except Exception:                                  # noqa: BLE001 - 查不到留痕不影响判定
        return ""
    for r in reversed(logs):
        if r.get("to_status") == db.ST_PARSE_FAILED and r.get("reason"):
            # 理由可能是一整条降级链（用「；」串起来），齐套表只放第一句
            first = re.split(r"[，；]", str(r["reason"]))[0].strip()
            return first[:60]
    return ""


def _material_channel(mat: dict, material_id: str) -> str:
    ch = mat.get("channel") or ""
    if ch:
        return ch
    try:
        rows = db.list_fields(material_id)
        return (rows[0].get("channel") or "") if rows else ""
    except Exception:                        # noqa: BLE001
        return ""


def _entity_baseline(by_type: dict, fields_state: dict) -> str:
    """交易主体基准 = 合同里抽到的债务人名称。没有合同就跳过主体校验。"""
    contracts = by_type.get("contract") or []
    if not contracts:
        return ""
    lead = _lead_of(contracts)
    if lead.get("status") != db.ST_PARSED:
        return ""
    mid = lead.get("material_id") or lead.get("file_id") or ""
    return _field_values(fields_state, mid).get("counterparty", "")


def node_validate(state: PerceptionState) -> dict:
    """第 4 步 · 校验：实际材料 vs 材料清单模板逐项比对 —— 齐套性闸门。

    比对口径：
      · 模板项不适用（条件未触发）→ 结论「不适用」，**也要落库**，
        否则半年后复核无法回答「这单当时到底要不要报关单」
      · 可选项（required=2）没传 → 「不适用」，reason 写明不影响齐套；
        传了就按必传项一样校验，但无效/待确认**不阻塞齐套**
      · 适用但一份没有 → 「缺失」
      · 份数不够 min_count → 「缺失」（缺件，不是无效）
      · 有材料：**以最新那份为准**判——最新那份分类不确定 →「待确认」，
        解析失败 →「无效」，否则继续查关键要素与主体一致性；依据材料指向最新那份
      · 解析成功但清单模板 critical_fields 缺任一项 →「无效」；发票购买方与
        合同债务人明显不符 →「无效」。stub 演示通道是固定假要素，不做这两项判定。
      · 存在未分类材料但某项显示缺失 → 该项记「待确认」而非「缺失」，
        因为不确定那堆文件里是不是就有它
    """
    task_id = state.get("run_id") or "TASK-UNKNOWN"
    checklist = state.get("checklist") or _load_checklist(task_id)
    materials = [dict(m) for m in (state.get("materials") or [])]
    dead: set[str] = set()                   # 本轮被同类新版本取代的材料

    by_type: dict[str, list[dict]] = {}
    for mat in materials:
        by_type.setdefault(mat.get("material_type"), []).append(mat)
    unknown = by_type.get("待确认") or []
    fields_state = state.get("material_fields") or {}
    baseline_entity = _entity_baseline(by_type, fields_state)

    results: list[dict] = []
    detail: dict[str, dict] = {}

    for item in checklist:
        itype = item["item"]
        label = item.get("label") or itype
        ver = item.get("version") or CHECKLIST_VERSION
        why = item.get("trigger_reason") or ""
        kind = item.get("required_kind") or "must"

        def put(conclusion: str, reason: str, suggest: str, mid: str | None = None,
                _itype=itype, _label=label, _ver=ver, _why=why, _kind=kind):
            results.append({
                "task_id": task_id, "item": _itype, "conclusion": conclusion,
                "template_version": _ver, "material_id": mid,
                "trigger_reason": _why, "reason": reason, "suggest": suggest,
            })
            detail[_itype] = {"item": _itype, "label": _label, "status": conclusion,
                              "reason": reason, "action": suggest or "—",
                              "trigger_reason": _why, "material_id": mid,
                              "required_kind": _kind}

        if not item.get("applicable", True):
            put(db.CONCL_NA, why, "—")
            continue

        mats = by_type.get(itype) or []
        if not mats:
            if kind == "optional":
                # 可选项没传不判缺失，但结论要落「不适用」，否则复核时看不出「这单查过这一项」
                put(db.CONCL_NA, "可选项，本单未上传（不影响齐套）", "—")
            elif unknown:
                put(db.CONCL_UNCERTAIN,
                    f"有 {len(unknown)} 份材料类型未确定，可能包含{label}", "人工指定类型")
            else:
                put(db.CONCL_MISSING, f"{label}未上传", "请客户补传")
            continue

        need = int(item.get("min_count") or 1)
        if len(mats) < need:
            put(db.CONCL_MISSING, f"要求 {need} 份{label}，实收 {len(mats)} 份", "请补传")
            continue

        lead = _lead_of(mats)
        # 同类多份：旧版标「已失效」留档（带 task_id），齐套表与依据仍只指向 lead。
        # 放在判定前做，保证 lead 判成齐套/无效/待确认时旧版都不再作依据。
        dead |= {x for x in _supersede_others(task_id, mats, lead, label) if x}
        if lead.get("status") == db.ST_UNCERTAIN:
            put(db.CONCL_UNCERTAIN, f"最新一份{label}分类不确定", "人工确认类型",
                lead["material_id"])
        elif lead.get("status") == db.ST_PARSE_FAILED:
            # 带上失败原因的第一段：让审单员分清「格式没接通道」与「内容抽不到要素」
            why_parse = _parse_fail_reason(lead.get("material_id") or "")
            put(db.CONCL_INVALID,
                f"最新一份{label}解析失败" + (f" · {why_parse}" if why_parse else ""),
                "重传或人工补录", lead["material_id"])
        else:
            mid = lead.get("material_id") or lead.get("file_id") or ""
            # 演示材料的 stub 通道返回固定假要素，不用关键要素规则重判
            if _material_channel(lead, mid) != "stub":
                vals = _field_values(fields_state, mid)
                critical = item.get("critical_fields") or []
                missing = [f for f in critical if not vals.get(f)]
                if missing:
                    labels = "、".join(_FIELD_LABELS.get(f, f) for f in missing)
                    put(db.CONCL_INVALID, f"关键要素缺失：{labels}",
                        "重传或人工补录", lead["material_id"])
                    continue
                # 主体一致性：发票购买方必须与合同债务人一致（C1 保留取最新，不合格按无效报）
                if itype == "invoice" and baseline_entity:
                    buyer = vals.get("buyer") or ""
                    if buyer and not _same_entity(baseline_entity, buyer):
                        put(db.CONCL_INVALID,
                            f"发票购买方「{buyer}」与合同债务人「{baseline_entity}」不一致",
                            "核对交易主体或重传发票", lead["material_id"])
                        continue
            note = f"同类 {len(mats)} 份，以最新一份为准" if len(mats) > 1 else ""
            put(db.CONCL_OK, note, "—", lead["material_id"])

    # 整体齐套状态：不适用不计入；可选项的无效/待确认也不计入（不阻塞放款）。
    # 只有「必传项 + 本次触发的条件必传项」出问题才判不齐套。
    bad = {db.CONCL_MISSING, db.CONCL_INVALID, db.CONCL_UNCERTAIN}
    status = "齐套" if not any(
        d["status"] in bad and d.get("required_kind") != "optional"
        for d in detail.values()
    ) else "不齐套"
    completeness = {
        "status": status, "detail": detail,
        "version": checklist[0].get("version") if checklist else CHECKLIST_VERSION,
    }

    # 落库：结论按任务覆盖写，只留当前一轮（依据材料指向最新那份）。
    # 轮次计数在 review_task.check_round；材料状态沿革在 material_status_log（不挂 task）。
    try:
        check_round = db.next_check_round(task_id)
    except Exception:                                  # noqa: BLE001
        check_round = 1
    try:
        db.save_check_results(task_id, results, round_no=check_round)
        db.set_task_completeness(task_id, status)
    except Exception:                                  # noqa: BLE001 - 落库失败不影响本轮结论
        pass

    return {
        "materials": [m for m in materials
                      if (m.get("material_id") or m.get("file_id")) not in dead],
        "checklist": checklist,
        "check_result": results,
        "completeness": completeness,
        "check_round": check_round,
        "trace": [f"{_nid('validate')}:{status}#{check_round}"
                  + (f"(失效{len(dead)})" if dead else "")],
    }


def _checklist_md(report: dict) -> str:
    """把齐套表渲染成 Markdown 表。

    齐套表是感知阶段的确认依据：必须在感知层输出，人工确认后才流转到理解节点；
    补件/人工/归档不再重复渲染同一张表。
    数据源是 node_report 的 report.lines，与 API 查到的 check_result 一致。
    """
    lines = report.get("lines") or []
    if not lines:
        return ""
    order = {db.CONCL_MISSING: 0, db.CONCL_INVALID: 1, db.CONCL_UNCERTAIN: 2,
             db.CONCL_OK: 3, db.CONCL_NA: 4}

    def esc(v) -> str:
        return str(v or "—").replace("|", "\\|").replace("\n", " ")

    def material_cell(r: dict) -> str:
        """材料列：有真实原件就做成下载链接，缺失/不适用/演示材料只显示名称。"""
        name = esc(r.get("label") or r.get("item"))
        mid = r.get("material_id")
        if not mid:
            return name
        try:
            row = db.get_material(mid)
            storage = (row or {}).get("storage_path") or ""
        except Exception:                              # noqa: BLE001 - 库不可读就退化为纯文本
            storage = ""
        if storage.startswith("demo://"):
            return name
        return f"[{name}](/perception/files/{mid}?download=1)"

    out = [
        "",
        f"**齐套清单**（{report.get('checklist_version') or '-'}，"
        f"{_completeness_head(report.get('status') or '不齐套')}）",
        "",
        "| 序号 | 材料 | 结论 | 原因 | 建议 |",
        "|---|---|---|---|---|",
    ]
    for no, r in enumerate(sorted(lines, key=lambda x: order.get(x.get("status"), 9)), 1):
        st = r.get("status")
        out.append("| {} | {} | {} | {} | {} |".format(
            no,
            material_cell(r),
            f"{CONCLUSION_ICONS.get(st, '')} {esc(st)}".strip(),
            esc(r.get("reason")),
            esc(r.get("action")),
        ))
    return "\n".join(out)


def _material_gaps(comp: dict) -> list[dict]:
    """齐套缺口（材料维度），供主图分流到补件/转人工。

    可选项不阻塞放款：传了但解析失败，只在 check_result 里留痕，不进缺口、不逼补件。
    缺口提示用中文标签，不用编码——审单员看的是「预报关单缺失」，不是 customs:MISSING。
    """
    gaps: list[dict] = []
    for k, v in (comp.get("detail") or {}).items():
        if v.get("required_kind") == "optional":
            continue
        if v.get("status") in ("缺失", "无效", "待确认"):
            label = v.get("label") or MATERIAL_LABELS.get(k, k)
            gaps.append({
                "type": "MATERIAL",
                "code": k.upper(),          # 内部编码，只用于 trace 与规则匹配
                "label": label,             # 回显一律用中文标签
                "status": v.get("status"),  # 路由按状态分流，不靠解析 hint 文本
                "hint": f"{v.get('status')} · {v.get('reason') or '—'}",
            })
    return gaps


def node_report(state: PerceptionState) -> dict:
    """第 5 步 · 反馈：算出逐条齐套表，不是一句「材料不全」。

    按清单项逐条列出：状态 / 原因 / 建议动作 / 触发原因 / 依据材料。
    审单员看到的不是「缺报关单」，而是「报关单缺失（条件必传项：本任务标记跨境交易）」。

    齐套表的落点分两种走法（因为子图挂起时写入看不到，详见文件头）：
      · **不齐套** → 子图不挂起，本节点直接把清单发进会话，主图据此补件/转人工；
      · **齐套**   → 后面紧跟确认卡口，挂起期本节点写的消息看不到，
                     所以这里只写 state，清单由「确认播报」节点在确认后统一落会话
                     （否则 resume 后会出现两份一样的清单）。
    """
    comp = state.get("completeness") or {}
    detail = comp.get("detail") or {}

    lines = [{
        "item": itype,
        "label": v.get("label") or itype,
        "status": v.get("status"),
        "reason": v.get("reason") or "",
        "action": v.get("action") or "—",
        "trigger_reason": v.get("trigger_reason") or "",
        "material_id": v.get("material_id"),
    } for itype, v in detail.items()]

    # 缺失/无效/待确认 排前面，齐套与不适用沉底，审单员一眼看到要做的事
    order = {db.CONCL_MISSING: 0, db.CONCL_INVALID: 1, db.CONCL_UNCERTAIN: 2,
             db.CONCL_OK: 3, db.CONCL_NA: 4}
    lines.sort(key=lambda x: order.get(x["status"], 9))

    report = {
        "status": comp.get("status", "不齐套"),
        "lines": lines,
        "checklist_version": comp.get("version") or CHECKLIST_VERSION,
        "summary": {k: sum(1 for x in lines if x["status"] == k) for k in order},
    }

    # 兼容主图：感知层输出 ocr 摘要供 route_after_perceive 读
    mats = state.get("materials") or []
    confs = [m.get("confidence") for m in mats if m.get("confidence") is not None]
    ocr = {
        "ok": comp.get("status") == "齐套",
        "min_confidence": min(confs) if confs else 0.0,
        "pages": len(mats),
        "doc_type": "bundle",
        "completeness": comp,
    }

    status = comp.get("status") or "不齐套"
    material_gaps = _material_gaps(comp) if status != "齐套" else []
    # 分类阶段留下的「类型未决」缺口不能丢：否则客户只看到「合同待确认」，
    # 不知道根因是上传文件没匹配上任何材料类型。按 code 去重，防 resume 重放重复。
    classify_gaps = [g for g in (state.get("gaps") or [])
                     if g.get("code") == "CLASSIFY"]
    gaps = material_gaps + classify_gaps

    # 感知播报：摘要 + 齐套表。
    # 齐套时不发消息——紧接着就是人工卡口，挂起期写入看不到，resume 后还会与
    # 「确认播报」的清单重复。不齐套时不挂起，照常发，界面才能看到缺什么。
    head = _step_md(_node_title("perceive"), _completeness_head(status), [
        f"登记材料 **{len(mats)}** 份",
        f"清单核对 **{len(lines)}** 项",
        f"清单版本 `{report.get('checklist_version') or '-'}`",
    ])
    # 摘要与表之间必须留空行：否则「**齐套清单**」会被 Markdown 当成上一个
    # 列表项的续行，表格直接消失。
    msg = head + "\n" + _checklist_md(report)
    msgs = [] if status == "齐套" else [AIMessage(content=msg)]

    return {
        "report": report,
        "ocr": ocr,
        "gaps": gaps,
        "perception": {"status": status, "report": report, "registered": len(mats)},
        "messages": msgs,
        "trace": [_nid("report")],
    }


def _thread_id_of(config) -> str:
    """从 RunnableConfig 取 threadId（卡口登记要用它做超时 resume 的地址）。"""
    try:
        return (config or {}).get("configurable", {}).get("thread_id") or ""
    except Exception:                                  # noqa: BLE001
        return ""


def node_confirm(state: PerceptionState, config: RunnableConfig) -> dict:
    """第 6 步 · 齐套确认：把齐套表塞进确认卡片，人工点同意才放行。

    **这是感知子图内唯一的人工卡口**（审批门 gate 管的是写操作，不是材料齐套性）。

    清单为什么放在 payload 里而不是先发一条消息：
      子图内 interrupt 挂起时，子图已写入的 channel 不会立刻回写父图，
      挂起期发的消息响应界面根本看不到。payload 是随 interrupt 一起抛出去的，
      前端拿到的就是这一份，所以卡片里必须**自带完整清单**，人才能逐项核对。
      确认之后再让 announce 把同一份清单落到会话（挂起结束、子图回写时才可见）。

    payload 必须符合 HumanInterrupt schema（allow_* 四件套齐全），
    否则前端会退化成只读的 GenericInterruptView，没有按钮。
    """
    report = state.get("report") or {}
    comp = state.get("completeness") or {}
    status = comp.get("status") or "-"
    version = report.get("checklist_version") or "-"
    registered = len(state.get("materials") or [])

    # 清单行结构带 item 编码：前端按 label 展示，验收脚本按 item 匹配
    checklist = [{
        "no": no,
        "item": r.get("item") or "",
        "label": r.get("label") or r.get("item"),
        "status": r.get("status") or "-",
        "reason": r.get("reason") or "",
        "action": r.get("action") or "—",
    } for no, r in enumerate(report.get("lines") or [], 1)]

    confirm_request = {
        "checklist_version": version,
        "completeness": status,
        "registered": registered,
        "summary": report.get("summary") or {},
        "checklist": checklist,
    }

    # 卡口登记：interrupt 之前落一行，外部才知道「这一单在等谁批、什么时候到期」。
    # 超时推进靠它（LangGraph 没有「超时自动 resume」的原语，图只能被动等 command）。
    gate = db.open_gate(
        thread_id=_thread_id_of(config),
        node=_nid("confirm"),
        action="confirm_checklist",
        task_id=state.get("run_id") or "",
        note=f"齐套状态 {status} · 登记 {registered} 份",
    )

    answer = interrupt({
        "action_request": {
            "action": "confirm_checklist",
            "args": {
                **confirm_request,
                "ask": "齐套清单已核对：同意=进入要素理解；忽略=按未审归档",
                # 卡口信息随 payload 一起下发，前端能直接显示倒计时
                "gate": {"gate_id": gate["gate_id"],
                         "requested_at": gate["requested_at"],
                         "deadline_at": gate["deadline_at"],
                         "sla_hours": gate["sla_hours"]},
            },
        },
        "config": {
            "allow_accept": True,   # 同意 → 进理解
            "allow_edit": False,
            "allow_respond": False,
            "allow_ignore": True,   # 忽略 → 未审归档
        },
        "description": "齐套清单确认：人工核对感知层齐套表后，才进入理解节点",
    })

    approved, claimed = _parse_human_answer(answer)
    withdrawn = _is_withdraw(answer)
    timeout = isinstance(answer, dict) and str(answer.get("reason") or "") == "timeout"
    if withdrawn or timeout:
        approved = False
    # 身份只从认证结果取：payload 里的 operator 是客户端自报的，只能当显示名兜底
    who = current_operator(config, claimed)
    if timeout:
        # 超时是系统了结，不是「谁批的」——记成当时触发的那个身份会误导审计
        who = {"operator_id": "system", "operator_name": "超时自动了结",
               "role": "system", "auth_source": "system", "operator": "超时自动了结"}
    gate_status = (db.GATE_ST_APPROVED if approved else
                   (db.GATE_ST_WITHDRAWN if withdrawn else db.GATE_ST_REJECTED))
    # 超时了结由 worker 自己写 timeout 状态；节点这次重放只负责把结论落到播报上，
    # 不覆盖 worker 写好的卡口状态（否则审计里看不出「是超时还是人驳回的」）。
    if timeout:
        gate_ok = True
    else:
        # 返回 False = 卡口已被超时 worker 抢先了结（或状态已被别人改），
        # 这次点击迟了一步。留痕里标出来，排障时不会误以为「点了没反应」。
        gate_ok = db.resolve_gate(gate["gate_id"], gate_status,
                                  operator_id=who["operator_id"],
                                  operator_name=who["operator_name"],
                                  note="撤回" if withdrawn else
                                       (f"确认人 {who['operator_name']}" if approved else
                                        f"驳回人 {who['operator_name']}"))
    trace = f"{_nid('confirm')}:" + ("timeout" if timeout else
                                     "withdraw" if withdrawn else
                                     ("approved" if approved else "rejected"))
    if not gate_ok:
        trace += "(卡口已被超时处理)"
    return {
        "confirm_request": confirm_request,
        "confirmations": [{**who, "approved": approved,
                           "withdrawn": withdrawn, "timeout": timeout,
                           "gate_id": gate["gate_id"],
                           "gate_conflict": not gate_ok,
                           "at": _now_iso()}],
        "trace": [trace],
    }


def node_announce(state: PerceptionState) -> dict:
    """第 7 步 · 确认播报：确认后把齐套清单落到会话，附结论与确认人。

    为什么单开一个节点，不塞进 node_confirm：
      · 塞在 interrupt 之前 —— 挂起期看不到，等于白发；
      · 塞在 interrupt 之后同一节点 —— 语义把「问」和「播」混在一起，
        排障时看不出这条消息是挂起前还是恢复后写的。
    单开一步，Studio 里也能一眼看到「确认 → 播报」两段。
    """
    report = state.get("report") or {}
    last = (state.get("confirmations") or [{}])[-1]
    approved = bool(last.get("approved"))
    withdrawn = bool(last.get("withdrawn"))
    timeout = bool(last.get("timeout"))
    operator = last.get("operator")
    who = operator if operator and operator != "unknown" else "人工"
    # 身份来源要显形：本地免登录 / 客户端自报，都不是「真人已登录」，
    # 审计看到该标注才知道这条确认的可信度。
    src = last.get("auth_source") or ""
    if src in _AUTH_SOURCE_HINTS:
        who += _AUTH_SOURCE_HINTS[src]
    status = report.get("status") or "-"

    bullets = [f"齐套状态 {_completeness_head(status)}",
               f"清单版本 `{report.get('checklist_version') or '-'}`",
               f"{'撤回人' if withdrawn else '确认人'} {who}"]
    if timeout:
        bullets.append("超过确认时限未处理，按**未审**归档，不进入理解节点")
    elif withdrawn:
        bullets.append("本单已由发起方撤回，按**未审**归档，不进入理解节点")
    else:
        bullets.append(f"下一步：进入**{_node_title('understand')}**节点，提取要素"
                       if approved else
                       "本单按**未审**归档，不进入理解节点")

    head = _step_md(_node_title("confirm"),
                    "⏰ 超时未处理" if timeout else
                    ("↩️ 已撤回" if withdrawn else ("✅ 已放行" if approved else "⚠️ 未放行")),
                    bullets)
    msg = head + "\n" + _checklist_md(report)

    return {
        "messages": [AIMessage(content=msg)],
        "trace": [_nid("announce")],
    }



# ============================================================================
# 5. 路由函数
# ============================================================================

def route_after_classify(state: PerceptionState) -> Literal["parse", "classify"]:
    """分类后：有「待确认」材料，先重试一次；仍识别不出也要走完齐套。

    修正：原来「两次仍待确认 → 直接结束子图转人工」，主图拿到
    CLASSIFY 缺口就走 manual → archive，客户只看到「流程结束」，齐套表都没出，
    也补不了件。现在不在这里掐断——让 parse/validate/report 照常跑完：
      · parse 对「待确认」材料保持待确认，不硬抽要素；
      · validate 因存在未知材料，把必传项判「待确认/缺失」，出完整齐套表；
      · 主图按 gaps 统一走补件，客户看得见「哪几项没匹配上、要补什么」。
    """
    mats = state.get("materials") or []
    if any(m.get("material_type") == "待确认" for m in mats):
        if state.get("classify_rounds", {}).get("classify", 0) < 2:
            return "classify"                        # 环：重分类
    return "parse"


def route_after_validate(state: PerceptionState) -> Literal["report", "supplement"]:
    """校验（齐套性闸门）后的分支：齐套 → 反馈收口；不齐套 → 出清单后补件。

     修正：无效/待确认原来是 manual，客户看到「需人工介入」后
    直奔归档，无法再传文件。材料侧问题一律先过 report 出完整齐套表，
    再由主图按 gaps 分流到补件——「重传或人工补录」对客户就是补件动作。
    真正的非材料类人工判定（要素置信度、对齐冲突）仍由理解/决策层触发。
    """
    comp = state.get("completeness") or {}
    return "report" if comp.get("status") == "齐套" else "supplement"


def route_after_report(state: PerceptionState) -> Literal["confirm", "end"]:
    """反馈之后的分支：齐套才进人工确认；不齐套直接交回主图分流。

    齐套 → 齐套确认（子图内 interrupt，卡片自带清单）
    不齐套 → 出口（主图按 gaps 分流到补件 / 转人工，不再多一次点击）
    """
    comp = state.get("completeness") or {}
    return "confirm" if comp.get("status") == "齐套" else "end"


# ============================================================================
# 6. 组装感知子图
# ============================================================================

def build_perception_subgraph():
    """七步流水线子图。作为主图「感知perceive」节点的真子图运行。

    拓扑：register → classify → parse → validate → report → confirm → announce → END
          classify 有环（重分类）；    validate 判断齐套/缺失/无效/待确认，但**两条分支都要经过 report**——
          不齐套时也要出完整清单（哪个在、哪个没匹配上），否则审单员只看到
          一句「不齐套」，不知道该补什么。
          report 之后：齐套才进 confirm（人工卡口，清单随 payload 出去），
          不齐套直接交回主图，主图 route_after_perceive 依据 gaps 决定补件/继续。

    interrupt 在子图里（confirm 节点），所以挂起期父图看不到子图写入——清单靠
    确认卡片的 payload 展示；确认后由 announce 落会话，子图结束再整段回写父图。
    run_id 仍由父图「受理」节点产出，子图只读，挂起期父图仍有任务号。

    output_schema 限定回写父图的键，避免把 docs/run_id 这类入参也回灌一遍。
    """
    g = StateGraph(PerceptionState, output_schema=PerceptionOutput)

    g.add_node(_nid("register"), node_register)
    g.add_node(_nid("classify"), node_classify)
    g.add_node(_nid("parse"), node_parse)
    g.add_node(_nid("validate"), node_validate)
    g.add_node(_nid("report"), node_report)
    g.add_node(_nid("confirm"), node_confirm)
    g.add_node(_nid("announce"), node_announce)

    g.add_edge(START, _nid("register"))
    g.add_edge(_nid("register"), _nid("classify"))
    g.add_conditional_edges(_nid("classify"), route_after_classify,
                            {"parse": _nid("parse"),
                             "classify": _nid("classify")})   # 环：重分类；仍不决也继续出齐套表
    g.add_edge(_nid("parse"), _nid("validate"))
    g.add_conditional_edges(_nid("validate"), route_after_validate,
                            {"report": _nid("report"),
                             "supplement": _nid("report")})    # 不齐套：先出清单，再由主图补件
    g.add_conditional_edges(_nid("report"), route_after_report,
                            {"confirm": _nid("confirm"),       # 齐套 → 人工确认（挂起）
                             "end": END})                      # 不齐套 → 回主图分流
    g.add_edge(_nid("confirm"), _nid("announce"))
    g.add_edge(_nid("announce"), END)

    return g.compile()
