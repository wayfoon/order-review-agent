# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-19
# ============================================================

"""验证方案 B（thread 复用 + task_id 显式化）与受理节点 7 项改进。

用隔离库跑，不动生产数据。断言：
  B  归档 thread 无显式任务号续办             → 拒绝
  D  归档 thread 直接上传补件                 → 拒绝（引导走 /supplement）
  E  归档 thread 显式新任务号                 → 放行、全量 reset、真实材料不打演示标记
  F  新 thread 零附件无任务号                 → 拒绝
  ①  新任务不残留上一单理解层数据
  ②  真实上传 demo=real（桩仍只认 demo:// 路径）
  ③  任务状态写入失败写进 trace/degrade_reason
  ④  db.assemble_round_docs 回灌历史、过滤已失效
  ⑤  README 演示任务号口径（静态检查由人工确认，脚本只验运行行为）
  ⑥  /perception/upload 无 task_id → 400；带 task_id → 200
  ⑦  附件问答识别「这些单据齐了吗」并回答齐套结论
"""
import asyncio

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from langchain_core.messages import HumanMessage

from src.agent import api, db, review_defs as rd
from src.agent import review_graph as rg
from src.agent import review_nodes as rn

db.init_db()
app = rg.build_graph(checkpointer=InMemorySaver())

LEARN_KEYS = ("consistency", "entities", "bindings", "align_conflicts",
              "align_pending", "align_relations", "align_stats")
results: list[tuple[str, bool]] = []


