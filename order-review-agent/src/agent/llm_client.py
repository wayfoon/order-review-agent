# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-07
# ============================================================

"""锋卫 AI 审单 · LLM 客户端（结构化输出）
=====================================================

给理解层的第三层用：**要结构化 JSON，不要自由文本**。

为什么单独一个文件：
  · 端点、模型、超时、重试都集中在这里，换模型只改 .env；
  · 结构化输出失败时返回 None 而不是抛异常 —— 语义层缺证据就缺证据，
    不该让整条审单流程挂掉。

**LLM 在本项目里的边界**（很重要）：
  · 理解层用 LLM 做**关系推理**（谁是谁、说的是不是同一件事）；
  · LLM **不修改**感知层已读出的字段值 —— 原始抽取值永远不动；
  · LLM **不判断业务对错**（金额超没超、日期过没过、风险高低）——
    那是规则引擎（Drools）的事。
  这条边界一旦破了，整套「规则兜底 + 模型处理模糊文本」的设计就失效了。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage


def _load_env_file() -> None:
    """加载项目根的 .env。

    `langgraph dev` 会自己加载 .env，但**直接跑 python / 脚本时不会**——
    端点没配就静默走到「没有模型」，调用失败还看不出原因。
    这里自己兜一层：已存在的环境变量不覆盖（外部注入优先）。
    """
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if not env_path.exists():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            os.environ.setdefault(key, val)
    except Exception:                                  # noqa: BLE001
        pass


_load_env_file()

# ==========================================================================
# 调用总开关 + 独立日志
# ==========================================================================
# AGENT_LLM_ENABLED=0 时**一个外部请求都不发**：理解层按「这层没证据」降级，
# 感知分类保留「待确认」。开发环境想省 token 就关掉，默认开启。
_DISABLE_WORDS = {"0", "false", "no", "off", "disable", "disabled"}
_ROOT = Path(__file__).resolve().parents[2]


def llm_enabled() -> bool:
    return os.getenv("AGENT_LLM_ENABLED", "1").strip().lower() not in _DISABLE_WORDS


def _log_path() -> Path:
    raw = os.getenv("LLM_LOG_FILE", "logs/llm_calls.log").strip()
    path = Path(raw)
    return path if path.is_absolute() else _ROOT / path


def _write_call_log(record: dict) -> None:
    """JSONL 追加：提示词、原文返回、耗时、错误一条不漏，写日志失败不阻断审单。"""
    rec = {"ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
           **record}
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:                                  # noqa: BLE001
        pass


def _messages_view(messages) -> list[dict]:
    out: list[dict] = []
    for m in messages or []:
        if isinstance(m, dict):
            out.append({"role": m.get("role"), "content": m.get("content")})
        else:
            out.append({"role": getattr(m, "type", "unknown"),
                        "content": getattr(m, "content", "")})
    return out


def _response_text(resp) -> str:
    content = getattr(resp, "content", resp)
    if isinstance(content, list):
        return "".join(
            c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return str(content or "")


def _usage_view(resp) -> dict:
    usage = getattr(resp, "usage_metadata", None) or {}
    if not usage:
        usage = ((getattr(resp, "response_metadata", None) or {})
                 .get("token_usage") or {})
    return dict(usage) if isinstance(usage, dict) else {}


def _invoke(messages, *, temperature: float, kind: str,
            parse: bool = False, extra: dict | None = None):
    """统一调用入口：开关判定 + 全量日志。返回 None 表示「这层没证据」。"""
    started = time.perf_counter()
    base = {
        "kind": kind,
        "model": os.getenv("MODEL_NAME", "gpt-4o-mini"),
        "base_url": os.getenv("OPENAI_BASE_URL") or "default",
        "messages": _messages_view(messages),
    }
    if extra:
        base.update(extra)

    if not llm_enabled():
        _write_call_log({**base, "ok": False, "skipped": True, "cost_ms": 0,
                         "error": "AGENT_LLM_ENABLED=0，未发起外部调用"})
        return None

    try:
        from langchain_openai import ChatOpenAI
        llm = ChatOpenAI(
            model=base["model"],
            base_url=os.getenv("OPENAI_BASE_URL") or None,
            api_key=os.getenv("OPENAI_API_KEY") or None,
            temperature=temperature,
            timeout=float(os.getenv("LLM_TIMEOUT_SEC", "60")),
            max_retries=2,
        )
        resp = llm.invoke(messages)
        content = _response_text(resp)
        parsed = _extract_json(resp) if parse else None
        _write_call_log({
            **base, "ok": True, "skipped": False,
            "cost_ms": round((time.perf_counter() - started) * 1000, 1),
            "response": content, "parsed": parsed, "usage": _usage_view(resp),
        })
        return (parsed, resp) if parse else resp
    except Exception as exc:                            # noqa: BLE001
        _write_call_log({
            **base, "ok": False, "skipped": False,
            "cost_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": f"{type(exc).__name__}: {exc}",
        })
        return None


def chat_messages(messages, *, temperature: float = 0,
                  kind: str = "chat"):
    """原始消息调用（对话图用），同样受总开关与日志约束。"""
    return _invoke(messages, temperature=temperature, kind=kind)


def classify_material_type(text: str, filename: str,
                           type_labels: dict[str, str]) -> dict | None:
    """感知层兜底：从附件正文判断单据类型。

    只输出类型编码/置信度/理由，不抽金额、不判业务对错。返回 None 表示
    「没证据」，调用方保持「待确认」，人工指定类型永远是第一信源。
    """
    try:
        max_chars = max(500, int(os.getenv("LLM_CLASSIFY_MAX_CHARS", "4000")))
    except ValueError:
        max_chars = 4000
    catalog = "\n".join(f"- {code}：{label}" for code, label in type_labels.items())
    system = (
        "你是审单材料的分类助手。只根据提供的正文判断这份单据属于哪一类，"
        "不要推断正文里没有的信息，不要判断金额或日期对错。"
        '严格返回 JSON：{"material_type":"编码","confidence":0~1,"reason":"不超过40字的依据"}。'
        "无法确定时返回 material_type 为 unknown、confidence 低于 0.6。"
    )
    user = (
        f"文件名：{filename or '(无)'}\n"
        f"正文摘录（可能不完整）：\n{(text or '')[:max_chars]}\n\n"
        f"可选类型：\n{catalog}"
    )
    data = chat_json(system, user, kind="classify_document")
    if not data:
        return None
    mtype = str(data.get("material_type") or "").strip()
    if mtype not in type_labels:
        return None
    try:
        conf = float(data.get("confidence", 0))
    except (TypeError, ValueError):
        return None
    return {"material_type": mtype, "confidence": conf,
            "reason": str(data.get("reason") or "")[:80]}


def chat_json(system_prompt: str, user_prompt: str,
              temperature: float = 0, *, kind: str = "chat_json") -> dict | None:
    """调用模型拿结构化 JSON（提示词与原文返回写入独立日志）。

    返回 None 的情形（调用方一律按「这层没证据」处理）：
      · 总开关关闭 / 端点未配置 / 调用失败 / 超时
      · 模型返回的不是合法 JSON
      · 模型返回了 JSON 但不是对象
    """
    msg = [SystemMessage(content=system_prompt),
           HumanMessage(content=user_prompt)]
    result = _invoke(msg, temperature=temperature, kind=kind, parse=True)
    return result[0] if result else None


def _extract_json(resp) -> dict | None:
    """从模型回复里抠出 JSON 对象。

    模型有时会包一层 ```json 代码块，有时会前后带话术，两种都容错。
    """
    text = _response_text(resp).strip()
    if not text:
        return None

    # 优先用模型自带的结构化输出
    meta = getattr(resp, "additional_kwargs", None) or {}
    parsed = meta.get("parsed")
    if isinstance(parsed, dict):
        return parsed

    # 代码块包裹
    if "```" in text:
        seg = text.split("```")
        for s in seg[1:]:
            s = s.lstrip()
            if s.lower().startswith("json"):
                s = s[4:]
            s = s.strip()
            if s.startswith("{"):
                obj = _try_json(s)
                if obj is not None:
                    return obj

    # 裸 JSON
    if text.startswith("{"):
        return _try_json(text)

    # 花括号区间（模型前面加了话术）
    i, j = text.find("{"), text.rfind("}")
    if i >= 0 and j > i:
        obj = _try_json(text[i:j + 1])
        if obj is not None:
            return obj

    # 兜底：模型输出的是 Markdown 表格（DeepSeek 在不支持 json_object 时会这样）。
    # 不做这层兜底，语义层在 DeepSeek 上永远空转。
    return _parse_markdown_tables(text)


