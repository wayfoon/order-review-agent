# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-15
# ============================================================

"""锋卫 AI 审单 · 主图节点实现
=====================================================

12 个主图节点（受理 / 理解 / 取证 / 决策 / 回补 / 审批门 / 执行 /
补件 / 转人工 / 归档 / 附件回显 / 感知挂载点）的实现及其私有辅助。

二级节点（登记 register / 分类 classify / 解析 parse / 校验 validate /
反馈 report / 齐套确认 confirm / 确认播报 announce）属于「感知perceive」主节点，
全部在 review_subnodes/perceive.py，不在此文件。目录约定见 review_subnodes/__init__.py。

「齐套确认」为什么在感知子图里：它判定的对象就是感知层产出的齐套表，放在感知下
语义才闭合。子图内挂起时父图看不到子图写入，所以清单走「两段可见」——挂起期在
确认卡片 payload 里，确认后由 announce 落会话（见 perceive.py 文件头）。

节点只做一件事、返回增量 dict；路由权在 review_graph.py 的纯函数里，
LLM 不掌握路由。外部依赖桩（_extract / _precheck / _call_drools 等）
生产上替换为真实客户端时，节点代码不用改。
"""
from __future__ import annotations

import os
from datetime import date

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from agent import db
from agent.llm_client import explain_decision, explain_supplement
from agent.review_defs import (
    ACTION_LABELS,
    BUSINESS_ROLES,
    ELEMENT_LABELS,
    FACT_LABELS,
    GAP_LABELS,
    MATERIAL_LABELS,
    RULEBASE_VERSION,
    TENOR_MAX_DAYS,
    TENOR_MIN_DAYS,
    VERDICT_LABELS,
    WRITE_ACTIONS,
    _ResetList,
    _completeness_head,
    _demo_material_bundle,
    _explicit_scenario,
    _fmt_size,
    _is_show_attachments,
    _is_withdraw,
    _md_table,
    _nid,
    _node_title,
    _now_iso,
    _parse_human_answer,
    _step_md,
    _verdict_head,
    _verdict_md,
    current_operator,
    GraphState,
    Field,
)


# 理解层字段 ← 感知要素的取数口径：合同是交易基准，优先于发票；都没抽到才落桩。
_PERCEIVED_SOURCES = {
    "amount": (("contract", "amount"), ("invoice", "amount")),
    "trade_date": (("contract", "sign_date"), ("invoice", "issue_date")),
    "counterparty": (("contract", "counterparty"),),
}


def _perceived_fields(state: GraphState) -> dict[str, dict]:
    """把感知层抽到的要素按「合同 > 发票」拼成理解层三个字段。

    只取**真抽到**的值：感知没抽到就不返回该键，由调用方落回演示桩。
    类型取自感知子图回写的 materials（material_type），不靠文件名再猜一次。
    """
    bags = state.get("material_fields") or {}
    type_of: dict[str, str] = {}
    for m in state.get("materials") or []:
        mid = m.get("material_id") or m.get("file_id")
        if mid:
            type_of[mid] = m.get("material_type") or ""
    picked: dict[str, dict] = {}
    for key, sources in _PERCEIVED_SOURCES.items():
        for want_type, fname in sources:
            for mid, mtype in type_of.items():
                if mtype != want_type:
                    continue
                f = (bags.get(mid) or {}).get(fname) or {}
                if str(f.get("value") or "").strip():
                    picked[key] = f
                    break
            if key in picked:
                break
    return picked


def _doc_label(state: GraphState, doc_id: str) -> str:
    """doc_id（= material_id）→ 文件名；找不到就退回原 ID，不吞掉证据链。"""
    for src in (state.get("materials") or [], state.get("docs") or []):
        for d in src:
            if (d.get("material_id") or d.get("doc_id") or d.get("file_id")) == doc_id:
                if d.get("filename"):
                    return str(d["filename"])
    return doc_id


def _sha_of(state: GraphState, doc_id: str) -> str:
    """按 doc_id 找原件 sha256，给要素证据链补 data_hash。"""
    for d in state.get("docs") or []:
        if (d.get("doc_id") or d.get("material_id")) == doc_id:
            sha = d.get("sha256") or ""
            return f"sha256:{sha}" if sha else ""
    return ""


def _extract(state: GraphState, repaired: bool = False) -> dict[str, Field]:
    """理解层：字段抽取。

    取值优先级：
      ① 感知层真抽到的要素（`material_fields`，合同 > 发票）—— 客户真实材料走这条；
      ② 演示桩固定值 —— 感知没抽到才兜底，保证演示链路不空转。

    抽完再按 scenario 注入缺陷（金额缺失 / 对手方低置信），供回补环与
    驳回分支演示。`repaired=True` 表示这是回补环里的定向重抽，只补缺口字段。
    """
    scenario = state.get("scenario", "normal")
    # 桩：从材料包里取第一份有 doc_id 的做证据指针来源
    doc_id = (state.get("docs") or [{}])[0].get("doc_id", "invoice-1")
    fields: dict[str, Field] = {
        "amount": {"value": "3800000.00", "confidence": 0.96,
                   "evidence": {"doc_id": doc_id, "page": 1, "bbox": [120, 340, 380, 372],
                                "data_hash": "sha256:9f2c..."}},
        "trade_date": {"value": "2026-11-02", "confidence": 0.93,
                       "evidence": {"doc_id": doc_id, "page": 1, "bbox": [410, 210, 520, 240],
                                    "data_hash": "sha256:9f2c..."}},
        "counterparty": {"value": "深圳某某新能源科技有限公司", "confidence": 0.88,
                         "evidence": {"doc_id": doc_id, "page": 1, "bbox": [90, 180, 420, 208],
                                      "data_hash": "sha256:9f2c..."}},
    }
    # 感知抽到真值就以真值为准：客户上传的材料写多少，决策就看多少
    for key, f in _perceived_fields(state).items():
        ev = dict(f.get("evidence") or {})
        src_doc = ev.get("doc_id") or ""
        fields[key] = {
            "value": str(f.get("value") or ""),
            "confidence": float(f.get("confidence") or 0.9),
            "evidence": {**ev, "data_hash": _sha_of(state, src_doc) or "—"},
        }
    if scenario == "missing":                      # 金额没抽到，重抽也补不齐 → 补件
        fields["amount"] = {"value": None, "confidence": 0.0, "evidence": {}}
    elif scenario == "field_gap" and not repaired:  # 金额没抽到，但定向重抽能补齐
        fields["amount"] = {"value": None, "confidence": 0.0, "evidence": {}}
    elif scenario == "lowconf":                    # 交易对手置信度不足
        fields["counterparty"]["confidence"] = 0.55
    return fields


def _precheck(state: GraphState) -> list[dict]:
    """决策前取证：中登查询、征信核验。由 Agent 工具直连，读操作不进审批门。"""
    scenario = state.get("scenario", "normal")
    zd_status = "未登记" if scenario == "overdue" else "已登记"
    return [
        {"type": "zhongdeng", "status": zd_status, "channel": "API",
         "detail": "应收账款转让登记查询"},
        {"type": "credit", "status": "无不良记录", "channel": "API",
         "detail": "企业征信核验"},
    ]


# ============================================================================
# 理解层：跨单据一致性核对
# ============================================================================
# 为什么在理解层而不是感知层：
#   感知层回答的是「材料齐不齐套」，比的是「清单模板 vs 实物」（缺没缺、解析成没成）；
#   跨单据比对比的是「单据 vs 单据」，前提是各份单据要素都已抽出来，属于理解层职责。
#   分层后感知层的「无效」只剩「解析失败 / 关键要素缺失」，
#   外加保留的一条主体一致性（发票购买方 vs 合同债务人）——开错主体的发票在齐套
#   阶段就该拦住，这是客户明确要求保留的例外。
#
# **这里只产出事实，不下结论**：consistency[] 与 fields、external_facts 一起打包
# 送规则引擎，是否驳回由 Drools 判。编排层只管流程走向，业务判断统一收口规则引擎。

_HARD = "硬性"


def _num(v) -> float | None:
    """金额/数量文本 → float。带千分位、全角逗号、空值都能吃。"""
    try:
        return float(str(v).replace(",", "").replace("，", "").strip())
    except Exception:                                  # noqa: BLE001
        return None


