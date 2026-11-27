# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-06
# ============================================================

"""锋卫 AI 审单 · 语义对齐层（理解层的智能内核）
=====================================================

**理解层在做什么**（用户 2026-11-26 定稿）：
    把感知层输出的、已经结构化（原始中性）的各单据字段，
    **对齐到同一笔业务的同一个语义基准上**，并识别出跨单据的语义冲突或等价关系。
    它**不判断「对不对」**，只回答「它们说的是不是同一件事，差在哪里」。
    业务对错由规则引擎（Drools）判，理解层只产事实。

**数据分层红线**：
    感知层解析会入库，入的是「原始识别结果层」（`parsed_field`），
    里面是**原文写了什么**，是证据，永久保留只读。
    理解层的归一化是**推断**，写入独立的「归一化/对齐层」
    （`biz_entity` / `element_binding` / `align_conflict`）。
    **绝不回写 parsed_field** —— 改写它就再也分不清「模型看到的」与「原文写的」。

**四层混合架构**（金融业务不能纯靠大模型瞎猜：规则兜底，模型处理模糊文本）：
    第一层  确定性规则对齐   低成本、可审计、置信高（rule_match, 0.90）
    第二层  向量语义匹配     解决名称不一致（semantic_embedding, 0.60~0.85）
    第三层  LLM 关系推理     复杂业务语义（llm_reasoning, 0.75）
    第四层  裁决器           证据融合打分，不直接采信模型

**四层都只产候选，不做终审。** 裁决器融合后仍是「候选绑定」，
真的对不齐的进 `align_conflict` 交给人，不自动拍板。

模块边界
--------
    align.py          本文件：装载器 + 四层推理 + 裁决器（纯逻辑，可单测）
    review_subnodes/understand.py  图节点：把本文件的四层串成子图
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from agent import db
from agent.review_defs import (
    ALIGN_CONFIRM_THRESHOLD,
    ALIGN_INPUT_FIELDS,
    AMOUNT_DATE_FIELDS,
    EVIDENCE_AGREE_BONUS,
    EVIDENCE_BASE_CONFIDENCE,
    EVIDENCE_EMBEDDING,
    EVIDENCE_LLM,
    EVIDENCE_MAX_CONFIDENCE,
    EVIDENCE_RULE,
    EVIDENCE_SOURCES,
    LOCAL_SIMILARITY_THRESHOLD,
    ROLE_EXCLUSIVE_GROUPS,
    SIMILARITY_THRESHOLD,
    SUBJECT_FIELDS,
)

# ============================================================================
# 0. 名称归一
# ============================================================================
# 「深圳某某新能源科技有限公司」与「深圳某某新能源科技」在原文里是同一个企业，
# 但在做实体归并前必须先把书写差异抹平：全角半角、空白、括号后缀、公司后缀。
#
# **注意**：归一只是「同一个企业的不同写法」的必要条件，不是充分条件。
# 归一后相同 ≠ 一定是同一实体（可能是同名不同主体），所以归一结果只作为
# 第一层规则的输入，且规则命中的置信分不是 1.0。

_BRACKET_RE = re.compile(r"[（(\[【][^）)\]】]*[）)\]】]")
_NOISE_RE = re.compile(r"[\s　·・\-—_,，。.、;；:：'\"“”‘’]+")

# 企业后缀：比较时剥掉（顺序有意义：先长后短，否则「有限公司」会先被剥掉）
_COMPANY_SUFFIXES = (
    "股份有限公司", "有限责任公司", "有限公司", "集团有限公司", "集团股份公司",
    "股份公司", "分公司", "子公司", "总公司", "集团", "公司",
)
# 常见英文/中文括号里的说明性后缀，剥掉后更接近主体核心名
_ALIAS_TAIL_RE = re.compile(
    r"(以下简称|原名|又称|又名|英文名|原称|又称|总部|分公司|集团)$")


def normalize_name(raw: str | None) -> str:
    """主体名归一：全角半角统一 → 去括号说明 → 去噪字符 → 去公司后缀。

    归一结果**只用于比较**，展示与落库仍用原文（`canonical_name` 取原文出现最多的写法）。
    """
    if not raw:
        return ""
    s = str(raw).strip()
    # 全角 → 半角（英数与部分标点）
    s = s.translate({i: i - 0xFEE0 for i in range(0xFF01, 0xFF5F)})
    s = s.replace("　", " ")
    # 去掉括号里的说明（"(集团)" "（以下简称XX）"）
    s = _BRACKET_RE.sub("", s)
    s = _NOISE_RE.sub("", s)
    # 去公司后缀（长后缀优先）
    changed = True
    while changed:
        changed = False
        for suf in _COMPANY_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[: -len(suf)]
                changed = True
                break
    s = _ALIAS_TAIL_RE.sub("", s)
    return s


def name_core(raw: str | None) -> str:
    """更激进的归一：归一 + 去公司后缀 + 取核心词。

    用于「深圳某某新能源科技」vs「深圳某某新能源科技有限公司」这种
    前者被截断的情况 —— 取两边的公共前缀作为核心词。
    """
    return normalize_name(raw)


def _char_ngrams(s: str, n: int = 2) -> set[str]:
    """字符二元组集合，中文短文本上比词切分稳。"""
    if len(s) < n:
        return {s} if s else set()
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def local_similarity(a: str, b: str) -> float:
    """本地字符级相似度（无 embedding 端点时的降级实现）。

    三个信号取加权组合，而不是只取最大 —— 单取 Jaccard 会让
    「深圳市ABC供应链」vs「ABC供应链」这种「前缀+截断」写法掉到 0.6 以下，
    而这恰恰是最常见的简写场景。

      · Jaccard        字符二元组重合度：整体相近
      · 前缀占比      最长公共前缀 / 较长者：「深圳市ABC供应链」vs「ABC供应链」= 0
                       （公共前缀在尾部），但「ABC供应链公司」vs「ABC供应链」= 1.0
      · 包含关系      一方是另一方的前缀或子串：截断写法直接命中
      · 核心词重合    去掉省市前缀后的核心部分是否一致：「深圳市ABC供应链」与
                       「ABC供应链」核心都是「ABC供应链」→ 命中
    """
    x, y = normalize_name(a), normalize_name(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0

    gx, gy = _char_ngrams(x), _char_ngrams(y)
    jaccard = len(gx & gy) / len(gx | gy) if (gx | gy) else 0.0

    # 最长公共前缀
    i = 0
    for ca, cb in zip(x, y):
        if ca != cb:
            break
        i += 1
    prefix = i / max(len(x), len(y))

    # 包含关系（一方是另一方的子串）
    contain = 1.0 if (x in y or y in x) else 0.0

    # 核心词：去掉省市/地域前缀后的部分
    core = _core_name(x), _core_name(y)
    core_hit = 1.0 if (core[0] and core[0] == core[1]) else 0.0

    return max(jaccard, prefix * 0.95, contain * 0.92,
               (jaccard * 0.4 + core_hit * 0.35 + contain * 0.25))


# 常见地域前缀：去掉后看核心词是否一致
# 「深圳市ABC供应链」与「ABC供应链」→ 核心都是 ABC供应链 → 判为同一企业
_REGION_PREFIXES = (
    "深圳市", "广州市", "上海市", "北京市", "天津市", "重庆市", "杭州市", "南京市",
    "苏州市", "青岛市", "宁波市", "成都市", "武汉市", "西安市", "合肥市", "福州市",
    "厦门市", "东莞市", "佛山市", "珠海市", "中山市", "无锡市", "温州市", "济南市",
    "河北省", "河南省", "山东省", "江苏省", "浙江省", "广东省", "福建省", "安徽省",
    "四川省", "湖北省", "陕西省", "辽宁省", "吉林省", "黑龙江省", "云南省", "广西",
    "新疆", "西藏", "内蒙古", "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州",
)


def _core_name(s: str) -> str:
    """去掉地域前缀与常见修饰后的核心名，用于「同一企业的不同写法」判定。"""
    out = s
    for p in _REGION_PREFIXES:
        if out.startswith(p) and len(out) > len(p):
            out = out[len(p):]
            break
    return out


# 公开别名：感知层的主体比对也要用同一套核心词判定
core_name = _core_name


# ============================================================================
# 1. 输入集合装载
# ============================================================================
# 理解层一开始要加载的三批数据（用户口径）：
#   ① 任务上下文：task_id、申请人、产品类型、交易标签、适用模板
#   ② 全部感知要素：material_element_id / material_type / field_code /
#      field_value / 来源材料 ID
#   ③ 业务白名单：允许的实体角色
#
# 状态里**不传全部原文**，只传要素 ID + 值；原文 / 版式坐标留在感知层表，
# 需要审计时再关联查询。


@dataclass
class AlignInput:
    """理解层的输入集合。"""

    task_id: str
    context: dict[str, Any] = field(default_factory=dict)
    elements: list[dict] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)

    # 只取参与语义对齐的字段（主体类 + 标识类）
    def alignable(self) -> list[dict]:
        return [e for e in self.elements
                if e["field_code"] in ALIGN_INPUT_FIELDS]

    def subject_elements(self) -> list[dict]:
        """主体类要素：承载企业/个人名称，可参与实体归并。"""
        out = []
        for e in self.elements:
            allowed = SUBJECT_FIELDS.get(e["material_type"]) or []
            if e["field_code"] in allowed and str(e["field_value"] or "").strip():
                out.append(e)
        return out

    def numeric_elements(self) -> list[dict]:
        """金额与日期类要素：跨单据**关系**推理的输入（分期？汇总？拆分？）。

        不参与实体归并 —— 金额不是主体。它们只喂给 LLM 做语义关系判断，
        数值对错仍由 `_cross_check` 的确定性规则判。
        """
        out = []
        for e in self.elements:
            if e["field_code"] not in AMOUNT_DATE_FIELDS:
                continue
            if not str(e["field_value"] or "").strip():
                continue
            out.append(e)
        return out


def load_align_input(task_id: str) -> AlignInput:
    """从库里装载理解层输入集合。

    要素来自 `parsed_field`（原始识别结果层，只读）；
    任务上下文来自 `review_task`。
    """
    task = db.get_task(task_id) or {}
    ctx = {
        "task_id": task_id,
        "product": task.get("product") or "",
        "structure": task.get("structure") or "",
        "stage": task.get("stage") or "",
        "tags": db.tag_labels(json.loads(task.get("tags") or "[]")),
        "checklist_version": task.get("checklist_version") or "",
        "applicant": "",            # 申请人由第一/二/三层推断后回填
        "is_cross_border": "跨境交易" in db.tag_labels(
            json.loads(task.get("tags") or "[]")),
    }
    elements = db.list_task_elements(task_id)
    return AlignInput(
        task_id=task_id,
        context=ctx,
        elements=elements,
        roles=list(SUBJECT_FIELDS.keys()) and _role_whitelist(),
    )


def _role_whitelist() -> list[str]:
    from agent.review_defs import BUSINESS_ROLES
    return list(BUSINESS_ROLES.keys())


# ============================================================================
# 2. 第一层：确定性规则对齐
# ============================================================================
# 规则**写在配置表 align_rule 里**，不硬编码到图节点 —— 改规则改库即可。
# 规则只产生候选，不做终审。规则命中的置信分来自配置（默认 0.9）。


@dataclass
class Candidate:
    """一条候选绑定/归并结论。

    subject_key : 被归一的主体名（主体类要素用它，标识类要素用字段值）
    entity_id   : 归并到的实体号（空 = 尚未归并）
    role        : 语义角色
    confidence  : 置信分
    source      : 证据来源（rule_match / semantic_embedding / llm_reasoning）
    evidence    : 支撑的要素 ID 列表
    """

    subject_key: str
    role: str = ""
    entity_id: str = ""
    confidence: float = 0.0
    source: str = ""
    evidence: list[str] = field(default_factory=list)
    detail: str = ""
    # 结论**本身**针对的那条要素（落库时按它定位 material_id 与 field_code）。
    # evidence 是支撑证据（可能多条、可能含别人的），element_id 是主体。
    element_id: str = ""
    # 归并关系：这些归一后的主体名**是同一个实体**。
    # 语义层与 LLM 归并组产出它；规则层不产出（规则只判角色）。
    # 没有这个维度，归并关系会被丢掉 —— 「深圳市ABC供应链」与「ABC供应链」
    # 归一后不同名，光靠 role 表达不出来它们是同一家。
    merge_with: list[str] = field(default_factory=list)
    # 模型**直接指认的冲突**（不是候选，是结论）。
    # LLM 能看出「合同债务人与发票购买方不是同一家」「三张发票金额合计超合同」，
    # 这类判断没法用角色表达，只能单独承载。
    # 空 = 无冲突。
    conflict: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "subject_key": self.subject_key,
            "role": self.role,
            "entity_id": self.entity_id,
            "confidence": round(self.confidence, 4),
            "source": self.source,
            "evidence": list(self.evidence),
            "element_id": self.element_id,
            "merge_with": list(self.merge_with),
            "conflict": dict(self.conflict),
            "detail": self.detail,
        }


def run_rule_layer(inp: AlignInput) -> list[Candidate]:
    """跑第一层规则对齐。

    三种规则：
      role_infer    由「某材料类型的某字段」推出「它扮演某角色」
      field_equal   两个主体类字段字面相等 → 归并为同一实体
      field_contains 一方的标识出现在另一方的文本里 → 归属本交易
    """
    out: list[Candidate] = []
    for rule in db.list_align_rules(enabled_only=True):
        kind = rule["rule_kind"]
        params = rule.get("params") or {}
        conf = float(rule.get("confidence") or 0.9)
        try:
            if kind == "role_infer":
                out.extend(_rule_role_infer(rule, params, conf, inp))
            elif kind == "field_equal":
                out.extend(_rule_field_equal(rule, params, conf, inp))
            elif kind == "field_contains":
                out.extend(_rule_field_contains(rule, params, conf, inp))
        except Exception:                              # noqa: BLE001
            # 单条规则出错不影响其余规则 —— 规则是配置，不是代码
            continue
    return out


def _rule_role_infer(rule: dict, params: dict, conf: float,
                     inp: AlignInput) -> list[Candidate]:
    """role_infer：某材料类型的某字段 → 某语义角色。"""
    mtype = params.get("material_type") or ""
    field = params.get("field") or ""
    role = params.get("role") or ""
    if not (mtype and field and role):
        return []
    out: list[Candidate] = []
    for e in inp.elements:
        if e["material_type"] != mtype or e["field_code"] != field:
            continue
        val = str(e["field_value"] or "").strip()
        if not val:
            continue
        out.append(Candidate(
            subject_key=normalize_name(val),
            role=role,
            confidence=conf,
            source=EVIDENCE_RULE,
            evidence=[e["element_id"]],
            element_id=e["element_id"],
            detail=f"{rule['description'] or rule['rule_id']}：{val}",
        ))
    return out


def _rule_field_equal(rule: dict, params: dict, conf: float,
                      inp: AlignInput) -> list[Candidate]:
    """field_equal：同名字段字面相等 → 归并为同一实体。

    只在**主体类**字段之间做（金额、日期相等没有归并意义）。
    """
    field = params.get("field") or ""
    role = params.get("role") or ""
    hits = [e for e in inp.subject_elements() if e["field_code"] == field]
    if len(hits) < 2:
        return []
    # 取值相同 → 归并；取值不同 → 不产生候选（留给第二/三层）
    values: dict[str, list[dict]] = {}
    for e in hits:
        values.setdefault(str(e["field_value"] or "").strip(), []).append(e)
    out: list[Candidate] = []
    for val, group in values.items():
        if len(group) < 2 or not val:
            continue
        out.append(Candidate(
            subject_key=normalize_name(val),
            role=role,
            confidence=conf,
            source=EVIDENCE_RULE,
            evidence=[g["element_id"] for g in group],
            element_id=group[0]["element_id"],
            detail=f"{rule['description'] or rule['rule_id']}：{val}",
        ))
    return out


def _rule_field_contains(rule: dict, params: dict, conf: float,
                         inp: AlignInput) -> list[Candidate]:
    """field_contains：标识号出现在某文本字段里 → 归属本交易。

    例：发票号 INV001 出现在合同附件约定的发票清单里 → 该发票属于本交易。
    """
    text_field = params.get("text_field") or ""
    list_field = params.get("list_field") or ""
    role = params.get("role") or ""
    if not (text_field and list_field):
        return []
    out: list[Candidate] = []
    for e in inp.elements:
        if e["field_code"] != text_field:
            continue
        needle = str(e["field_value"] or "").strip()
        if not needle:
            continue
        for holder in inp.elements:
            if holder["field_code"] != list_field:
                continue
            hay = str(holder["field_value"] or "")
            if needle and needle in hay:
                out.append(Candidate(
                    subject_key=needle,
                    role=role,
                    confidence=conf,
                    source=EVIDENCE_RULE,
                    evidence=[e["element_id"], holder["element_id"]],
                    element_id=e["element_id"],
                    detail=f"{rule['description'] or rule['rule_id']}：{needle}",
                ))
    return out


# ============================================================================
# 3. 第二层：向量语义匹配
# ============================================================================
# 业务痛点：合同写「深圳市 ABC 供应链有限公司」，发票写「ABC 供应链」，
# 征信报告简写「ABC 供应链公司」——字面不等，但说的是同一个企业。
#
# 本项目**没有 embedding 端点**（DeepSeek 未提供 embedding 模型），
# 所以这里做成**可插拔**：配了 EMBEDDING_BASE_URL 就用真向量，
# 没配就降级到本地字符级相似度。降级实现不是摆设——它覆盖了
# 「同一企业不同写法」这个最主要的场景，能力弱但方向对。
#
# 关键红线：**跨任务绝不混在一起匹配**。向量检索范围严格限定在当前 task 的
# 要素集合内，防止串单（甲单的名称与乙单的名称误判为同一企业）。


class Embedder:
    """可插拔嵌入客户端。

    优先用 OpenAI 兼容的 /embeddings 端点；没配或调不通 → 本地降级。
    降级不抛异常：语义层是辅助证据，缺了不该让整条流程挂掉。
    """

    def __init__(self) -> None:
        self.base_url = (os.getenv("EMBEDDING_BASE_URL") or "").strip()
        self.model = (os.getenv("EMBEDDING_MODEL") or "").strip()
        self.api_key = (os.getenv("EMBEDDING_API_KEY")
                        or os.getenv("OPENAI_API_KEY") or "").strip()
        self._remote_ok = bool(self.base_url and self.model)

    @property
    def mode(self) -> str:
        return "remote" if self._remote_ok else "local"

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        """远程向量化。失败返回 None（调用方降级到本地）。"""
        if not self._remote_ok or not texts:
            return None
        try:
            from langchain_openai import OpenAIEmbeddings
            emb = OpenAIEmbeddings(
                model=self.model, base_url=self.base_url, api_key=self.api_key,
                timeout=30, max_retries=1,
            )
            return emb.embed_documents(texts)
        except Exception:                              # noqa: BLE001
            return None


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def run_semantic_layer(inp: AlignInput,
                       existing: list[Candidate] | None = None) -> list[Candidate]:
    """第二层：同一任务内的主体名两两比对，找出「同一个企业的不同写法」。

    existing：第一层已产生的候选。**用来排除规则层已确证的归并**（省算力、
    避免对同一对名称重复产候选），但**不能排除规则层已处理的主体本身**——
    规则层给的是「角色」，没给「这几个名字是不是同一家公司」。
    「深圳市ABC供应链有限公司」（合同债务人）与「ABC供应链」（发票销售方）
    归一后不同名，恰恰要靠这一层发现它们是同一家。
    """
    subjects = inp.subject_elements()
    if len(subjects) < 2:
        return []
    # 规则层已确证「同一归一名」的组合不再重复比
    confirmed: set[tuple[str, str]] = set()
    for c in (existing or []):
        confirmed.add((c.subject_key, c.subject_key))

    items = []
    for e in subjects:
        key = normalize_name(e["field_value"])
        if not key:
            continue
        items.append((key, e))
    if len(items) < 2:
        return []

    emb = Embedder()
    vectors = emb.embed([k for k, _ in items]) if emb.mode == "remote" else None
    threshold = SIMILARITY_THRESHOLD if vectors else LOCAL_SIMILARITY_THRESHOLD

    out: list[Candidate] = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            key_i, e_i = items[i]
            key_j, e_j = items[j]
            if (key_i, key_j) in confirmed:
                continue
            if vectors:
                sim = _cosine(vectors[i], vectors[j])
            else:
                sim = local_similarity(e_i["field_value"], e_j["field_value"])
            if sim < threshold:
                continue
            src_conf = min(0.85, 0.60 + (sim - threshold) * 0.5)
            # 业务约束过滤：互斥角色**原则上**不得自动合并。
            #
            # 但 buyer/seller 这一对要**放行到裁决器**去报「自融」——
            # 如果这里直接拦掉，出让人与债务人是同一家这件事就被吞了，
            # 而这恰恰是应收账款融资里最典型的虚假贸易手法。
            # 拦掉 = 看不见风险，放过去 = 裁决器会把它标成 self_financing 冲突交人工。
            role_i = _role_of(inp, e_i)
            role_j = _role_of(inp, e_j)
            if _roles_exclusive(role_i, role_j):
                pair = {role_i, role_j}
                if pair != {"counterparty_buyer", "counterparty_seller"}:
                    continue
            out.append(Candidate(
                subject_key=key_i,
                role=role_i or role_j,
                confidence=src_conf,
                source=EVIDENCE_EMBEDDING,
                evidence=[e_i["element_id"], e_j["element_id"]],
                element_id=e_i["element_id"],
                merge_with=[key_j] if key_j != key_i else [],
                detail=(f"{e_i['field_value']} ≈ {e_j['field_value']}"
                        f"（相似度 {sim:.2f}，{'向量' if vectors else '本地字符'}匹配）"),
            ))
    return out


def _role_of(inp: AlignInput, element: dict) -> str:
    """要素的语义角色：查第一层 role_infer 规则（不跑规则，只取角色定义）。"""
    for rule in db.list_align_rules(enabled_only=True):
        if rule["rule_kind"] != "role_infer":
            continue
        p = rule.get("params") or {}
        if (p.get("material_type") == element["material_type"]
                and p.get("field") == element["field_code"]):
            return p.get("role") or ""
    return ""


def _roles_exclusive(role_a: str, role_b: str) -> bool:
    """两个角色是否互斥（不得归并为同一实体）。"""
    if not role_a or not role_b or role_a == role_b:
        return False
    for a, b in ROLE_EXCLUSIVE_GROUPS:
        if {role_a, role_b} == {a, b}:
            return True
    return False


# ============================================================================
# 4. 第三层：LLM 关系推理
# ============================================================================
# 规则 + 向量只能处理「相等 / 相似」；复杂业务语义关系交给 LLM。
#
# 三条硬规矩：
#   ① 只给证据列表，不让模型自由发挥 —— prompt 里只有真实抽到的要素；
#   ② 输出用 Pydantic Schema 约束，代码能稳定解析；
#   ③ **LLM 只做关系推理，不修改感知层已读出的字段值** —— 原始抽取值永远不动。
#
# 模型不可用时（无端点、超时、返回不合法）→ 返回空列表，
# 语义层缺证据就缺证据，不让整条流程挂掉。

LLM_SYSTEM_PROMPT = """你是应收账款融资审单系统里的「语义对齐器」。
你的唯一职责：把多份单据抽出的字段，对齐到同一笔业务的同一个语义基准上。

