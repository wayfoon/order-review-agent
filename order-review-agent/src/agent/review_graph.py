# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-16
# ============================================================

"""锋卫 AI 审单 · LangGraph 主干状态机（图骨架）
=====================================================

只保留图主干：状态 schema、常量、节点显示名、场景归一、演示材料桩
在 review_defs.py；主图节点实现在 review_nodes.py；
二级节点按主节点分文件放在 review_subnodes/（感知perceive 的登记/分类/解析/
校验/反馈/齐套确认/确认播报在 review_subnodes/perceive.py），目录约定见 review_subnodes/__init__.py。

本文件负责：路由函数（纯函数，不调用 LLM）、组装图、出图、跑场景、入口。
langgraph.json 注册的就是本模块的 graph。

主干流程：
    受理 intake → 感知 perceive（登记/分类/解析/校验/反馈/齐套确认/确认播报 七步子图）
    → 理解 understand → 决策 decide → 审批门 gate → 执行 execute → 归档 archive
分支出口：补件 supplement、转人工 manual
两道人工卡口：齐套确认（感知子图的二级节点，管「材料齐不齐套」）、
gate（主图一级节点，管「写操作放不放行」）

设计红线（与方案文档一致）
------------------------
1. 节点与边全部硬编码在 StateGraph 里，LLM 不掌握路由权；
2. 三态结论 PASS / FAIL / UNREVIEWED，UNREVIEWED 绝不等于通过；
3. 写操作前必过 interrupt 审批门；放款不在本图执行，只做移交（handoff）；
4. state 只放事实与指针，不放影像正文；
5. **子图内可以挂起，但挂起前写的消息父图看不到**：齐套确认因此把清单放进
   interrupt payload（人当场核对），确认后由 announce 落会话——两段合起来才不丢清单。
   同理，任务号 run_id 由父图「受理」产出，子图只读，挂起期父图才有任务号。
"""
from __future__ import annotations

import argparse
import base64
import os
import urllib.request
from typing import Literal

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from agent.review_defs import (
    DEMO_CASES,
    FIELD_MIN_CONFIDENCE,
    GraphState,
    KEY_FIELDS,
    NODE_LABELS,
    OUT_DIR,
    WRITE_ACTIONS,
    _demo_material_bundle,
    _nid,
    _normalize_scenario,
)
from agent.review_nodes import (
    node_archive,
    node_attach,
    node_decide,
    node_execute,
    node_fetch,
    node_gate,
    node_intake,
    node_manual,
    node_repair,
    node_supplement,
    node_understand,
)
from agent.review_subnodes.perceive import (
    NODE_LABELS as PERCEPTION_NODE_LABELS,
    PerceptionInput,
    build_perception_subgraph,
)


MAX_LOOP = 2        # 单个环最多重试几次


MAX_REPAIR = 2      # 全局回补轮次上限


def route_after_intake(state: GraphState) -> Literal["perceive", "attach"]:
    """受理后分流：问「刚才传了什么」→ 附件回显；否则进感知走审单。

    判定在 node_intake 里完成（那里能同时看到本轮 uploads 与用户原文），
    这里只读结论，保持路由函数是纯函数。
    """
    return "attach" if state.get("intent") == "attach" else "perceive"


def route_after_perceive(state: GraphState) -> Literal["understand", "archive", "supplement", "manual"]:
    """感知（含齐套确认）之后的路由。

    感知是**真子图**：登记/分类/解析/校验/反馈/齐套确认/确认播报七步都在里面，
    齐套确认的 interrupt 也在子图内——所以走到这里时，人已经点过了，
    子图也跑完了，清单与齐套结论已整段回写父图。

    三种出口：
      · 有材料缺口 → 补件挂起（非终态；客户在同一会话补传后继续，不落归档快照）
      · 齐套 + 人点了同意 → 进理解
      · 齐套 + 人点了忽略 → 未审归档

     修正：原来「无效/待确认 → manual → archive」，上传一份无法识别
    的 PDF 时客户看到齐套表没匹配上文件却直接被判流程结束，且任务已归档无法补件。
    材料侧问题（缺失/无效/待确认/分类未决）统一走补件；manual 只留给非材料类的
    人工判定（要素置信度不足、对齐冲突等）。
    """
    gaps = state.get("gaps") or []
    if gaps:
        material_gaps = [g for g in gaps
                         if g.get("type") == "MATERIAL" or g.get("code") == "CLASSIFY"]
        if material_gaps:
            return "supplement"                          # 补件：非终态，允许继续上传
        return "manual"                                  # 非材料类：交人工判定
    # 齐套：能走出子图说明挂起已恢复，按人点的结果放行或未审归档
    last = (state.get("confirmations") or [{}])[-1]
    return "understand" if last.get("approved", True) else "archive"