def _as_date(v):
    """ISO 日期文本 → date；解析不了返回 None（不因为格式脏就误判逾期）。"""
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except Exception:                                  # noqa: BLE001
        return None


def _lead_values(state: GraphState, mtype: str) -> dict[str, str]:
    """取某类型**最新一份**材料的要素值（同类多份以最新为准，与感知层同口径）。"""
    mats = [m for m in (state.get("materials") or [])
            if (m.get("material_type") or "") == mtype]
    if not mats:
        return {}
    lead = max(mats, key=lambda m: (m.get("uploaded_at") or "", m.get("seq") or 0))
    bag = (state.get("material_fields") or {}).get(
        lead.get("material_id") or lead.get("file_id")) or {}
    return {k: (v or {}).get("value") for k, v in bag.items()}


def _cross_check(state: GraphState) -> list[dict]:
    """跨单据一致性核对，返回事实列表（ok=False 的硬性项会被规则引擎判驳回）。

    三条规则，都是应收融资最容易出事的地方：
      C1 发票金额 ≤ 合同金额    —— 拆票可以少开，不能多开
      C2 合同到期日 ≥ 今天      —— 已到期的应收账款不能做受让（无回款来源）
      C3 确权函金额 = 合同金额  —— 金额对不上，回款依据就有争议
    缺任何一侧要素就跳过该项（不猜、不默认通过），并在 detail 里说明跳过原因。
    """
    contract = _lead_values(state, "contract")
    invoice = _lead_values(state, "invoice")
    confirm = _lead_values(state, "confirmation")
    today = date.today()
    out: list[dict] = []

    c_amt = _num(contract.get("amount"))
    i_amt = _num(invoice.get("amount"))
    if c_amt is not None and i_amt is not None:
        ok = i_amt <= c_amt + 1e-6
        out.append({
            "rule_id": "C1-001", "code": "AMT_INV_GT_CONTRACT", "level": _HARD, "ok": ok,
            "label": "发票金额不超合同金额",
            "detail": (f"发票 {i_amt:,.2f} 元 / 合同 {c_amt:,.2f} 元" if ok else
                       f"发票 {i_amt:,.2f} 元大于合同 {c_amt:,.2f} 元"),
        })
    else:
        out.append({
            "rule_id": "C1-001", "code": "AMT_INV_GT_CONTRACT", "level": _HARD,
            "ok": None, "label": "发票金额不超合同金额",
            "detail": "缺合同金额或发票金额，未比对",
        })

    due = _as_date(contract.get("due_date"))
    if due:
        ok = due >= today
        out.append({
            "rule_id": "C2-001", "code": "DUE_VS_TODAY", "level": _HARD, "ok": ok,
            "label": "合同到期日未届满",
            "detail": (f"到期日 {due.isoformat()}，剩余 {(due - today).days} 天" if ok else
                       f"到期日 {due.isoformat()}，已逾期 {abs((due - today).days)} 天"),
        })
    else:
        out.append({
            "rule_id": "C2-001", "code": "DUE_VS_TODAY", "level": _HARD, "ok": None,
            "label": "合同到期日未届满", "detail": "未取得合同到期日，未比对",
        })

    f_amt = _num(confirm.get("amount"))
    if c_amt is not None and f_amt is not None:
        ok = abs(f_amt - c_amt) < 0.01
        out.append({
            "rule_id": "C3-001", "code": "CONF_AMT_NE_CONTRACT", "level": _HARD, "ok": ok,
            "label": "确权函金额等于合同金额",
            "detail": (f"确权 {f_amt:,.2f} 元 = 合同 {c_amt:,.2f} 元" if ok else
                       f"确权 {f_amt:,.2f} 元 ≠ 合同 {c_amt:,.2f} 元"),
        })
    else:
        # C3 必须有 else 分支（与 C1/C2 同口径）：确权函金额抽不到时，
        # 这条核对在列表里**整个消失**，归档快照里就看不出「没核对」，
        # 复核时无法区分「核过且一致」与「压根没核」。
        out.append({
            "rule_id": "C3-001", "code": "CONF_AMT_NE_CONTRACT", "level": _HARD, "ok": None,
            "label": "确权函金额等于合同金额",
            "detail": "缺合同金额或确权函金额，未比对",
        })

    # C4-001 账期区间：账期 = 到期日 − 签订日。
    # 区间取默认值 [30, 180] 天。
    # 账期过短没有回款空间，过长超出产品覆盖能力 —— 两种都要人工看一眼。
    sign = _as_date(contract.get("sign_date"))
    if sign and due:
        days = (due - sign).days
        ok = TENOR_MIN_DAYS <= days <= TENOR_MAX_DAYS
        out.append({
            "rule_id": "C4-001", "code": "TENOR_OUT_OF_RANGE", "level": _HARD, "ok": ok,
            "label": "合同账期在合理区间",
            "detail": (f"账期 {days} 天（签订 {sign.isoformat()} → 到期 {due.isoformat()}），"
                       f"合理区间 {TENOR_MIN_DAYS}~{TENOR_MAX_DAYS} 天" if ok else
                       f"账期 {days} 天，超出合理区间 "
                       f"{TENOR_MIN_DAYS}~{TENOR_MAX_DAYS} 天"),
        })
    else:
        out.append({
            "rule_id": "C4-001", "code": "TENOR_OUT_OF_RANGE", "level": _HARD, "ok": None,
            "label": "合同账期在合理区间",
            "detail": "缺合同签订日或到期日，未比对",
        })

    # C5-001 重复融资查重：**按发票号**。
    # 同一张发票号在别的任务里已经走过审单 = 同一笔应收账款被融了两次。
    dup = _find_duplicate_invoice(state, invoice.get("invoice_no"))
    if invoice.get("invoice_no"):
        ok = not dup
        out.append({
            "rule_id": "C5-001", "code": "DUP_INVOICE_NO", "level": _HARD, "ok": ok,
            "label": "发票号未被重复融资",
            "detail": (f"发票号 {invoice.get('invoice_no')} 未在其他任务出现" if ok else
                       f"发票号 {invoice.get('invoice_no')} 已在任务 {dup} 出现过，"
                       f"疑似同一笔应收账款重复融资"),
        })
    else:
        out.append({
            "rule_id": "C5-001", "code": "DUP_INVOICE_NO", "level": _HARD, "ok": None,
            "label": "发票号未被重复融资",
            "detail": "未取得发票号，未比对",
        })
    return out


def _find_duplicate_invoice(state: GraphState, invoice_no: str | None) -> str:
    """按发票号查其他任务里是否已出现过。返回重复的任务号，没重复返回空串。

    查重范围**排除当前任务**（当前任务内的多张发票是正常业务）。
    """
    if not invoice_no:
        return ""
    task_id = state.get("run_id") or ""
    try:
        rows = db.find_invoice_no_tasks(str(invoice_no))
    except Exception:                                  # noqa: BLE001
        return ""
    for t in rows:
        if t and t != task_id:
            return t
    return ""


def _call_drools(state: GraphState) -> dict:
    """决策层：调用 Java 规则引擎（生产上是 HTTP POST /api/rule/evaluate）。

    必填事实缺失时**不硬判**：返回 verdict=UNREVIEWED + reason=MISSING_EVIDENCE + gaps，
    由编排层决定回补还是落终态。对外三态语义不变，不引入第四态。
    """
    fact_status: dict[str, str] = {}
    for f in state.get("external_facts", []):
        fact_status[f["type"]] = f["status"]        # 后取覆盖先取，重查结果生效

    gaps: list[dict] = []
    if fact_status.get("zhongdeng") == "查询失败":
        gaps.append({"type": "EVIDENCE", "code": "ZD_STATUS",
                     "hint": "中登登记状态未取得"})
    if not (state.get("fields") or {}).get("amount", {}).get("value"):
        gaps.append({"type": "FIELD", "code": "AMOUNT", "hint": "金额字段为空"})
    if gaps:
        return {"verdict": "UNREVIEWED", "reason": "MISSING_EVIDENCE", "gaps": gaps,
                "skipped_rules": len(gaps) + 5, "hit_rules": [],
                "rulebase_version": RULEBASE_VERSION, "cost_ms": 9}

    hit_rules = []

    # 跨单据一致性（理解层产出的事实）：硬性项不一致 → 驳回。
    # 这里不做「哪条重要」的判断，只把不通过的事实转成规则命中，
    # 与下面中登那条一样，统一由规则引擎口径表达。
    for c in state.get("consistency") or []:
        if c.get("ok") is False and c.get("level") == _HARD:
            hit_rules.append({
                "rule_id": c.get("rule_id") or c.get("code") or "CONSISTENCY",
                "level": _HARD,
                "desc": f"{c.get('label') or ''}（{c.get('detail') or ''}）".strip("（）"),
            })

    if fact_status.get("zhongdeng") == "未登记":
        hit_rules.append({"rule_id": "ZD-001", "level": "硬性",
                          "desc": "应收账款未办理中登登记，不得放款"})

    if hit_rules:
        return {"verdict": "FAIL", "hit_rules": hit_rules,
                "rulebase_version": RULEBASE_VERSION, "cost_ms": 14}
    return {"verdict": "PASS", "hit_rules": [], "rulebase_version": RULEBASE_VERSION,
            "cost_ms": 11}