**你只做关系推理，绝不判断「对不对」**（金额是否超限、日期是否过期、风险高低
这些都不归你管，那是下游规则引擎的事）。你只回答：
- 这些名称说的是不是同一个企业/主体？
- 这张单据里的这个字段扮演什么角色？
- **这些金额/日期之间是什么关系**（是分期？是汇总？是同一笔的拆分？）
- 它们之间哪里对不齐？

严格遵守：
1. 只使用【证据列表】里出现的信息，**禁止编造**不存在的字段、编号、金额、日期。
2. **禁止修改**任何字段的原始值。你只做「归属与角色」的判断。
3. 证据不足时，明确输出「无法判定」，不要猜。
4. 主体名称不完全一致时（简写、去掉后缀、括号说明），若高度可能是同一主体，
   应给出归并候选并说明依据。
5. **金额与日期你只判断「关系」，不判断「对错」**。例如：
   - 「合同 1200 万，发票 300 万」→ 你可以说「疑似分期开票，300 万是 1200 万的一部分」，
     但**不要**说「金额不符，应驳回」——超没超限由规则引擎判。
   - 「合同到期 2027-06-01，确权承诺 2027-05-01」→ 你可以说「承诺付款日早于到期日」，
     但**不要**说「已逾期」。
6. **同一张单据内的两个金额口径不等，不是冲突**。例如发票的
   `amount`（不含税金额）与 `tax_total`（价税合计）本来就是两个口径，
   数值必然不同，**不要报 field_mismatch**。跨单据的金额也不等不直接是冲突 ——
   先判断它们是什么关系（分期/汇总/拆分），关系判断不出来才报冲突。
