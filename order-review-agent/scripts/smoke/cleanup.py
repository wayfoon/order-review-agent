"""清掉验收产生的任务行（不动 uploads 里的内容寻址文件，可能被他处共用）。"""
import sys

sys.path.insert(0, "src")
from agent import db  # noqa: E402

TASKS = ("TASK-API-1", "TASK-API-2", "TASK-API-3", "TASK-LOG-1")
with db.tx() as conn:
    for t in TASKS:
        mids = [r["material_id"] for r in conn.execute(
            "SELECT material_id FROM upload_material WHERE task_id=?", (t,))]
        for m in mids:
            conn.execute("DELETE FROM parsed_field WHERE material_id=?", (m,))
            conn.execute("DELETE FROM material_status_log WHERE material_id=?", (m,))
        conn.execute("DELETE FROM upload_material WHERE task_id=?", (t,))
        conn.execute("DELETE FROM check_result WHERE task_id=?", (t,))
        conn.execute("DELETE FROM review_task WHERE task_id=?", (t,))
        print(f"{t}: 清 {len(mids)} 份材料")

with db.tx() as conn:
    n = conn.execute("SELECT COUNT(*) AS n FROM upload_material").fetchone()["n"]
    print("剩余材料行：", n)
