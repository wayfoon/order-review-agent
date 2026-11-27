# -*- coding: utf-8 -*-
"""验证 11.3 口径：合同、发票必传，其余可选；可选项出问题不阻塞齐套。

素材目录只给本地验收用，必须显式指定（代码里不写死任何默认路径）：
    $env:ORDER_REVIEW_SAMPLES = "D:\\path\\to\\samples"
运行时不读该目录——程序唯一附件来源是前端对话框上传。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, "src")
from agent import db                                   # noqa: E402
from agent.review_subnodes.perceive import build_perception_subgraph  # noqa: E402

ATT = os.getenv("ORDER_REVIEW_SAMPLES")
if not ATT:
    raise SystemExit("本地验收需显式设置 ORDER_REVIEW_SAMPLES=<素材目录>；运行时程序不读该目录")
ATT = Path(ATT)
SUB = build_perception_subgraph()

MUST = ["01_合同_应收账款转让合同.txt", "02_发票_增值税专用发票_20261102.txt"]
OPT = ["04_审批单_OA审批单.txt", "05_确权函_付款确认书.txt",
       "06_中登_中登网登记查询结果.txt", "07_征信_企业征信报告.txt"]


def upload(task_id, items):
    """items: [(源文件路径, 入库文件名), ...]"""
    docs = []
    for src, name in items:
        data = Path(src).read_bytes()
        sha, rel = db.save_bytes(data, name)
        row = db.insert_material(task_id=task_id, filename=name, sha256=sha,
                                 size_bytes=len(data), storage_path=rel)
        docs.append({"material_id": row["material_id"], "doc_id": row["material_id"],
                     "filename": name, "sha256": sha, "size": len(data),
                     "storage_path": rel, "source": "upload", "demo": "normal"})
    return docs


def run(title, task, files, **kw):
    db.ensure_task(task, **kw)
    out = SUB.invoke({"docs": upload(task, files), "task_id": task})
    comp = out.get("completeness") or {}
    rep = out.get("report")
    print(f"\n{'=' * 74}\n{title}")
    print(f"  齐套状态 {comp.get('status', '未进入校验')} · 清单版本 {comp.get('version', '-')}")
    if rep:
        print(f"  统计 {rep['summary']}")
        for ln in rep["lines"]:
            print(f"  {ln['label']:<12}{ln['status']:<6}{(ln['reason'] or '-')[:34]}")
    else:
        # 不齐套走补件分支，子图不产出 report，直接读 completeness
        for d in comp.get("detail", {}).values():
            print(f"  {d['label']:<12}{d['status']:<6}{(d.get('reason') or '-')[:34]:<36}"
                  f"[{d.get('required_kind', '-')}]")
        # 注：gaps 由主图 node_perceive 依据 completeness 生成，子图不产出
    return comp

db.init_db()

run("A. 只传合同 + 发票（核心诉求：应当齐套）", "TASK-OPT-A",
    [(ATT / n, n) for n in MUST])

run("B. 九份全传（应当齐套，可选项为「齐套」）", "TASK-OPT-B",
    [(ATT / n, n) for n in sorted(p.name for p in ATT.glob("*.txt")
                                  if not p.name.startswith("附件一_"))])

# C. 可选项传了但解析失败 → 该项判无效，但整体仍齐套、不进缺口
bad = Path(db.DATA_DIR) / "_tmp_oa.txt"
bad.parent.mkdir(parents=True, exist_ok=True)
bad.write_text("这是一份没有任何要素的审批单扫描件", encoding="utf-8")
run("C. 可选项 OA 解析失败（应当仍齐套，OA 判无效）", "TASK-OPT-C",
    [(ATT / MUST[0], MUST[0]), (ATT / MUST[1], MUST[1]),
     (bad, "04_审批单_OA审批单.txt")])

run("D. 只传合同、缺发票（应当不齐套，缺口只有发票）", "TASK-OPT-D",
    [(ATT / MUST[0], MUST[0])])

run("E. 订单融资（物流单应从「条件未触发」升为必传）", "TASK-OPT-E",
    [(ATT / MUST[0], MUST[0]), (ATT / MUST[1], MUST[1])], product="订单融资")

run("F. 应收融资 + 跨境标签（报关单应升为必传、缺件）", "TASK-OPT-F",
    [(ATT / MUST[0], MUST[0]), (ATT / MUST[1], MUST[1])], tags=["cross_border"])

bad.unlink(missing_ok=True)
print("\n完成。")
