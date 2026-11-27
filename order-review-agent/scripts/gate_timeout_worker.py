# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-12
# ============================================================

"""
锋卫 AI 审单 · 卡口超时兜底 worker
====================================

**为什么必须是独立进程**：LangGraph 没有「超时自动 resume」的原语，图挂在
interrupt 上只能被动等 command。所以超时推进只能由外部进程做——这也是把卡口
状态外置到 `pending_gate` 表的原因：worker 扫表就知道哪些单子到期了，不用遍历
thread 猜图里停在哪个节点。

它干三件事，每轮一次：
  1. 扫 `pending_gate` 里 `status=pending` 且 `deadline_at <= now` 的卡口；
  2. **先抢**（pending → processing 乐观锁），抢不到就跳过——人工可能刚批完，
     或另一个 worker 先抢到，双推进会让一次审批走两遍；
  3. 推进该会话（resume 未放行）并把卡口了结成 `timeout`；
     推进失败则放回 `pending`，下一轮重试，不吞异常。

用法：
    python scripts/gate_timeout_worker.py --once              # 扫一轮就退出（可接 cron/计划任务）
    python scripts/gate_timeout_worker.py --interval 60       # 常驻，每 60 秒扫一轮
    python scripts/gate_timeout_worker.py --once --dry-run    # 只看会推进哪些，不动

环境变量：
    ORDER_REVIEW_DATA_DIR / ORDER_REVIEW_DB   数据目录（与后端一致）
    LANGGRAPH_API_URL                         默认 http://127.0.0.1:2024
    AGENT_WORKER_TOKEN                        严格模式下 worker 自己的 token
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent import db                                            # noqa: E402
from agent import config                                       # noqa: E402

API_URL = os.getenv("LANGGRAPH_API_URL", "http://127.0.0.1:2024")
ASSISTANT_ID = os.getenv("ORDER_REVIEW_ASSISTANT", "order_review")
WORKER_TOKEN = (os.getenv("AGENT_WORKER_TOKEN")
                # 没配专用 token 就退回引导令牌：strict 模式下没身份连 resume 都进不去。
                # 走 config 解析，和后端同一套优先级（环境变量 > config/agent.toml > .env），
                # 否则改了配置文件、后端认新令牌而 worker 还拿着旧的，resume 直接 401。
                or config.BOOTSTRAP_TOKEN).strip()


def _client():
    from langgraph_sdk import get_sync_client
    headers = {"Authorization": f"Bearer {WORKER_TOKEN}"} if WORKER_TOKEN else {}
    return get_sync_client(url=API_URL, headers=headers or None)


def sweep(client, *, dry_run: bool = False) -> list[dict]:
    """扫一轮到期卡口，返回本轮处理过的卡口列表。"""
    now = datetime.now().isoformat(timespec="seconds")
    gates = db.list_gates(status=db.GATE_ST_PENDING, due_before=now)
    done: list[dict] = []
    for g in gates:
        label = f"{g['gate_id']} {g['action']} thread={g['thread_id'][:8]}"
        if dry_run:
            print(f"[dry-run] 将推进 {label}（到期 {g['deadline_at']}）")
            done.append(g)
            continue

        # 抢锁：抢不到说明有人在动它（人工刚批 / 另一个 worker）
        if not db.claim_gate(g["gate_id"]):
            print(f"[skip] {label} 已被处理或正被处理")
            continue

        try:
            client.runs.wait(
                g["thread_id"], ASSISTANT_ID,
                command={"resume": {
                    "approved": False,
                    "reason": "timeout",
                    "operator": "系统超时",
                    "note": f"卡口超过 {g['sla_hours']} 小时未处理",
                }},
            )
        except Exception as exc:                        # noqa: BLE001
            # 推进失败要放回 pending，否则这单永远卡着没人知道
            db.release_gate(g["gate_id"], note=f"推进失败：{type(exc).__name__}: {exc}"[:180])
            print(f"[fail] {label} 推进失败：{type(exc).__name__}: {exc}")
            continue

        db.resolve_gate(
            g["gate_id"], db.GATE_ST_TIMEOUT,
            operator_id="system", operator_name="超时自动了结",
            note=f"超过 SLA {g['sla_hours']} 小时未处理，按未审归档",
            from_status=(db.GATE_ST_PROCESSING,),
        )
        print(f"[done] {label} 已按超时了结（未审归档）")
        done.append(g)
    return done


def main() -> None:
    ap = argparse.ArgumentParser(description="卡口超时兜底 worker")
    ap.add_argument("--once", action="store_true", help="只扫一轮")
    ap.add_argument("--interval", type=int, default=60, help="常驻时的扫描间隔（秒）")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不推进")
    args = ap.parse_args()

    db.init_db()
    client = None if args.dry_run else _client()

    while True:
        try:
            done = sweep(client, dry_run=args.dry_run)
            if not done:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] 无到期卡口")
        except Exception as exc:                        # noqa: BLE001 - 常驻进程不能因一轮失败退出
            print(f"[error] 本轮扫描失败：{type(exc).__name__}: {exc}")
        if args.once:
            break
        time.sleep(max(5, args.interval))


if __name__ == "__main__":
    main()