def route_after_understand(state: GraphState) -> Literal["fetch", "understand", "supplement", "manual", "archive"]:
    """理解之后的分流。

    ① **语义对齐人工复核未通过 → 直接归档**（不取证、不做风险审核）。
       理由：理解层的职责是「把各单据对齐到同一语义基准」。主体归属都没确认，
       后面拿不确定的主体去查中登、查征信、判风险，判出来的结论没有意义。
       「证据不足就不往下走」是理解层第四层的硬规则。
    ② 关键字段缺 → 环 B 定向重抽 → 补件
    ③ 置信度持续偏低 → 转人工，不猜
    ④ 正常 → 取证
    """
    # ① 语义对齐复核未通过（人工明确否决）→ 归档
    if state.get("align_reviewed") and not state.get("align_review_ok"):
        return "archive"
    fields = state["fields"]
    missing = [k for k in KEY_FIELDS if not fields.get(k, {}).get("value")]
    if missing:
        if state.get("loops", {}).get("understand", 0) < MAX_LOOP:
            return "understand"                   # 环 B：定向重抽
        return "supplement"                       # 抽不出来 → 补件
    if min(f["confidence"] for f in fields.values()) < FIELD_MIN_CONFIDENCE:
        return "manual"                           # 置信度持续偏低 → 转人工，不猜
    return "fetch"


def route_after_decide(state: GraphState) -> Literal["gate", "execute", "repair", "archive", "manual"]:
    d = state["decision"]
    if state["verdict"] == "PASS":
        has_write = any(a["type"] in WRITE_ACTIONS for a in state.get("pending_actions", []))
        return "gate" if has_write else "execute"
    if state["verdict"] == "FAIL":
        return "archive"                          # 不符合：归档，不放行
    # 未审：只有「缺料」才值得回补，其它原因（规则库超时等）直接落终态
    if d.get("reason") != "MISSING_EVIDENCE" or d.get("skipped_rules", 0) == 0:
        return "archive"
    if state.get("repair_round", 0) >= MAX_REPAIR:
        return "manual"                           # 补不动了，转人工
    return "repair"


def route_after_repair(state: GraphState) -> Literal["fetch", "understand", "perceive"]:
    return state.get("repair_target") or "manual"   # type: ignore[return-value]


def route_after_gate(state: GraphState) -> Literal["execute", "archive"]:
    last = state["approvals"][-1] if state.get("approvals") else {}
    return "execute" if last.get("approved") else "archive"


