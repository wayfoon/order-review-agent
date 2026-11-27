# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-08
# ============================================================

"""
锋卫 AI 审单 · 材料解析通道（基础设施层）
==========================================

**这一层只回答一个问题：这份文件里能读到哪些要素。**

放在图之外的原因：
  · 解析是 IO 密集的基础设施，不是编排逻辑，图节点只该调它、不该内嵌它；
  · 接口层（`/perception/materials/{id}/reparse`）要能单份重解析，
    不能为了重解析一张发票去跑一整张图。

通道 = 降级链，按成本从低到高排，前一级抽不到要素才降一级：
    txt/csv/xml  → 文本直读
    pdf          → PDF 文本层（pdfplumber） → OCR
    图片          → OCR

三条硬规矩（都是踩过的）：
  1. **桩只对演示材料生效**（storage_path 以 demo:// 开头）。真实文件抽不出要素
     就判「解析失败」，绝不返回一组看起来合理的假金额——假绿结论比报错危险。
  2. **单份材料总预算 30 秒**，超时即判失败，不占住图节点。
  3. **每级最多重试 1 次**，且只对异常重试；读到空文本直接降级，重试无意义。

留痕 `attempts` 逐级记录 (channel, ok, cost_ms, try, error)，排障时能直接看出
「是没装 OCR」还是「装了但识别不出来」。
"""

from __future__ import annotations

import pathlib
import re
import time

from agent import db

# ===========================================================================
# 解析通道：降级链 + 预算 + 留痕
# 通道按「成本从低到高」排：文本直读 → PDF 文本层 → OCR。
# 前一级抽不到要素才降级，绝不在任何一级编造要素。
# ===========================================================================
_TEXT_SUFFIX = {".txt", ".csv", ".xml"}
_PDF_SUFFIX = {".pdf"}
_IMAGE_SUFFIX = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}

ENGINE_VERSION = "v1"           # 解析引擎版本，与 sha256、通道一起构成增量幂等键
PARSE_BUDGET_SEC = 30.0      # 单份材料解析总预算：超时判失败，不占住图节点
_CHANNEL_RETRY = 1           # 每级通道额外重试次数（仅对异常，空结果直接降级）
OCR_MIN_CONFIDENCE = 0.75    # OCR 平均置信度门槛，低于此值视为不可用

CHANNEL_LABELS = {"txt": "文本通道", "pdf_text": "PDF 文本层",
                   "ocr": "OCR 识别", "stub": "演示桩"}


def _abs_path(storage_path: str):
    """原件绝对路径。内容寻址存 uploads/<前2位>/<sha><ext>，库内只存相对路径。"""
    return db.DATA_DIR / storage_path


def _read_text(storage_path: str | None) -> str:
    """文本通道：.txt/.csv/.xml 直读。读不到抛异常，由上层决定重试还是降级。"""
    if not storage_path or storage_path.startswith("demo://"):
        raise FileNotFoundError("无原件")
    path = _abs_path(storage_path)
    if not path.exists():
        raise FileNotFoundError(f"原件不在盘：{storage_path}")
    if path.suffix.lower() not in _TEXT_SUFFIX:
        raise ValueError(f"非文本格式：{path.suffix}")
    return path.read_text(encoding="utf-8", errors="ignore")