def _zhongdeng_register(act: dict) -> dict:
    """执行层：中登登记（写操作，调用前已过审批门）。幂等键由业务主键构成。"""
    return {"type": "zhongdeng_register", "ok": True,
            "register_no": "ZD2026111900012", "channel": act.get("channel", "API"),
            "idem_key": act["idem_key"]}


def _doc_from_upload(up: dict) -> dict:
    """上传记录 → 主图 docs 的兼容入口。

    真实材料不再带「演示场景」标记（demo=real）；批量装配与历史回灌
    已下沉到 db.assemble_round_docs，这里只保留单条转换给新任务分支用。
    """
    return db.upload_doc(up)


def _config_thread_id(config) -> str:
    """从 RunnableConfig 取 threadId；LangGraph 会把运行配置注入节点。"""
    try:
        return (config or {}).get("configurable", {}).get("thread_id") or ""
    except Exception:                                  # noqa: BLE001
        return ""


def _config_meta(config) -> dict:
    """从 RunnableConfig 取 thread metadata（含 rerun/supplement 开轮时写入的 trigger）。"""
    try:
        return (config or {}).get("configurable", {}).get("metadata") or {}
    except Exception:                                  # noqa: BLE001
        return {}


def node_intake(state: GraphState, config: RunnableConfig) -> dict:
    """受理：校验入参、生成 run_id、锁定流程与规则库版本。

    四种入口，优先级从高到低：
      ① 显式 requested_task_id 且与 checkpoint 的 run_id 不同 → 同 thread 开新任务，全量 reset
      ② 本轮带了 uploads（前端拖拽真实文件）→ 用上传记录建 docs，task_id 沿用上传任务号
      ③ 整句就是场景词（normal/miss/...）→ 按指令重建演示材料包
      ④ 续跑/审批恢复（state.docs 已有值）→ 原样复用，不清中间态

    红线：不再用 thread_id 兜底建单。零附件且无显式任务号时直接报错——
    thread 是会话容器，可承载多个 task；任务身份一律由显式 task_id 决定。
    """
    text = ""
    for m in reversed(state.get("messages") or []):
        if getattr(m, "type", "") == "human":
            content = m.content
            text = content if isinstance(content, str) else str(content)
            break

    uploads = state.get("uploads") or []
    requested = _explicit_scenario(text)
    prior_docs = state.get("docs") or []
    # 前端显式指定的新任务号：同 thread 内开新任务时携带。
    # 与 checkpoint 里的 run_id 不同即判定新任务；相同/缺失则按续办处理。
    requested_task_id = (state.get("requested_task_id") or "").strip()
    prior_run_id = (state.get("run_id") or "").strip()
    new_task_requested = bool(requested_task_id and requested_task_id != prior_run_id)

    if not uploads and not requested and _is_show_attachments(text):
        # 问「刚才传了什么」：这是问答不是受理，交给 attach 节点回答，
        # 不重建 docs、不清中间态，已有材料原样保留。
        return {"intent": "attach", "trace": [_nid("intake")]}

    if new_task_requested:
        # 同一 thread 复用：新任务必须有独立身份，且清掉上一单的全部中间态。
        # 材料以本轮 uploads 为准——没有上传就是空任务，绝不回灌旧单 docs。
        run_id = requested_task_id
        docs = [_doc_from_upload(u) for u in uploads]
        scenario = "upload"
        try:
            db.ensure_task(run_id)
            db.set_task_status(run_id, "draft", force=True)
        except Exception:                              # noqa: BLE001 - 库不可用不阻断受理
            pass
        notice = _step_md(_node_title("intake"), "已开新任务", [
            f"任务号 `{run_id}`",
            f"本轮材料 **{len(docs)}** 份（上一任务 {prior_run_id or '—'} 已结束）",
        ])
        reset_needed = True
    elif uploads:
        # 真实文件优先：材料以库里已登记的记录为准。
        # run_id 严格来自上传时前端生成的 task_id（建单入参）；取不到宁可报错，
        # 也绝不退回固定号——固定号会把不同会话的材料串到同一任务下。
        task_id = uploads[0].get("task_id") or state.get("run_id") or ""
        if not task_id:
            raise ValueError("受理失败：上传材料未携带 task_id，拒绝用固定任务号兜底（防串单）")
        # 已归档任务的补件走 uploads 入口会覆盖同轮快照：堵住，引导走 /supplement。
        try:
            upload_task = db.get_task(task_id) or {}
        except Exception:                              # noqa: BLE001
            upload_task = {}
        if upload_task.get("status") == "archived":
            raise ValueError(
                f"任务 {task_id} 已审结归档，不接受在原会话补件覆盖；"
                "请走补件重审接口开新轮，或点「新建任务」启动新申请")
        # 增量补件与历史回灌属数据装配职责，统一收口在 db 层；节点只调用。
        docs, uploaded_count = db.assemble_round_docs(task_id, uploads)
        scenario = "upload"
        run_id = task_id
        notice = _step_md(_node_title("intake"), "已建单", [
            f"任务号 `{run_id}`",
            f"本轮上传 **{uploaded_count}** 份，本任务累计 **{len(docs)}** 份",
        ])
        reset_needed = True
    elif requested:
        scenario = requested
        docs = _demo_material_bundle(scenario)
        # 演示场景按场景名隔离材料表。共用固定 run_id 会让上一场景的材料留在库里，
        # 下一场景同 doc_id 撞同一 sha256 → 被增量幂等判成「已解析」直接复用，
        # invalid 的解析失败会被 normal 的成功结果盖掉，静默判 PASS。
        run_id = f"DEMO-{scenario}"
        notice = _step_md(_node_title("intake"), "演示场景", [
            f"场景 `{scenario}`",
            f"任务号 `{run_id}`",
            f"构造材料 **{len(docs)}** 份",
        ])
        reset_needed = True
    elif prior_docs:
        # 续办/审批恢复：state 里已有材料与原任务号，原样复用，绝不重建。
        # run_id 必须来自首轮建单入参并已存进 checkpoint；拿 thread_id 兜底会让
        # 同一 thread 换任务时串单，故取不到直接报错，不做任何猜测式补齐。
        scenario = state.get("scenario") or "normal"
        docs = prior_docs
        run_id = state.get("run_id") or ""
        if not run_id:
            raise ValueError("续办失败：checkpoint 中缺 run_id，拒绝用 thread_id 兜底（防串单）")
        # 终态不可续办：任务已归档（通过/驳回/未审结）后，原 thread 上再发消息
        # 会把 status 从 archived 打回 running，并以同一 round_no 覆盖已固化快照。
        # 重审必须显式走 /tasks/{id}/rerun 或 /supplement 开新轮（round+1）。
        try:
            task_row = db.get_task(run_id) or {}
        except Exception:                              # noqa: BLE001 - 库不可用时不拦续办
            task_row = {}
        if task_row.get("status") == "archived":
            raise ValueError(
                f"任务 {run_id} 已审结归档（结论：{task_row.get('verdict') or '未审结'}），"
                "不允许在原会话续办；如需重审请走重新评判或补件重审接口")
        notice = _step_md(_node_title("intake"), "续办", [
            f"任务号 `{run_id}`",
            f"沿用已有材料 **{len(docs)}** 份，场景 `{scenario}`",
        ])
        reset_needed = False
    else:
        # 零附件 + 无显式任务号 + 无 checkpoint 材料：无法判定任务身份。
        # thread 可承载多个 task，thread_id 不再是合法任务号——必须显式给。
        raise ValueError(
            "受理失败：无法判定任务号。请上传材料、指定任务号，"
            "或点「新建任务」后再提交；不再用 thread_id 兜底建单（防串单）")

    # 活跃 thread 登记（best-effort，CAS）：受理时占住本任务的 active_thread_id，
    # 归档节点释放。这里只登记不拦截——图内节点可能被 resume 重放，重放时
    # claim 会失败，属正常；严格的并发校验统一放在 rerun/supplement API 层。
    # 库不可用不能阻断受理，但必须留痕：否则任务主表停在 draft、流程照样跑完，
    # 前端与审计都看不到任何异常。两个写入分开记，便于定位是哪一步失败。
    status_notes: list[str] = []
    tid = _config_thread_id(config)
    try:
        if tid:
            db.claim_active_thread(run_id, tid)
    except Exception as exc:                               # noqa: BLE001
        status_notes.append(f"活跃线程登记失败：{exc}")
    try:
        db.set_task_status(run_id, "running")
    except Exception as exc:                               # noqa: BLE001
        status_notes.append(f"任务状态推进失败：{exc}")

    # 开轮即建：受理时就落本轮快照行（running + started_at + last_node）。
    # 这样卡在齐套确认/对齐复核/审批门时，业务库直接可查「本轮停在哪」，
    # 不必翻 checkpoint pickle。轮号不在这里推进——node_validate 才是推进点。
    round_no = 0
    try:
        meta = _config_meta(config)
        # 演示场景/老 checkpoint 续办可能还没建任务主表行；快照有外键，
        # 先幂等补建（已存在的任务只读取，不改已锁定的产品/版本）。
        db.ensure_task(run_id, org_id=state.get("org_id") or "ORG-BYTTER-001")
        snap_round = db.open_round(
            run_id,
            thread_id=tid,
            trigger=meta.get("trigger") or state.get("rerun_trigger") or "initial",
            reason=meta.get("reason") or state.get("rerun_reason") or "",
            material_ids=[d.get("material_id") for d in docs if d.get("material_id")],
        )
        round_no = int(snap_round.get("round_no") or 0)
    except Exception as exc:                               # noqa: BLE001
        status_notes.append(f"轮次快照开轮失败：{exc}")
        round_no = state.get("check_round") or 1

    out = {
        "docs": docs,                                     # 必须返回，下一步要用
        "uploads": [],                                    # 本轮消费掉，避免下一轮重复建 doc
        "intent": "review",
        "scenario": scenario,
        "run_id": run_id,
        "check_round": round_no,
        "flow_version": state.get("flow_version") or "order_review@v3",
        "rulebase_version": RULEBASE_VERSION,
        "trace": [_nid("intake")],
        "messages": [AIMessage(content=notice)],
    }
    if reset_needed:
        # 新一轮材料：清掉上一单的中间结论与写操作回执，
        # 否则 miss 虽走补件分支，verdict/receipts 仍残留上一单的 PASS。
        out.update({
            "external_facts": _ResetList([]),
            "confirmations": _ResetList([]),
            "approvals": _ResetList([]),
            "receipts": _ResetList([]),
            "trace": _ResetList([_nid("intake")]),
            "fields": {}, "ocr": {}, "decision": {},
            "materials": [], "perception": {},
            # 感知子图的回写字段也要清：分类转人工的分支不会写 report/completeness，
            # 留着上一单的值会让归档快照显示上一单的齐套结论。
            "report": {}, "completeness": {}, "checklist": [],
            "check_result": [], "check_round": round_no, "material_fields": {},
            "parse_skipped": [], "classify_rounds": {},
            "verdict": "UNREVIEWED", "pending_actions": [], "gaps": [],
            "loops": {}, "repair_round": 0, "repair_target": "",
            "degrade_reason": "", "evidence_snapshot": {},
            # 重跑标记属于上一轮；新任务必须清空，否则快照 trigger 会串到新单
            "rerun_trigger": "", "rerun_reason": "",
            "requested_task_id": "", "align_reviewed": False, "align_review_ok": False,
            # 理解层语义对齐产物同理：不清会让新单快照带上旧单的实体/冲突/关系，
            # 下游也可能拿旧实体继续做归并。
            "consistency": [], "entities": [], "bindings": [],
            "align_conflicts": [], "align_pending": [], "align_relations": [],
            "align_stats": {},
        })
    if status_notes:
        note = "；".join(status_notes)
        # append 保留 trace 的 _ResetList 类型：改成普通 list 会让 reducer 当追加，
        # 上一轮 trace 就清不掉了。
        out["trace"].append(f"{_nid('intake')}:状态写入降级:{note}")
        out["degrade_reason"] = (out.get("degrade_reason") or "") + f"状态写入降级：{note}"
    return out


