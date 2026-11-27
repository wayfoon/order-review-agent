# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-18
# ============================================================

"""理解层语义对齐 · 真图 interrupt 验证

用最小 LangGraph 图跑「理解节点」，验证：
  ① 冲突时 interrupt 真的挂起，payload 带冲突清单
  ② resume（accept）后节点返回，继续往下走
  ③ 原始识别层 parsed_field 未被改写

跑法（项目根目录）：
    PYTHONPATH= .venv/Scripts/python.exe scripts/test_align_interrupt.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

_tmp = tempfile.mkdtemp(prefix="align_int_")
os.environ["ORDER_REVIEW_DATA_DIR"] = _tmp
os.environ["ORDER_REVIEW_DB"] = str(Path(_tmp) / "test.db")
os.environ["ALIGN_DISABLE_LLM"] = "1"

from langgraph.checkpoint.memory import InMemorySaver   # noqa: E402
from langgraph.graph import END, START, StateGraph        # noqa: E402
from langgraph.types import Command                      # noqa: E402

from agent import db                                     # noqa: E402
from agent.review_defs import GraphState                 # noqa: E402
from agent.review_nodes import node_understand           # noqa: E402


def seed(task_id: str) -> None:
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
    for fname, sha, mtype, fields in specs:
        mid = db.insert_material(task_id=task_id, filename=fname, sha256=sha,
                                 size_bytes=100, storage_path=f"demo://{mtype}",
                                 material_type=mtype)["material_id"]
        db.save_fields(mid, {k: {"value": v, "confidence": 0.99, "evidence": {}}
                             for k, v in fields.items()})
        db.set_material_status(mid, "已解析")


def build_mini_graph():
    """最小图：START → 理解节点 → END。验证 interrupt 挂起与 resume。"""
    g = StateGraph(GraphState)
    g.add_node("understand", node_understand)
    g.add_edge(START, "understand")
    g.add_edge("understand", END)
    return g.compile(checkpointer=InMemorySaver())


def main() -> None:
    task_id = "INT-TEST-001"
    seed(task_id)
    graph = build_mini_graph()
    cfg = {"configurable": {"thread_id": "th-int-001"}}

    mats = db.list_materials(task_id)
    init_state = {
        "run_id": task_id, "scenario": "upload", "materials": mats,
        "docs": [{"doc_id": m["material_id"], "material_id": m["material_id"],
                  "filename": m["filename"]} for m in mats],
        "fields": {}, "loops": {},
    }

    print("=== ① 首次执行：应挂起 ===")
    out = graph.invoke(init_state, config=cfg)
    interrupts = out.get("__interrupt__") or []
    if not interrupts:
        print("  未挂起（冲突数为 0）")
        print(f"  align_stats: {out.get('align_stats')}")
        return
    payload = interrupts[0].value
    args = (payload.get("action_request") or {}).get("args") or {}
    print(f"  挂起 action: {(payload.get('action_request') or {}).get('action')}")
    print(f"  摘要: {args.get('summary')}")
    print(f"  冲突清单 {len(args.get('conflicts') or [])} 项：")
    for c in (args.get("conflicts") or []):
        print(f"    [{c['type']}] {c['subject']}")
        print(f"      {c['detail']}")
    print(f"  实体对照 {len(args.get('entities') or [])} 行：")
    for e in (args.get("entities") or []):
        print(f"    {e['name']:24s} 角色 {e['roles']:20s} 置信 {e['confidence']}")

    print("\n=== ② 卡口已登记（超时 worker 可推进）===")
    for g in db.list_gates(task_id=task_id):
        print(f"  {g['gate_id']} 节点 {g['node']} 动作 {g['action']} 状态 {g['status']}")

    print("\n=== ③ resume（人工点同意）→ 节点应返回 ===")
    out2 = graph.invoke(Command(resume=[{"type": "accept", "operator": "张审单"}]),
                         config=cfg)
    print(f"  align_review_ok: {out2.get('align_review_ok')}")
    print(f"  align_reviewed:  {out2.get('align_reviewed')}")
    print(f"  trace: {out2.get('trace')}")
    msgs = out2.get("messages") or []
    if msgs:
        print("  最后一条消息：")
        for line in str(msgs[-1].content).splitlines()[:8]:
            print(f"    {line}")

    print("\n=== ④ 冲突已由人工裁决关闭 ===")
    for c in db.list_conflicts(task_id):
        print(f"  [{c['status']}] {c['conflict_type']}  {c['subject']}")
        print(f"      裁决：{c.get('resolution') or '—'}  裁决人：{c.get('resolved_by') or '—'}")

    print("\n=== ⑤ 原始识别层未被改写（关键红线）===")
    for r in db.list_task_elements(task_id):
        if r["field_code"] in ("counterparty", "seller", "buyer"):
            print(f"  parsed_field 原值：{r['field_code']:12s} = {r['field_value']}")


if __name__ == "__main__":
    main()