def check(label: str, ok: bool, extra: str = "") -> None:
    results.append((label, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {label}  {extra}")


def archived_thread(name: str, run_id: str) -> tuple[dict, dict]:
    cfg = {"configurable": {
        "thread_id": name,
        "langgraph_auth_user": {"identity": "u", "name": "演示", "role": "approver"},
    }}
    docs = rg._demo_material_bundle(rg.DEMO_CASES["normal"])
    app.invoke({"org_id": "ORG", "docs": docs, "scenario": "normal",
                "run_id": run_id}, cfg)
    guard = 0
    while app.get_state(cfg).next and guard < 6:
        guard += 1
        app.invoke(Command(resume={"approved": True, "operator": "测试"}), cfg)
    return cfg, app.get_state(cfg).values


def expect_error(label: str, fn, keyword: str) -> None:
    try:
        fn()
    except Exception as exc:
        msg = str(exc)
        ok = keyword in msg
        print(f"{label}_BLOCKED={ok} msg={msg.splitlines()[-1][:90]}")
        results.append((f"{label}阻断", ok))
        return
    print(f"{label}_WRONG_ALLOWED")
    results.append((f"{label}阻断", False))


# ---------------- 方案 B 四入口 ----------------
cfg_b, _ = archived_thread("th-resume", "DEMO-normal-B-1911")
expect_error(
    "B",
    lambda: app.invoke({"messages": [HumanMessage(content="继续")]}, cfg_b),
    "已审结归档",
)

cfg_d, _ = archived_thread("th-upload", "DEMO-normal-D-1911")
up = [{"task_id": "DEMO-normal-D-1911", "material_id": "M-X", "filename": "x.pdf",
       "storage_path": "demo://x", "sha256": "h"}]
expect_error(
    "D",
    lambda: app.invoke({"messages": [HumanMessage(content="补件")], "uploads": up}, cfg_d),
    "不接受在原会话补件",
)

cfg_e, old_state = archived_thread("th-new", "DEMO-normal-E-1911")
up2 = [{"task_id": "TASK-NEW-003", "material_id": "M-Y", "filename": "y.pdf",
        "storage_path": "demo://y", "sha256": "h2"}]
out = app.invoke({"messages": [HumanMessage(content="新申请")],
                  "requested_task_id": "TASK-NEW-003", "uploads": up2}, cfg_e)
check("E新任务", out.get("run_id") == "TASK-NEW-003" and len(out.get("docs") or []) == 1,
      f"run_id={out.get('run_id')} docs={len(out.get('docs') or [])}")

cfg_f = {"configurable": {"thread_id": "th-empty"}}
expect_error(
    "F",
    lambda: app.invoke({"messages": [HumanMessage(content="开始新任务")]}, cfg_f),
    "无法判定任务号",
)

# ---------------- ① 新任务 reset 理解层 ----------------
old_hit = [k for k in LEARN_KEYS if old_state.get(k)]
new_hit = [k for k in LEARN_KEYS if out.get(k)]
check("①理解层不串单", bool(old_hit) and not new_hit,
      f"旧单残留字段={old_hit}；新单残留字段={new_hit}")

# ---------------- ② 真实上传不打演示标记 ----------------
demo_values = sorted({d.get("demo") for d in (out.get("docs") or [])})
check("②真实材料demo", demo_values == ["real"], f"demo={demo_values}")

# ---------------- ③ 状态写入失败留痕 ----------------
# 节点内部是 `from agent import db`，脚本用 `src.agent` 导入会得到另一个模块对象，
# 必须 patch 节点实际持有的那个引用。
orig_set_status = rn.db.set_task_status


def _boom(*_args, **_kwargs):
    raise RuntimeError("模拟任务库故障")


rn.db.set_task_status = _boom
try:
    degraded = rn.node_intake(
        {"messages": [], "docs": [{"doc_id": "D"}], "run_id": "TASK-STATUS-TEST"},
        {"configurable": {"thread_id": "th-status"}},
    )
finally:
    rn.db.set_task_status = orig_set_status
trace_hit = any("状态写入降级" in t for t in (degraded.get("trace") or []))
reason_hit = "状态写入降级" in (degraded.get("degrade_reason") or "")
check("③状态写入留痕", trace_hit and reason_hit,
      f"trace={trace_hit} degrade_reason={reason_hit}")

# ---------------- ④ 材料装配下沉 ----------------
tid = "TASK-ASSEMBLE-1911"
db.ensure_task(tid)
old = db.insert_material(task_id=tid, filename="old.pdf", sha256="sha-old-1911",
                         size_bytes=1, storage_path="data/old.pdf", material_type="contract")
db.set_material_status(old["material_id"], db.ST_SUPERSEDED, task_id=tid)
db.insert_material(task_id=tid, filename="new.pdf", sha256="sha-new-1911",
                   size_bytes=2, storage_path="data/new.pdf", material_type="invoice")
now = {"material_id": "M-NOW", "task_id": tid, "filename": "now.pdf",
       "sha256": "sha-now-1911", "size": 3, "storage_path": "data/now.pdf"}
docs, uploaded = db.assemble_round_docs(tid, [now])
ids = [d.get("material_id") for d in docs]
check("④装配与失效过滤",
      uploaded == 1 and len(ids) == 2 and ids[0] == "M-NOW"
      and old["material_id"] not in ids,
      f"本轮={uploaded} docs={ids}")

# ---------------- ⑥ 上传接口任务号必填 ----------------
async def _upload_codes() -> tuple[int, int]:
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad = await client.post("/perception/upload",
                                files=[("files", ("a.txt", b"hello", "text/plain"))])
        good = await client.post(
            "/perception/upload", data={"task_id": "TASK-UPLOAD-1911"},
            files=[("files", ("b.txt", b"hello", "text/plain"))])
    return bad.status_code, good.status_code


codes = asyncio.run(_upload_codes())
check("⑥上传必填任务号", codes == (400, 200), f"无号={codes[0]} 有号={codes[1]}")

# ---------------- ⑧ 归档任务材料只读（前端隐藏面板的后端兜底） ----------------
guard_task = "TASK-ARCHIVE-GUARD-1911"
db.ensure_task(guard_task)
gm = db.insert_material(task_id=guard_task, filename="g.txt", sha256="sha-guard-1911",
                        size_bytes=1, storage_path="data/g.txt", material_type="contract")
db.set_task_status(guard_task, "archived", force=True)


async def _guard_codes() -> tuple[int, int]:
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        patch = await client.patch(f"/perception/materials/{gm['material_id']}",
                                   json={"material_type": "invoice"})
        reparse = await client.post(f"/perception/materials/{gm['material_id']}/reparse",
                                    json={})
    return patch.status_code, reparse.status_code


gcodes = asyncio.run(_guard_codes())
check("⑧归档材料只读", gcodes == (409, 409), f"改类型={gcodes[0]} 重解析={gcodes[1]}")

# ---------------- ⑦ 附件问答识别与回答 ----------------
intent_cases = {
    "什么材料": True,
    "刚才上传的材料有哪些": True,
    "这些单据齐了吗": True,
    "查看合同附件": True,
    "材料传了几份": True,
    "上传材料": False,
    "提交审单": False,
    "新建任务": False,
    "normal": False,
    "合同金额是多少": False,
}
intent_bad = [k for k, want in intent_cases.items() if rd._is_show_attachments(k) != want]
check("⑦意图识别", not intent_bad, f"误判={intent_bad}")
attach = rn.node_attach({"messages": [], "run_id": "DEMO-normal-E-1911",
                         "completeness": {"status": "齐套"}})
attach_text = "".join(getattr(m, "content", "") for m in (attach.get("messages") or []))
check("⑦齐套回答", "齐套结论" in attach_text, "含齐套结论" if "齐套结论" in attach_text else attach_text[:80])

bad = [k for k, ok in results if not ok]
print(f"TOTAL={len(results)} PASS={len(results) - len(bad)} FAIL={len(bad)}")
if bad:
    raise SystemExit(f"FAILED: {bad}")
