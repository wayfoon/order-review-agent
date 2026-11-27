# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-13
# ============================================================

"""LangGraph Server 入口。

langgraph.json 里配的是：
    "graphs": {"agent": "agent.graph:graph"}
变量名必须叫 graph，改了要同步改 json。

先跑通最小对话图，再接审单图——两件事分开做，出问题好定位。
"""

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from .llm_client import chat_messages
from .state import ChatState


def chat(state: ChatState) -> dict:
    """最小节点：把消息原样交给模型（走统一开关与独立日志）。

    注意这里只返回增量 {"messages": [...]}，不回整份 state，
    否则 add_messages 会重复合并，历史翻倍。
    """
    resp = chat_messages(state["messages"], kind="graph.chat")
    if resp is None:
        resp = AIMessage(
            content="LLM 调用未发起（AGENT_LLM_ENABLED=0 或调用失败），本次未消耗 token。")
    return {"messages": [resp]}


builder = StateGraph(ChatState)
builder.add_node("chat", chat)
builder.add_edge(START, "chat")
builder.add_edge("chat", END)

# 不要自己传 checkpointer：
# langgraph dev 会在运行时注入托管的 checkpointer，自己再传一个不兼容的 saver，
# interrupt 的 resume 会找不到断点，表现为「点了同意没反应」。
graph = builder.compile()


# ============================================================================
# 接审单图时改这三处（改完必须重启 langgraph dev）
# ============================================================================
#
# 1) 图定义换成审单图
#       from .state import ReviewState
#       from .review_graph import build_review_graph
#       graph = build_review_graph()
#
# 2) 若要连 Studio / 前端调试，节点里补一条解释消息（结论仍走 state）：
#       from langchain_core.messages import AIMessage
#       return {
#           "ocr": ocr,
#           "messages": [AIMessage(content=f"已识别 {n} 页，类型 {doc_type}")],
#       }
#
# 3) 审批门用 interrupt，前端会自动渲染审批面板：
#       from langgraph.types import interrupt
#       answer = interrupt({
#           "action": state["pending_action"],
#           "verdict": state["verdict"],
#           "hit_rules": state["decision"]["hit_rules"],
#           "evidence": state["evidence"],
#       })
