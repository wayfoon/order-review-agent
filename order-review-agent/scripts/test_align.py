# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-14
# ============================================================

"""理解层语义对齐 · 端到端自测

造一份「同一企业不同写法 + 角色冲突」的多单据任务，跑完四层，
打印每层产出与裁决结果。用完即弃，不进正式代码路径。

跑法（项目根目录）：
    PYTHONPATH= .venv/Scripts/python.exe scripts/test_align.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# 用临时库，不碰真库
_tmp = tempfile.mkdtemp(prefix="align_test_")
os.environ["ORDER_REVIEW_DATA_DIR"] = _tmp
os.environ["ORDER_REVIEW_DB"] = str(Path(_tmp) / "test.db")

from agent import align, db            # noqa: E402


def seed() -> str:
    """造一份任务：合同 + 发票 + 物流单，同一企业三种写法。"""
    db.init_db()
    task_id = "TEST-ALIGN-001"
    db.ensure_task(task_id, tags=["cross_border", "goods_flow"])

    # 合同：债务人 =「深圳市ABC供应链有限公司」；卖方未抽（parser 没这个字段）
    m1 = db.insert_material(task_id=task_id, filename="合同.txt",
                            sha256="a" * 64, size_bytes=100,
                            storage_path="demo://contract-1",
                            material_type="contract")["material_id"]
    db.save_fields(m1, {
        "contract_no": {"value": "HT20261101", "confidence": 0.99, "evidence": {}},
        "amount": {"value": "12000000.00", "confidence": 0.99, "evidence": {}},
        "counterparty": {"value": "深圳市ABC供应链有限公司", "confidence": 0.99,
                         "evidence": {}},
        "due_date": {"value": "2027-05-01", "confidence": 0.99, "evidence": {}},
    })
    db.set_material_status(m1, "已解析")

    # 发票：销售方 =「ABC供应链」（同一企业不同写法）；购买方 = 另一家
    m2 = db.insert_material(task_id=task_id, filename="发票.txt",
                            sha256="b" * 64, size_bytes=100,
                            storage_path="demo://invoice-1",
                            material_type="invoice")["material_id"]
    db.save_fields(m2, {
        "invoice_no": {"value": "INV001", "confidence": 0.99, "evidence": {}},
        "amount": {"value": "3000000.00", "confidence": 0.99, "evidence": {}},
        "tax_total": {"value": "3390000.00", "confidence": 0.99, "evidence": {}},
        "seller": {"value": "ABC供应链", "confidence": 0.99, "evidence": {}},
        "buyer": {"value": "B制造有限公司", "confidence": 0.99, "evidence": {}},
        "issue_date": {"value": "2026-11-20", "confidence": 0.99, "evidence": {}},
    })
    db.set_material_status(m2, "已解析")

    # 物流单：收货方 = 合同债务人（字面略有差异）
    m3 = db.insert_material(task_id=task_id, filename="物流单.txt",
                            sha256="c" * 64, size_bytes=100,
                            storage_path="demo://logistics-1",
                            material_type="logistics")["material_id"]
    db.save_fields(m3, {
        "waybill_no": {"value": "WB888", "confidence": 0.99, "evidence": {}},
        "receiver": {"value": "深圳市ABC供应链", "confidence": 0.99, "evidence": {}},
    })
    db.set_material_status(m3, "已解析")

    # 第四份：同一主体被指派两个互斥角色 → 应触发 role_conflict
    m4 = db.insert_material(task_id=task_id, filename="OA审批单.txt",
                            sha256="d" * 64, size_bytes=100,
                            storage_path="demo://oa-1",
                            material_type="oa_approval")["material_id"]
    db.save_fields(m4, {
        "approval_no": {"value": "OA2026", "confidence": 0.99, "evidence": {}},
        "applicant": {"value": "深圳市ABC供应链有限公司", "confidence": 0.99,
                      "evidence": {}},
        "amount": {"value": "12000000.00", "confidence": 0.99, "evidence": {}},
    })
    db.set_material_status(m4, "已解析")
    return task_id


def main() -> None:
    task_id = seed()
    inp = align.load_align_input(task_id)
    print(f"=== 任务 {task_id} ===")
    print(f"上下文：{json.dumps(inp.context, ensure_ascii=False)}")
    print(f"要素数：{len(inp.elements)}，其中参与对齐的：{len(inp.alignable())}")
    for e in inp.elements:
        print(f"  {e['element_id']:34s} {e['field_code']:12s} = {e['field_value']}")

    print("\n=== 第一层：规则对齐 ===")
    c1 = align.run_rule_layer(inp)
    for c in c1:
        print(f"  {c.source:20s} {c.role:24s} {c.confidence:.2f} {c.detail}")

    print("\n=== 第二层：语义匹配（本地降级，无 embedding 端点）===")
    c2 = align.run_semantic_layer(inp, existing=c1)
    for c in c2:
        print(f"  {c.source:20s} {c.role:24s} {c.confidence:.2f} {c.detail}")
    if not c2:
        print("  （无候选：本地相似度未达阈值或被角色互斥规则过滤）")

    print("\n=== 第三层：LLM 关系推理 ===")
    c3 = align.run_llm_layer(inp)
    for c in c3:
        print(f"  {c.source:20s} {c.role:24s} {c.confidence:.2f} {c.detail}")
    if not c3:
        print("  （无候选：LLM 不可用或返回不合法，按「这层没证据」处理）")

    print("\n=== 第四层：裁决 ===")
    result = align.adjudicate(c1 + c2 + c3, inp)
    print(f"统计：{json.dumps(result.stats, ensure_ascii=False)}")
    for b in result.bindings:
        print(f"  绑定 {b['subject_key']:20s} → {b['role']:24s} "
              f"{b['confidence']:.2f}  来源={'+'.join(b['sources'])}")
    for c in result.conflicts:
        print(f"  冲突 [{c['conflict_type']}] {c['subject']}")
        print(f"        {c['detail']}")
    for p in result.pending:
        print(f"  待确认 {p['subject_key']} → {p['role']}  {p['reason']}")

    print(f"\n裁决结论：{'可继续向下走' if result.ok else '需人工介入'}")

    print("\n=== 落库（归一化/对齐层）===")
    info = align.persist_alignment(task_id, result)
    print(f"实体数：{info['entities']}")
    print("实体表：")
    for e in db.list_entities(task_id):
        print(f"  {e['entity_id']}  {e['canonical_name']:24s} "
              f"置信 {e['confidence']:.2f} 来源 {e['source']}")
    print("映射表：")
    for b in db.list_bindings(task_id):
        print(f"  {b['field_code']:12s} = {str(b['field_value'])[:22]:24s} "
              f"→ {b['role']:22s} {b['confidence']:.2f} {b['source']}")
    print("冲突表：")
    for c in db.list_conflicts(task_id):
        print(f"  [{c['status']}] {c['conflict_type']}  {c['subject']}")

    print("\n=== 原始识别层未被改写（关键红线）===")
    for mid, fname, fval in [
        ("?", "counterparty", "深圳市ABC供应链有限公司"),
        ("?", "seller", "ABC供应链"),
    ]:
        pass
    rows = db.list_task_elements(task_id)
    for r in rows:
        if r["field_code"] in ("counterparty", "seller", "applicant"):
            print(f"  parsed_field 原值：{r['field_code']:12s} = {r['field_value']}")


if __name__ == "__main__":
    main()