def _try_json(s: str) -> dict | None:
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:                                  # noqa: BLE001
        return None


def _split_md_row(line: str) -> list[str]:
    """拆 Markdown 表格行：去掉首尾竖线，按 | 切分。"""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_md_sep(line: str) -> bool:
    """判断是不是表格分隔行（|---|---|）。"""
    s = line.strip()
    return bool(s) and all(c in "-:| " for c in s) and "-" in s


def _parse_markdown_tables(text: str) -> dict | None:
    """从 Markdown 表格里抠出结构化结果。

    模型的表格列名是中文（「entity_key」「归并后主体名称」「成员（element_id）」…），
    这里按**关键词**匹配列，不依赖精确列名 —— 模型换个说法也能认出来。
    """
    lines = text.splitlines()
    entities: list[dict] = []
    role_mappings: list[dict] = []
    conflicts: list[dict] = []
    merge_groups: list[dict] = []

    i = 0
    while i < len(lines):
        line = lines[i]
        if "|" not in line or _is_md_sep(line):
            i += 1
            continue
        header = _split_md_row(line)
        low = [h.lower() for h in header]
        # 找下一个非分隔行当数据行
        j = i + 1
        while j < len(lines) and _is_md_sep(lines[j]):
            j += 1
        if j >= len(lines) or "|" not in lines[j]:
            i += 1
            continue
        cols = header
        rows: list[list[str]] = []
        k = j
        while k < len(lines) and "|" in lines[k] and not _is_md_sep(lines[k]):
            rows.append(_split_md_row(lines[k]))
            k += 1

        kind = _classify_table(low, " ".join(header))
        for r in rows:
            rec = {cols[idx] if idx < len(cols) else f"c{idx}": (r[idx] if idx < len(r) else "")
                   for idx in range(len(cols))}
            if kind == "entities":
                ent = _row_to_entity(rec)
                if ent:
                    entities.append(ent)
            elif kind == "roles":
                rm = _row_to_role(rec)
                if rm:
                    role_mappings.append(rm)
            elif kind == "conflicts":
                cf = _row_to_conflict(rec)
                if cf:
                    conflicts.append(cf)
            elif kind == "merge":
                mg = _row_to_merge(rec)
                if mg:
                    merge_groups.append(mg)
        i = k

    if not (entities or role_mappings or conflicts or merge_groups):
        return None
    return {
        "entities": entities,
        "role_mappings": role_mappings,
        "conflicts": conflicts,
        "merge_groups": merge_groups,
    }


