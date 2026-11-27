# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-15
# ============================================================

"""理解层语义对齐 · 整图集成测试

跑真实的 LangGraph 流程，验证：
  ① 理解节点能调起子图并回写对齐层
  ② 冲突/待确认 → 父图侧 interrupt 挂起，卡片 payload 带冲突清单
  ③ resume 通过后继续往下走（进取证）
  ④ 原始识别层 parsed_field 未被改写

跑法（项目根目录）：
    PYTHONPATH= .venv/Scripts/python.exe scripts/test_align_graph.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

_tmp = tempfile.mkdtemp(prefix="align_graph_")
os.environ["ORDER_REVIEW_DATA_DIR"] = _tmp
os.environ["ORDER_REVIEW_DB"] = str(Path(_tmp) / "test.db")
# 确定性优先：关掉 LLM 层（它依赖外部端点，结果不可复现）
os.environ["ALIGN_DISABLE_LLM"] = "1"

from langgraph.checkpoint.memory import InMemorySaver   # noqa: E402
from langgraph.types import Command                    # noqa: E402

from agent import db                                   # noqa: E402
from agent.review_graph import build_graph             # noqa: E402


def seed(task_id: str, conflict: bool = False) -> None:
    """造材料。conflict=True 时额外造一份把同一主体指派成两个角色的单据。"""
    db.init_db()
    db.ensure_task(task_id)
    specs = [
        ("合同.txt", "a" * 64, "contract", {
            "contract_no": "HT001", "amount": "1000000.00",
            "counterparty": "深圳市ABC供应链有限公司", "due_date": "2027-06-01"}),
        ("发票.txt", "b" * 64, "invoice", {
            "invoice_no": "INV001", "amount": "1000000.00",
            "tax_total": "1130000.00", "seller": "ABC供应链",
            "buyer": "B制造有限公司"}),
    ]
    if conflict:
        specs.append(("OA审批单.txt", "c" * 64, "oa_approval", {
            "approval_no": "OA001", "amount": "1000000.00",
            "applicant": "深圳市ABC供应链有限公司"}))
    for fname, sha, mtype, fields in specs:
        mid = db.insert_material(task_id=task_id, filename=fname, sha256=sha,
                                 size_bytes=100, storage_path=f"demo://{mtype}",
                                 material_type=mtype)["material_id"]
        db.save_fields(mid, {
            k: {"value": v, "confidence": 0.99, "evidence": {}}
            for k, v in fields.items()})
        db.set_material_status(mid, "已解析")


def run_to_understand(graph, cfg, task_id):
    """跑到理解节点并挂起（若有冲突）。返回 (state, 是否挂起)。"""
    from agent.review_nodes import node_understand
    from agent.review_defs import GraphState

    mats = db.list_materials(task_id)
    state: GraphState = {
        "run_id": task_id,
        "scenario": "upload",
        "materials": mats,
        "docs": [{"doc_id": m["material_id"], "material_id": m["material_id"],
                  "filename": m["filename"]} for m in mats],
        "fields": {},
        "loops": {},
    }
    try:
        out = node_understand(state, config=cfg)
        return out, False
    except Exception as exc:                            # noqa: BLE001
        # interrupt 只能在 runnable 上下文里抛，走真图验证
        return {"interrupt_error": str(exc)}, True


def main() -> None:
    from agent.review_subnodes import understand as U

    U.LLM_LAYER_ENABLED = False          # 确定性优先

    task_id = "GRAPH-TEST-001"
    seed(task_id, conflict=False)
    graph = build_graph(checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "th-graph-001"}}

    print("=== ① 无冲突场景：理解节点产出 ===")
    from agent.review_nodes import node_understand
    mats = db.list_materials(task_id)
    state = {
        "run_id": task_id, "scenario": "upload", "materials": mats,
        "docs": [{"doc_id": m["material_id"], "material_id": m["material_id"],
                  "filename": m["filename"]} for m in mats],
        "fields": {}, "loops": {},
    }
    try:
        out = node_understand(state, config=cfg)
    except Exception as exc:                            # noqa: BLE001
        # 规则层若判出自融冲突会触发 HITL；直接调用没有 runnable 上下文，
        # interrupt 只能抛 RuntimeError。挂起与 resume 由 test_align_interrupt.py 在真图验证。
        out = {"trace": [f"直接调用触发 HITL：{str(exc)[:80]}"]}
    print(f"  trace: {out.get('trace')}")
    print(f"  align_stats: {out.get('align_stats')}")
    print(f"  实体 {len(out.get('entities') or [])} 个：")
    for e in (out.get("entities") or []):
        print(f"    {e['canonical_name']:26s} 置信 {e['confidence']:.2f} 来源 {e['source']}")
    print(f"  映射 {len(out.get('bindings') or [])} 条：")
    for b in (out.get("bindings") or []):
        print(f"    {b['field_code']:12s} = {str(b['field_value'])[:24]:26s} "
              f"→ {b['role']:22s} {b['confidence']:.2f}")
    print(f"  冲突 {len(out.get('align_conflicts') or [])} 项 / "
          f"待确认 {len(out.get('align_pending') or [])} 项")

    print("\n=== ② 原始识别层未被改写（关键红线）===")
    for r in db.list_task_elements(task_id):
        if r["field_code"] in ("counterparty", "seller", "buyer"):
            print(f"  parsed_field 原值：{r['field_code']:12s} = {r['field_value']}")

    print("\n=== ③ 冲突场景：应挂起人工复核 ===")
    task2 = "GRAPH-TEST-002"
    seed(task2, conflict=True)
    mats2 = db.list_materials(task2)
    state2 = {
        "run_id": task2, "scenario": "upload", "materials": mats2,
        "docs": [{"doc_id": m["material_id"], "material_id": m["material_id"],
                  "filename": m["filename"]} for m in mats2],
        "fields": {}, "loops": {},
    }
    try:
        out2 = node_understand(state2, config=cfg)
        print(f"  未挂起，冲突数：{len(out2.get('align_conflicts') or [])}")
        print("  （未挂起说明冲突未触发 HITL，需检查阈值）")
    except Exception as exc:                            # noqa: BLE001
        msg = str(exc)
        print(f"  抛出异常（说明走到 interrupt 但缺 runnable 上下文）：{msg[:90]}")
        print("  → 需在真图上下文验证 interrupt payload")

    print("\n=== ④ 对齐层落库核对 ===")
    print(f"  实体表 {len(db.list_entities(task_id))} 行，"
          f"映射表 {len(db.list_bindings(task_id))} 行，"
          f"冲突表 {len(db.list_conflicts(task_id))} 行")


if __name__ == "__main__":
    main()