7. **只输出一个 JSON 对象**，不要输出任何解释文字、不要用 Markdown 表格。
   JSON 结构必须是：
   {
     "entities": [{"entity_key": "E1", "canonical_name": "归一后的主体名",
                   "members": ["元素ID", ...], "confidence": 0.9}],
     "role_mappings": [{"element_id": "元素ID", "role": "角色编码",
                        "entity_key": "E1", "confidence": 0.9,
                        "reason": "依据", "evidence": ["元素ID"]}],
     "merge_groups": [{"entity_key": "E1", "members": ["元素ID", ...],
                       "confidence": 0.8}],
     "field_relations": [{"elements": ["元素ID", "元素ID"],
                          "relation": "分期|汇总|拆分|同一笔|未知",
                          "detail": "关系说明", "confidence": 0.8}],
     "conflicts": [{"subject": "冲突主体", "detail": "冲突详情",
                    "conflict_type": "entity_mismatch|role_conflict|field_mismatch",
                    "confidence": 0.8, "evidence": ["元素ID"]}]
   }"""


def build_llm_prompt(inp: AlignInput, subjects: list[dict] | None = None,
                     numerics: list[dict] | None = None) -> str:
    """组装 LLM 的证据上下文。

    **分两块喂**：
      ① 主体类要素（名称、编号）—— 让模型判「是不是同一家、扮演什么角色」
      ② 金额与日期要素 —— 让模型判「这些金额/日期之间是什么关系」
         （分期？汇总？拆分？同一笔？），**不判对错**。

    为什么金额日期只喂「关系」不喂「对错」：数值比较是确定性规则的事
    （`_cross_check` 的 C1~C5），LLM 判数值对错既不可靠也不可审计。
    但「合同 1200 万 vs 发票 300 万」是不是分期关系、几张发票是不是同一笔的拆分，
    这是规则写不出来的语义判断，正是模型该干的。

    **只传要素 ID + 值 + 来源材料**，不给原文全文（原文在库里，需要时再查）。
    """
    lines = [
        "【业务场景】应收账款融资审单",
        f"【任务上下文】产品：{inp.context.get('product') or '未指定'}；"
        f"交易结构：{inp.context.get('structure') or '未指定'}；"
        f"交易标签：{'、'.join(inp.context.get('tags') or []) or '无'}；"
        f"跨境交易：{'是' if inp.context.get('is_cross_border') else '否'}",
        "",
        "【证据列表 ①：主体类要素】",
    ]
    mat_label = {
        "contract": "合同", "invoice": "增值税发票", "oa_approval": "OA审批单",
        "confirmation": "确权函", "zhongdeng": "中登查询结果",
        "credit_report": "企业征信报告", "customs": "报关单", "logistics": "物流单",
    }
    items = subjects if subjects is not None else inp.elements
    for e in items:
        lines.append(
            f"- {e['element_id']}｜{mat_label.get(e['material_type'], e['material_type'])}"
            f"｜{e['field_code']} = {e['field_value']}"
        )

    nums = numerics if numerics is not None else []
    if nums:
        lines += ["", "【证据列表 ②：金额与日期要素】",
                  "（请你判断它们之间的**关系**：分期/汇总/拆分/同一笔；不要判断超没超限）"]
        for e in nums:
            lines.append(
                f"- {e['element_id']}｜{mat_label.get(e['material_type'], e['material_type'])}"
                f"｜{e['field_code']} = {e['field_value']}"
            )

    lines += [
        "",
        "【允许的语义角色】",
        "applicant=申请人；counterparty_buyer=交易买方；counterparty_seller=交易卖方；"
        "guarantor=担保方；this_transaction_invoice=本交易发票；unknown=角色待定",
        "",
        "【请输出】",
        "① 识别全部业务实体，每个实体分配 entity_key（同一实体用同一个 key）",
        "② 给每条要素分配语义角色",
        "③ 给出各要素之间的字段关系（field_relations）与不一致冲突（conflicts）",
        "④ 每条结论给出依据的 element_id 列表与置信度（0~1）",
    ]
    return "\n".join(lines)


def run_llm_layer(inp: AlignInput) -> list[Candidate]:
    """第三层：LLM 跨文档关系推理。返回候选 + 冲突（冲突在裁决器里转成 align_conflict）。

    **喂两块证据，职责分开**：
      · 主体类要素 → 让模型判「是不是同一家、扮演什么角色」（可归并）
      · 金额日期类要素 → 让模型判「它们之间是什么关系」（分期/汇总/拆分）

    **不让模型给金额日期分配实体角色** —— 金额不是主体，让模型这么干，
    产出的是「金额 1000000.00 是一个实体」这种垃圾结论（实测模型确实会这么干，
    把 8 个字段全识别成实体）。
    金额日期的**对错**由 `_cross_check` 的确定性规则判，LLM 不参与。
    """
    subjects = inp.subject_elements()
    numerics = inp.numeric_elements()
    if not subjects and not numerics:
        return []
    try:
        from agent.llm_client import chat_json
    except Exception:                                  # noqa: BLE001
        return []
    prompt = build_llm_prompt(inp, subjects, numerics)
    data = chat_json(LLM_SYSTEM_PROMPT, prompt)
    if not isinstance(data, dict):
        return []
    return _parse_llm_result(data, inp)


def _parse_llm_result(data: dict, inp: AlignInput) -> list[Candidate]:
    """把 LLM 的结构化输出转成候选。**白名单外的角色一律丢弃**（模型自造角色不接受）。"""
    from agent.review_defs import BUSINESS_ROLES

    allowed_roles = set(BUSINESS_ROLES.keys())
    element_ids = {e["element_id"] for e in inp.elements}
    out: list[Candidate] = []

    # 实体列表：entity_key → 规范名
    entity_names: dict[str, str] = {}
    for ent in (data.get("entities") or []):
        if not isinstance(ent, dict):
            continue
        key = str(ent.get("entity_key") or "").strip()
        if not key:
            continue
        entity_names[key] = str(ent.get("canonical_name")
                                or ent.get("name") or key).strip()

    # 角色映射
    for m in (data.get("role_mappings") or []):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "").strip()
        if role not in allowed_roles:
            continue                       # 模型自造角色 → 丢弃
        eid = str(m.get("element_id") or "").strip()
        if eid not in element_ids:
            continue                       # 引用了不存在的证据 → 丢弃
        el = next(e for e in inp.elements if e["element_id"] == eid)
        # 证据只认**这条结论自己的那条要素** + 模型显式给出的依据。
        # 模型的 evidence 字段常把同批其它要素也塞进来，直接用会让落库时
        # 把「这条要素」错绑成「别人的字段」（实测：seller 被记成 buyer 的字段）。
        ev = [x for x in (m.get("evidence") or []) if x in element_ids]
        out.append(Candidate(
            subject_key=normalize_name(el["field_value"]),
            role=role,
            entity_id=str(m.get("entity_key") or ""),
            confidence=float(m.get("confidence") or 0.75),
            source=EVIDENCE_LLM,
            evidence=[eid],
            detail=str(m.get("reason") or "")[:200],
            element_id=eid,
        ))

    # 实体归并建议：模型说这几个主体是同一个
    for g in (data.get("merge_groups") or []):
        if not isinstance(g, dict):
            continue
        members = [x for x in (g.get("members") or []) if x in element_ids]
        if len(members) < 2:
            continue
        ev = [x for x in (g.get("evidence") or []) if x in element_ids]
        names = []
        for mid in members:
            el = next(e for e in inp.elements if e["element_id"] == mid)
            names.append(str(el["field_value"]))
        out.append(Candidate(
            subject_key=normalize_name(names[0]),
            entity_id=str(g.get("entity_key") or ""),
            role=str(g.get("role") or ""),
            confidence=float(g.get("confidence") or 0.7),
            source=EVIDENCE_LLM,
            evidence=ev or members,
            element_id=members[0],
            merge_with=sorted({normalize_name(
                next(e for e in inp.elements if e["element_id"] == m)["field_value"])
                for m in members}),
            detail="；".join(names) + " 疑似同一主体",
        ))

    # **模型直接指认的冲突**：这是 LLM 层的独有价值 ——
    # 规则只会说「两个值不等」，模型能说「这两个值不等，且它们说的是两件事」
    # （如合同债务人与发票购买方不是同一家、几张发票不是同一笔的拆分）。
    # 之前这段输出被丢掉了（prompt 让模型输出 conflicts，解析时没接），
    # 导致模型明明看出矛盾却只留下一条低置信候选。现在它进冲突表。
    #
    # subject 要写**人话**：模型给的 entity_key（E1）审单员看不懂，
    # 要用该 key 对应的规范名（entities 列表里的 canonical_name）。
    for c in (data.get("conflicts") or []):
        if not isinstance(c, dict):
            continue
        detail = str(c.get("detail") or "").strip()
        subject = str(c.get("subject") or "").strip()
        if not (detail or subject):
            continue
        ev = [x for x in (c.get("evidence") or []) if x in element_ids]
        ctype = str(c.get("conflict_type") or "").strip()
        if ctype not in ("entity_mismatch", "role_conflict", "field_mismatch"):
            ctype = "entity_mismatch"
        # subject 若是 entity_key，换成规范名；换不到就用要素原值兜底
        display = entity_names.get(subject, "")
        if not display:
            vals = []
            for eid in ev[:2]:
                el = next((e for e in inp.elements if e["element_id"] == eid), None)
                if el:
                    vals.append(str(el["field_value"]))
            display = "、".join(vals) or subject or "跨单据要素"
        out.append(Candidate(
            subject_key=normalize_name(display) or "__conflict__",
            role="",
            confidence=float(c.get("confidence") or 0.8),
            source=EVIDENCE_LLM,
            evidence=ev,
            element_id=ev[0] if ev else "",
            detail=detail or subject,
            conflict={
                "conflict_type": ctype,
                "subject": display,
                "detail": detail,
                "evidence_refs": ev,
            },
        ))

    # **跨单据字段关系**：分期 / 汇总 / 拆分 / 同一笔。
    # 这类关系规则判不了（规则只会比较大小），是模型该干的活。
    # 产出的是**事实**，不是结论 —— 它说明「这几张发票是同一笔的分期」，
    # 至于分期金额累计有没有超合同，那还是 C1 那条规则的事。
    for r in (data.get("field_relations") or []):
        if not isinstance(r, dict):
            continue
        members = [x for x in (r.get("elements") or []) if x in element_ids]
        if len(members) < 2:
            continue
        relation = str(r.get("relation") or "").strip()
        if relation not in ("分期", "汇总", "拆分", "同一笔"):
            continue
        names = []
        for mid in members:
            el = next(e for e in inp.elements if e["element_id"] == mid)
            names.append(f"{el['field_code']}={el['field_value']}")
        out.append(Candidate(
            subject_key="__relation__",
            role="",
            confidence=float(r.get("confidence") or 0.75),
            source=EVIDENCE_LLM,
            evidence=members,
            element_id=members[0],
            detail=f"{relation}关系：{'；'.join(names)}"
                    f"{'（' + str(r.get('detail') or '') + '）' if r.get('detail') else ''}",
            conflict={
                "conflict_type": "field_relation",
                "subject": f"跨单据要素关系：{relation}",
                "detail": (f"{relation}关系：{'；'.join(names)}。"
                           f"{str(r.get('detail') or '')}"),
                "evidence_refs": members,
            },
        ))
    return out


# ============================================================================
# 5. 第四层：裁决器
# ============================================================================
# 三路候选证据（规则 / 向量 / LLM）融合打分，**不直接采信模型**。
#
# 融合规则：
#   · 多条证据支持同一结论 → 拉高置信（每多一路 +0.08，封顶 0.98）
#   · 证据之间矛盾      → 标记【语义冲突】，交人裁决
#   · 综合置信低于阈值  → 标记【待人工确认】，走 HITL
#
# 裁决后三种结果（用户口径）：
#   ① 绑定成功、无冲突、置信足够 → 写实体表 + 要素归属映射表
#   ② 语义冲突                     → 进人工复核
#   ③ 证据不足无法判定角色         → 标记待确认，**不继续向下送到判断层**


@dataclass
class AlignResult:
    """裁决结果。"""

    entities: list[dict] = field(default_factory=list)
    bindings: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)   # 证据不足，待确认
    # 跨单据字段关系事实（分期/汇总/拆分/同一笔）。
    # **不是矛盾，是关系** —— 它说明「这几张发票是同一笔的分期」，
    # 累计有没有超合同仍由确定性规则判。
    relations: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """是否可继续向下走（无冲突且无待确认）。"""
        return not self.conflicts and not self.pending


def _candidate_key(c: Candidate) -> str:
    """候选的归并键：主体名 + 角色。

    角色不同不算同一结论 —— 「甲公司是买方」与「甲公司是担保方」是**矛盾**，
    不是同一结论的两次印证。
    """
    return f"{c.subject_key}|{c.role}"


def _merge_closure(candidates: list[Candidate]) -> dict[str, str]:
    """归并关系的传递闭包：归一名 → 归并组代表名。

    「深圳市ABC供应链」与「ABC供应链」经语义层判为同一主体后，
    两条绑定里的 subject_key 不同，但它们指的是同一家企业。
    不做闭包，两条绑定会落成两个实体，主体数虚高、跨单据比对失效。

    用并查集：把 merge_with 里的名字连成等价类，每类取**字典序最小**的
    作代表（稳定，与候选顺序无关）。
    """
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        # 小者为代表，保证结果稳定
        if ra <= rb:
            parent[rb] = ra
        else:
            parent[ra] = rb

    for c in candidates:
        find(c.subject_key)
        for other in (c.merge_with or []):
            if other and other != c.subject_key:
                union(c.subject_key, other)

    # 归一名 → 代表名
    rep: dict[str, str] = {}
    for name in list(parent.keys()):
        rep[name] = find(name)
    return rep


def _is_same_caliber(evidence_refs: list[str], inp: AlignInput) -> bool:
    """判断这些证据是否落在**同一张单据的同一口径组**内。

    命中 = 这是同一笔金额的两种口径（发票不含税金额 vs 价税合计），
    两者天生不等，**不是数据冲突**，不该拦人。

    只在同一材料类型 + 同一口径组内才判定命中 —— 跨材料的两份 amount
    （合同本金 vs 发票金额）不是口径关系，是待判的业务关系（分期？汇总？），
    那是 LLM 判关系、C1 判超限的事，不能在这里放过去。
    """
    from agent.review_defs import FIELD_CALIBER_GROUPS

    if len(evidence_refs) < 2:
        return False
    by_id = {e["element_id"]: e for e in inp.elements}
    els = [by_id[r] for r in evidence_refs if r in by_id]
    if len(els) < 2:
        return False

    for g in FIELD_CALIBER_GROUPS:
        mtype = g.get("material_type")
        fields = set(g.get("fields") or ())
        same_mat = [e for e in els if e["material_type"] == mtype]
        if len(same_mat) < 2:
            continue
        if {e["field_code"] for e in same_mat} <= fields:
            return True
    return False


def adjudicate(candidates: list[Candidate],
               inp: AlignInput) -> AlignResult:
    """裁决：融合多路证据，判冲突与待确认。"""
    result = AlignResult()
    if not candidates:
        result.stats = {"candidates": 0, "entities": 0, "bindings": 0,
                        "conflicts": 0, "pending": 0}
        return result

    # 0. 归并闭包：把同一主体的不同写法合成一个 key
    rep = _merge_closure(candidates)
    for c in candidates:
        c.subject_key = rep.get(c.subject_key, c.subject_key)

    # 0b. **模型直接指认的冲突与字段关系单独分流**。
    # 它们不是「某个主体的角色候选」，不能进聚簇（聚簇是按「主体名+角色」
    # 算置信的，冲突没有主体名也没有角色）。分出来单独落冲突表。
    direct_conflicts = [c for c in candidates if c.conflict]
    normal = [c for c in candidates if not c.conflict]

    # 1. 按结论键聚簇
    clusters: dict[str, list[Candidate]] = {}
    for c in normal:
        clusters.setdefault(_candidate_key(c), []).append(c)

    # 2. 融合打分
    for key, group in clusters.items():
        subject_key, role = key.split("|", 1)
        sources = {c.source for c in group}
        # 基础分取该来源的最高基准，多源一致则加成
        base = max(EVIDENCE_BASE_CONFIDENCE.get(s, 0.6) for s in sources)
        # 组内实际最高置信也要参与（向量相似度会给出 0.6~0.85 的实数）
        observed = max(c.confidence for c in group)
        agree_bonus = EVIDENCE_AGREE_BONUS * max(0, len(sources) - 1)
        confidence = min(EVIDENCE_MAX_CONFIDENCE, max(base, observed) + agree_bonus)

        # **矛盾证据不加分**。同一结论下若有一路证据自己就说不确定
        # （低置信 / 明写"存在歧义"），说明这条路认为结论有争议，
        # 此时取**保守值**（各路里最低的那个），而不是让一致的路把分歧盖过去。
        # 金融场景下漏掉一条分歧的代价，远高于多送一次人工复核。
        cautious = [c.confidence for c in group if c.confidence < 0.7]
        if cautious:
            confidence = min(confidence, min(cautious))
        # 明写歧义的模型结论一律压到 0.7 以下，交人工
        if any(("歧义" in (c.detail or "") or "矛盾" in (c.detail or "")
                or "不一致" in (c.detail or "")) for c in group):
            confidence = min(confidence, 0.70)

        evidence: list[str] = []
        for c in group:
            for e in c.evidence:
                if e not in evidence:
                    evidence.append(e)
        # 结论针对的那条要素：同组内取第一条有 element_id 的
        element_id = next((c.element_id for c in group if c.element_id),
                          (group[0].evidence or [""])[0] if group[0].evidence else "")
        result.bindings.append({
            "subject_key": subject_key,
            "role": role,
            "confidence": confidence,
            "source": (EVIDENCE_RULE if EVIDENCE_RULE in sources else
                       EVIDENCE_EMBEDDING if EVIDENCE_EMBEDDING in sources
                       else EVIDENCE_LLM),
            "sources": sorted(sources),
            "evidence_refs": evidence,
            "element_id": element_id,
            "detail": next((c.detail for c in group if c.detail), ""),
        })

    # 3. 冲突检测：同一主体被指派了互斥角色
    by_subject: dict[str, list[dict]] = {}
    for b in result.bindings:
        by_subject.setdefault(b["subject_key"], []).append(b)
    conflicted_subjects: set[str] = set()
    for subject, binds in by_subject.items():
        roles = {b["role"] for b in binds if b["role"]}
        for a, bb in ROLE_EXCLUSIVE_GROUPS:
            if {a, bb} <= roles:
                names = sorted({s for s in roles})
                if {a, bb} == {"counterparty_buyer", "counterparty_seller"}:
                    # 自融信号：出让人与债务人是同一家 —— 应收账款融资里这是
                    # 最典型的虚假贸易手法，必须交人工，不能自动放行。
                    detail = (f"「{subject}」同时是本交易的卖方（出让人）与买方（债务人）。"
                              f"应收账款融资本应出让人与债务人是两家企业，"
                              f"归并为一家属于自融嫌疑，需人工核实交易背景真实性。")
                    ctype = "self_financing"
                else:
                    detail = (f"「{subject}」在候选证据里同时出现 {len(roles)} 个角色："
                               f"{'、'.join(names)}。这些角色按业务约束不得归并为同一主体。")
                    ctype = "role_conflict"
                result.conflicts.append({
                    "conflict_type": ctype,
                    "subject_key": subject,
                    "subject": f"主体「{subject}」被同时指派为互斥角色",
                    "detail": detail,
                    "entity_id": "",
                    "evidence_refs": [e for b in binds for e in b["evidence_refs"]],
                    "sources": sorted({s for b in binds for s in b["sources"]}),
                })
                conflicted_subjects.add(subject)
                break

    # 4. 待确认：置信不足
    for b in result.bindings:
        if b["subject_key"] in conflicted_subjects:
            continue
        if b["confidence"] < ALIGN_CONFIRM_THRESHOLD:
            result.pending.append({
                "subject_key": b["subject_key"],
                "role": b["role"],
                "confidence": b["confidence"],
                "reason": (f"综合置信 {b['confidence']:.0%} 低于阈值 "
                           f"{ALIGN_CONFIRM_THRESHOLD:.0%}，证据不足以判定归属"),
                "evidence_refs": b["evidence_refs"],
                "sources": b["sources"],
            })

    # 5. 同一要素被指派多个角色 → 也是冲突。
    #    这条比「主体多角色」更硬：同一条要素（同一份材料里的同一个字段）
    #    只能有一个角色归属，出现两个说明有一层判错了。
    by_element: dict[str, list[dict]] = {}
    for b in result.bindings:
        eid = b.get("element_id") or ""
        if eid:
            by_element.setdefault(eid, []).append(b)
    for eid, binds in by_element.items():
        roles = {b["role"] for b in binds if b["role"] and b["role"] != "unknown"}
        if len(roles) > 1:
            result.conflicts.append({
                "conflict_type": "role_conflict",
                "subject_key": binds[0]["subject_key"],
                "subject": f"要素「{eid}」被指派了多个角色",
                "detail": (f"同一条要素被判定为 {len(roles)} 个不同角色："
                           f"{'、'.join(sorted(roles))}。一条要素只能有一个角色归属，"
                           f"说明其中一层判错了。"),
                "entity_id": "",
                "evidence_refs": [e for b in binds for e in b["evidence_refs"]],
                "sources": sorted({s for b in binds for s in b["sources"]}),
            })

    # 6. 模型直接指认的冲突与字段关系 → 并入结果。
    #    「field_relation」（分期/汇总/拆分）不是矛盾，是**关系事实** ——
    #    它说明「这几张发票是同一笔的分期」，至于累计有没有超合同，
    #    那是 C1 那条确定性规则的事，不归这里判。
    for c in direct_conflicts:
        cf = c.conflict
        if cf.get("conflict_type") == "field_relation":
            continue                     # 关系事实不进冲突表（不是矛盾）
        # **口径误报过滤**：模型看到两个数不一样就报 field_mismatch，
        # 但「发票不含税金额 380万 vs 价税合计 429.4万」是**同一张发票的两个口径**，
        # 本来就不相等，不是数据冲突。这类误报挂到人工卡口上纯粹浪费审单员时间。
        # 命中口径等价组 → 降级为关系事实（记下来，但不拦人）。
        if cf.get("conflict_type") == "field_mismatch" \
                and _is_same_caliber(cf.get("evidence_refs") or [], inp):
            result.relations.append({
                "detail": (f"口径说明（不构成冲突）：{cf.get('detail') or c.detail}"),
                "evidence_refs": cf.get("evidence_refs") or c.evidence,
                "confidence": c.confidence,
            })
            continue
        result.conflicts.append({
            "conflict_type": cf.get("conflict_type") or "entity_mismatch",
            "subject_key": c.subject_key,
            "subject": cf.get("subject") or "跨单据要素不一致",
            "detail": cf.get("detail") or c.detail,
            "entity_id": "",
            "evidence_refs": cf.get("evidence_refs") or c.evidence,
            "sources": [c.source],
        })

    # 7. 字段关系事实单独收集（不判对错，只说明关系）
    relations = [c for c in direct_conflicts
                 if c.conflict.get("conflict_type") == "field_relation"]
    if relations:
        result.stats["relations"] = len(relations)
        result.relations = [
            {"detail": c.detail,
             "evidence_refs": c.evidence,
             "confidence": c.confidence}
            for c in relations
        ]

    result.stats = {
        **result.stats,
        "candidates": len(candidates),
        "entities": len({b["subject_key"] for b in result.bindings}),
        "bindings": len(result.bindings),
        "conflicts": len(result.conflicts),
        "pending": len(result.pending),
    }
    return result


# ============================================================================
# 6. 落库：写入归一化/对齐层
# ============================================================================

def persist_alignment(task_id: str, result: AlignResult) -> dict:
    """把裁决结果写入对齐层。

    **不碰 parsed_field** —— 原始识别结果层只读。
    """
    db.clear_bindings(task_id)

    # 主体归并：把归一后同名的绑定合并到一个实体
    by_subject: dict[str, list[dict]] = {}
    for b in result.bindings:
        by_subject.setdefault(b["subject_key"], []).append(b)

    entity_of: dict[str, str] = {}
    for subject, binds in by_subject.items():
        conflict = any(c.get("subject_key") == subject for c in result.pending)
        best = max(binds, key=lambda x: x["confidence"])
        evidence = sorted({e for b in binds for e in b["evidence_refs"]})
        eid = db.save_entity(task_id, {
            "canonical_name": _display_name(task_id, subject, binds),
            "entity_kind": "企业",
            "evidence": evidence,
            "confidence": best["confidence"],
            "source": best["source"],
        })
        entity_of[subject] = eid
        # **每条结论各自成行**：一个主体可能在合同、发票、物流单里各出现一次，
        # 三条都要有归属记录 —— 审计时才能看出「这个主体在哪些单据里出现过」。
        #
        # 定位字段用 element_id（结论本身针对的那条要素），**不能用 evidence[0]**：
        # 语义匹配/归并结论的 evidence 含别人的要素，按 evidence[0] 定位会
        # 把「这条要素」错记成「别人的字段」（实测踩过：seller 被记成 buyer 的字段）。
        for b in binds:
            mid, fname = _split_element_id(b.get("element_id") or "")
            if not mid:
                # LLM 的归并结论可能没带 element_id，退回 evidence 首条
                mid, fname = _split_element_id((b["evidence_refs"] or [""])[0])
            if not mid:
                continue
            db.save_binding(task_id, {
                "material_id": mid,
                "field_code": fname,
                "field_value": _raw_value(mid, fname),
                "entity_id": eid,
                "role": b["role"],
                "confidence": b["confidence"],
                "source": b["source"],
                "evidence_refs": b["evidence_refs"],
                "conflict": conflict,
            })

    for c in result.conflicts:
        db.save_conflict(task_id, {
            "conflict_type": c.get("conflict_type") or "entity_mismatch",
            "entity_id": entity_of.get(c.get("subject_key") or "") or c.get("entity_id"),
            "subject": c.get("subject") or "",
            "detail": c.get("detail") or "",
            "evidence_refs": c.get("evidence_refs") or [],
            "sources": c.get("sources") or [],
        })
    # 字段关系事实（分期/汇总/拆分）：落冲突表但用独立类型标记。
    # 它不是矛盾，是**关系** —— 复核时看到它要知道「这是模型判的关系，不是冲突」。
    for r in result.relations:
        db.save_conflict(task_id, {
            "conflict_type": "field_relation",
            "entity_id": "",
            "subject": (r.get("detail") or "跨单据要素关系").split("：")[0],
            "detail": r.get("detail") or "",
            "evidence_refs": r.get("evidence_refs") or [],
            "sources": [EVIDENCE_LLM],
            "status": "resolved",      # 关系事实不需要人裁决，直接视为已确认
        })
    # 待确认（置信不足）**不进冲突表** —— 冲突表是「真矛盾，要人裁决」。
    # 低置信走 pending 通道，由调用方决定降级还是拦人。
    # 但要留在库里（否则复核时看不到哪些项置信不足），用 status='pending' 区分。
    for p in result.pending:
        db.save_conflict(task_id, {
            "conflict_type": "low_confidence",
            "entity_id": entity_of.get(p.get("subject_key") or "") or "",
            "subject": f"主体「{p.get('subject_key')}」归属置信偏低",
            "detail": p.get("reason") or "",
            "evidence_refs": p.get("evidence_refs") or [],
            "sources": p.get("sources") or [],
            "status": "pending",
        })
    return {"entities": len(entity_of)}


def _split_element_id(element_id: str) -> tuple[str, str]:
    """要素ID "MAT-xxx#field_name" → (material_id, field_name)。"""
    if not element_id or "#" not in element_id:
        return "", ""
    mid, fname = element_id.split("#", 1)
    return mid, fname


def _display_name(task_id: str, subject_key: str, binds: list[dict]) -> str:
    """实体的展示名：**原文里出现最多的写法**，不是归一后的 key。

    归一后的「深圳市ABC供应链」是给机器比较用的，给人看必须是
    「深圳市ABC供应链有限公司」——审单员要能在自己的单据上找到这个名字。
    """
    counts: dict[str, int] = {}
    for b in binds:
        for ref in (b.get("evidence_refs") or []):
            mid, fname = _split_element_id(ref)
            raw = _raw_value(mid, fname) if mid else ""
            if raw:
                counts[raw] = counts.get(raw, 0) + 1
    if counts:
        # 出现次数最多；并列时取最长（通常是最完整的那种写法）
        return max(counts.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
    return subject_key or "未知主体"


def _raw_value(material_id: str, field_name: str) -> str:
    """按 material_id + field_name 回查原始识别值（不改写，原样取）。"""
    if not material_id or not field_name:
        return ""
    try:
        rows = db.list_fields(material_id)
    except Exception:                                  # noqa: BLE001
        return ""
    for r in rows:
        if r.get("field_name") == field_name:
            return r.get("field_value") or ""
    return ""
