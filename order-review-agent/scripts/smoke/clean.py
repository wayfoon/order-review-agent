"""清空临时库并重建（smoke / negative 跑之前先执行）。

    ORDER_REVIEW_DATA_DIR=<临时目录> python scripts/smoke/clean.py
"""
import shutil
import sys

sys.path.insert(0, "src")

from agent import db  # noqa: E402

base = db.DATA_DIR
for p in base.glob("*.db*"):
    p.unlink()
if (base / "uploads").exists():
    shutil.rmtree(base / "uploads")
db.init_db()
print("cleaned+init", base)
