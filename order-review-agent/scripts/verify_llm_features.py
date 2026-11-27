# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-20
# ============================================================

"""回归：LLM 总开关、独立日志、感知分类兜底。

全程用桩模型，不发真实请求、不消耗 token。运行：
  PYTHONPATH=. ORDER_REVIEW_DATA_DIR=data/_verify_llm_features .venv/Scripts/python.exe scripts/verify_llm_features.py
"""
import hashlib
import json
import os
import pathlib
import sys
import types
import uuid

os.environ["ORDER_REVIEW_DATA_DIR"] = "data/_verify_llm_features"
os.environ["LLM_LOG_FILE"] = "logs/verify_llm_features.log"
os.environ["AGENT_LLM_ENABLED"] = "1"

from agent import db, llm_client                       # noqa: E402
from agent.parser import read_text_preview             # noqa: E402
from agent.review_subnodes.perceive import node_classify  # noqa: E402


class _Resp:
    def __init__(self, content):
        self.content = content
        self.additional_kwargs = {}
        self.usage_metadata = {"total_tokens": 11}


class _FakeChat:
    reply = '{"material_type":"invoice","confidence":0.91,"reason":"正文有发票号码"}'
    calls: list = []

    def __init__(self, **_kwargs):
        pass

    def invoke(self, messages):
        self.calls.append(messages)
        return _Resp(self.reply)


_fake = types.ModuleType("langchain_openai")
_fake.ChatOpenAI = _FakeChat
sys.modules["langchain_openai"] = _fake

LOG = pathlib.Path(os.environ["LLM_LOG_FILE"])
PASS = []


def check(name, ok, detail=""):
    PASS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")


def last_log() -> dict:
    return json.loads(LOG.read_text(encoding="utf-8").splitlines()[-1])


def material(task_id: str, filename: str, storage: str, sha: str) -> dict:
    db.ensure_task(task_id)
    row = db.insert_material(
        task_id=task_id, filename=filename, sha256=sha,
        size_bytes=32, storage_path=storage, source="upload")
    return {
        "material_id": row["material_id"], "filename": filename,
        "storage_path": storage, "material_type": None, "demo": "",
        "status": db.ST_UPLOADED, "sha256": sha,
    }


db.init_db()
LOG.write_text("", encoding="utf-8")       # 清空上次留痕，不删文件

# ① 总开关关闭：一个请求都不发，但仍留痕
os.environ["AGENT_LLM_ENABLED"] = "0"
check("①总开关关闭", llm_client.llm_enabled() is False
      and llm_client.chat_json("SYS", "USR") is None
      and not _FakeChat.calls)
rec = last_log()
check("①关闭时仍记提示词", rec["skipped"] is True
      and rec["messages"][0]["content"] == "SYS"
      and "AGENT_LLM_ENABLED" in rec["error"])

# ② 打开后提示词 / 原文返回 / token 用量全量入日志
os.environ["AGENT_LLM_ENABLED"] = "1"
data = llm_client.chat_json("SYS2", "USR2")
rec = last_log()
check("②日志记全提示词与返回", data["material_type"] == "invoice"
      and rec["response"] == _FakeChat.reply
      and rec["parsed"] == data
      and rec["usage"]["total_tokens"] == 11
      and rec["messages"][1]["content"] == "USR2")

# ③ 分类接口只接受清单内编码
res = llm_client.classify_material_type(
    "发票号码：123", "unknown.txt", {"invoice": "发票", "contract": "合同"})
check("③分类结果合法", res["material_type"] == "invoice" and res["confidence"] == 0.91)
_FakeChat.reply = '{"material_type":"hacker","confidence":0.9,"reason":"越界"}'
check("③越界编码丢弃", llm_client.classify_material_type(
    "正文", "x.txt", {"invoice": "发票"}) is None)

# ④ 正文摘录：真读原件，演示材料不读
text = "发票号码：123456\n金额（元）：100.00\n购买方名称：某公司\n"
sha, rel = db.save_bytes(text.encode("utf-8"), "plain.txt")
preview, why = read_text_preview(rel)
check("④正文摘录真读文件", "发票号码" in preview and not why)
demo_text, demo_why = read_text_preview("demo://MAT-1")
check("④演示材料不读正文", demo_text == "" and "演示" in demo_why)

# ⑤ 感知层兜底：文件名识别不出 → 模型按正文定类型
tag = uuid.uuid4().hex[:8]
_FakeChat.reply = ('{"material_type":"invoice","confidence":0.88,'
                   '"reason":"正文含发票号码"}')
before = len(_FakeChat.calls)
state = {"materials": [material(f"TASK-LLM-{tag}", "scan.txt", rel, sha)],
         "classify_rounds": {}}
out = node_classify(state)
m = out["materials"][0]
check("⑤LLM兜底定类型", m["material_type"] == "invoice"
      and m["status"] == db.ST_CLASSIFIED
      and len(_FakeChat.calls) == before + 1
      and any("分类LLM兜底" in t for t in out["trace"]))

# ⑥ 关闭开关后兜底不发请求，类型保持「待确认」
os.environ["AGENT_LLM_ENABLED"] = "0"
before = len(_FakeChat.calls)
state2 = {"materials": [material(f"TASK-LLM-OFF-{tag}", "scan2.txt", rel, sha)],
          "classify_rounds": {}}
out2 = node_classify(state2)
m2 = out2["materials"][0]
logs = db.list_status_log(m2["material_id"])
check("⑥关开关保持待确认", m2["material_type"] == "待确认"
      and len(_FakeChat.calls) == before
      and any("AGENT_LLM_ENABLED=0" in str(x.get("reason")) for x in logs),
      f"日志={len(logs)}条")

# ⑦ 对话图关开关时给兜底答复，不空转
from agent.graph import chat as graph_chat                 # noqa: E402
msg = graph_chat({"messages": []})["messages"][0]
check("⑦对话图兜底答复", "未发起" in str(getattr(msg, "content", "")))

os.environ["AGENT_LLM_ENABLED"] = "1"
print(f"RESULT {sum(PASS)}/{len(PASS)}")
raise SystemExit(0 if all(PASS) else 1)