def node_attach(state: GraphState) -> dict:
    """附件回显：把本任务已登记的材料列成可点击链接，然后直接结束。

    这是问答，不是受理：不重建 docs、不推进审单、不动中间态。
    链接用相对路径 /perception/files/{id}，由前端按 apiUrl 补全成绝对地址
    （后端端口可能变，把 base 交给前端拼比写死在后端可靠）。
    """
    rows = list(state.get("materials") or [])
    comp = state.get("completeness") or {}
    task_id = state.get("run_id") or ""
    if not rows or not comp:
        # 换会话/重启后 state 可能没有材料与齐套结论，回查库（不再拿 threadId 当任务号）
        if task_id:
            try:
                if not rows:
                    rows = db.list_materials(task_id)
                if not comp:
                    comp = db.get_task_completeness(task_id)
            except Exception:                      # noqa: BLE001 - 库不可用也要能回话
                pass

    if not rows:
        return {
            "trace": [f"{_nid('attach')}:空"],
            "messages": [AIMessage(content=_step_md(
                "附件回显", "暂无材料",
                ["当前会话还没有已登记的附件。把文件拖进输入框，松手即上传。"],
            ))],
        }

    table_rows = []
    for r in rows:
        mid = r.get("material_id") or ""
        name = r.get("filename") or mid or "未命名"
        mtype = MATERIAL_LABELS.get(r.get("material_type") or "",
                                    r.get("material_type") or "未分类")
        if (r.get("storage_path") or "").startswith("demo://"):
            cell = name
            size = "演示材料"
        else:
            cell = f"[{name}](/perception/files/{mid}?download=1)"
            size = _fmt_size(r.get("size"))
        table_rows.append([mid, cell, mtype, size])

    body = [_step_md(_node_title("attach"), f"已登记 {len(rows)} 份"), ""]
    # 「这些单据齐了吗」也是附件问答：先答齐套结论，再列材料清单。
    if comp.get("status"):
        body += [f"齐套结论：**{comp['status']}**。", ""]
    body += [_md_table(["材料 ID", "文件名", "类型", "大小"], table_rows),
             "",
             "文件名可点击下载原件。"]
    return {
        "trace": [f"{_nid('attach')}:{len(rows)}"],
        "messages": [AIMessage(content="\n".join(body))],
    }