def _read_pdf(storage_path: str) -> tuple[str, int]:
    """PDF 文本层（pdfplumber）。

    扫描件没有文本层时返回 ("", 页数)——上层据此降级到 OCR，
    而不是拿空文本当归零要素。
    """
    path = _abs_path(storage_path)
    if not path.exists():
        raise FileNotFoundError(f"原件不在盘：{storage_path}")
    import pdfplumber                                  # 延迟导入：未装不影响文本通道
    texts: list[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            texts.append(page.extract_text() or "")
    return "\n".join(texts), len(texts)


def _ocr_ready() -> tuple[bool, str]:
    """OCR 可用性探测。装了就自动启用，没装就诚实报不可用（不假装识别成功）。"""
    try:
        import pytesseract                              # noqa: F401
        from PIL import Image                           # noqa: F401
    except Exception:                                   # noqa: BLE001
        return False, "OCR 组件未部署（pytesseract / Pillow 未安装）"
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
    except Exception as exc:                            # noqa: BLE001
        return False, f"OCR 引擎不可用（{type(exc).__name__}）"
    return True, ""


def _read_ocr(storage_path: str) -> tuple[str, float]:
    """OCR 通道：图片直读；PDF 逐页渲染后识别。返回 (文本, 平均置信度 0~1)。"""
    ok, why = _ocr_ready()
    if not ok:
        raise RuntimeError(why)
    import pytesseract
    from PIL import Image
    path = _abs_path(storage_path)
    if not path.exists():
        raise FileNotFoundError(f"原件不在盘：{storage_path}")

    def _ocr_image(img) -> tuple[str, float]:
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        words = [t for t in data.get("text", []) if t and str(t).strip()]
        confs = [float(c) for c in data.get("conf", []) if str(c) not in ("-1", "")]
        avg = (sum(confs) / len(confs) / 100.0) if confs else 0.0
        return " ".join(words), avg

    if path.suffix.lower() in _PDF_SUFFIX:
        import pdfplumber
        texts: list[str] = []
        confs: list[float] = []
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                t, c = _ocr_image(page.to_image(resolution=200).original)
                texts.append(t)
                confs.append(c)
        return "\n".join(texts), (sum(confs) / len(confs) if confs else 0.0)

    return _ocr_image(Image.open(str(path)))


def channel_chain(suffix: str) -> list[str]:
    """某格式的通道降级链。顺序即优先级。"""
    if suffix in _TEXT_SUFFIX:
        return ["txt"]
    if suffix in _PDF_SUFFIX:
        return ["pdf_text", "ocr"]
    if suffix in _IMAGE_SUFFIX:
        return ["ocr"]
    return []


def read_text_preview(storage_path: str | None, max_chars: int = 4000) -> tuple[str, str]:
    """给分类兜底用的正文摘录：真读原件，读不到就返回空 + 人话原因。

    与 parse_material 共用同一套通道（txt → PDF 文本层 → OCR），但只取前
    max_chars 字，避免把整份合同塞进提示词。**不调用桩、不编造内容**：
    演示材料没有原件，直接返回「无原件」，由调用方维持「待确认」。
    """
    if not storage_path or storage_path.startswith("demo://"):
        return "", "演示材料无原件"
    path = _abs_path(storage_path)
    if not path.exists():
        return "", f"原件不在盘：{storage_path}"
    suffix = path.suffix.lower()
    try:
        if suffix in _TEXT_SUFFIX:
            text = _read_text(storage_path)
        elif suffix in _PDF_SUFFIX:
            text, _ = _read_pdf(storage_path)
        elif suffix in _IMAGE_SUFFIX:
            text, _ = _read_ocr(storage_path)
        else:
            return "", f"不支持的格式：{suffix or '(无扩展名)'}"
    except Exception as exc:                            # noqa: BLE001
        return "", f"正文读取失败（{type(exc).__name__}: {exc}）"[:160]
    text = (text or "").strip()
    if not text:
        return "", "原件可读但未提取到文字（扫描件需 OCR）"
    return text[:max_chars], ""


def _extract_fields(text: str, mtype: str, doc_id: str) -> dict:
    """正则抽取：只抽该附件类型关心的要素，不做万能抽取。

    confidence 固定 0.99 —— 文本精确匹配，不是模型猜的。
    """
    fields: dict[str, dict] = {}
    for name, pat in _FIELD_PATTERNS.get(mtype, ()):
        m = re.search(pat, text)
        if not m:
            continue
        fields[name] = {
            "value": m.group(1).strip(),
            "confidence": 0.99,
            "evidence": {"doc_id": doc_id, "page": 1, "bbox": None,
                         "text": m.group(0)[:60]},
        }
    return fields


# 各附件类型关心的要素：(字段名, 正则)。只抽有业务含义的，不做万能抽取。
_FIELD_PATTERNS: dict[str, tuple[tuple[str, str], ...]] = {
    "contract": (
        ("contract_no",  r"合同编号[：:]\s*([A-Za-z0-9\-]+)"),
        ("amount",       r"应收账款金额（元）[：:]\s*([\d.,]+)"),
        ("sign_date",    r"签订日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("due_date",     r"付款到期日[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("counterparty", r"债务人名称[：:]\s*(\S+)"),
    ),
    "invoice": (
        ("invoice_no",  r"发票号码[：:]\s*(\d+)"),
        ("issue_date",  r"开票日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("amount",      r"金额（元）[：:]\s*([\d.,]+)"),
        ("tax_total",   r"价税合计（小写）[：:]\s*([\d.,]+)"),
        ("seller",      r"销售方名称[：:]\s*(\S+)"),
        ("buyer",       r"购买方名称[：:]\s*(\S+)"),
    ),
    "oa_approval": (
        ("approval_no", r"审批单号[：:]\s*([A-Za-z0-9\-]+)"),
        ("amount",      r"申请金额（元）[：:]\s*([\d.,]+)"),
        ("apply_date",  r"申请日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("conclusion",  r"最终审批结论[：:]\s*(\S+)"),
    ),
    "confirmation": (
        ("confirm_no",   r"编号[：:]\s*([A-Za-z0-9\-]+)"),
        ("amount",       r"金额为人民币\s*([\d.,]+)\s*元"),
        ("confirm_date", r"确认日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("promise_date", r"承诺于\s*(\d{4}-\d{2}-\d{2})"),
    ),
    "zhongdeng": (
        ("query_no",   r"查询流水号[：:]\s*([A-Za-z0-9\-]+)"),
        ("query_date", r"查询日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("reg_status", r"登记状态[：:]\s*(\S+)"),
        ("reg_no",     r"登记编号[：:]\s*([A-Za-z0-9\-]+)"),
    ),
    "credit_report": (
        ("report_no",      r"报告编号[：:]\s*([A-Za-z0-9\-]+)"),
        ("query_date",     r"查询日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("credit_balance", r"未结清信贷余额（元）[：:]\s*([\d.,]+)"),
        ("overdue",        r"当前逾期金额[：:]\s*([\d.,]+)"),
    ),
    "customs": (
        ("customs_no",   r"海关编号[：:]\s*(\d+)"),
        ("declare_date", r"申报日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("trade_mode",   r"贸易方式[：:]\s*(\S+)"),
        ("total_usd",    r"总价（美元）[：:]\s*([\d.,]+)"),
    ),
    "logistics": (
        ("waybill_no", r"运单号[：:]\s*([A-Za-z0-9\-]+)"),
        ("ship_date",  r"托运日期[：:]\s*(\d{4}-\d{2}-\d{2})"),
        ("freight",    r"运费（元）[：:]\s*([\d.,]+)"),
        ("receiver",   r"收货方[：:]\s*(\S+)"),
    ),
}

# 内部字段编码 → 审单员看得懂的中文名，反馈清单里不暴露 invoice_no 这类编码
_FIELD_LABELS = {
    "contract_no": "合同编号", "amount": "应收账款金额", "sign_date": "签订日期",
    "due_date": "付款到期日", "counterparty": "债务人名称",
    "invoice_no": "发票号码", "issue_date": "开票日期", "tax_total": "价税合计",
    "seller": "销售方名称", "buyer": "购买方名称",
    "approval_no": "审批单号", "apply_date": "申请日期", "conclusion": "审批结论",
    "confirm_no": "确权函编号", "confirm_date": "确认日期", "promise_date": "承诺付款日",
    "query_no": "查询流水号", "query_date": "查询日期",
    "reg_status": "登记状态", "reg_no": "登记编号",
    "report_no": "报告编号", "credit_balance": "未结清信贷余额", "overdue": "当前逾期金额",
    "customs_no": "海关编号", "declare_date": "申报日期", "trade_mode": "贸易方式",
    "total_usd": "总价（美元）", "waybill_no": "运单号", "ship_date": "托运日期",
    "freight": "运费", "receiver": "收货方",
}


def parse_material(doc: dict, mtype: str) -> tuple[dict, str, list[dict], str]:
    """按通道降级链解析，返回 (要素, 命中的通道, 尝试留痕, 失败说明)。

    通道选择：
      · 演示材料（storage_path 以 demo:// 开头，本来就没有原件）→ 桩，
        返回一组固定要素让演示链路跑通。**桩只对演示材料生效**，
        真实文件哪怕叫「合同_xxx.pdf」也休想拿到这组假值。
      · 真实文件按扩展名排降级链：
          txt/csv/xml → 文本直读
          pdf        → PDF 文本层 → OCR（扫描件没有文本层时的唯一出路）
          图片        → OCR
      · 全链抽不到要素 → 返回空 + 人话原因，上层置「解析失败」进补件/转人工。

    最后这条是关键：真实文件抽不出内容时宁可判失败，也不允许编出一组看起来
    合理的金额与日期——那种假绿结论比报错危险得多。

    留痕 attempts 逐级记录 (channel, ok, cost_ms, error)，排障时能直接看出
    「是没装 OCR」还是「装了但识别不出来」。
    """
    doc_id = doc.get("doc_id") or "unknown"
    storage = str(doc.get("storage_path") or "")
    attempts: list[dict] = []

    if storage.startswith("demo://"):
        if doc.get("demo") == "parse_fail":
            return ({}, "stub",
                    [{"channel": "stub", "ok": False, "cost_ms": 0,
                      "error": "演示场景：模拟解析失败"}],
                    "演示材料模拟解析失败")
        # 桩通道：演示材料没有原件，返回一组固定要素让下游能跑通
        return ({
            "amount":       {"value": "3800000.00", "confidence": 0.96,
                             "evidence": {"doc_id": doc_id, "page": 1,
                                          "bbox": [120, 340, 380, 372]}},
            "trade_date":   {"value": "2026-11-02", "confidence": 0.93,
                             "evidence": {"doc_id": doc_id, "page": 1,
                                          "bbox": [410, 210, 520, 240]}},
            "counterparty": {"value": "深圳某某新能源科技有限公司", "confidence": 0.88,
                             "evidence": {"doc_id": doc_id, "page": 1,
                                          "bbox": [90, 180, 420, 208]}},
        }, "stub", [{"channel": "stub", "ok": True, "cost_ms": 1, "error": ""}], "")

    suffix = pathlib.PurePosixPath(storage).suffix.lower()
    chain = channel_chain(suffix)
    if not chain:
        label = suffix.lstrip(".").upper() or "该格式"
        return ({}, "", [],
                f"暂不支持 {label} 格式（当前支持 txt/csv/xml/pdf 与常见图片）")

    deadline = time.monotonic() + PARSE_BUDGET_SEC
    notes: list[str] = []
    for channel in chain:
        label = CHANNEL_LABELS.get(channel, channel)
        for attempt_no in range(_CHANNEL_RETRY + 1):
            if time.monotonic() >= deadline:
                attempts.append({"channel": channel, "ok": False, "cost_ms": 0,
                                 "try": attempt_no + 1,
                                 "error": f"超出 {int(PARSE_BUDGET_SEC)} 秒解析预算"})
                notes.append(f"解析超时（{int(PARSE_BUDGET_SEC)} 秒预算用尽）")
                return {}, "", attempts, "；".join(notes)

            t0 = time.monotonic()
            try:
                if channel == "txt":
                    text = _read_text(storage)
                elif channel == "pdf_text":
                    text, _pages = _read_pdf(storage)
                else:
                    text, conf = _read_ocr(storage)
                    if not text.strip():
                        raise RuntimeError("未识别到任何文字")
                    if conf < OCR_MIN_CONFIDENCE:
                        raise RuntimeError(
                            f"识别置信度 {conf:.0%} 低于阈值 {OCR_MIN_CONFIDENCE:.0%}")
            except Exception as exc:                   # noqa: BLE001
                cost = int((time.monotonic() - t0) * 1000)
                msg = f"{type(exc).__name__}: {exc}" if not isinstance(exc, RuntimeError) \
                    else str(exc)
                attempts.append({"channel": channel, "ok": False, "cost_ms": cost,
                                 "try": attempt_no + 1, "error": msg[:180]})
                if attempt_no < _CHANNEL_RETRY and time.monotonic() < deadline:
                    continue                            # IO 抖动：同级重试一次
                notes.append(f"{label}不可用（{msg[:70]}）")
                break

            cost = int((time.monotonic() - t0) * 1000)
            fields = _extract_fields(text, mtype, doc_id)
            if fields:
                attempts.append({"channel": channel, "ok": True, "cost_ms": cost,
                                 "try": attempt_no + 1, "error": ""})
                return fields, channel, attempts, ""
            why = ("未识别到任何文字" if not text.strip()
                   else "读到文字但未匹配到关键要素")
            attempts.append({"channel": channel, "ok": False, "cost_ms": cost,
                             "try": attempt_no + 1, "error": why})
            notes.append(f"{label}：{why}")
            break                                      # 空结果同级重试无意义，直接降级

    return {}, "", attempts, ("；".join(notes) or "解析失败")
