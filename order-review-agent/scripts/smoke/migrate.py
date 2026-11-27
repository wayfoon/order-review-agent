"""真实库迁移：先 sqlite 一致性备份，再执行 init_db（建新表 + 迁移 + 灌模板）。"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, "src")
from agent import db  # noqa: E402

bak = Path("bak") / "order_review.db.V1.0-20261125.bak"
bak.parent.mkdir(exist_ok=True)
if db.DB_PATH.exists():
    if bak.exists():
        bak.unlink()
    src = sqlite3.connect(str(db.DB_PATH))
    dst = sqlite3.connect(str(bak))
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    print(f"备份完成 → {bak} ({bak.stat().st_size} bytes)")

# 迁移前先看旧库有什么
with sqlite3.connect(str(db.DB_PATH)) as conn:
    conn.row_factory = sqlite3.Row
    tables = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print("旧表：", tables)
    if "upload_material" in tables:
        n = conn.execute("SELECT COUNT(*) AS n FROM upload_material").fetchone()["n"]
        print("旧材料行数：", n)
    if "review_task" in tables:
        for r in conn.execute("SELECT task_id, product, checklist_version FROM review_task"):
            print("  旧任务：", dict(r))

db.init_db()
print("\n迁移完成。")

with sqlite3.connect(str(db.DB_PATH)) as conn:
    conn.row_factory = sqlite3.Row
    tables = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print("新表：", tables)
    print("模板版本：", [dict(r) for r in conn.execute(
        "SELECT version, status FROM checklist_version ORDER BY version")])
    print("清单项数：", conn.execute(
        "SELECT COUNT(*) AS n FROM checklist_item").fetchone()["n"])
    print("review_task 列：", [r["name"] for r in conn.execute(
        "PRAGMA table_info(review_task)")])
    print("check_result 列：", [r["name"] for r in conn.execute(
        "PRAGMA table_info(check_result)")])