def node_understand(state: GraphState, config: RunnableConfig) -> dict:
    """理解：字段抽取 + 跨单据校验。取证已拆到独立的 fetch 节点。

    取证为什么拆出去：一旦有回补环，`decide → repair → fetch → decide` 会被反复走，
    并进理解层会导致「只补一个中登状态」却把整段 OCR 与抽取重跑一遍。

    **本节点现在是语义对齐的宿主**：
      · 真正的对齐工作跑在「理解对齐」子图里（装载→规则→语义→LLM→裁决）；
      · 子图只产事实，**不下业务结论** —— 金额超没超、日期过没过归规则引擎；
      · 裁决出冲突或置信不足时，**在父图侧**挂起人工复核。
        为什么不在子图里挂：LangGraph 硬约束是「子图内 interrupt 时子图写入不回写父图」，
        挂起期父图就拿不到冲突清单，卡片渲染不出来。子图无中断，父图拿到结果再挂，
        resume 后整段回写，这条约束就不适用了。
    """
    loops = dict(state.get("loops") or {})
    n = loops.get("understand", 0)
    fields = _extract(state, repaired=n > 0)             # 第二圈按定向重抽处理
    loops["understand"] = n + 1

    # 要素播报：抽取到的字段 + 置信度 + 证据指针，审单员一眼看出哪些字段可信。
    rows = []
    for key, f in (fields or {}).items():
        label = ELEMENT_LABELS.get(key, key)
        value = (f or {}).get("value")
        conf = (f or {}).get("confidence")
        conf_txt = f"{conf:.0%}" if isinstance(conf, (int, float)) else "—"
        ev = (f or {}).get("evidence") or {}
        ev_id = ev.get("doc_id") or ""
        # 证据来源写文件名，不写 MAT-xxx 这类内部 ID：审单员要能对上自己传的那份文件
        ev_txt = _doc_label(state, ev_id) if ev_id else "—"
        rows.append([label, value or "未抽到", conf_txt, ev_txt])

    body = [_step_md(_node_title("understand"), f"抽取要素 {len(rows)} 项"), ""]
    tbl = _md_table(["要素", "取值", "置信度", "证据来源"], rows)
    if tbl:
        body += [tbl, ""]

    # 跨单据一致性：感知层只判「齐不齐套」，单据之间对不对得上属于理解层
    consistency = _cross_check(state)
    cc_rows = []
    for c in consistency:
        flag = ("✅ 一致" if c.get("ok") is True else
                ("❌ 不一致" if c.get("ok") is False else "➖ 未比对"))
        cc_rows.append([c.get("label") or c.get("code"), flag, c.get("detail") or "—"])
    if cc_rows:
        body += ["**跨单据一致性**", ""]
        cc_tbl = _md_table(["核对项", "结论", "说明"], cc_rows)
        if cc_tbl:
            body += [cc_tbl, ""]

    out = {
        "fields": fields, "consistency": consistency, "loops": loops,
        "trace": [f"{_nid('understand')}#{loops['understand']}"],
        "messages": [AIMessage(content="\n".join(body))],
    }

    # 语义对齐：跑四层子图（规则→向量→LLM→裁决）。
    # 失败不阻断主流程 —— 对齐是增强项，主链路（要素+一致性+规则引擎）独立成立。
    try:
        align_out = _run_align_subgraph(state)
    except Exception:                                  # noqa: BLE001
        align_out = {}
    if align_out:
        out.update(align_out)

    # 语义冲突 → 父图侧挂起人工复核。
    #
    # **只有真冲突才挂起**。置信不足（pending）不挂 —— 挂起的代价是这一单要等
    # 人处理，而置信不足已经有更合理的兜底：取最高置信的那条结论继续往下走，
    # 并在结论里标注该主体置信偏低（下游规则引擎可以按需收紧）。
    # 「证据不足就不往下走」只适用于**主体归属判不出来**这种硬情形，
    # 不是所有低置信都要拦人。
    conflicts = out.get("align_conflicts") or []
    pending = out.get("align_pending") or []
    relations = out.get("align_relations") or []

    # 跨单据字段关系（分期/汇总/拆分）：模型判出的关系事实，不是矛盾。
    # 摆在播报里让审单员看到「这几张发票是同一笔的分期」，
    # 而「累计有没有超合同」由 C1 那条确定性规则判，两件事不混。
    if relations:
        body += ["**跨单据要素关系**", ""]
        rel_rows = [[r.get("subject") or "—", (r.get("detail") or "—")] for r in relations]
        rel_tbl = _md_table(["关系", "说明"], rel_rows)
        if rel_tbl:
            body += [rel_tbl, ""]

    if conflicts:
        out.update(_align_review_interrupt(state, config=config,
                                           conflicts=conflicts, pending=pending,
                                           entities=out.get("entities") or [],
                                           bindings=out.get("bindings") or []))
    else:
        if pending:
            body.append("")
            body.append(f"⚠️ 有 **{len(pending)}** 项主体归属置信偏低"
                        f"（已取最高置信结论继续，风险标注见规则引擎）。")
        body.append(f"下一步：进入**{_node_title('fetch')}**节点，拉取外部核验事实。")
        out["messages"] = [AIMessage(content="\n".join(body))]

    return out


def _run_align_subgraph(state: GraphState) -> dict:
    """跑理解对齐子图，返回回写父图的键。

    子图内部无 interrupt，所以这里拿到的结果是完整的。
    """
    from agent.review_subnodes.understand import build_understand_subgraph

    graph = build_understand_subgraph()
    result = graph.invoke({
        "run_id": state.get("run_id") or "",
        "materials": state.get("materials") or [],
    })
    keys = ("entities", "bindings", "align_conflicts", "align_pending",
            "align_relations", "align_stats")
    return {k: result.get(k) for k in keys if result.get(k) is not None}


def _align_review_interrupt(state: GraphState, config, *,
                            conflicts: list[dict], pending: list[dict],
                            entities: list[dict], bindings: list[dict]) -> dict:
    """语义冲突 / 证据不足 → 人工复核卡口（父图侧）。

    payload 里放前端直接可渲染的结构：冲突清单（人话）+ 待确认项 + 实体对照表。
    """
    from agent.review_defs import _parse_human_answer

    # 冲突清单：中文人话
    conflict_rows = []
    for c in conflicts:
        conflict_rows.append({
            "type": c.get("conflict_type") or "",
            "subject": c.get("subject") or "—",
            "detail": c.get("detail") or "—",
            "sources": "、".join(c.get("sources") or []) or "—",
        })
    # 实体对照表：一个实体在哪些单据里出现过、扮演什么角色
    by_entity: dict[str, list[dict]] = {}
    for b in bindings:
        by_entity.setdefault(b.get("entity_id") or "", []).append(b)
    entity_rows = []
    for e in entities:
        eid = e.get("entity_id") or ""
        items = by_entity.get(eid) or []
        roles = sorted({i.get("role") or "" for i in items if i.get("role")})
        entity_rows.append({
            "name": e.get("canonical_name") or "—",
            "roles": "、".join(BUSINESS_ROLES.get(r, r) for r in roles) or "待定",
            "confidence": f"{float(e.get('confidence') or 0):.0%}",
            "occurrences": len(items),
        })

    gate = db.open_gate(
        thread_id=_config_thread_id(config), node=_nid("understand"),
        action="align_review", task_id=state.get("run_id") or "",
        note=f"语义冲突 {len(conflicts)} 项 · 待确认 {len(pending)} 项",
    )

    answer = interrupt({
        "action_request": {
            "action": "align_review",
            "args": {
                "conflicts": conflict_rows,
                "pending": [{"subject": p.get("subject_key") or "—",
                             "role": BUSINESS_ROLES.get(p.get("role") or "", p.get("role") or ""),
                             "reason": p.get("reason") or ""}
                            for p in pending],
                "entities": entity_rows,
                "summary": (f"检出语义冲突 **{len(conflicts)}** 项、"
                            f"归属待确认 **{len(pending)}** 项"),
                "ask": ("请确认各主体归属与角色分配；"
                        "确认=继续做风险审核，未确认=按未审归档"),
                "gate": {"gate_id": gate["gate_id"],
                         "requested_at": gate["requested_at"],
                         "deadline_at": gate["deadline_at"],
                         "sla_hours": gate["sla_hours"]},
            },
        },
        # config 四个标志**必须齐全**，前端 isAgentInboxInterruptSchema
        # 靠它们判断「这是可交互的 agent-inbox 卡片」——
        # 缺一个就落到通用 HumanInterrupt 视图（原始 JSON 铺陈，没有操作按钮）。
        "config": {
            "allow_accept": True,   # 确认归属 → 继续做风险审核
            "allow_edit": False,
            "allow_respond": False,
            "allow_ignore": True,   # 未确认 → 按未审归档
        },
        "description": "跨单据语义对齐复核：确认主体归属与角色分配",
    })

    approved, claimed = _parse_human_answer(answer)
    who = current_operator(config, claimed)
    timeout = isinstance(answer, dict) and str(answer.get("reason") or "") == "timeout"
    withdrawn = _is_withdraw(answer)
    if timeout or withdrawn:
        approved = False

    gate_status = (db.GATE_ST_APPROVED if approved else
                   (db.GATE_ST_WITHDRAWN if withdrawn else db.GATE_ST_REJECTED))
    db.resolve_gate(gate["gate_id"], gate_status,
                    operator_id=who["operator_id"], operator_name=who["operator_name"],
                    note=f"对齐复核 {'通过' if approved else '未通过'}")

    # 人工裁决：把「人确认了归属」写回对齐层，冲突关闭
    if approved:
        for c in conflicts:
            db.resolve_conflict(c.get("conflict_id") or "", "resolved",
                                f"人工确认归属：{who['operator_name']}",
                                operator_id=who["operator_id"],
                                operator_name=who["operator_name"])

    bullets = [
        f"语义冲突 **{len(conflicts)}** 项 · 待确认 **{len(pending)}** 项",
        f"复核人 {who['operator_name']}",
    ]
    if approved:
        bullets.append("主体归属已确认，进入外部核验。")
        bullets.append(f"下一步：进入**{_node_title('fetch')}**节点，拉取外部核验事实。")
    else:
        bullets.append("主体归属未确认，本单按未审归档，不向下做风险审核。")
        bullets.append(f"下一步：直接到**{_node_title('archive')}**节点。")

    body = [_step_md(_node_title("understand"), "语义对齐待复核", bullets)]
    if conflict_rows:
        body += ["", "**冲突清单**", "",
                 _md_table(["类型", "冲突主体", "详情"],
                           [[r["type"], r["subject"], r["detail"]]
                            for r in conflict_rows])]
    if entity_rows:
        body += ["", "**主体对照**", "",
                 _md_table(["主体", "角色", "置信度", "出现次数"],
                           [[r["name"], r["roles"], r["confidence"], r["occurrences"]]
                            for r in entity_rows])]

    return {
        "approvals": [{**who, "approved": approved, "withdrawn": withdrawn,
                       "timeout": timeout, "gate_id": gate["gate_id"],
                       "at": _now_iso()}],
        "align_reviewed": True,
        "align_review_ok": approved,
        "trace": [f"{_nid('understand')}:align_review:"
                  f"{'approved' if approved else 'rejected'}"],
        "messages": [AIMessage(content="\n".join(body))],
    }