def build_graph(checkpointer=None):
    """主干 + 三个出口 + 三条回边。拓扑固定，路由由纯函数决定。

    注册名带中文前缀（如 `取证fetch`），只影响可视化显示；
    路由函数返回值与 path_map 的键仍是英文原名，跳转逻辑一字未改。

    **感知 perceive 是真子图**：登记/分类/解析/校验/反馈/齐套确认/确认播报七步作为
    它的二级节点，Studio 里能看到嵌套结构；**齐套确认的人工卡口也在子图里**
    （confirm 节点的 interrupt），挂起期清单靠卡片 payload 展示，确认后由 announce
    落会话。input_schema 只给子图 run_id + docs 两个入参——父图整段历史消息不能进
    子图的 messages 通道，否则 resume 后回写会把历史重复一遍。
    """
    g = StateGraph(GraphState)

    for name, fn in (("intake", node_intake),
                     ("understand", node_understand), ("fetch", node_fetch),
                     ("decide", node_decide), ("repair", node_repair),
                     ("gate", node_gate), ("execute", node_execute),
                     ("archive", node_archive), ("supplement", node_supplement),
                     ("manual", node_manual), ("attach", node_attach)):
        g.add_node(_nid(name), fn)

    # 感知：真子图（内含登记/分类/解析/校验/反馈/齐套确认/确认播报七个二级节点）
    # 齐套确认的 interrupt 在子图内：挂起期父图拿不到子图写入，所以清单要随
    # payload 出去、确认后再由 announce 落会话（见 perceive.py 文件头）。
    g.add_node(_nid("perceive"), build_perception_subgraph(),
               input_schema=PerceptionInput)

    g.add_edge(START, _nid("intake"))
    g.add_conditional_edges(_nid("intake"), route_after_intake,
                            {"perceive": _nid("perceive"),
                             "attach": _nid("attach")})
    g.add_edge(_nid("attach"), END)                     # 回显类问答，答完即止
    g.add_conditional_edges(_nid("perceive"), route_after_perceive,
                            {"understand": _nid("understand"),   # 齐套 + 同意 → 进理解
                             "archive": _nid("archive"),         # 齐套 + 忽略 → 未审归档
                             "supplement": _nid("supplement"),   # 缺件 → 补件
                             "manual": _nid("manual")})          # 无效/待确认 → 转人工
    g.add_conditional_edges(_nid("understand"), route_after_understand,
                            {"fetch": _nid("fetch"),
                             "understand": _nid("understand"),  # 环 B：定向重抽
                             "supplement": _nid("supplement"),
                             "manual": _nid("manual"),
                             "archive": _nid("archive")})   # 语义对齐复核否决 → 归档
    g.add_edge(_nid("fetch"), _nid("decide"))
    g.add_conditional_edges(_nid("decide"), route_after_decide,
                            {"gate": _nid("gate"),
                             "execute": _nid("execute"),
                             "repair": _nid("repair"),          # 环 C：缺料回补
                             "archive": _nid("archive"),
                             "manual": _nid("manual")})
    g.add_conditional_edges(_nid("repair"), route_after_repair,
                            {"fetch": _nid("fetch"),
                             "understand": _nid("understand"),
                             "perceive": _nid("perceive")})
    g.add_conditional_edges(_nid("gate"), route_after_gate,
                            {"execute": _nid("execute"),
                             "archive": _nid("archive")})
    g.add_edge(_nid("execute"), _nid("archive"))
    g.add_edge(_nid("supplement"), END)                 # 挂起等补件，由外部事件重新入图
    g.add_edge(_nid("manual"), END)                     # 挂起等人工，不落归档快照
    g.add_edge(_nid("archive"), END)

    return g.compile(checkpointer=checkpointer)


def _localize(mermaid_src: str) -> str:
    """mermaid 会把中文 id 转义成 \\53d6\\8bc1fetch 这种形式，标签默认与 id 同文。

    这里只把括号里的标签补成「中文 英文」带空格的样子，读起来更清楚；
    id 保持原样，不影响边的连接。子图节点（感知七步）用子图自己的标签表。
    """
    for base, label in {**NODE_LABELS, **PERCEPTION_NODE_LABELS}.items():
        nid = _nid(base) if base in NODE_LABELS else f"{PERCEPTION_NODE_LABELS[base]}{base}"
        mermaid_src = mermaid_src.replace(f"({nid})", f'("{label} {base}")')
    return mermaid_src


def _mmd_to_png(mermaid_src: str) -> bytes:
    """把 Mermaid 源码交给 mermaid.ink 渲染成 PNG（与 md 文档里的图完全一致）。"""
    encoded = base64.urlsafe_b64encode(mermaid_src.encode("utf-8")).decode("ascii")
    url = f"https://mermaid.ink/img/{encoded}?type=png&bgColor=FFFFFF"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read()


def render_graph(compiled, out_dir: str = OUT_DIR) -> str:
    """打印并导出流程图。PNG 依赖 mermaid.ink 联网，失败不影响其它输出。"""
    graph = compiled.get_graph()
    mermaid_src = _localize(graph.draw_mermaid())

    os.makedirs(out_dir, exist_ok=True)
    mmd_path = os.path.join(out_dir, "order_review_graph.mmd")
    with open(mmd_path, "w", encoding="utf-8") as f:
        f.write(mermaid_src)

    print("=" * 78)
    print("Mermaid 源码（复制到 Typora / Obsidian / mermaid.live 即可渲染）")
    print("=" * 78)
    print(mermaid_src)
    print(f"[已写入] {mmd_path}")

    png_path = os.path.join(out_dir, "order_review_graph.png")
    try:
        png = _mmd_to_png(mermaid_src)
        with open(png_path, "wb") as f:
            f.write(png)
        print(f"[已写入] {png_path}  ({len(png) / 1024:.1f} KB)")
    except Exception as e:                      # 无网络 / 被墙 / 未装依赖
        print(f"[跳过 PNG] 导出失败：{type(e).__name__}: {e}")
        print("           可改用 mmd 文件在本地渲染，或装 graphviz 后调用 draw_png()")

    try:
        print("\n" + "=" * 78)
        print("ASCII 拓扑")
        print("=" * 78)
        print(graph.draw_ascii())
    except Exception as e:
        print(f"[跳过 ASCII] {type(e).__name__}: {e}")

    return mermaid_src


