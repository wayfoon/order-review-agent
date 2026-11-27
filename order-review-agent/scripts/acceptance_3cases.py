# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-13
# ============================================================

# -*- coding: utf-8 -*-
"""三项验收用例（用户口径）：

1. 清单模板要求「合同 + 发票」必传，其余不是必传；
2. 新审批任务新建 taskId，上传文件关联该 taskId；
3. 新任务先传合同 → 清单显示合同在、发票缺；再补发票 → 清单显示已齐套。

链路：REST /perception/upload 上传（内容脚本内生成，不读样例目录）→ 前端等价的
uploads 回传主图 → 感知子图校验。服务需先起在 2025 端口，且进程与脚本指向同一
ORDER_REVIEW_DATA_DIR。

用法：
    $env:ORDER_REVIEW_DATA_DIR = ".../data/_acceptance"
    .venv\\Scripts\\python.exe -m langgraph_cli dev --port 2025 --no-browser
    .venv\\Scripts\\python.exe scripts/acceptance_3cases.py
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import httpx
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from agent import db                                   # noqa: E402
from agent.review_graph import build_graph             # noqa: E402

BASE = "http://127.0.0.1:2025"
SCENE = {"product": "应收账款融资", "structure": "应收账款转让", "stage": "融资放款前"}

# 内容直接写在脚本里，覆盖解析桩的正则；不读取任何样例目录。
CONTRACT = """应收账款转让合同
合同编号：HT-ACCEPT-20261125
应收账款金额（元）：1000000.00
签订日期：2026-11-20
付款到期日：2027-02-20
债务人名称：深圳验收测试科技有限公司
"""
INVOICE = """增值税专用发票
发票号码：24442000000123456789
开票日期：2026-11-25
金额（元）：1000000.00
价税合计（小写）：1060000.00
销售方名称：深圳拜特科技股份有限公司
购买方名称：深圳验收测试科技有限公司
"""
FILE_CONTRACT = ("合同_应收账款转让合同.txt", CONTRACT.encode("utf-8"))
FILE_INVOICE = ("发票_增值税专用发票.txt", INVOICE.encode("utf-8"))

results: list[tuple[bool, str, str]] = []


def check(case: str, ok: bool, msg: str) -> None:
    results.append((ok, case, msg))
    print(f"{'PASS' if ok else 'FAIL'}  {case}  {msg}")


def upload(c: httpx.Client, task: str, file: tuple[str, bytes]) -> dict:
    r = c.post("/perception/upload",
               data={"task_id": task, "uploader": "acceptance", **SCENE},
               files=[("files", (file[0], file[1], "text/plain"))])
    r.raise_for_status()
    return r.json()


def review(app, cfg, items: list[dict], thread: str, text: str) -> dict:
    """跑一轮审单。

    感知是**子图**（登记/分类/解析/校验/反馈/齐套确认/确认播报七步），
    齐套确认的人工卡口也在子图里。子图内挂起时父图拿不到子图写入，
    所以清单走两段可见：挂起期在确认卡片 payload，确认后由「确认播报」落会话。
    """
    return app.invoke(
        {"messages": [HumanMessage(text)], "uploads": items},
        config=cfg,
    )


def resume(app, cfg) -> dict:
    """放行当前人工卡口，继续往下跑。"""
    return app.invoke(Command(resume=[{"type": "accept"}]), config=cfg)


def interrupt_payload(out: dict) -> dict:
    """取挂起时 interrupt 的 action_request.args。"""
    ints = out.get("__interrupt__") or []
    if not ints:
        return {}
    value = getattr(ints[0], "value", None) or {}
    if isinstance(value, list):
        value = value[0] if value else {}
    return (value.get("action_request") or {}).get("args") or {}


def line_of(out: dict, item: str) -> dict:
    for ln in out.get("perception", {}).get("report", {}).get("lines", []):
        if ln["item"] == item:
            return ln
    return {}


def line_of_payload(args: dict, item: str) -> dict:
    for ln in args.get("checklist") or []:
        if ln.get("item") == item:
            return ln
    return {}


def main() -> int:
    task = f"TASK-ACCEPT-{uuid.uuid4().hex[:8]}"
    thread = f"TH-ACCEPT-{uuid.uuid4().hex[:8]}"
    db.init_db()
    # 带 checkpointer 才能在同一个 thread 里 resume 人工卡口
    app = build_graph(InMemorySaver())
    cfg = {"configurable": {"thread_id": thread}}
    print(f"测试任务 task_id = {task}\n")

    with httpx.Client(base_url=BASE, timeout=30) as c:
        # ---- 用例 1：清单配置 ----
        raw = c.get("/perception/checklist", params=SCENE).json()
        by = {i["item"]: i for i in raw["items"]}
        must = [k for k, v in by.items() if v.get("required_kind") == "must"]
        check("用例1 清单配置",
              sorted(must) == ["contract", "invoice"],
              f"版本={raw['version']} 固定必传={must} 共{len(by)}项")

        # ---- 用例 2：新建 taskId，上传关联 ----
        u1 = upload(c, task, FILE_CONTRACT)
        mats = c.get(f"/perception/tasks/{task}/materials").json()
        row = db.get_material(u1["items"][0]["material_id"])
        check("用例2 上传关联 taskId",
              u1["task_id"] == task and mats["count"] == 1
              and row and row["task_id"] == task,
              f"上传返回task={u1['task_id']} 材料数={mats['count']} 库内task={row and row['task_id']}")

        # 接口：未审单时也要能查出清单，逐项标「未校验」
        pre = c.get(f"/perception/tasks/{task}/check-results").json()
        check("接口 未审单可查", pre["ok"] and pre["status"] == "未校验"
              and pre["round_no"] == 0 and pre["count"] == 8
              and all(i["conclusion"] == "未校验" for i in pre["items"]),
              f"状态={pre['status']} 轮次={pre['round_no']} 项数={pre['count']}")

        # ---- 用例 3-1：只传合同，应显示合同在、发票缺 ----
        out1 = review(app, cfg, u1["items"], thread, "请审单")
        ct, iv = line_of(out1, "contract"), line_of(out1, "invoice")
        check("用例3-1 清单逐项回显",
              ct.get("status") == "齐套" and iv.get("status") == "缺失"
              and out1["perception"]["status"] == "不齐套",
              f"合同={ct.get('status')} 发票={iv.get('status')} 整体={out1['perception']['status']}"
              f" 缺口={[g['hint'] for g in out1.get('gaps', [])]}")

        # 审单结论是否也落在同一个 taskId 下（用例2 的延伸）
        results_before = db.list_check_results(task)
        check("用例2 审单结论关联 taskId", bool(results_before),
              f"task={task} 的 check_result 行数={len(results_before)}；"
              f"主图实际用的任务号={out1.get('run_id')}")

        # 接口：缺件状态下查到的应该是最新一轮（第1轮）结论，带中文标签和依据
        mid = c.get(f"/perception/tasks/{task}/check-results").json()
        mk = {i["item"]: i for i in mid["items"]}
        check("接口 缺件轮次回显",
              mid["round_no"] == 1 and mid["status"] == "不齐套"
              and mk["contract"]["conclusion"] == "齐套" and mk["contract"]["filename"]
              and mk["invoice"]["conclusion"] == "缺失"
              and mk["invoice"]["suggest"] == "请客户补传",
              f"轮次={mid['round_no']} 状态={mid['status']} 合同依据={mk['contract']['filename']}"
              f" 发票={mk['invoice']['conclusion']}/{mk['invoice']['suggest']}")

        # ---- 用例 3-2：补发票，应齐套 ----
        u2 = upload(c, task, FILE_INVOICE)
        # 齐套后子图挂起在「确认」人工卡口，此刻父图 state 还没拿到感知结论，
        # 齐套清单在 interrupt payload 里（前端确认卡片渲染的就是它）。
        out2 = review(app, cfg, u2["items"], thread, "已补发票，请复审")
        p2 = interrupt_payload(out2)
        ct2, iv2 = line_of_payload(p2, "contract"), line_of_payload(p2, "invoice")
        check("用例3-2a 确认卡内清单已齐套",
              ct2.get("status") == "齐套" and iv2.get("status") == "齐套"
              and p2.get("completeness") == "齐套",
              f"合同={ct2.get('status')} 发票={iv2.get('status')} 整体={p2.get('completeness')}"
              f" 确认卡清单项={len(p2.get('checklist') or [])}")

        # 清单两段可见：挂起期随卡片下发，确认后由「确认播报」落回会话。
        # 判据不是「父图没有清单」（同 thread 上一轮的清单还在历史消息里），
        # 而是「父图的齐套结论还没回写」——说明本轮清单只能来自卡片 payload。
        held = (out2.get("perception") or {}).get("status")
        check("用例3-2c 挂起期清单随确认卡片下发",
              len(p2.get("checklist") or []) == 8 and held != "齐套",
              f"卡片清单 {len(p2.get('checklist') or [])} 项；"
              f"父图 perception={held}（子图未回写，本轮结论还没落地）")

        # 放行确认 → 子图跑完整段回写，感知结论与清单一起落到父图
        out2b = resume(app, cfg)
        after = out2b.get("messages") or []
        check("用例3-2d 确认后清单落回会话",
              any("齐套清单" in str(m.content) and "确认人" in str(m.content)
                  for m in after),
              f"确认后父图消息 {len(after)} 条，"
              f"末条={str(after[-1].content).splitlines()[0] if after else '-'}")
        check("用例3-2b 放行后父图拿到齐套结论",
              out2b.get("perception", {}).get("status") == "齐套"
              and not out2b.get("gaps"),
              f"整体={out2b.get('perception', {}).get('status')}"
              f" 缺口={[g['hint'] for g in out2b.get('gaps', [])]}"
              f" 下一步={out2b.get('__interrupt__') and '审批门挂起' or '已结束'}")

        # 接口：补件后应返回最新一轮（第2轮），不是第1轮的旧结论
        fin = c.get(f"/perception/tasks/{task}/check-results").json()
        fk = {i["item"]: i for i in fin["items"]}
        check("接口 只返回最新一轮",
              fin["round_no"] == 2 and fin["status"] == "齐套"
              and fk["invoice"]["conclusion"] == "齐套"
              and fk["invoice"]["filename"] == FILE_INVOICE[0],
              f"轮次={fin['round_no']} 状态={fin['status']} 发票依据={fk['invoice']['filename']}"
              f" 汇总={fin['summary']}")

        # 按轮留档语义（2026-11-26 六项确认第 5 条）：每轮完整留一份，
        # 唯一键 (task_id, round_no, item)，历史轮不删；接口默认只返回最新一轮。
        # 材料沿革在留痕表，按 material_id 归档且冗余 task_id 便于按本次任务审计。
        all_rounds = db.list_check_results(task, latest_only=False)
        rounds_set = {r["round_no"] for r in all_rounds}
        per_round = {n: sum(1 for r in all_rounds if r["round_no"] == n)
                     for n in rounds_set}
        logs = [db.list_status_log(i["material_id"]) for i in u1["items"] + u2["items"]]
        fl = logs[0] if logs and logs[0] else []
        has_task = bool(fl) and "task_id" in fl[0]
        all_tagged = all(lg and all(x.get("task_id") == task for x in lg) for lg in logs)
        check("结论按轮留档 + 留痕带 task_id",
              rounds_set == {1, 2}
              and all(n == fin["count"] for n in per_round.values())
              and any(fl) and has_task and all_tagged,
              f"各轮行数={per_round} "
              f"留痕条数={sum(len(lg) for lg in logs)} 留痕含task_id={has_task} 全部归属本任务={all_tagged}")

        print("\n完整清单（补齐后，来自 /check-results）：")
        for it in fin["items"]:
            print(f"  {it['label']:<12}{it['conclusion']:<6}{it['reason']}")

    failed = [c for ok, c, _ in results if not ok]
    print(f"\n结论：{len(results) - len(failed)}/{len(results)} 通过"
          + (f"；未通过：{', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