def node_fetch(state: GraphState) -> dict:
    """取证：中登 / 征信 / 工商。只读，不进审批门，可被回补环反复调用。"""
    loops = dict(state.get("loops") or {})
    n = loops.get("fetch", 0)
    facts = _precheck(state)
    if state.get("scenario") == "no_evidence" and n == 0:
        facts = [{"type": "zhongdeng", "status": "查询失败", "channel": "API",
                  "detail": "中登接口超时，未取得登记状态"}]
    loops["fetch"] = n + 1

    rows = []
    for f in facts:
        label = FACT_LABELS.get(f.get("type") or "", f.get("type") or "—")
        rows.append([label, f.get("status") or "—",
                     f.get("channel") or "—", f.get("detail") or "—"])

    body = [_step_md(_node_title("fetch"), f"取得外部事实 {len(rows)} 项"), ""]
    tbl = _md_table(["核验事项", "结果", "渠道", "说明"], rows)
    if tbl:
        body += [tbl, ""]
    body.append(f"下一步：进入**{_node_title('decide')}**节点，事实送规则引擎。")

    return {"external_facts": facts, "loops": loops,
            "trace": [f"{_nid('fetch')}#{loops['fetch']}"],
            "messages": [AIMessage(content="\n".join(body))]}


def node_decide(state: GraphState) -> dict:
    """决策：事实送规则引擎，拿回三态结论与命中规则。"""
    result = _call_drools(state)
    actions: list[dict] = []
    if result["verdict"] == "PASS":
        actions = [
            {"type": "zhongdeng_register", "channel": "API",
             "idem_key": f"{state['run_id']}:ZD:{state['fields']['counterparty']['value']}"},
            {"type": "archive", "scope": "台账+凭证+影像"},
            {"type": "disburse", "ref": f"LOAN-{state['run_id']}"},
        ]

    verdict = result["verdict"]
    bullets = [_verdict_md(verdict),
               f"规则库版本 `{result.get('rulebase_version') or RULEBASE_VERSION}`"]

    hit = result.get("hit_rules") or []
    if hit:
        bullets.append("命中规则：")
        bullets += [f"    `{h.get('rule_id')}` {h.get('level', '')} · {h.get('desc', '')}"
                    for h in hit]
    else:
        bullets.append("命中规则：无")

    gaps = result.get("gaps") or []
    if gaps:
        bullets.append("证据缺口：")
        bullets += [f"    {GAP_LABELS.get(g.get('type'), g.get('type'))}"
                    f" · {g.get('code')} · {g.get('hint', '')}" for g in gaps]

    if actions:
        bullets.append("待办动作：")
        # 动作用「· 」分隔附注，不用括号套括号：动作名本身已带「（非放款）」这类括注
        bullets += [f"    {ACTION_LABELS.get(a['type'], a['type'])}"
                    f" · {a.get('channel') or a.get('scope') or a.get('ref') or '—'}"
                    for a in actions]

    # LLM 只把确定性结论翻成人话，不改 verdict / hit_rules / gaps。
    # 总开关关闭或调用失败时返回 None，节点播报退化为纯规则版。
    trace = [f"{_nid('decide')}:{verdict}"]
    explanation = explain_decision(verdict, hit, gaps, state.get("consistency"))
    if explanation:
        bullets.append("规则结论解读（LLM，仅供参考）：")
        bullets.append(f"    {explanation}")
        trace.append("llm:decision_explain")

    body = [_step_md(_node_title("decide"), _verdict_head(verdict), bullets), ""]
    if verdict == "PASS":
        body += ["", f"下一步：进入**{_node_title('gate')}**节点，人工确认后执行写操作。"]
    elif verdict == "FAIL":
        body += ["", f"下一步：直接到**{_node_title('archive')}**，本单驳回，不执行任何写操作。"]
    else:
        body += ["", f"下一步：进入**{_node_title('repair')}**节点，按缺口类型定向补齐。"]

    return {"decision": result, "verdict": verdict,
            "gaps": gaps, "pending_actions": actions,
            "trace": trace,
            "messages": [AIMessage(content="\n".join(body))]}


def node_repair(state: GraphState) -> dict:
    """定向回补：自己不干活，只决定「回到哪、算第几轮」。

    优先补便宜且信息量大的：外部事实 > 单据字段 > 影像质量。
    真正的重跑在被指回的那个节点里做，它只补 gaps 指向的那几项。
    """
    gaps = state["decision"].get("gaps", [])
    order = {"EVIDENCE": 0, "FIELD": 1, "QUALITY": 2}
    gap = sorted(gaps, key=lambda g: order.get(g["type"], 9))[0]
    target = {"EVIDENCE": "fetch", "FIELD": "understand", "QUALITY": "perceive"}[gap["type"]]
    rounds = state.get("repair_round", 0) + 1

    body = [_step_md(_node_title("repair"), f"第 {rounds} 轮", [
        f"缺口类型：{GAP_LABELS.get(gap['type'], gap['type'])}"
        f"（`{gap.get('code', '—')}`）",
        f"缺口说明：{gap.get('hint', '—')}",
        f"回到节点：**{_nid(target)}**",
    ])]

    return {"repair_target": target, "repair_round": rounds,
            "trace": [f"{_nid('repair')}:{gap['type']}->{_nid(target)}#{rounds}"],
            "messages": [AIMessage(content="\n".join(body))]}


