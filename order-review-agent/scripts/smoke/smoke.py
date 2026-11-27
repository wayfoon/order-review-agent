"""感知层冒烟：真实附件 → 登记→分类→解析→校验→反馈，含落库与留痕校验。"""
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
TASK = "TASK-SMOKE-1"


def upload_all(task_id, names):
    docs = []
    for fn in names:
        p = os.path.join(ATT, fn)
        data = open(p, "rb").read()
        sha, rel = db.save_bytes(data, fn)
        row = db.insert_material(task_id=task_id, filename=fn, sha256=sha,
                                 size_bytes=len(data), storage_path=rel)
        docs.append({"material_id": row["material_id"], "doc_id": row["material_id"],
                     "filename": fn, "sha256": sha, "size": len(data),
                     "storage_path": rel, "source": "upload", "demo": "normal"})
    return docs


db.init_db()
db.ensure_task(TASK, tags=[])
# 排除用户先前放的占位文件（44 字节、无合同要素），它会被「以最新为准」判成无效，
# 那是数据问题不是代码问题，单独留作负例。
all_txt = sorted(f for f in os.listdir(ATT)
                 if f.endswith(".txt") and not f.startswith("附件一_"))
docs = upload_all(TASK, all_txt)

out = build_perception_subgraph().invoke({"docs": docs, "task_id": TASK})
rep = out["report"]

print("=" * 78)
print(f"材料 {len(docs)} 份 · 齐套状态 {rep['status']} · 清单版本 {rep['checklist_version']}")
print(f"统计 {rep['summary']}")
print("-" * 78)
print(f"{'清单项':<14}{'状态':<8}{'原因':<40}{'依据材料'}")
for ln in rep["lines"]:
    print(f"{ln['label']:<14}{ln['status']:<8}{(ln['reason'] or '-')[:38]:<40}"
          f"{(ln['material_id'] or '-')[:14]}")

print("-" * 78)
print("材料状态与留痕：")
for m in out["materials"]:
    logs = db.list_status_log(m["material_id"])
    chain = " → ".join(f"{l['to_status']}" for l in logs)
    print(f"  {m['filename'][:34]:<36}{m['material_type']:<14}"
          f"conf={m['confidence']:<5}{m['status']:<6}{chain}")

print("-" * 78)
print("结构化要素（抽样：发票取最新那份）：")
inv = [m for m in out["materials"] if m["material_type"] == "invoice"]
lead = sorted(inv, key=lambda x: (x["uploaded_at"], x["seq"]), reverse=True)[0]
print(f"  以最新为准 → {lead['filename']}")
for f in db.list_fields(lead["material_id"]):
    print(f"    {f['field_name']:<14}{f['field_value']:<24}"
          f"{f['channel']}/{f['engine_version']}")

print("-" * 78)
print("校验结果落库（最新一轮）：")
for r in db.list_check_results(TASK):
    print(f"  round{r['round_no']} {r['item']:<14}{r['conclusion']:<8}"
          f"{(r['trigger_reason'] or '')[:30]}")

print("-" * 78)
print("增量幂等（同一批再跑一次，应全部复用解析结果）：")
out2 = build_perception_subgraph().invoke({"docs": docs, "task_id": TASK})
print(f"  跳过重解析 {len(out2.get('parse_skipped') or [])} 份 · "
      f"齐套状态 {out2['report']['status']} · 轮次 {out2.get('check_round')}")
print("=" * 78)