def run_demo(kind: str = "normal", approve: bool = True) -> dict:
    """跑一个场景：跑到挂起点（或终点），审批后继续。"""
    kind = _normalize_scenario(kind)
    if kind not in DEMO_CASES:
        raise SystemExit(f"未知场景 {kind}，可选：{', '.join(DEMO_CASES)}")

    app = build_graph(checkpointer=InMemorySaver())
    # 演示身份：脚本直调不经 langgraph-api，config 里没有认证用户。
    # 注入一个明确的「演示操作人」，既让审批播报有名字，也让审计看得出
    # 这不是真人登录（auth_source=demo），而不是记成 unknown。
    cfg = {"configurable": {
        "thread_id": f"thread-{kind}",
        "langgraph_auth_user": {"identity": "u-demo", "name": "演示操作人",
                                "role": "approver", "auth_source": "demo"},
    }}

    print("\n" + "=" * 78)
    print(f"场景 {kind}：{DEMO_CASES[kind]}")
    print("=" * 78)

    docs = _demo_material_bundle(DEMO_CASES[kind])
    # run_id 必须显式传入：续办分支已禁止用 thread_id 兜底（防串单）。
    # 演示入口的建单入参就是场景名，与场景词入口（DEMO-xxx）保持同一套号。
    final = app.invoke({"org_id": "ORG-BYTTER-001", "docs": docs,
                        "scenario": DEMO_CASES[kind],
                        "run_id": f"DEMO-{DEMO_CASES[kind]}"}, cfg)

    # 一趟可能连过两个挂起点：齐套确认 → 写操作审批门。
    # 循环 resume 到没有 next 为止，否则只批第一个就停在第二个上。
    guard = 0
    while guard < 6:
        snapshot = app.get_state(cfg)
        if not snapshot.next:
            break
        guard += 1
        payload = snapshot.tasks[0].interrupts[0].value
        # payload 是 Agent Inbox schema：动作与参数都在 action_request 里，
        # 不是扁平的 action / verdict / rule_trace / ask。
        request = payload.get("action_request") or {}
        args = request.get("args") or {}
        print(f"[挂起] 等待节点：{snapshot.next}")
        print(f"[审批卡片] 动作：{request.get('action')}  写操作：{args.get('write_action', '-')}")
        print(f"[审批卡片] 结论：{args.get('verdict', '-')}")
        print(f"[审批卡片] 依据：{args.get('rule_trace') or '无命中规则'}")
        print(f"[审批卡片] 提示：{args.get('ask')}")
        print(f"[模拟操作] 人工{'同意' if approve else '拒绝'}")
        final = app.invoke(Command(resume={"approved": approve, "operator": "李四（风控）"}), cfg)

    print(f"\n[轨迹] {' → '.join(final.get('trace', []))}")
    print(f"[结论] {final.get('verdict', '-')}")
    if final.get("receipts"):
        for r in final["receipts"]:
            print(f"[回执] {r}")
    snap = final.get("evidence_snapshot") or {}
    if snap:
        print(f"[证据快照] 规则库 {snap['rulebase_version']} / 模型 {snap['model_version']}"
              f" / 流程 {snap['flow_version']}")
    return final


def main() -> None:
    parser = argparse.ArgumentParser(description="LangGraph 审单主干示例")
    parser.add_argument("--render", action="store_true", help="只出图")
    parser.add_argument("--demo", default="normal", choices=list(DEMO_CASES),
                        help="跑指定场景")
    parser.add_argument("--all", action="store_true", help="出图并跑完全部场景")
    parser.add_argument("--reject", action="store_true", help="审批环节模拟拒绝")
    args = parser.parse_args()

    if args.render or args.all:
        render_graph(build_graph())

    if args.all:
        for k in DEMO_CASES:
            run_demo(k, approve=not args.reject)
    elif not args.render:
        run_demo(args.demo, approve=not args.reject)


graph = build_graph()

if __name__ == "__main__":
    main()