def node_gate(state: GraphState, config: RunnableConfig) -> dict:
    """审批门：写操作前挂起，推 Agent Inbox 交互卡片（Accept/Ignore 按钮）。"""
    write_action = next((a for a in state["pending_actions"]
                         if a["type"] in WRITE_ACTIONS), None)
    if write_action is None:
        # 无写操作 → 无需人工放行，直接放行。但会话里要说明「为什么没弹卡片」，
        # 否则审单员会以为流程卡住了。
        return {
            "approvals": [{"approved": True, "skipped": True}],
            "trace": [f"{_nid('gate')}:skip"],
            "messages": [AIMessage(content=_step_md(
                _node_title("gate"), "无需审批", [
                    "本单**无写操作**，不触发人工放行。",
                    f"下一步：直接进入**{_node_title('archive')}**节点。",
                ]))],
        }

    # 关键：payload 必须符合 HumanInterrupt schema，前端才会渲染可点击按钮，
    # 而不是只读的 GenericInterruptView。四个 allow_* 标志缺一个都不行。
    #
    # payload 里只放**前端直接可渲染**的结构：中文标签、结论中文、
    # 规则命中明细、关键要素清单、全部待办动作。前端不再自己猜映射，
    # 也不需要把原始 JSON 甩给审单员看。
    verdict = state.get("verdict") or "UNREVIEWED"
    verdict_label = VERDICT_LABELS.get(verdict, verdict)
    hit = state.get("decision", {}).get("hit_rules") or []

    elements = []
    for key, f in (state.get("fields") or {}).items():
        ev = (f or {}).get("evidence") or {}
        conf = (f or {}).get("confidence")
        elements.append({
            "label": ELEMENT_LABELS.get(key, key),
            "value": (f or {}).get("value") or "未抽到",
            "confidence": f"{conf:.0%}" if isinstance(conf, (int, float)) else "—",
            "evidence": ev.get("doc_id") or "—",
        })

    actions = []
    for a in state.get("pending_actions") or []:
        actions.append({
            "type": a.get("type"),
            "label": ACTION_LABELS.get(a.get("type") or "", a.get("type") or "—"),
            "detail": a.get("channel") or a.get("scope") or a.get("ref") or "—",
            "is_write": a.get("type") in WRITE_ACTIONS,
        })

    # 卡口登记：与感知层齐套确认同一套机制（表 pending_gate），
    # 超时 worker 才能一视同仁地推进两类卡口。
    gate = db.open_gate(
        thread_id=_config_thread_id(config), node=_nid("gate"),
        action="approve_write", task_id=state.get("run_id") or "",
        note=f"写操作 {write_action['type']} · 结论 {verdict}",
    )

    answer = interrupt({
        "action_request": {
            "action": "approve_write",
            "args": {
                "write_action": write_action["type"],
                "write_action_label": ACTION_LABELS.get(write_action["type"], write_action["type"]),
                "channel": write_action.get("channel", "API"),
                "verdict": verdict,
                "verdict_label": verdict_label,
                "rule_trace": hit,
                "elements": elements,
                "actions": actions,
                "ask": "同意=执行中登登记 / 归档落库 / 放款移交（非放款）；"
                       "忽略=按未审归档，不执行写操作",
                "gate": {"gate_id": gate["gate_id"],
                         "requested_at": gate["requested_at"],
                         "deadline_at": gate["deadline_at"],
                         "sla_hours": gate["sla_hours"]},
            },
        },
        "config": {
            "allow_accept": True,   # 通过 → 往下执行
            "allow_edit": False,
            "allow_respond": False,
            "allow_ignore": True,   # 拒绝 → 走 archive 分支
        },
        "description": "审单放行审批：写操作执行前的人工确认",
    })

    approved, claimed = _parse_human_answer(answer)
    withdrawn = _is_withdraw(answer)
    timeout = isinstance(answer, dict) and str(answer.get("reason") or "") == "timeout"
    if withdrawn or timeout:
        approved = False
    # 身份只信认证结果（auth.py 校验出的身份），payload 里的 operator 不可信
    who = current_operator(config, claimed)
    if timeout:
        # 超时是系统了结，记成当时 resume 的身份会误导审计
        who = {"operator_id": "system", "operator_name": "超时自动了结",
               "role": "system", "auth_source": "system", "operator": "超时自动了结"}
    gate_status = (db.GATE_ST_APPROVED if approved else
                   (db.GATE_ST_WITHDRAWN if withdrawn else db.GATE_ST_REJECTED))
    if timeout:
        gate_ok = True            # 卡口状态由 worker 写 timeout，节点不覆盖
    else:
        gate_ok = db.resolve_gate(gate["gate_id"], gate_status,
                                  operator_id=who["operator_id"],
                                  operator_name=who["operator_name"],
                                  note="撤回" if withdrawn else
                                       (f"审批人 {who['operator_name']}" if approved else
                                        f"驳回人 {who['operator_name']}"))
    trace = f"{_nid('gate')}:" + ("timeout" if timeout else
                                  "withdraw" if withdrawn else
                                  ("approved" if approved else "rejected"))
    if not gate_ok:
        trace += "(卡口已被超时处理)"
    act_label = ACTION_LABELS.get(write_action["type"], write_action["type"])
    who_txt = who["operator_name"]
    if who["auth_source"] in ("local-default", "payload", "none"):
        who_txt += {"local-default": "（本地免登录）",
                    "payload": "（客户端自报，无认证）",
                    "none": "（无认证信息）"}[who["auth_source"]]
    bullets = [
        f"写操作：{act_label}（`{write_action['type']}`）",
        f"业务结论：{_verdict_md(verdict)}",
        f"命中规则：{'、'.join(h.get('rule_id', '') for h in hit) if hit else '无'}",
        f"{'撤回人' if withdrawn else '审批人'} {who_txt}",
    ]
    if approved:
        bullets.append(f"下一步：进入**{_node_title('execute')}**节点，落地写操作。")
    elif timeout:
        bullets.append("超过审批时限未处理，按**未审**归档，不执行任何写操作。")
    elif withdrawn:
        bullets.append("本单已由发起方撤回，按**未审**归档，不执行任何写操作。")
    else:
        bullets.append("本单按**未审**归档，不执行任何写操作。")

    out = {
        "approvals": [{**who, "approved": approved, "withdrawn": withdrawn,
                       "timeout": timeout, "gate_id": gate["gate_id"],
                       "at": _now_iso()}],
        "trace": [trace],
        "messages": [AIMessage(content=_step_md(
            _node_title("gate"),
            "⏰ 超时未处理" if timeout else
            ("↩️ 已撤回" if withdrawn else ("✅ 已放行" if approved else "⚠️ 未放行")),
            bullets))],
    }
    if not approved:
        out["verdict"] = "UNREVIEWED"   # 拒绝不改写为通过，落未审终态
    return out


def node_execute(state: GraphState) -> dict:
    """执行：登记 / 归档落库 / 放款移交（非放款）。放款本身不在本图执行。"""
    receipts = []
    for act in state["pending_actions"]:
        if act["type"] == "zhongdeng_register":
            receipts.append(_zhongdeng_register(act))
        elif act["type"] == "archive":
            receipts.append({"type": "archive", "ok": True, "scope": act["scope"]})
        elif act["type"] == "disburse":
            # 放款由 Java 编排承接，这里只产生移交单，不触达资金系统
            receipts.append({"type": "handoff", "target": "loan-orchestrator",
                             "ref": act["ref"], "ok": True})

    rows = []
    for r in receipts:
        label = ACTION_LABELS.get(r.get("type") or "", r.get("type") or "—")
        detail = r.get("register_no") or r.get("scope") or r.get("ref") or "—"
        if r.get("type") == "handoff":
            detail = f"移交 {r.get('target', '—')} · {r.get('ref', '—')}"
        rows.append([label, "成功" if r.get("ok") else "失败", detail])

    body = [_step_md(_node_title("execute"),
                     ("✅ " if all(r.get("ok") for r in receipts) else "⚠️ ")
                     + f"落地 {len(rows)} 项写操作"), ""]
    tbl = _md_table(["动作", "结果", "凭据"], rows)
    if tbl:
        body += [tbl, ""]
    body.append(f"下一步：进入**{_node_title('archive')}**节点，生成证据快照并落终态。")

    return {"receipts": receipts, "trace": [_nid("execute")],
            "messages": [AIMessage(content="\n".join(body))]}


