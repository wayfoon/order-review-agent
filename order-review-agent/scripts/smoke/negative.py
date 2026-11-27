"""负例：缺件 / 跨境条件项 / 解析失败 / 无法分类，验证分支与结论。"""
import os
import sys

sys.path.insert(0, "src")
from agent import db                      # noqa: E402
from agent.review_subnodes.perceive import build_perception_subgraph   # noqa: E402

# 素材目录只给本地验收脚本用，必须由调用方显式指定，代码里不写死任何默认路径。
# 运行时链路（src/）不读该目录；程序唯一附件来源是前端对话框上传 → POST /perception/upload。
ATT = os.getenv("ORDER_REVIEW_SAMPLES")
if not ATT:
    raise SystemExit("本地验收需显式设置 ORDER_REVIEW_SAMPLES=<素材目录>；运行时程序不读该目录")
SUB = build_perception_subgraph()


def upload(task_id, names, tags=None, product="应收账款融资"):
    db.ensure_task(task_id, product=product, tags=tags or [])
    docs = []
    for fn in names:
        data = open(os.path.join(ATT, fn), "rb").read()
        sha, rel = db.save_bytes(data, fn)
        row = db.insert_material(task_id=task_id, filename=fn, sha256=sha,
                                 size_bytes=len(data), storage_path=rel)
        docs.append({"material_id": row["material_id"], "doc_id": row["material_id"],
                     "filename": fn, "sha256": sha, "size": len(data),
                     "storage_path": rel, "source": "upload", "demo": "normal"})
    return docs


def show(title, out, expect):
    comp = out.get("completeness") or {}
    rep = out.get("report") or {}
    detail = comp.get("detail") or {}
    print(f"\n【{title}】期望：{expect}")
    print(f"  齐套状态：{comp.get('status') or '未进入校验（分类阶段转人工）'}")
    print(f"  出口：{'report 反馈' if rep else 'END（supplement / manual）'}")
    for k, v in detail.items():
        if v["status"] != "齐套":
            print(f"    {v['label']:<12}{v['status']:<6}{v['reason']}")
    if not detail:
        print(f"    材料状态：{[m['status'] for m in out.get('materials') or []]}")
    bad = [m for m in (out.get("materials") or []) if m["status"] != db.ST_PARSED]
    if bad:
        print(f"    未解析材料：{[(m['filename'], m['status']) for m in bad]}")


# A. 缺件：不传征信
A = ["01_合同_应收账款转让合同.txt", "02_发票_增值税专用发票_20261102.txt",
     "04_审批单_OA审批单.txt", "05_确权函_付款确认书.txt",
     "06_中登_中登网登记查询结果.txt"]
out = SUB.invoke({"docs": upload("TASK-N-MISS", A), "task_id": "TASK-N-MISS"})
show("缺件", out, "企业征信报告缺失 → 补件")

# B. 跨境：条件项变必传，但没传报关单
B = A + ["07_征信_企业征信报告.txt"]
out = SUB.invoke({"docs": upload("TASK-N-CROSS", B, tags=["cross_border"]),
                  "task_id": "TASK-N-CROSS"})
show("跨境条件项", out, "报关单由不适用转为缺失 → 补件")

# C. 解析失败：占位合同（无任何要素）
out = SUB.invoke({"docs": upload("TASK-N-BAD", ["附件一_合同.txt"]),
                  "task_id": "TASK-N-BAD"})
show("解析失败", out, "合同无效 + 其余缺失")

# D. 无法分类：文件名无关键字
os.makedirs(db.UPLOAD_DIR, exist_ok=True)
sha, rel = db.save_bytes("这是一份看不出类型的扫描件".encode("utf-8"), "扫描件001.txt")
db.ensure_task("TASK-N-UNK", tags=[])
row = db.insert_material(task_id="TASK-N-UNK", filename="扫描件001.txt",
                         sha256=sha, size_bytes=30, storage_path=rel)
out = SUB.invoke({"docs": [{"material_id": row["material_id"],
                            "doc_id": row["material_id"],
                            "filename": "扫描件001.txt", "sha256": sha,
                            "size": 30, "storage_path": rel,
                            "source": "upload", "demo": "normal"}],
                  "task_id": "TASK-N-UNK"})
show("无法分类", out, "待确认 → 转人工（不进校验）")
print("\ntrace:", out.get("trace"))