def _classify_table(low_headers: list[str], joined: str) -> str:
    """判断这张表是「实体表」「角色表」「冲突表」还是「归并表」。"""
    j = joined.lower()
    has = lambda *ws: any(w in j for w in ws)          # noqa: E731
    if has("冲突", "conflict", "不一致"):
        return "conflicts"
    if has("归并依据", "归并后", "merge"):
        return "merge"
    if has("entity_key", "实体id", "实体 id"):
        return "entities"
    if has("语义角色", "role", "角色分配"):
        return "roles"
    return ""


def _first_cell(rec: dict, *keywords) -> str:
    """按关键词在表头里找列值。"""
    for k, v in rec.items():
        kl = k.lower()
        if any(w.lower() in kl for w in keywords):
            return str(v or "").strip()
    return ""


def _extract_ids(text: str) -> list[str]:
    """从单元格里抠出所有 MAT-xxx#field 形式的要素ID。"""
    import re
    return re.findall(r"[A-Za-z0-9\-]+#[A-Za-z0-9_]+", str(text or ""))


def _to_float(text: str, default: float = 0.0) -> float:
    m = __import__("re").search(r"0?\.\d+|\d+", str(text or ""))
    try:
        return float(m.group(0)) if m else default
    except Exception:                                  # noqa: BLE001
        return default


def _row_to_entity(rec: dict) -> dict | None:
    key = _first_cell(rec, "entity_key", "实体id", "实体 id", "实体编号")
    name = _first_cell(rec, "归并后主体名称", "主体名称", "名称", "canonical")
    if not key and not name:
        return None
    members = _extract_ids(" ".join(str(v) for v in rec.values()))
    return {
        "entity_key": key or (name[:24] if name else ""),
        "canonical_name": name or key,
        "members": members,
        "confidence": _to_float(_first_cell(rec, "置信"), 0.75),
    }


def _row_to_role(rec: dict) -> dict | None:
    eid = _first_cell(rec, "element_id", "要素id", "要素 id", "要素id")
    if not eid:
        ids = _extract_ids(" ".join(str(v) for v in rec.values()))
        eid = ids[0] if ids else ""
    if not eid:
        return None
    role = _first_cell(rec, "语义角色", "角色", "role")
    # 模型可能写成「unknown（收货方，实体=E1；角色待定）」——取括号前的部分
    role = str(role or "").split("（")[0].split("(")[0].strip()
    return {
        "element_id": eid,
        "role": role,
        "entity_key": _first_cell(rec, "entity_key", "实体"),
        "confidence": _to_float(_first_cell(rec, "置信"), 0.75),
        "reason": _first_cell(rec, "依据", "说明", "理由"),
        "evidence": _extract_ids(" ".join(str(v) for v in rec.values())),
    }


def _row_to_conflict(rec: dict) -> dict | None:
    subject = _first_cell(rec, "冲突", "主体", "问题", "subject")
    if not subject:
        return None
    return {
        "subject": subject,
        "detail": _first_cell(rec, "详情", "说明", "描述", "detail"),
        "confidence": _to_float(_first_cell(rec, "置信"), 0.8),
        "evidence": _extract_ids(" ".join(str(v) for v in rec.values())),
    }


def _row_to_merge(rec: dict) -> dict | None:
    ids = _extract_ids(" ".join(str(v) for v in rec.values()))
    if len(ids) < 2:
        return None
    return {
        "entity_key": _first_cell(rec, "entity_key", "实体"),
        "members": ids,
        "confidence": _to_float(_first_cell(rec, "置信"), 0.7),
    }