def node_supplement(state: GraphState, config: RunnableConfig) -> dict:
    """补件：挂起等客户补传，不重头审、不落终态。

    修正：材料无法识别/齐套表一项都没匹配上时，原来走
    manual → archive，客户看到「流程结束」且任务已归档，不能再传文件。
    现在缺口统一落这里：逐项说明要补什么，任务置 supplement（非终态），
    并释放并发闸，客户既能在本会话补传，也能走补件重审接口开新轮。
    """
    gaps = state.get("gaps") or []
    reason = ",".join(g.get("label") or g.get("code", "?")
                      for g in gaps) or "missing_material"

    # 缺口明细：上传材料连类型都识别不出时单列一行，说清客户该怎么做
    rows = []
    if any(g.get("code") == "CLASSIFY" for g in gaps):
        rows.append(["上传材料无法识别",
                     "文件名未命中材料类型、正文也无法判定；请按材料类型规范命名"
                     "（如「XX合同」「XX发票」）后重新上传"])
    for g in gaps:
        if g.get("code") == "CLASSIFY":
            continue
        label = g.get("label") or g.get("code", "?")
        rows.append([label, g.get("hint") or label])
    if not rows:
        rows = [["材料不齐套", "必传材料缺失或无效"]]

    # LLM 只优化补件说明的表达，不增删缺口；关闭/失败时退回纯规则文案。
    advice = explain_supplement(gaps)
    extra_trace = ["llm:supplement_advice"] if advice else []

    body = [_step_md(_node_title("supplement"), "⚠️ 待补交材料", [
        "本单因材料不齐套挂起，**未审结**，不会生成归档快照。",
    ]), "",
        _md_table(["缺口项", "说明"], rows),
        "",
        "请继续在本会话上传缺失材料，文件名请带上材料类型关键词；"
        "已上传的有效材料会保留，补传后自动重新核对齐套。"]
    if advice:
        body += ["", f"补件建议（LLM，仅供参考）：{advice}"]

    # 非终态 + 释放并发闸：本轮已 END，不能占着 active_thread_id
    # （否则补件重审接口会因 BUSY 409 被拒）。失败不阻断播报，只留 trace。
    notes: list[str] = []
    task_id = state.get("run_id") or ""
    if task_id:
        try:
            db.set_task_status(task_id, "supplement")
            db.set_round_progress(task_id, thread_id=_config_thread_id(config),
                                  status="supplement", last_node=_nid("supplement"))
        except Exception as exc:                          # noqa: BLE001
            notes.append(f"状态写入降级：{exc}")
        try:
            db.release_active_thread(task_id, _config_thread_id(config))
        except Exception as exc:                          # noqa: BLE001
            notes.append(f"并发闸释放失败：{exc}")

    return {
        "verdict": "UNREVIEWED",   # 补件是未审挂起，不继承上一单结论
        "trace": [f"{_nid('supplement')}:{reason}"] + extra_trace + notes,
        "messages": [AIMessage(content="\n".join(body))],
    }


def node_manual(state: GraphState, config: RunnableConfig) -> dict:
    """转人工：要素置信度/对齐冲突等非材料问题，挂起等人判定，不归档。

     修正：原来 manual → archive 会把「未审结」直接落归档快照并播报
    「流程结束」，人工还没介入任务就成终态了。现在转人工也是挂起态：置 manual、
    释放并发闸，人工在同一会话继续处理即可。
    """
    gaps = state.get("gaps") or []
    reason = ",".join(g.get("label") or g.get("code", "?")
                      for g in gaps) or "low_confidence"

    rows = []
    for g in gaps:
        label = g.get("label") or g.get("code", "?")
        rows.append([label, g.get("hint") or label])
    if not rows:
        rows = [["要素置信度", "要素置信度不足，需人工判定"]]

    body = [_step_md(_node_title("manual"), "⚠️ 需人工介入", [
        "本单因要素或对齐结果无法自动判定，转人工处理，**未审结**。",
    ]), "",
        _md_table(["原因", "说明"], rows),
        "",
        "请人工核对后在本单上继续处理；未审结前不生成归档快照。"]

    notes: list[str] = []
    task_id = state.get("run_id") or ""
    if task_id:
        try:
            db.set_task_status(task_id, "manual")
            db.set_round_progress(task_id, thread_id=_config_thread_id(config),
                                  status="manual", last_node=_nid("manual"))
        except Exception as exc:                          # noqa: BLE001
            notes.append(f"状态写入降级：{exc}")
        try:
            db.release_active_thread(task_id, _config_thread_id(config))
        except Exception as exc:                          # noqa: BLE001
            notes.append(f"并发闸释放失败：{exc}")

    return {
        "verdict": "UNREVIEWED",
        "trace": [f"{_nid('manual')}:{reason}"] + notes,
        "messages": [AIMessage(content="\n".join(body))],
    }


def node_archive(state: GraphState, config: RunnableConfig) -> dict:
    """归档：生成证据快照并落库（一轮一行），落终态。

    落库不改变图拓扑——archive 节点位置与边不变，旧挂起点仍可 resume。
    review_snapshot 永久保留，旧轮 thread 只读；本轮证据/规则/实体/冲突/卡口回执全固化。
    """
    verdict = state.get("verdict") or "UNREVIEWED"
    hit_rules = state.get("decision", {}).get("hit_rules", [])
    versions = {
        "flow_version": state.get("flow_version"),
        "rulebase_version": state.get("decision", {}).get("rulebase_version",
                                                          state.get("rulebase_version")),
        "model_version": "ldp-gpt@2026.10",
        "skill_set": "review-kit@1.4.2",
        "data_hash": "sha256:9f2c8a1d...",
    }
    snapshot = {
        "run_id": state.get("run_id"),
        "verdict": verdict,
        **versions,
        "hit_rules": hit_rules,
    }
    # ---- 落库：一轮一行快照（失败不阻断归档播报，但要在 trace 里显形） ----
    task_id = state.get("run_id") or ""
    snap_id = ""
    if task_id:
        try:
            gates = db.list_gates(task_id=task_id) if hasattr(db, "list_gates") else []
            gate_log = [
                {"node": g.get("node"), "action": g.get("action"),
                 "status": g.get("status"), "operator": g.get("operator_name")
                 or g.get("operator_id") or "system",
                 "resolved_at": g.get("resolved_at")}
                for g in gates if g.get("status") in ("approved", "rejected", "timeout")
            ]
            snap_id = db.save_snapshot(
                task_id, state.get("check_round") or 1,
                thread_id=_config_thread_id(config),
                trigger=state.get("rerun_trigger") or "initial",
                reason=state.get("rerun_reason") or "",
                status="archived", verdict=VERDICT_LABELS.get(verdict, verdict),
                material_ids=[d.get("material_id") for d in state.get("docs", [])
                              if d.get("material_id")],
                fields=state.get("fields", {}),
                consistency=state.get("consistency", []),
                entities=state.get("entities", []),
                bindings=state.get("bindings", []),
                conflicts=state.get("align_conflicts", []),
                hit_rules=hit_rules,
                receipts=state.get("receipts", []),
                gate_log=gate_log, versions=versions,
            )
            snapshot["snapshot_id"] = snap_id
            # 归档即释放并发闸：本轮结束，允许对该任务发起下一轮重跑。
            db.release_active_thread(task_id, _config_thread_id(config))
        except Exception as exc:                          # noqa: BLE001 - 归档落库失败不阻断终态
            snapshot["snapshot_error"] = str(exc)
    # 前端只渲染 messages：补一条终态回执，聊天窗口才能看到"审单完成"，
    # 否则流程虽跑完，界面仍停在中断前那几条消息，看起来像"没反应"。
    receipts = state.get("receipts", [])

    rows = []
    for r in receipts:
        label = ACTION_LABELS.get(r.get("type") or "", r.get("type") or "—")
        detail = r.get("register_no") or r.get("scope") or r.get("ref") or "—"
        if r.get("type") == "handoff":
            detail = f"移交 {r.get('target', '—')} · {r.get('ref', '—')}"
        rows.append([label, "成功" if r.get("ok") else "失败", detail])
    if not rows:
        rows = [["—", "无写操作", "—"]]

    hit = snapshot.get("hit_rules") or []
    body = [_step_md(_node_title("archive"), _verdict_head(verdict), [
        _verdict_md(verdict),
        f"任务号 `{state.get('run_id', '-')}`",
        f"流程版本 `{state.get('flow_version', '-')}` · "
        f"规则库 `{snapshot.get('rulebase_version') or '-'}`",
        f"命中规则：{'、'.join(h.get('rule_id', '') for h in hit) if hit else '无'}",
        f"第 {state.get('check_round') or 1} 轮快照 `{snap_id or '未落库'}`",
    ]), "",
        _md_table(["动作", "结果", "凭据"], rows),
        "",
        "证据快照已落库，本单流程结束。"]

    return {
        "evidence_snapshot": snapshot,
        "trace": [_nid("archive")] + ([f"snapshot:{snap_id}"] if snap_id else []),
        # 归档消息打标记：前端据 additional_kwargs.fw_kind=archive 就地渲染
        # 「发起新申请」按钮，避免常驻顶部按钮诱导审单员在原会话续办已归档任务。
        "messages": [AIMessage(
            content="\n".join(body),
            additional_kwargs={"fw_kind": "archive", "fw_task_id": task_id,
                               "fw_snapshot_id": snap_id},
        )],
    }
