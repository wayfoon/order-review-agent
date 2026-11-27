# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-07
# ============================================================

"""
锋卫 AI 审单 · 内嵌库（登记 / 感知层落地）
==========================================

为什么用 SQLite 而不是 H2
--------------------------
本后端是 Python（LangGraph Server）。H2 是 Java 嵌入式库，Python 访问需要
JDBC 桥接（jaydebeapi + JPype + 本机 JDK + h2*.jar），与「尽量最小化」冲突。
SQLite 同为**嵌入式、单文件、零外部服务**的关系库，Python 标准库自带。
下面的 DDL 按 H2 习惯书写（每列显式类型、主键显式声明），日后若确需换 H2，
只改本文件的 connect() 与 placeholders，上层节点代码不动。

目录约定
--------
    order-review-agent/data/order_review.db     库文件
    order-review-agent/data/uploads/ab/abcd...  原始文件（内容寻址，sha256 前两位分桶）

**附件唯一来源**：前端对话框上传 → POST /perception/upload → 落 data/uploads/。
项目根下的 `附件/` 只是给人手工挑选、拖进对话框的**样例素材**，
运行时代码（src/）绝不扫描、读取该目录；解析只读 upload_material.storage_path
指向的落库副本。demo:// 是演示桩占位，不读任何磁盘文件。

七类表（1 拆成 1a+1b，另加若干辅助表）
--------------------------------------
    0.  db_dictionary       数据字典     全库表名/字段名的中文注释（SQLite 无 COMMENT ON 的替代）
    1a. checklist_version   模板版本头   一版一行，发布后不可变，active 版禁止改
    1b. checklist_item      清单项       **item 就是附件类型**，按三元组匹配，带条件触发
    ── 1a + 1b 合起来才是「材料清单模板」──
    2.  review_task         任务主表     申请单维度，锁模板版本 + 业务标签 + 生命周期状态
    2b. review_snapshot     轮次快照     一轮一行，固化证据/规则/实体/冲突/回执/版本（永久保留）
    3.  upload_material     上传材料表   文件元数据 + 当前状态
    3b. material_status_log 状态留痕     每次状态变更一行，可回溯「谁在什么时候改的」
    4.  parsed_field        结构化要素表 字段值 + 原文位置
    5.  check_result        校验结果表   五态结论 + 依据材料 + 触发原因（按轮留档，不覆盖）

字段注释怎么维护
----------------
SQLite 没有 `COMMENT ON`，注释挂不到表上。这里做双轨：
  · DDL 里每张表、每个字段都写行内 `--` 注释，看结构时直接可见；
  · 同一份注释再以数据形式存进 `DICTIONARY`，init_db() 刷进 `db_dictionary` 表，
    于是可以 `SELECT ... FROM db_dictionary` 查，也能自动生成
    `docs/数据库数据字典.md`（脚本 `scripts/gen_dict.py`）。
**加字段必须同步改 DICTIONARY**，否则 check_dictionary() 会报差异。

三个口径，写死在设计里，不要改回去
----------------------------------
（一）**清单项 item 就是附件类型，不是业务概念。**
    模板说「要传发票」，材料分类结果也必须是 invoice，两边同一个编码，校验才能
    直接相等比对。模板由后台配置，不在代码里硬编码业务规则。
（二）**材料状态只描述这份材料自己走到哪一步，不承载齐套结论。**
    状态有：已上传 / 已分类 / 已解析 / 解析失败 / 待确认 / 已失效。
    「齐套 / 缺失 / 无效 / 不适用」是**校验结果表**的结论，不是材料状态。
    「已失效」是材料自己的生命周期态——被同类更新版本取代，不再作为齐套依据；
    它与结论表的「无效」（解析失败/要素缺/主体不符）不同：前者是"被顶替"，后者是"本身不合格"。
    一份材料解析成功后状态是「已解析」，它齐不齐套取决于模板要不要它——两件事，两张表。
（三）**样例素材目录不是附件来源。**
    `附件/` 里的文件只供人工挑选后拖进对话框，程序不主动读。
    程序读到的一切附件都来自前端上传，路径由 storage_path 给出。
（四）**结论按轮留档，历史不再覆盖。**
    `check_result` 唯一键是 (task_id, round_no, item)：补件重审/重新评判各写新一轮，
    旧轮结论不删；轮次计数记在 `review_task.check_round`。材料状态沿革另写 `material_status_log`，
    以 material_id 为主体、冗余 task_id 便于按本次任务审计；旧版被同类新版取代时标「已失效」。

（五）**一个任务多个轮次，一轮一个 thread + 一份 snapshot。**
    `task_id` 是唯一业务主键、终身不变；`run_id` 严格等于 task_id（图内查库锚点，绝不 encode 轮次，
    也不许拿 thread_id 兜底）。`review_task.active_thread_id` 指向当前唯一活跃 thread（并发闸），
    `review_snapshot` 每轮一行记 thread_id + 版本组合，永久保留不删；旧轮 thread 打 readonly 只读。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from agent import config

# ============================================================================
# 0. 路径与常量
# ============================================================================

ROOT = Path(__file__).resolve().parents[2]          # src/agent/db.py → order-review-agent
DATA_DIR = Path(os.getenv("ORDER_REVIEW_DATA_DIR", str(ROOT / "data")))
DB_PATH = Path(os.getenv("ORDER_REVIEW_DB", str(DATA_DIR / "order_review.db")))
UPLOAD_DIR = DATA_DIR / "uploads"

# 版本流水：当前生效 + 两个历史版本（历史任务按建单时锁定的版本回溯）。
# 改模板口径必须发新版，不许就地改 active 版——否则历史单的「当时要不要这份材料」就查不清了。
CHECKLIST_VERSION = "CL-2026.11.3"      # 当前生效：合同、发票必传，其余可选
PRIOR_VERSION = "CL-2026.11.2"          # 已停用：六项固定必传
LEGACY_VERSION = "CL-2026.11.1"         # 已停用：初版

# 材料状态机：只表示「这份材料处理到哪一步」
ST_UPLOADED = "已上传"
ST_CLASSIFIED = "已分类"
ST_PARSED = "已解析"
ST_PARSE_FAILED = "解析失败"
ST_UNCERTAIN = "待确认"
ST_SUPERSEDED = "已失效"          # 被同类更新版本取代，留档但不作齐套依据（≠结论表的「无效」）
MATERIAL_STATUSES = (ST_UPLOADED, ST_CLASSIFIED, ST_PARSED,
                     ST_PARSE_FAILED, ST_UNCERTAIN, ST_SUPERSEDED)

# 校验结论五态：齐套 / 缺失 / 无效 / 待确认 / 不适用
CONCL_OK = "齐套"
CONCL_MISSING = "缺失"
CONCL_INVALID = "无效"
CONCL_UNCERTAIN = "待确认"
CONCL_NA = "不适用"

# 业务标签：库里存英文码（cross_border），回显给审单员一律转中文。
# 新增条件必传项时在这里补一行，别让编码漏到界面和会话消息里。
TAG_LABELS = {
    "cross_border": "跨境交易",
    "goods_flow": "货物流",
}


def tag_label(tag: str) -> str:
    """标签编码 → 中文；未登记的标签原样返回，避免吞掉新配置。"""
    key = str(tag or "").strip()
    return TAG_LABELS.get(key, key)


def tag_labels(tags) -> list[str]:
    return [tag_label(t) for t in _normalize_tags(tags)]


# 允许上传的扩展名（最小白名单，避免把可执行文件当材料收进来）
ALLOWED_EXT = {".pdf", ".ofd", ".xml", ".jpg", ".jpeg", ".png", ".tif", ".tiff",
               ".doc", ".docx", ".xls", ".xlsx", ".txt", ".csv"}

MAX_FILE_MB = 20

# ============================================================================
# 1. 表结构
# ============================================================================

DDL = """
-- ===========================================================================
-- 0. 库自述（数据字典）：SQLite 没有 COMMENT ON，注释挂不到表上，
--    于是把注释变成数据——一表一行 + 一列一行，用 SQL 就能查出中文说明：
--        SELECT table_name, column_name, comment FROM db_dictionary
--         WHERE table_name = 'checklist_item';
--    内容由本文件的 DICTIONARY 常量灌入，init_db() 每次幂等刷新；
--    check_dictionary() 会核对表结构与注释是否一一对应。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS db_dictionary (
    table_name    TEXT NOT NULL,               -- 表名
    column_name   TEXT NOT NULL DEFAULT '*',   -- 列名；'*' 这一行是表级说明
    data_type     TEXT,                        -- 数据类型（从 PRAGMA table_info 自动取）
    is_nullable   TEXT,                        -- 是否可空 YES/NO（同上，自动取）
    default_value TEXT,                        -- 默认值（同上，自动取）
    comment       TEXT NOT NULL,               -- 中文注释
    PRIMARY KEY (table_name, column_name)
);

-- ===========================================================================
-- 1a. 材料清单模板 · 版本头
--     一版一行。status=active 的版本禁止 UPDATE，只能发新版，
--     否则「历史任务回溯当时口径」就是假的。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS checklist_version (
    version        TEXT PRIMARY KEY,       -- 模板版本号，如 CL-2026.11.2
    name           TEXT NOT NULL,          -- 模板名称，如 应收账款融资清单
    status         TEXT NOT NULL DEFAULT 'draft',  -- 版本状态 draft/active/retired
    effective_from TEXT,                   -- 生效日期 YYYY-MM-DD
    published_by   TEXT,                   -- 发布人
    published_at   TEXT,                   -- 发布时间
    note           TEXT                    -- 变更说明
);

-- ===========================================================================
-- 1b. 材料清单模板 · 清单项
--     item 即附件类型（与 upload_material.material_type 同一套编码）。
--     三元组用 * 通配；同一 item 可配多行，靠「精确度」选最匹配的一条。
--     这两张表（1a+1b）合起来就是「材料清单模板」。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS checklist_item (
    rule_id      INTEGER PRIMARY KEY AUTOINCREMENT,  -- 自增主键，同时作同分时的优先级（大者胜）
    version      TEXT    NOT NULL,         -- 所属模板版本号，外键 → checklist_version.version
    item         TEXT    NOT NULL,         -- 清单项编码 = 附件类型编码，如 invoice
    label        TEXT    NOT NULL,         -- 清单项展示名，如 发票
    product      TEXT    NOT NULL DEFAULT '*',   -- 适用产品类型，* 为通配
    structure    TEXT    NOT NULL DEFAULT '*',   -- 适用交易结构，* 为通配
    stage        TEXT    NOT NULL DEFAULT '*',   -- 适用融资阶段，* 为通配
    required     INTEGER NOT NULL DEFAULT 1,     -- 必传级别 1=固定必传 2=可选 0=条件必传
    min_count    INTEGER NOT NULL DEFAULT 1,     -- 最少份数，发票要 N 张就填 N
    trigger_tags TEXT,                     -- JSON 数组，条件必传的触发标签，如 ["cross_border"]
    critical_fields TEXT,                  -- JSON 数组，该类型必须抽到的要素编码；缺任一项判无效
    sort_no      INTEGER NOT NULL DEFAULT 0,     -- 展示排序号，小者在前
    FOREIGN KEY (version) REFERENCES checklist_version(version)
);

CREATE INDEX IF NOT EXISTS ix_ci_version ON checklist_item (version, item);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ci_rule
    ON checklist_item (version, item, product, structure, stage);

-- ===========================================================================
-- 2. 任务主表（申请单）：一张申请单一行
-- ===========================================================================
CREATE TABLE IF NOT EXISTS review_task (
    task_id            TEXT PRIMARY KEY,   -- 任务号 / 申请单号，如 TASK-20261125-001，业务主键终身不变
    org_id             TEXT,               -- 申请机构编号
    product            TEXT,               -- 产品类型，如 应收账款融资（决定用哪版清单）
    structure          TEXT,               -- 交易结构，如 应收账款转让
    stage              TEXT,               -- 融资阶段，如 融资放款前
    tags               TEXT,               -- JSON 数组，业务标签，条件必传项的触发依据
    checklist_version  TEXT NOT NULL,      -- 建单时锁定的清单模板版本号，历史回溯用
    completeness_status TEXT,              -- 整体齐套状态 齐套/不齐套；NULL=尚未校验
    check_round        INTEGER NOT NULL DEFAULT 0,  -- 当前轮次；补件重审/重评判 +1
    status             TEXT NOT NULL DEFAULT 'draft', -- 生命周期：draft/running/gate_checklist/gate_align/gate_approve/supplement/manual/archived
    verdict            TEXT,               -- 审结结论：通过/驳回/未审结；与 status 正交
    active_thread_id   TEXT,               -- 当前唯一活跃 thread（并发闸）；NULL=当前无运行中的轮
    snapshot_id        TEXT,               -- 最新一轮快照号 → review_snapshot.snapshot_id
    created_at         TEXT NOT NULL,      -- 建单时间
    updated_at         TEXT NOT NULL       -- 最后更新时间
);

-- ===========================================================================
-- 2b. 轮次快照：一轮一行，永久保留不删。
--     一轮 = 一个 thread + 一份 snapshot。证据/规则/实体/冲突/回执/版本全部固化，
--     用于「规则升级前后逐轮对比」与「旧 thread 只读归档后仍能还原当时证据」。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS review_snapshot (
    snapshot_id      TEXT PRIMARY KEY,     -- 快照号，如 SNAP-xxxx
    task_id          TEXT NOT NULL,        -- 所属任务号 → review_task.task_id（终身不变的锚点）
    round_no         INTEGER NOT NULL,     -- 第几轮，与 review_task.check_round 同号
    thread_id        TEXT,                 -- 本轮 LangGraph thread_id（旧轮只读归档）
    trigger          TEXT,                 -- 本轮触发原因：initial 首轮 / supplement 补件 / rerun 重评判
    reason           TEXT,                 -- 触发说明（rerun 必填）
    status           TEXT,                 -- 本轮结束时的 status
    verdict          TEXT,                 -- 本轮审结结论：通过/驳回/未审结
    material_ids     TEXT,                 -- JSON 数组，本轮参与的材料号
    fields           TEXT,                 -- JSON，本轮要素（state.fields）
    consistency      TEXT,                 -- JSON，C1~C5 硬核对结果（state.consistency）
    entities         TEXT,                 -- JSON，理解层归并后的实体
    bindings         TEXT,                 -- JSON，要素-实体绑定
    conflicts        TEXT,                 -- JSON，语义对齐冲突
    hit_rules        TEXT,                 -- JSON，Drools 命中规则
    receipts         TEXT,                 -- JSON，写操作回执
    gate_log         TEXT,                 -- JSON，三个卡口回执（操作人/时间/结论）
    versions         TEXT,                 -- JSON，流程/规则库/解析器/对齐配置/清单模板版本组合
    created_at       TEXT NOT NULL,        -- 固化时间
    FOREIGN KEY (task_id) REFERENCES review_task(task_id),
    UNIQUE (task_id, round_no)
);

CREATE INDEX IF NOT EXISTS ix_snap_task ON review_snapshot (task_id, round_no);

-- ===========================================================================
-- 3. 上传材料表：登记的落点
--    status 只描述这份材料自身走到哪一步，不承载齐套结论（见文件头口径二）。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS upload_material (
    material_id    TEXT PRIMARY KEY,       -- 材料号，如 MAT-xxxx
    task_id        TEXT NOT NULL,          -- 所属任务号，外键 → review_task.task_id
    filename       TEXT NOT NULL,          -- 原始文件名（分类的第一信源）
    ext            TEXT,                   -- 扩展名（小写，含点）
    mime           TEXT,                   -- MIME 类型，如 text/plain
    size_bytes     INTEGER NOT NULL DEFAULT 0,   -- 文件字节数
    sha256         TEXT NOT NULL,          -- 内容哈希，去重与内容寻址依据
    storage_path   TEXT,                   -- 相对 data/ 的存储路径；演示数据为 demo://doc_id
    uploader       TEXT,                   -- 上传人
    uploaded_at    TEXT NOT NULL,          -- 上传时间（「多份同类取最新」的排序依据）
    source         TEXT NOT NULL DEFAULT 'upload',   -- 来源 upload=真实上传 demo=演示数据
    material_type  TEXT,                   -- 材料类型 = 清单项 item 编码，如 invoice；NULL=待确认
    confidence     REAL,                   -- 分类置信度 0~1（文件名命中 0.90，人工指定 1.0）
    status         TEXT NOT NULL DEFAULT '已上传',   -- 材料状态 已上传/已分类/已解析/解析失败/待确认/已失效
    parse_attempts TEXT,                   -- 解析尝试留痕：JSON 数组 [{channel,ok,cost_ms,error}]
    FOREIGN KEY (task_id) REFERENCES review_task(task_id)
);

-- 同一任务内同内容只算一份（重复上传识别为同一材料）
CREATE UNIQUE INDEX IF NOT EXISTS ux_material_task_sha
    ON upload_material (task_id, sha256);

CREATE INDEX IF NOT EXISTS ix_material_task
    ON upload_material (task_id, material_type, status);

-- ===========================================================================
-- 3b. 材料状态留痕：每次状态变更一行，可回溯「谁在什么时候因为什么改的」
--     留痕按材料归档（material_id 是主体），同时冗余 task_id 便于按本次任务审计。
--     结论只在 check_result 存最新一轮；这里存材料的完整状态沿革，两者不互相覆盖。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS material_status_log (
    log_id      INTEGER PRIMARY KEY AUTOINCREMENT,  -- 自增主键，同时是时间顺序
    material_id TEXT NOT NULL,             -- 材料号，外键 → upload_material.material_id
    task_id     TEXT,                      -- 所属任务号（冗余，便于按单审计留痕）
    from_status TEXT,                      -- 变更前状态；首次入库为 NULL
    to_status   TEXT NOT NULL,             -- 变更后状态
    reason      TEXT,                      -- 变更原因，如 文件名命中 / 解析成功 / 通道报错
    operator    TEXT,                      -- 操作者 system=系统 / 人名=人工标注
    changed_at  TEXT NOT NULL,             -- 变更时间
    FOREIGN KEY (material_id) REFERENCES upload_material(material_id)
);

CREATE INDEX IF NOT EXISTS ix_msl_material ON material_status_log (material_id, log_id);

-- ===========================================================================
-- 4. 结构化要素表：解析阶段写入，带原文位置便于审计
-- ===========================================================================
CREATE TABLE IF NOT EXISTS parsed_field (
    material_id  TEXT NOT NULL,            -- 材料号，外键 → upload_material.material_id
    field_name   TEXT NOT NULL,            -- 字段名，如 合同金额
    field_value  TEXT,                     -- 字段值（统一按文本存，便于留原样）
    confidence   REAL,                     -- 抽取置信度 0~1
    page         INTEGER,                  -- 原文页码，从 1 开始
    bbox         TEXT,                     -- 原文位置框，JSON 数组字符串
    channel      TEXT,                     -- 解析通道，如 txt/pdfplumber/ocr
    engine_version TEXT,                   -- 解析引擎版本，(sha256, engine_version) 作增量幂等键
    parsed_at    TEXT,                     -- 解析时间
    PRIMARY KEY (material_id, field_name),
    FOREIGN KEY (material_id) REFERENCES upload_material(material_id)
);

-- ===========================================================================
-- 5. 校验结果表：五态结论。缺失与无效分开记（处理动作不同）。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS check_result (
    check_id         TEXT PRIMARY KEY,     -- 校验记录号，如 CHK-xxxx
    task_id          TEXT NOT NULL,        -- 所属任务号
    item             TEXT NOT NULL,        -- 清单项编码 = 附件类型，如 invoice
    conclusion       TEXT NOT NULL,        -- 结论 齐套/缺失/无效/待确认/不适用
    template_version TEXT NOT NULL,        -- 本次判定依据的模板版本号
    material_id      TEXT,                 -- 依据材料号（同类多份时取最新那份）
    trigger_reason   TEXT,                 -- 为什么必传 / 为什么不适用，可直接回显给审单员
    reason           TEXT,                 -- 结论的具体原因
    suggest          TEXT,                 -- 处理建议
    round_no         INTEGER NOT NULL DEFAULT 1,   -- 第几轮（补件重审/重评判 +1）；按轮留档，与 review_task.check_round 同号
    checked_at       TEXT NOT NULL         -- 校验时间
);

-- 按轮留档：（task_id, round_no, item）唯一。老库从覆盖写迁移时先删掉旧的
-- ux_check_task_item 再建 ux_check_task_item_round（见 _migrate），避免撞 UNIQUE。
CREATE INDEX IF NOT EXISTS ix_check_task ON check_result (task_id, round_no, item);

-- ===========================================================================
-- 7. 本地账号：客户内网没有 4A/OAuth2 时的最小可用身份源
--    token 只存 sha256，库被拷走也拿不到明文；角色只做粗粒度区分（审批权）。
--    接上客户 4A 后这张表可整体停用（auth.py 换校验实现即可，节点侧不用改）。
-- ===========================================================================
CREATE TABLE IF NOT EXISTS local_user (
    user_id    TEXT PRIMARY KEY,           -- 用户号，如 u-baite
    name       TEXT NOT NULL,              -- 显示名，写进审批留痕
    role       TEXT NOT NULL DEFAULT 'reviewer',  -- reviewer 审单员 / approver 审批人 / admin 管理员
    token_hash TEXT NOT NULL,              -- sha256(token)，不存明文
    disabled   INTEGER NOT NULL DEFAULT 0, -- 1 = 停用（离职/换岗），保留账号不删
    created_at TEXT NOT NULL               -- 建号时间
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_local_user_token ON local_user (token_hash);

-- ===========================================================================
-- 8. 卡口登记表：把「图上正在等谁批」这件事外置成数据
--    为什么要外置：interrupt 是图内部状态，外部既看不到「有哪些卡口在等」，
--    也无法超时推进（LangGraph 没有「超时自动 resume」的原语，图只能被动等
--    command）。所以卡口一开就落一行，超时 worker 扫这张表，清单面板也读这张表，
--    不再靠遍历 thread 猜。
--    status: pending 待处理 / processing 已被 worker 抢到 / approved 已放行 /
--            rejected 已驳回 / timeout 超时自动了结 / withdrawn 已撤回
-- ===========================================================================
CREATE TABLE IF NOT EXISTS pending_gate (
    gate_id       TEXT PRIMARY KEY,        -- 卡口号，如 PG-xxxx
    task_id       TEXT,                    -- 任务号（冗余，便于按单查「卡在哪」）
    thread_id     TEXT NOT NULL,           -- 会话号（超时推进要按它 resume）
    node          TEXT NOT NULL,           -- 卡口所在节点 id
    action        TEXT NOT NULL,           -- confirm_checklist / approve_write
    requested_at  TEXT NOT NULL,           -- 开始等待时间
    deadline_at   TEXT NOT NULL,           -- 到期时间（= requested_at + sla_hours）
    sla_hours     REAL NOT NULL,           -- SLA 时长（小时），配置化
    status        TEXT NOT NULL DEFAULT 'pending',  -- 见上方状态说明
    operator_id   TEXT,                    -- 了结人账号（认证身份）
    operator_name TEXT,                    -- 了结人姓名
    resolved_at   TEXT,                    -- 了结时间
    reminded_at   TEXT,                    -- 最近一次催办时间（二期用）
    note          TEXT                     -- 备注：超时原因 / 推进失败原因
);

CREATE INDEX IF NOT EXISTS ix_gate_status ON pending_gate (status, deadline_at);
CREATE INDEX IF NOT EXISTS ix_gate_thread ON pending_gate (thread_id, status);
CREATE INDEX IF NOT EXISTS ix_gate_task ON pending_gate (task_id, status);

-- ===========================================================================
-- 9. 语义对齐层：理解层的落点（**独立层，不回写 parsed_field**）
-- ---------------------------------------------------------------------------
-- 为什么单独开一层，而不是就地改 parsed_field：
--   parsed_field 是**原始识别结果层**，装的是「这份材料上原文写了什么」。
--   理解层做的是**归一化/对齐**：把各单据的字段对齐到同一笔业务的同一语义基准上，
--   这是**推断**，不是原文。改写 parsed_field 会让「原文是什么」永久丢失，
--   审计时无法回查模型到底基于什么证据做的判断。
--   所以：原始层永久保留只读，推断结果另存一张表。两者靠 material_id + field_name 关联。
--
-- 四张表：
--   9a. biz_entity        业务实体表       —— 「A贸易有限公司」这个企业实体
--   9b. element_binding   要素归属映射表   —— 某要素属于哪个实体、扮演什么角色
--   9c. align_conflict    语义冲突表       —— 对不齐的地方，交给人裁决
--   9d. align_rule        对齐规则配置表   —— 第一层规则硬约束，配置化不硬编码
-- ===========================================================================
CREATE TABLE IF NOT EXISTS biz_entity (
    entity_id     TEXT PRIMARY KEY,        -- 实体号，如 ENT-xxxx（任务内唯一）
    task_id       TEXT NOT NULL,           -- 所属任务号
    canonical_name TEXT NOT NULL,          -- 归一后的规范名（证据里出现最多的写法）
    entity_kind   TEXT,                    -- 企业/个人/组织，未判定时为空
    uscc          TEXT,                    -- 统一社会信用代码（抽到才有）
    evidence      TEXT,                    -- JSON 数组：支撑该实体的要素引用
    confidence    REAL NOT NULL DEFAULT 0, -- 实体级置信度（裁决器融合打分结果）
    source        TEXT,                    -- 主要证据来源 rule_match/semantic_embedding/llm_reasoning
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_entity_task ON biz_entity (task_id);

-- ===========================================================================
-- 10. 要素归属映射表：理解层的核心产出
--     一行 = 「某个材料的某个字段，归属于哪个实体、扮演什么语义角色」
--     role 取值见 review_defs.BUSINESS_ROLES（applicant / counterparty_buyer …）
-- ===========================================================================
CREATE TABLE IF NOT EXISTS element_binding (
    binding_id    TEXT PRIMARY KEY,        -- 映射号，如 BIND-xxxx
    task_id       TEXT NOT NULL,           -- 所属任务号
    material_id   TEXT NOT NULL,           -- 来源材料号（→ upload_material.material_id）
    field_code    TEXT NOT NULL,           -- 字段编码，如 seller / buyer / counterparty
    field_value   TEXT,                    -- **原始识别值，原样保留不改**
    entity_id     TEXT,                    -- 归属实体号（→ biz_entity.entity_id）
    role          TEXT,                    -- 语义角色，如 counterparty_seller
    confidence    REAL NOT NULL DEFAULT 0, -- 该条映射的置信度
    source        TEXT,                    -- 证据来源 rule_match/semantic_embedding/llm_reasoning
    evidence_refs TEXT,                    -- JSON 数组：支撑该结论的依据要素ID
    conflict      INTEGER NOT NULL DEFAULT 0, -- 1 = 存在证据矛盾，待人工裁决
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_binding_task ON element_binding (task_id);
CREATE INDEX IF NOT EXISTS ix_binding_material ON element_binding (material_id, field_code);

-- ===========================================================================
-- 11. 语义冲突表：对不齐的地方，不自动拍板，交给人
--     status: open 待裁决 / resolved 已裁决 / ignored 已忽略
-- ===========================================================================
CREATE TABLE IF NOT EXISTS align_conflict (
    conflict_id   TEXT PRIMARY KEY,        -- 冲突号，如 CF-xxxx
    task_id       TEXT NOT NULL,           -- 所属任务号
    conflict_type TEXT NOT NULL,           -- entity_mismatch 主体矛盾 / role_conflict 角色冲突 / field_mismatch 字段不符
    entity_id     TEXT,                    -- 关联实体号
    subject       TEXT,                    -- 冲突主体（人话，如「发票购买方与合同债务人」）
    detail        TEXT,                    -- 冲突详情
    evidence_refs TEXT,                    -- JSON 数组：依据的要素ID
    sources       TEXT,                    -- JSON 数组：哪些证据层互相矛盾
    status        TEXT NOT NULL DEFAULT 'open',  -- open / resolved / ignored
    resolution    TEXT,                    -- 人工裁决结果（人话）
    resolved_by   TEXT,                    -- 裁决人账号
    resolved_at   TEXT,                    -- 裁决时间
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_conflict_task ON align_conflict (task_id, status);

-- ===========================================================================
-- 12. 对齐规则配置表：第一层规则硬约束的配置化落点
--     **规则写在这里，不硬编码到图节点**——改规则不用改代码、不用重启图。
--     rule_kind:
--       field_equal      两份材料的某字段字面相等 → 同一实体
--       field_contains   一方的字段值出现在另一方的某个文本字段里 → 归属本交易
--       role_infer       由「某材料类型的某字段」推出「它扮演某角色」
--     params: JSON 对象，规则参数（字段名、材料类型、目标角色、阈值等）
-- ===========================================================================
CREATE TABLE IF NOT EXISTS align_rule (
    rule_id       TEXT PRIMARY KEY,        -- 规则号，如 AR-001
    rule_kind     TEXT NOT NULL,           -- field_equal / field_contains / role_infer
    params        TEXT NOT NULL,           -- JSON 对象：规则参数
    priority      INTEGER NOT NULL DEFAULT 100, -- 数字小的先跑
    confidence    REAL NOT NULL DEFAULT 0.9, -- 该规则命中后的置信分
    enabled       INTEGER NOT NULL DEFAULT 1, -- 1 = 启用
    description   TEXT,                    -- 规则说明（人能读，便于配置者理解）
    created_at    TEXT NOT NULL
);
"""

# 模板种子：item 与 review_subnodes/perceive.py 的 _TYPE_KEYWORDS 编码完全一致，两边靠这个编码对齐。
# 字段序：(item, label, product, structure, stage, required, min_count, trigger_tags, sort_no)
#   required = 1 固定必传 / 2 可选（非必传，传了就校验）/ 0 条件必传（看 trigger_tags）

# 11.1 / 11.2 的历史口径：六项固定必传 + 两项条件必传。只为让老任务能回溯，不再被新单使用。
_HISTORICAL_ITEMS = [
    ("contract",      "合同",         "*", "*", "*", 1, 1, None, 10),
    ("invoice",       "发票",         "*", "*", "*", 1, 1, None, 20),
    ("oa_approval",   "OA审批单",     "*", "*", "*", 1, 1, None, 30),
    ("confirmation",  "确权函",       "*", "*", "*", 1, 1, None, 40),
    ("zhongdeng",     "中登查询结果", "*", "*", "*", 1, 1, None, 50),
    ("credit_report", "企业征信报告", "*", "*", "*", 1, 1, None, 60),
    ("customs",       "报关单",       "*", "*", "*", 0, 1, '["cross_border"]', 70),
    ("logistics",     "物流单",       "*", "*", "*", 0, 1, '["goods_flow"]', 80),
    ("logistics",     "物流单",       "订单融资", "*", "*", 1, 1, None, 81),
]

# 11.3 起的现口径：**只有合同、发票是必传**，OA/确权/中登/征信 改为可选。
# 报关单、物流单仍留条件必传，用来承载「跨境才要报关单」这类按业务标签触发的规则；
# 默认任务（无标签）它们落「不适用」，不影响齐套。
SEED_ITEMS = [
    ("contract",      "合同",         "*", "*", "*", 1, 1, None, 10),
    ("invoice",       "发票",         "*", "*", "*", 1, 1, None, 20),
    ("oa_approval",   "OA审批单",     "*", "*", "*", 2, 1, None, 30),
    ("confirmation",  "确权函",       "*", "*", "*", 2, 1, None, 40),
    ("zhongdeng",     "中登查询结果", "*", "*", "*", 2, 1, None, 50),
    ("credit_report", "企业征信报告", "*", "*", "*", 2, 1, None, 60),
    # 条件必传：仅跨境交易需要报关单
    ("customs",       "报关单",       "*", "*", "*", 0, 1, '["cross_border"]', 70),
    # 条件必传（通配行）+ 订单融资下升为固定必传（精确行）。
    # 同一 item 两行，靠精确度取胜，用来验证三元组匹配真的生效。
    ("logistics",     "物流单",       "*", "*", "*", 0, 1, '["goods_flow"]', 80),
    ("logistics",     "物流单",       "订单融资", "*", "*", 1, 1, None, 81),
]

# 各材料类型的关键要素（与 review_subnodes/perceive.py 的 _FIELD_PATTERNS 字段名一致）。
# 解析成功但关键要素有缺失 → 校验判「无效」，而不是假装齐套。
# 只作用于当前版清单：历史任务仍按当时的口径判，不被新规则重判。
CRITICAL_FIELDS = {
    "contract":      ["contract_no", "amount", "counterparty"],
    "invoice":       ["invoice_no", "amount", "tax_total", "buyer"],
    "oa_approval":   ["approval_no", "amount"],
    "confirmation":  ["confirm_no", "amount"],
    "zhongdeng":     ["query_no", "reg_status"],
    "credit_report": ["report_no", "credit_balance"],
    "customs":       ["customs_no", "declare_date"],
    "logistics":     ["waybill_no", "receiver"],
}

# 版本号 → 该版清单项。发新版只加一行，历史版本内容不动。
SEED_BY_VERSION = {
    LEGACY_VERSION: _HISTORICAL_ITEMS,
    PRIOR_VERSION: _HISTORICAL_ITEMS,
    CHECKLIST_VERSION: SEED_ITEMS,
}


# ----------------------------------------------------------------------------
# 数据字典：注释的唯一真相源
# ----------------------------------------------------------------------------
# SQLite 不支持 COMMENT ON，注释没法挂在表结构上。这里把注释集中成一份数据，
# init_db() 时刷进 db_dictionary 表，于是「注释」既能被人读（本文件 DDL + 生成的
# 数据字典文档），也能被 SQL 查（SELECT * FROM db_dictionary）。
# 加字段时**必须同时**在下面补一行，否则 check_dictionary() 会报出来。
# 结构：表级说明 + [(列名, 列注释), ...]，列的顺序不影响，缺一个就会被校验出来。
DICTIONARY = [
    {
        "table": "db_dictionary",
        "comment": "库自述 / 数据字典：一表一行 + 一列一行，存全库表名与字段的中文注释",
        "columns": [
            ("table_name", "表名"),
            ("column_name", "列名；'*' 这一行是表级说明"),
            ("data_type", "数据类型，从 PRAGMA table_info 自动取"),
            ("is_nullable", "是否可空 YES/NO，从 PRAGMA table_info 自动取"),
            ("default_value", "默认值，从 PRAGMA table_info 自动取"),
            ("comment", "中文注释"),
        ],
    },
    {
        "table": "checklist_version",
        "comment": "材料清单模板 · 版本头：一版一行，发布后不可变，历史任务据此回溯当时口径",
        "columns": [
            ("version", "模板版本号，如 CL-2026.11.2，主键"),
            ("name", "模板名称，如 应收账款融资清单"),
            ("status", "版本状态：draft 草稿 / active 生效 / retired 停用"),
            ("effective_from", "生效日期 YYYY-MM-DD"),
            ("published_by", "发布人"),
            ("published_at", "发布时间"),
            ("note", "变更说明"),
        ],
    },
    {
        "table": "checklist_item",
        "comment": "材料清单模板 · 清单项：item 即附件类型，按产品/结构/阶段三元组匹配，支持条件必传",
        "columns": [
            ("rule_id", "自增主键，同时作同分规则的优先级（大者胜）"),
            ("version", "所属模板版本号，外键 → checklist_version.version"),
            ("item", "清单项编码 = 附件类型编码，如 invoice（必须与 upload_material.material_type 同一套）"),
            ("label", "清单项展示名，如 发票"),
            ("product", "适用产品类型，* 为通配"),
            ("structure", "适用交易结构，* 为通配"),
            ("stage", "适用融资阶段，* 为通配"),
            ("required", "必传级别：1 固定必传 / 2 可选（非必传，上传则校验）/ 0 条件必传（看 trigger_tags）"),
            ("min_count", "最少份数，发票要 N 张就填 N"),
            ("trigger_tags", "JSON 数组，条件必传的触发标签，如 [\"cross_border\"]"),
            ("critical_fields", "JSON 数组，该材料类型必须抽到的要素编码；解析成功但缺任一项判无效"),
            ("sort_no", "展示排序号，小者在前"),
        ],
    },
    {
        "table": "review_task",
        "comment": "任务主表（申请单）：一张申请单一行，建单即锁定清单模板版本与业务三元组",
        "columns": [
            ("task_id", "任务号 / 申请单号，主键"),
            ("org_id", "申请机构编号"),
            ("product", "产品类型，如 应收账款融资，决定用哪条清单规则"),
            ("structure", "交易结构，如 应收账款转让"),
            ("stage", "融资阶段，如 融资放款前"),
            ("tags", "JSON 数组，业务标签，条件必传项的触发依据，如 [\"cross_border\"]"),
            ("checklist_version", "建单时锁定的清单模板版本号，历史回溯用，中途不可换"),
            ("completeness_status", "整体齐套状态：齐套 / 不齐套；NULL=尚未校验"),
            ("check_round", "当前轮次，补件重审/重评判 +1；与 review_snapshot.round_no 同号"),
            ("status", "生命周期状态：draft/running/gate_checklist/gate_align/gate_approve/supplement/manual/archived"),
            ("verdict", "审结结论：通过 / 驳回 / 未审结；与 status 正交，NULL=未审结"),
            ("active_thread_id", "当前唯一活跃 thread（并发闸），NULL=当前无运行中的轮"),
            ("snapshot_id", "最新一轮快照号 → review_snapshot.snapshot_id"),
            ("created_at", "建单时间"),
            ("updated_at", "最后更新时间"),
        ],
    },
    {
        "table": "review_snapshot",
        "comment": "轮次快照：一轮一行，固化证据/规则/实体/冲突/回执/版本，永久保留不删；1 task 多轮，1 轮 1 thread",
        "columns": [
            ("snapshot_id", "快照号，如 SNAP-xxxx，主键"),
            ("task_id", "所属任务号 → review_task.task_id，终身不变的锚点"),
            ("round_no", "第几轮，与 review_task.check_round 同号；(task_id,round_no) 唯一"),
            ("thread_id", "本轮 LangGraph thread_id，旧轮只读归档"),
            ("trigger", "触发原因：initial 首轮 / supplement 补件 / rerun 重评判"),
            ("reason", "触发说明，rerun 必填"),
            ("status", "本轮结束时的 status"),
            ("verdict", "本轮审结结论：通过 / 驳回 / 未审结"),
            ("material_ids", "JSON 数组，本轮参与的材料号"),
            ("fields", "JSON，本轮要素 state.fields"),
            ("consistency", "JSON，C1~C5 硬核对结果 state.consistency"),
            ("entities", "JSON，理解层归并后的实体"),
            ("bindings", "JSON，要素-实体绑定"),
            ("conflicts", "JSON，语义对齐冲突"),
            ("hit_rules", "JSON，Drools 命中规则"),
            ("receipts", "JSON，写操作回执"),
            ("gate_log", "JSON，三个卡口回执（操作人/时间/结论）"),
            ("versions", "JSON，流程/规则库/解析器/对齐配置/清单模板版本组合"),
            ("created_at", "固化时间"),
        ],
    },
    {
        "table": "upload_material",
        "comment": "上传材料表：登记的落点，status 只描述这份材料自身进度，不承载齐套结论",
        "columns": [
            ("material_id", "材料号，如 MAT-xxxx，主键"),
            ("task_id", "所属任务号，外键 → review_task.task_id"),
            ("filename", "原始文件名，分类的第一信源"),
            ("ext", "扩展名（小写，含点）"),
            ("mime", "MIME 类型，如 text/plain"),
            ("size_bytes", "文件字节数"),
            ("sha256", "内容哈希，去重与内容寻址依据"),
            ("storage_path", "相对 data/ 的存储路径；演示数据为 demo://doc_id"),
            ("uploader", "上传人"),
            ("uploaded_at", "上传时间，「多份同类取最新」的排序依据"),
            ("source", "来源：upload 真实上传 / demo 演示数据"),
            ("material_type", "材料类型 = 清单项 item 编码，如 invoice；NULL 表示待确认"),
            ("confidence", "分类置信度 0~1：文件名命中 0.90，人工指定 1.0"),
            ("status", "材料状态：已上传 / 已分类 / 已解析 / 解析失败 / 待确认 / 已失效（被同类新版取代）"),
            ("parse_attempts", "解析尝试留痕 JSON：[{channel,ok,cost_ms,error}]，记录通道降级链逐级结果"),
        ],
    },
    {
        "table": "material_status_log",
        "comment": "材料状态留痕：每次状态变更一行，以 material_id 为主体，冗余 task_id 便于按任务审计",
        "columns": [
            ("log_id", "自增主键，同时也是时间顺序"),
            ("material_id", "材料号，外键 → upload_material.material_id"),
            ("task_id", "所属任务号（冗余，便于按单审计留痕）"),
            ("from_status", "变更前状态；首次入库为 NULL"),
            ("to_status", "变更后状态"),
            ("reason", "变更原因，如 文件名命中 / 解析成功 / 通道报错"),
            ("operator", "操作者：system 系统 / 人名 人工标注"),
            ("changed_at", "变更时间"),
        ],
    },
    {
        "table": "parsed_field",
        "comment": "结构化要素表：解析阶段写入，带原文位置便于审计，(sha256, engine_version) 作增量幂等键",
        "columns": [
            ("material_id", "材料号，外键 → upload_material.material_id"),
            ("field_name", "字段名，如 合同金额"),
            ("field_value", "字段值（统一按文本存，保留原样）"),
            ("confidence", "抽取置信度 0~1"),
            ("page", "原文页码，从 1 开始"),
            ("bbox", "原文位置框，JSON 数组字符串"),
            ("channel", "解析通道，如 txt / pdfplumber / ocr"),
            ("engine_version", "解析引擎版本，与 sha256 组成增量幂等缓存键"),
            ("parsed_at", "解析时间"),
        ],
    },
    {
        "table": "check_result",
        "comment": "校验结果表：五态结论（齐套/缺失/无效/待确认/不适用），缺失与无效分开记；按轮留档不覆盖，唯一键 (task_id,round_no,item)",
        "columns": [
            ("check_id", "校验记录号，如 CHK-xxxx，主键"),
            ("task_id", "所属任务号"),
            ("item", "清单项编码 = 附件类型，如 invoice"),
            ("conclusion", "结论：齐套 / 缺失 / 无效 / 待确认 / 不适用"),
            ("template_version", "本次判定依据的清单模板版本号"),
            ("material_id", "依据材料号（同类多份时取最新那份）"),
            ("trigger_reason", "为什么必传 / 为什么不适用，可直接回显给审单员"),
            ("reason", "结论的具体原因"),
            ("suggest", "处理建议"),
            ("round_no", "第几轮（补件重审/重评判 +1），与 review_task.check_round 同号；按轮留档"),
            ("checked_at", "校验时间"),
        ],
    },
    {
        "table": "local_user",
        "comment": "本地账号：客户内网无 4A/OAuth2 时的身份源，接上客户认证体系后可整体停用",
        "columns": [
            ("user_id", "用户号，如 u-baite，主键"),
            ("name", "显示名，写进审批留痕"),
            ("role", "角色：reviewer 审单员 / approver 审批人 / admin 管理员"),
            ("token_hash", "token 的 sha256，不存明文"),
            ("disabled", "1 = 停用（离职/换岗），保留账号不删"),
            ("created_at", "建号时间"),
        ],
    },
    {
        "table": "pending_gate",
        "comment": "卡口登记表：图上正在等谁批，外置成数据供超时推进与清单面板查询",
        "columns": [
            ("gate_id", "卡口号，如 PG-xxxx，主键"),
            ("task_id", "任务号（冗余，便于按单查卡在哪）"),
            ("thread_id", "会话号，超时推进按它 resume"),
            ("node", "卡口所在节点 id"),
            ("action", "卡口动作：confirm_checklist 齐套确认 / approve_write 写操作审批"),
            ("requested_at", "开始等待时间"),
            ("deadline_at", "到期时间 = requested_at + sla_hours"),
            ("sla_hours", "SLA 时长（小时），配置化"),
            ("status", "状态：pending / processing / approved / rejected / timeout / withdrawn"),
            ("operator_id", "了结人账号（认证身份）"),
            ("operator_name", "了结人姓名"),
            ("resolved_at", "了结时间"),
            ("reminded_at", "最近一次催办时间（二期用）"),
            ("note", "备注：超时原因 / 推进失败原因"),
        ],
    },
    {
        "table": "biz_entity",
        "comment": "业务实体表：理解层归一化后的企业/组织实体，与 parsed_field 原始识别层分离",
        "columns": [
            ("entity_id", "实体号，如 ENT-xxxx，任务内唯一，主键"),
            ("task_id", "所属任务号"),
            ("canonical_name", "归一后的规范名（证据里出现最多的写法）"),
            ("entity_kind", "实体类型：企业 / 个人 / 组织；未判定时为空"),
            ("uscc", "统一社会信用代码；材料里没抽到就为空"),
            ("evidence", "JSON 数组：支撑该实体的要素引用"),
            ("confidence", "实体级置信度（裁决器融合打分结果）"),
            ("source", "主要证据来源：rule_match / semantic_embedding / llm_reasoning"),
            ("created_at", "创建时间"),
        ],
    },
    {
        "table": "element_binding",
        "comment": "要素归属映射表：理解层核心产出，一条 = 某字段归哪个实体、扮演什么语义角色",
        "columns": [
            ("binding_id", "映射号，如 BIND-xxxx，主键"),
            ("task_id", "所属任务号"),
            ("material_id", "来源材料号，外键 → upload_material.material_id"),
            ("field_code", "字段编码，如 seller / buyer / counterparty"),
            ("field_value", "原始识别值，原样保留不改（归一化结果不回写 parsed_field）"),
            ("entity_id", "归属实体号，外键 → biz_entity.entity_id"),
            ("role", "语义角色，如 applicant / counterparty_buyer / counterparty_seller"),
            ("confidence", "该条映射的置信度"),
            ("source", "证据来源：rule_match / semantic_embedding / llm_reasoning"),
            ("evidence_refs", "JSON 数组：支撑该结论的依据要素ID"),
            ("conflict", "1 = 存在证据矛盾，待人工裁决"),
            ("created_at", "创建时间"),
        ],
    },
    {
        "table": "align_conflict",
        "comment": "语义冲突表：对不齐的地方不自动拍板，交给人裁决",
        "columns": [
            ("conflict_id", "冲突号，如 CF-xxxx，主键"),
            ("task_id", "所属任务号"),
            ("conflict_type", "冲突类型：entity_mismatch 主体矛盾 / role_conflict 角色冲突 / field_mismatch 字段不符"),
            ("entity_id", "关联实体号"),
            ("subject", "冲突主体，人话描述，如「发票购买方与合同债务人」"),
            ("detail", "冲突详情"),
            ("evidence_refs", "JSON 数组：依据的要素ID"),
            ("sources", "JSON 数组：哪些证据层互相矛盾"),
            ("status", "状态：open 待裁决 / resolved 已裁决 / ignored 已忽略"),
            ("resolution", "人工裁决结果（人话）"),
            ("resolved_by", "裁决人账号（认证身份）"),
            ("resolved_at", "裁决时间"),
            ("created_at", "创建时间"),
        ],
    },
    {
        "table": "align_rule",
        "comment": "对齐规则配置表：第一层规则硬约束写在这里，不硬编码到图节点",
        "columns": [
            ("rule_id", "规则号，如 AR-001，主键"),
            ("rule_kind", "规则类型：field_equal 字面相等 / field_contains 包含归属 / role_infer 角色推断"),
            ("params", "JSON 对象：规则参数（字段名、材料类型、目标角色、阈值）"),
            ("priority", "执行优先级，数字小的先跑"),
            ("confidence", "该规则命中后的置信分"),
            ("enabled", "1 = 启用；0 = 停用（缺字段的规则可停用而不是报错）"),
            ("description", "规则说明，便于配置者理解这条规则在做什么"),
            ("created_at", "创建时间"),
        ],
    },
]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ============================================================================
# 2. 连接与初始化
# ============================================================================

def connect() -> sqlite3.Connection:
    """打开连接。WAL 让读不阻塞写；busy_timeout 避免并发写出 SQLITE_BUSY。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def tx():
    """一次事务：正常结束提交，异常回滚，退出必关连接（避免句柄泄漏）。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _has_column(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return any(r["name"] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def _migrate(conn: sqlite3.Connection) -> None:
    """老库补列。SQLite 的 ADD COLUMN 不支持 IF NOT EXISTS，只能先探列。"""
    if not _has_column(conn, "review_task", "tags"):
        conn.execute("ALTER TABLE review_task ADD COLUMN tags TEXT")
    if not _has_column(conn, "check_result", "trigger_reason"):
        conn.execute("ALTER TABLE check_result ADD COLUMN trigger_reason TEXT")
    if not _has_column(conn, "check_result", "round_no"):
        conn.execute("ALTER TABLE check_result ADD COLUMN round_no INTEGER NOT NULL DEFAULT 1")
    if not _has_column(conn, "parsed_field", "engine_version"):
        conn.execute("ALTER TABLE parsed_field ADD COLUMN engine_version TEXT")
    if not _has_column(conn, "checklist_item", "critical_fields"):
        conn.execute("ALTER TABLE checklist_item ADD COLUMN critical_fields TEXT")
    # 解析尝试留痕：通道降级链每一级的结果（谁失败、为什么、花了多久）
    if not _has_column(conn, "upload_material", "parse_attempts"):
        conn.execute("ALTER TABLE upload_material ADD COLUMN parse_attempts TEXT")
    # 轮次计数上移到任务主表：新建库 DDL 已有该列，老库补列
    if not _has_column(conn, "review_task", "check_round"):
        conn.execute("ALTER TABLE review_task ADD COLUMN check_round INTEGER NOT NULL DEFAULT 0")
    # 生命周期字段：老库补列并回填默认值，历史任务按「已归档、未审结」处理
    for col, ddl in (
        ("status", "TEXT NOT NULL DEFAULT 'draft'"),
        ("verdict", "TEXT"),
        ("active_thread_id", "TEXT"),
        ("snapshot_id", "TEXT"),
    ):
        if not _has_column(conn, "review_task", col):
            conn.execute(f"ALTER TABLE review_task ADD COLUMN {col} {ddl}")
    conn.execute("UPDATE review_task SET status='archived' WHERE status='draft' AND check_round>0")
    # 结论按轮留档：老库历史轮次保留，不再 DELETE。旧覆盖写唯一索引作废，改按轮唯一。
    # 老库若有 (task_id,item) 重复（多轮残留），按轮拆开后不会撞新索引，无需清理。
    conn.execute("DROP INDEX IF EXISTS ux_check_task_item")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_check_task_item_round"
                 " ON check_result (task_id, round_no, item)")
    # 回填任务当前轮次 = 结论表里该任务的最大轮次（老库历史轮保留，取最大即最新）
    conn.execute(
        "UPDATE review_task SET check_round = MAX(check_round, COALESCE(("
        " SELECT MAX(round_no) FROM check_result WHERE task_id = review_task.task_id), 0))"
    )
    # 留痕表恢复 task_id（冗余，便于按任务审计）：老库若被上一版删过则补列，
    # 并从 upload_material 回填该材料所属任务（留痕主体仍是 material_id）。
    if not _has_column(conn, "material_status_log", "task_id"):
        conn.execute("ALTER TABLE material_status_log ADD COLUMN task_id TEXT")
    conn.execute(
        "UPDATE material_status_log SET task_id = ("
        " SELECT task_id FROM upload_material WHERE material_id = material_status_log.material_id)"
        " WHERE task_id IS NULL"
    )
    # 老库补列后回填当前版；已有配置（人工改过）不覆盖
    for item, fields in CRITICAL_FIELDS.items():
        conn.execute("UPDATE checklist_item SET critical_fields=? "
                     "WHERE version=? AND item=? AND critical_fields IS NULL",
                     (json.dumps(fields, ensure_ascii=False), CHECKLIST_VERSION, item))


def _seed(conn: sqlite3.Connection) -> None:
    """灌版本流水：两版历史（停用）+ 当前版（生效）。幂等。

    发新版自动下线旧版——同时只允许一版 active，避免「到底按哪版判」的歧义。
    """
    versions = [
        (LEGACY_VERSION, "应收账款融资清单（初版）", "retired", "2026-09-01"),
        (PRIOR_VERSION, "应收账款融资清单（六项必传）", "retired", "2026-11-25"),
        (CHECKLIST_VERSION, "应收账款融资清单（合同+发票必传）", "active", "2026-11-25"),
    ]
    for v, name, status, eff in versions:
        conn.execute(
            "INSERT OR IGNORE INTO checklist_version"
            " (version, name, status, effective_from, published_by, published_at, note)"
            " VALUES (?,?,?,?,?,?,?)",
            (v, name, status, eff, "系统初始化", _now(),
             "合同、发票必传，其余可选" if status == "active" else "历史版本，仅供回溯"),
        )
        for (item, label, prod, st, stage, req, cnt, tags, sort) in SEED_BY_VERSION[v]:
            crit = (json.dumps(CRITICAL_FIELDS[item], ensure_ascii=False)
                    if v == CHECKLIST_VERSION and item in CRITICAL_FIELDS else None)
            conn.execute(
                "INSERT OR IGNORE INTO checklist_item (version, item, label, product,"
                " structure, stage, required, min_count, trigger_tags, critical_fields, sort_no)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (v, item, label, prod, st, stage, req, cnt, tags, crit, sort),
            )
    # 同时只留一版 active：旧版若还是 active（升级上来的库），就地转 retired
    conn.execute("UPDATE checklist_version SET status='retired'"
                 " WHERE version<>? AND status='active'", (CHECKLIST_VERSION,))
    _seed_align_rules(conn)


# 第一层规则硬约束的种子配置。
# 规则**写进表、不硬编码到图节点**：改规则改库即可，不动代码、不重启图。
# 缺字段的规则（如 uscc）照样留着但 enabled=0 —— 材料里根本没这个字段时，
# 规则无从触发，留着比删掉好：将来解析层补上这个要素，规则自动生效。
SEED_ALIGN_RULES = [
    ("AR-001", "role_infer",
     {"material_type": "contract", "field": "counterparty",
      "role": "counterparty_buyer", "entity_kind": "企业"},
     10, 0.9, 1,
     "合同债务人 = 本交易买方（应收账款融资：债务人是付款方）"),
    ("AR-002", "role_infer",
     {"material_type": "invoice", "field": "seller",
      "role": "counterparty_seller", "entity_kind": "企业"},
     10, 0.9, 1,
     "发票销售方 = 本交易卖方（应收账款转让：出让人）"),
    ("AR-003", "role_infer",
     {"material_type": "invoice", "field": "buyer",
      "role": "counterparty_buyer", "entity_kind": "企业"},
     10, 0.9, 1,
     "发票购买方 = 本交易买方"),
    ("AR-004", "role_infer",
     {"material_type": "logistics", "field": "receiver",
      "role": "counterparty_buyer", "entity_kind": "企业"},
     20, 0.9, 1,
     "物流收货方 = 本交易买方"),
    ("AR-005", "role_infer",
     {"material_type": "customs", "field": "receiver",
      "role": "counterparty_buyer", "entity_kind": "企业"},
     20, 0.9, 1,
     "报关收货方 = 本交易买方"),
    ("AR-006", "role_infer",
     {"material_type": "oa_approval", "field": "applicant",
      "role": "applicant", "entity_kind": "企业"},
     15, 0.9, 1,
     "OA审批单申请人 = 融资申请方（申请人）"),
    ("AR-010", "field_equal",
     {"field": "counterparty", "role": "counterparty_buyer"},
     30, 0.9, 1,
     "字段字面完全相等 → 同一实体（如合同债务人与确权函承诺方）"),
    ("AR-011", "field_equal",
     {"field": "uscc", "role": None},
     5, 0.95, 0,
     "统一社会信用代码完全一致 → 同一实体（解析层未抽该字段，默认停用）"),
    ("AR-012", "field_contains",
     {"text_field": "invoice_no", "list_field": "attached_invoices",
      "role": "this_transaction_invoice"},
     40, 0.85, 0,
     "发票号出现在合同附件约定的发票清单中 → 归属本交易（合同未抽清单字段，默认停用）"),
]


def _seed_align_rules(conn: sqlite3.Connection) -> None:
    """灌对齐规则种子。幂等：已存在的规则不覆盖（人工改过的配置保留）。"""
    now = _now()
    for rid, kind, params, prio, conf, enabled, desc in SEED_ALIGN_RULES:
        conn.execute(
            "INSERT OR IGNORE INTO align_rule"
            " (rule_id, rule_kind, params, priority, confidence, enabled, description, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (rid, kind, json.dumps(params, ensure_ascii=False), prio, conf, enabled, desc, now),
        )


def _sync_dictionary(conn: sqlite3.Connection) -> None:
    """把 DICTIONARY 刷进 db_dictionary。类型/可空/默认值从 PRAGMA 现取，不手写。"""
    conn.execute("DELETE FROM db_dictionary")
    for t in DICTIONARY:
        cols = {r["name"]: r for r in conn.execute(f"PRAGMA table_info({t['table']})")}
        conn.execute(
            "INSERT OR REPLACE INTO db_dictionary"
            " (table_name, column_name, data_type, is_nullable, default_value, comment)"
            " VALUES (?,?,?,?,?,?)",
            (t["table"], "*", None, None, None, t["comment"]),
        )
        for col, comment in t["columns"]:
            r = cols.get(col)
            conn.execute(
                "INSERT OR REPLACE INTO db_dictionary"
                " (table_name, column_name, data_type, is_nullable, default_value, comment)"
                " VALUES (?,?,?,?,?,?)",
                (t["table"], col,
                 r["type"] if r else None,
                 ("NO" if r["notnull"] else "YES") if r else None,
                 r["dflt_value"] if r else None,
                 comment),
            )


def check_dictionary() -> list[str]:
    """核对「库里的表结构」与「DICTIONARY 注释」是否一一对应，返回差异清单。

    空列表 = 每张业务表、每个字段都有中文注释。改表忘补注释会立刻显形。
    """
    doc = {t["table"]: {c[0] for c in t["columns"]} for t in DICTIONARY}
    problems: list[str] = []
    with tx() as conn:
        tables = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            if t not in doc:
                problems.append(f"表 {t} 在 DICTIONARY 中没有登记")
                continue
            actual = {r["name"] for r in conn.execute(f"PRAGMA table_info({t})")}
            for c in sorted(actual - doc[t]):
                problems.append(f"{t}.{c} 缺少注释")
            for c in sorted(doc[t] - actual):
                problems.append(f"{t}.{c} 有注释但库里没有这一列")
        for t in doc:
            if t not in tables:
                problems.append(f"DICTIONARY 登记了表 {t}，但库里没有这张表")
    return problems


def init_db() -> None:
    """建表 + 迁移 + 灌种子 + 刷数据字典。幂等，可反复调用。"""
    with tx() as conn:
        # 旧版 checklist_template 是「单版本扁平表」，没有三元组维度，无法自动迁移，
        # 且模板内容完全由本文件 SEED_ITEMS 生成，故直接废弃该表，避免两套并存造成误读。
        conn.execute("DROP TABLE IF EXISTS checklist_template")
        conn.executescript(DDL)
        _migrate(conn)
        _seed(conn)
        _sync_dictionary(conn)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    gaps = check_dictionary()
    if gaps:                                  # 不阻断启动，但要在日志里显形
        print(f"[db] 数据字典与表结构不一致，共 {len(gaps)} 处：")
        for g in gaps:
            print(f"[db]   - {g}")


# ============================================================================
# 3. 文件存储（内容寻址）
# ============================================================================

def save_bytes(data: bytes, filename: str) -> tuple[str, str]:
    """把字节写入 uploads/<前2位>/<sha256><ext>，返回 (sha256, 相对路径)。

    内容寻址的好处：同一份文件重复上传不占第二份磁盘，路径天然可校验。
    """
    sha = hashlib.sha256(data).hexdigest()
    ext = Path(filename).suffix.lower()
    rel = Path("uploads") / sha[:2] / f"{sha}{ext}"
    abs_path = DATA_DIR / rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    if not abs_path.exists():
        abs_path.write_bytes(data)
    return sha, rel.as_posix()


# ============================================================================
# 4. 任务
# ============================================================================

def _normalize_tags(tags) -> list[str]:
    if not tags:
        return []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except Exception:                          # noqa: BLE001 - 容错，别让脏数据挂流程
            return [tags]
    return [str(t).strip() for t in tags if str(t).strip()]


def ensure_task(task_id: str, org_id: str = "ORG-BYTTER-001",
                product: str = "应收账款融资", structure: str = "应收账款转让",
                stage: str = "融资放款前", tags=None,
                checklist_version: str = CHECKLIST_VERSION) -> dict:
    """任务不存在则建，存在则只补 tags（不改已锁定的产品/结构/版本）。

    产品/结构/阶段一旦建单就不能改：它们决定了用哪版清单，中途改等于换口径，
    历史校验结果会失去参照。要改就新建任务。
    """
    now = _now()
    tag_json = json.dumps(_normalize_tags(tags), ensure_ascii=False)
    with tx() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO review_task"
            " (task_id, org_id, product, structure, stage, tags, checklist_version,"
            "  completeness_status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,NULL,?,?)",
            (task_id, org_id, product, structure, stage, tag_json,
             checklist_version, now, now),
        )
        if tag_json != "[]":
            # tags 是条件必传的判定输入，允许后续补充（如风控标注为跨境交易）
            conn.execute("UPDATE review_task SET tags=?, updated_at=? WHERE task_id=?",
                         (tag_json, now, task_id))
        row = conn.execute("SELECT * FROM review_task WHERE task_id=?",
                           (task_id,)).fetchone()
    return dict(row)


def get_task(task_id: str) -> dict | None:
    with tx() as conn:
        row = conn.execute("SELECT * FROM review_task WHERE task_id=?",
                           (task_id,)).fetchone()
    return dict(row) if row else None


def set_task_completeness(task_id: str, status: str) -> None:
    with tx() as conn:
        conn.execute("UPDATE review_task SET completeness_status=?, updated_at=?"
                     " WHERE task_id=?", (status, _now(), task_id))


# ============================================================================
# 5. 材料（登记的核心）
# ============================================================================

def find_by_hash(task_id: str, sha256: str) -> dict | None:
    with tx() as conn:
        row = conn.execute(
            "SELECT * FROM upload_material WHERE task_id=? AND sha256=?",
            (task_id, sha256)).fetchone()
    return dict(row) if row else None


_AUTO = object()          # 哨兵：from_status 未指定时去库里现查，显式 None 表示「首次入库」


def log_status(material_id: str, to_status: str, *, task_id: str | None = None,
               from_status=_AUTO, reason: str = "",
               operator: str = "system") -> None:
    """写一行状态留痕。以 material_id 为主体，冗余 task_id 便于按任务审计。

    from_status 语义：
      · 不传（哨兵）→ 去库里查当前状态，用于常规状态推进
      · 显式传 None → 记 NULL，表示「首次入库，此前没有状态」
    """
    with tx() as conn:
        row = conn.execute("SELECT status, task_id FROM upload_material"
                           " WHERE material_id=?", (material_id,)).fetchone()
        if row:
            # task_id 兜底与 from_status 解耦：即使调用方显式传了 from_status，
            # 也要从材料表补任务号，保证每条留痕都能按本次任务审计。
            task_id = task_id or row["task_id"]
            if from_status is _AUTO:
                from_status = row["status"]
        conn.execute(
            "INSERT INTO material_status_log (material_id, task_id, from_status,"
            " to_status, reason, operator, changed_at) VALUES (?,?,?,?,?,?,?)",
            (material_id, task_id, from_status, to_status, reason, operator, _now()),
        )


def insert_material(*, task_id: str, filename: str, sha256: str,
                    size_bytes: int, storage_path: str,
                    mime: str | None = None, uploader: str = "client",
                    material_type: str | None = None,
                    source: str = "upload") -> dict:
    """插入一行材料，状态为「已上传」，并写一条留痕。

    已存在（同任务同哈希）则返回旧行并标记 duplicate=true，不新增、不重复留痕。
    """
    dup = find_by_hash(task_id, sha256)
    if dup:
        return {**dup, "duplicate": True}

    material_id = f"MAT-{uuid.uuid4().hex[:12]}"
    row = {
        "material_id": material_id,
        "task_id": task_id,
        "filename": filename,
        "ext": Path(filename).suffix.lower(),
        "mime": mime,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "storage_path": storage_path,
        "uploader": uploader,
        "uploaded_at": _now(),
        "source": source,
        "material_type": material_type,
        "confidence": None,
        "status": ST_UPLOADED,
    }
    with tx() as conn:
        conn.execute(
            "INSERT INTO upload_material (material_id, task_id, filename, ext, mime,"
            " size_bytes, sha256, storage_path, uploader, uploaded_at, source,"
            " material_type, confidence, status)"
            " VALUES (:material_id,:task_id,:filename,:ext,:mime,:size_bytes,:sha256,"
            " :storage_path,:uploader,:uploaded_at,:source,:material_type,"
            " :confidence,:status)",
            row,
        )
    log_status(material_id, ST_UPLOADED, task_id=task_id, from_status=None,
               reason=f"文件入库（{source}）")
    return {**row, "duplicate": False}


def get_material(material_id: str) -> dict | None:
    with tx() as conn:
        row = conn.execute("SELECT * FROM upload_material WHERE material_id=?",
                           (material_id,)).fetchone()
    return dict(row) if row else None


def list_materials(task_id: str) -> list[dict]:
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM upload_material WHERE task_id=? ORDER BY uploaded_at, filename",
            (task_id,)).fetchall()
    return [dict(r) for r in rows]


def upload_doc(up: dict) -> dict:
    """上传记录 → 主图 docs（图节点只关心这个形状）。

    真实材料标 ``demo=real``：演示桩只认 storage_path 的 demo://，
    不能让真实上传带着「演示场景」的语义往下游流转。
    """
    return {
        "doc_id": up.get("material_id"),
        "material_id": up.get("material_id"),
        "filename": up.get("filename"),
        "sha256": up.get("sha256"),
        "size": up.get("size") if up.get("size") is not None else up.get("size_bytes"),
        "storage_path": up.get("storage_path"),
        "source": "upload",
        "demo": "real",
    }


def assemble_round_docs(task_id: str, uploads: list[dict]) -> tuple[list[dict], int]:
    """装配本轮 docs：本轮上传 + 同任务已登记材料（不含已失效）。

    从图节点下沉到数据层：去重按 material_id，已失效材料留档但不参与本轮判定，
    避免「补一张发票 → 合同反而变缺失」。库不可用时只回本轮上传，不阻断受理。
    返回 (docs, 本轮上传份数)。
    """
    docs = [upload_doc(u) for u in (uploads or [])]
    uploaded = len(docs)
    seen = {d.get("material_id") for d in docs}
    try:
        existing = list_materials(task_id)
    except Exception:                                  # noqa: BLE001 - 库不可用不阻断受理
        existing = []
    for row in existing:
        mid = row.get("material_id")
        if not mid or mid in seen or row.get("status") == ST_SUPERSEDED:
            continue
        seen.add(mid)
        docs.append(upload_doc({
            "material_id": mid,
            "task_id": task_id,
            "filename": row.get("filename"),
            "sha256": row.get("sha256"),
            "size": row.get("size_bytes"),
            "storage_path": row.get("storage_path"),
        }))
    return docs, uploaded


def list_materials_of_type(task_id: str, material_type: str) -> list[dict]:
    """同一清单项下的所有材料，**按上传时间倒序**——多份同类取最新那份为准。"""
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM upload_material WHERE task_id=? AND material_type=?"
            " ORDER BY uploaded_at DESC, material_id DESC",
            (task_id, material_type)).fetchall()
    return [dict(r) for r in rows]


def set_material_status(material_id: str, status: str, *,
                        material_type: str | None = None,
                        confidence: float | None = None, task_id: str | None = None,
                        reason: str = "", operator: str = "system",
                        force_log: bool = False) -> None:
    """推进材料状态并留痕。状态未变时不写日志（避免刷出无意义的行）。

    force_log=True 用于「状态没变但属性变了」的场景（如人工把类型从
    invoice 改成 contract，两者都是「已分类」），否则这次改动在留痕里查不到。
    """
    with tx() as conn:
        row = conn.execute("SELECT status FROM upload_material WHERE material_id=?",
                           (material_id,)).fetchone()
        old = row["status"] if row else None
        sets, args = ["status=?"], [status]
        if material_type is not None:
            sets.append("material_type=?"); args.append(material_type)
        if confidence is not None:
            sets.append("confidence=?"); args.append(confidence)
        args.append(material_id)
        conn.execute(f"UPDATE upload_material SET {', '.join(sets)} WHERE material_id=?",
                     args)
    if old != status or force_log:
        log_status(material_id, status, task_id=task_id, from_status=old,
                   reason=reason, operator=operator)


def list_status_log(material_id: str) -> list[dict]:
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM material_status_log WHERE material_id=? ORDER BY log_id",
            (material_id,)).fetchall()
    return [dict(r) for r in rows]


# ============================================================================
# 6. 清单模板（完整性判断的唯一依据）
# ============================================================================

def list_template_items(version: str | None = None) -> list[dict]:
    """某一版的全部原始行（含通配），后台配置页查看/编辑用。"""
    version = version or CHECKLIST_VERSION
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM checklist_item WHERE version=? ORDER BY sort_no, rule_id",
            (version,)).fetchall()
    return [dict(r) for r in rows]


def get_version(version: str | None = None) -> dict | None:
    version = version or CHECKLIST_VERSION
    with tx() as conn:
        row = conn.execute("SELECT * FROM checklist_version WHERE version=?",
                           (version,)).fetchone()
    return dict(row) if row else None


def resolve_checklist(product: str = "应收账款融资",
                      structure: str = "应收账款转让",
                      stage: str = "融资放款前",
                      tags=None, version: str | None = None) -> list[dict]:
    """按（产品类型, 交易结构, 融资阶段, 业务标签）解析出本任务适用的清单。

    匹配规则：
      · 三元组用 * 通配，每命中一个具体维度 +1 分，得分高者胜；
      · 同分取 rule_id 大的（后配置的覆盖先配置的）；
      · required=1 固定必传；required=2 可选（不强制，传了要校验）；
        required=0 条件必传，看 trigger_tags 与任务 tags 是否有交集。

    返回每项：item / label / required_kind（must/optional/conditional）/
              applicable（是否适用，条件未触发为 False）/ must_upload（是否必须上传）/
              min_count / trigger_reason（可直接回显给审单员的原话）/ version
    """
    version = version or CHECKLIST_VERSION
    tag_set = set(_normalize_tags(tags))
    rows = list_template_items(version)

    best: dict[str, tuple[tuple[int, int], dict]] = {}
    for r in rows:
        # 先过滤：三个维度都必须命中（等于任务值，或该维度为 * 通配）。
        # 少了这一步，一条「订单融资」的精确规则会被套到所有产品上。
        if r["product"] not in ("*", product or "*"):
            continue
        if r["structure"] not in ("*", structure or "*"):
            continue
        if r["stage"] not in ("*", stage or "*"):
            continue
        spec = (1 if r["product"] != "*" else 0) \
             + (1 if r["structure"] != "*" else 0) \
             + (1 if r["stage"] != "*" else 0)
        score = (spec, r["rule_id"])
        cur = best.get(r["item"])
        if cur is None or score > cur[0]:
            best[r["item"]] = (score, r)

    out: list[dict] = []
    for item, (_score, r) in best.items():
        needs = _normalize_tags(r.get("trigger_tags"))
        # required 是三值：1 必传 / 2 可选 / 0 条件必传。注意不能写 if r["required"]，
        # 2 是真值，会被误当成必传。
        lvl = int(r["required"] or 0)
        if lvl == 1:
            kind, applicable, must = "must", True, True
            why = "固定必传项"
        elif lvl == 2:
            kind, applicable, must = "optional", True, False
            why = "可选项（非必传，上传则校验）"
        elif needs and tag_set & set(needs):
            hit = "、".join(tag_labels(sorted(tag_set & set(needs))))
            kind, applicable, must = "conditional", True, True
            why = f"条件必传项（本任务标记：{hit}）"
        else:
            kind, applicable, must = "conditional", False, False
            why = "条件未触发" + (
                f"（仅 {'/'.join(tag_labels(needs))} 需要）" if needs else "")
        out.append({
            "item": item,
            "label": r["label"],
            "required_kind": kind,
            "applicable": applicable,
            "must_upload": must,
            "required": bool(r["required"]),
            "min_count": int(r["min_count"] or 1),
            "trigger_tags": needs,
            "trigger_reason": why,
            "critical_fields": _normalize_tags(r.get("critical_fields")),
            "sort_no": r["sort_no"],
            "version": version,
        })
    out.sort(key=lambda x: (x["sort_no"], x["item"]))
    return out


def get_task_checklist(task_id: str) -> list[dict]:
    """按任务建单时锁定的模板版本 + 任务三元组/tags 解析清单，新规则不重判历史单。"""
    task = get_task(task_id) or {}
    return resolve_checklist(
        product=task.get("product") or "应收账款融资",
        structure=task.get("structure") or "应收账款转让",
        stage=task.get("stage") or "融资放款前",
        tags=task.get("tags"),
        version=task.get("checklist_version") or CHECKLIST_VERSION,
    )


# ============================================================================
# 7. 校验结果
# ============================================================================

def save_check_results(task_id: str, results: list[dict], round_no: int = 1) -> None:
    """按轮**追加**校验结论：只清本任务本轮的旧行（重入幂等），旧轮不动。

    唯一键 (task_id, round_no, item)：补件重审/重评判各写新一轮，历史逐轮留档，
    可对比规则升级前后的结论差异。轮次计数同步上移到 review_task.check_round。
    """
    now = _now()
    with tx() as conn:
        conn.execute("DELETE FROM check_result WHERE task_id=? AND round_no=?",
                     (task_id, round_no))
        for r in results:
            conn.execute(
                "INSERT INTO check_result (check_id, task_id, item, conclusion,"
                " template_version, material_id, trigger_reason, reason, suggest,"
                " round_no, checked_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (f"CHK-{uuid.uuid4().hex[:12]}", task_id, r["item"], r["conclusion"],
                 r.get("template_version") or CHECKLIST_VERSION, r.get("material_id"),
                 r.get("trigger_reason"), r.get("reason"), r.get("suggest"),
                 round_no, now),
            )
        # 轮次计数上移到任务主表，只前进不回退（防止旧轮重入把序号倒退）
        conn.execute(
            "UPDATE review_task SET check_round=MAX(check_round, ?), updated_at=? WHERE task_id=?",
            (round_no, now, task_id),
        )


def next_check_round(task_id: str) -> int:
    """下一轮次 = 任务主表 check_round + 1（结论表按轮留档，不在那里取 MAX）。"""
    with tx() as conn:
        row = conn.execute("SELECT check_round FROM review_task WHERE task_id=?",
                           (task_id,)).fetchone()
    return ((row["check_round"] if row else 0) or 0) + 1


def list_check_results(task_id: str, round_no: int | None = None,
                       latest_only: bool = True) -> list[dict]:
    """取结论：round_no 指定取该轮；latest_only=False 取全部轮；缺省取最新一轮。

    latest_only 是覆盖写时代的旧参数，保留兼容验收脚本（查所有轮用 False）。
    """
    with tx() as conn:
        if round_no is not None:
            rows = conn.execute("SELECT * FROM check_result WHERE task_id=? AND round_no=?"
                                " ORDER BY round_no, item", (task_id, round_no)).fetchall()
        elif not latest_only:
            rows = conn.execute("SELECT * FROM check_result WHERE task_id=?"
                                " ORDER BY round_no, item", (task_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM check_result WHERE task_id=? AND round_no="
                " (SELECT MAX(round_no) FROM check_result WHERE task_id=?)"
                " ORDER BY item", (task_id, task_id)).fetchall()
    return [dict(r) for r in rows]


def get_task_completeness(task_id: str) -> dict:
    """按 taskId 查**最新一轮**校验结果，拼上清单模板的展示信息。

    为什么不在 API 层直接返回 list_check_results()：那张表只存 item 编码和结论，
    没有中文标签、必传级别、依据材料文件名，前端拿到还得再查两次接口。
    这里一次查完，返回「哪个在 / 哪个缺 / 为什么 / 该做什么」。

    还没审单（check_result 为空）时也要返回清单，逐项标 conclusion="未校验"，
    这样上传完不触发审单也能直接查出「还差什么」。
    历史回溯用 task 建单时锁定的模板版本，新规则不重判旧单。
    """
    task = get_task(task_id) or {}
    checklist = get_task_checklist(task_id)          # 锁定版本 + 三元组解析
    results = list_check_results(task_id)
    by_item = {r["item"]: r for r in results}

    mids = list({r["material_id"] for r in results if r.get("material_id")})
    names: dict[str, str] = {}
    if mids:
        ph = ",".join("?" for _ in mids)
        with tx() as conn:
            for row in conn.execute(
                f"SELECT material_id, filename FROM upload_material"
                f" WHERE material_id IN ({ph})", mids,
            ):
                names[row["material_id"]] = row["filename"]

    items: list[dict] = []
    for c in checklist:
        r = by_item.get(c["item"]) or {}
        mid = r.get("material_id")
        items.append({
            "item": c["item"],
            "label": c.get("label") or c["item"],
            "required_kind": c.get("required_kind"),
            "min_count": c.get("min_count"),
            "applicable": c.get("applicable"),
            "must_upload": c.get("must_upload"),
            "conclusion": r.get("conclusion") or "未校验",
            "material_id": mid,
            "filename": names.get(mid) if mid else None,
            "trigger_reason": r.get("trigger_reason") or c.get("trigger_reason") or "",
            "reason": r.get("reason") or "",
            "suggest": r.get("suggest") or "",
            "checked_at": r.get("checked_at"),
        })

    summary: dict[str, int] = {}
    for it in items:
        summary[it["conclusion"]] = summary.get(it["conclusion"], 0) + 1
    return {
        "task_id": task_id,
        "status": task.get("completeness_status") or ("未校验" if not results else "不齐套"),
        "checklist_version": task.get("checklist_version") or CHECKLIST_VERSION,
        "round_no": max((r.get("round_no") or 0) for r in results) if results else 0,
        "checked_at": max((r["checked_at"] for r in results), default=None),
        "count": len(items),
        "summary": summary,
        "items": items,
    }


# ============================================================================
# 8. 结构化要素
# ============================================================================

def save_fields(material_id: str, fields: dict, channel: str = "",
                engine_version: str = "v1") -> None:
    """覆盖写一份材料的要素。fields: {字段名: {value, confidence, evidence}}。"""
    now = _now()
    with tx() as conn:
        conn.execute("DELETE FROM parsed_field WHERE material_id=?", (material_id,))
        for name, f in (fields or {}).items():
            ev = (f or {}).get("evidence") or {}
            conn.execute(
                "INSERT INTO parsed_field (material_id, field_name, field_value,"
                " confidence, page, bbox, channel, engine_version, parsed_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (material_id, name, str((f or {}).get("value", "")),
                 (f or {}).get("confidence"), ev.get("page"),
                 json.dumps(ev.get("bbox")) if ev.get("bbox") else None,
                 channel, engine_version, now),
            )


def clear_fields(material_id: str) -> None:
    """清除一份材料的解析要素。

    材料类型被人工改正后，旧要素是按**旧类型**的规则抽的（字段集都不一样），
    留着会污染理解层。清掉等重解析，比「字段集混着两种类型」安全。
    """
    with tx() as conn:
        conn.execute("DELETE FROM parsed_field WHERE material_id=?", (material_id,))
        conn.execute("UPDATE upload_material SET parse_attempts=NULL WHERE material_id=?",
                     (material_id,))


def list_fields(material_id: str) -> list[dict]:
    with tx() as conn:
        rows = conn.execute("SELECT * FROM parsed_field WHERE material_id=?"
                            " ORDER BY field_name", (material_id,)).fetchall()
    return [dict(r) for r in rows]


def is_parsed(sha256: str, engine_version: str = "v1") -> bool:
    """增量幂等键：(sha256, engine_version) 是否已有解析结果。

    用 sha256 而不是 material_id：同一份文件换个文件名、换个申请单重传，
    内容没变就该复用解析结果，不该重跑解析。
    """
    with tx() as conn:
        row = conn.execute(
            "SELECT 1 FROM parsed_field pf JOIN upload_material um"
            " ON um.material_id = pf.material_id"
            " WHERE um.sha256=? AND pf.engine_version=? LIMIT 1",
            (sha256, engine_version)).fetchone()
    return row is not None


def find_parsed_source(sha256: str, engine_version: str = "v1",
                       channels: tuple[str, ...] | list[str] = ()) -> str | None:
    """找一份同内容（sha256 相同）且已有解析结果的材料，返回它的 material_id。

    增量复用不能只判断「有没有」，得知道「在哪」——否则命中后无法把要素搬过来，
    材料会停在中间状态，校验时被当成没问题放过去。

    channels 限定可复用的解析通道：解析通道升级后（txt → pdf_text → ocr），
    同一 sha256 的旧结果可能来自能力更弱的通道，必须按通道过滤，
    否则「换成 pdfplumber 重解析」永远命中旧的失败/空结果。传空表示不限通道。
    """
    sql = ("SELECT pf.material_id FROM parsed_field pf JOIN upload_material um"
           " ON um.material_id = pf.material_id"
           " WHERE um.sha256=? AND pf.engine_version=?")
    args: list = [sha256, engine_version]
    chans = [c for c in (channels or ()) if c]
    if chans:
        sql += f" AND pf.channel IN ({','.join('?' * len(chans))})"
        args += chans
    sql += " LIMIT 1"
    with tx() as conn:
        row = conn.execute(sql, args).fetchone()
    return row["material_id"] if row else None


def set_parse_attempts(material_id: str, attempts: list[dict]) -> None:
    """记录一份材料的解析尝试（通道降级链逐级结果）。纯留痕，不参与判定。"""
    with tx() as conn:
        conn.execute("UPDATE upload_material SET parse_attempts=? WHERE material_id=?",
                     (json.dumps(attempts or [], ensure_ascii=False), material_id))


def get_parse_attempts(material_id: str) -> list[dict]:
    """读解析尝试留痕，供接口/前端展示「试过哪些通道、卡在哪」。"""
    with tx() as conn:
        row = conn.execute(
            "SELECT parse_attempts FROM upload_material WHERE material_id=?",
            (material_id,)).fetchone()
    if not row or not row["parse_attempts"]:
        return []
    try:
        return json.loads(row["parse_attempts"]) or []
    except Exception:                                # noqa: BLE001
        return []


# ============================================================================
# 8. 本地账号（身份源）
# ============================================================================
# 客户内网多数没有对外开放的 4A/OAuth2，先给一套本地账号：token → 用户。
# token 只存 sha256；换到客户认证体系时，只换 auth.py 的校验实现，节点侧不用动
# （节点只认 config 里的身份，不认 token 怎么来的）。

BOOTSTRAP_TOKEN = config.BOOTSTRAP_TOKEN


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def get_user_by_token(token: str) -> dict | None:
    """token → 用户行；停用或无 token 返回 None。"""
    if not token:
        return None
    with tx() as conn:
        row = conn.execute(
            "SELECT * FROM local_user WHERE token_hash=? AND disabled=0",
            (hash_token(token),)).fetchone()
    return dict(row) if row else None


def get_local_user(user_id: str) -> dict | None:
    """按账号名查（不含 token_hash），给管理端改号/停用前核对。"""
    with tx() as conn:
        row = conn.execute(
            "SELECT user_id, name, role, disabled, created_at FROM local_user"
            " WHERE user_id=?", ((user_id or "").strip(),)).fetchone()
    return dict(row) if row else None


def set_user_disabled(user_id: str, disabled: bool) -> bool:
    """停用 / 启用。返回是否真的改了一行（账号不存在返回 False）。"""
    with tx() as conn:
        cur = conn.execute("UPDATE local_user SET disabled=? WHERE user_id=?",
                           (1 if disabled else 0, (user_id or "").strip()))
    return cur.rowcount > 0


def list_local_users() -> list[dict]:
    """账号清单（不含 token_hash），给管理端看。"""
    with tx() as conn:
        rows = conn.execute(
            "SELECT user_id, name, role, disabled, created_at FROM local_user"
            " ORDER BY created_at, user_id").fetchall()
    return [dict(r) for r in rows]


def upsert_local_user(user_id: str, name: str, role: str = "reviewer",
                      token: str | None = None) -> dict:
    """建号 / 改号。token 为空表示只改姓名与角色（不动口令）。"""
    user_id = (user_id or "").strip()
    if not user_id:
        raise ValueError("user_id 不能为空")
    name = (name or user_id).strip()
    with tx() as conn:
        exists = conn.execute("SELECT user_id FROM local_user WHERE user_id=?",
                              (user_id,)).fetchone()
        if exists:
            conn.execute("UPDATE local_user SET name=?, role=? WHERE user_id=?",
                         (name, role, user_id))
            if token:
                conn.execute("UPDATE local_user SET token_hash=? WHERE user_id=?",
                             (hash_token(token), user_id))
        else:
            conn.execute(
                "INSERT INTO local_user (user_id, name, role, token_hash, disabled, created_at)"
                " VALUES (?,?,?,?,0,?)",
                (user_id, name, role, hash_token(token or BOOTSTRAP_TOKEN), _now()))
    return {"user_id": user_id, "name": name, "role": role,
            "token_changed": bool(token) or not exists}


def ensure_bootstrap_user() -> dict | None:
    """一个账号都没有时建 admin，返回该账号（含明文 token 供首次登录打印）。

    只在空表时执行：已有账号的库不会被动过，避免每次启动把口令刷回默认值。
    """
    with tx() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM local_user").fetchone()["n"]
    if n:
        return None
    upsert_local_user("u-admin", "管理员", "admin", BOOTSTRAP_TOKEN)
    return {"user_id": "u-admin", "name": "管理员", "role": "admin",
            "token": BOOTSTRAP_TOKEN}


# ============================================================================
# 9. 卡口登记（超时推进 / 对外可见）
# ============================================================================
# 卡口一开就落一行，超时 worker 扫这张表推进，清单面板也读这张表。
# 不遍历 thread 的原因：thread 状态是图内部结构，查起来慢且不稳（字段随版本变）。

GATE_SLA_HOURS = {
    "confirm_checklist": float(os.getenv("GATE_SLA_HOURS_CONFIRM", "4")),
    "approve_write": float(os.getenv("GATE_SLA_HOURS_APPROVE", "8")),
    "align_review": float(os.getenv("GATE_SLA_HOURS_ALIGN", "4")),
}

GATE_ST_PENDING = "pending"
GATE_ST_PROCESSING = "processing"      # worker 已抢到，防人工与超时双推进
GATE_ST_APPROVED = "approved"
GATE_ST_REJECTED = "rejected"
GATE_ST_TIMEOUT = "timeout"
GATE_ST_WITHDRAWN = "withdrawn"

GATE_STATUS_LABELS = {
    GATE_ST_PENDING: "待处理", GATE_ST_PROCESSING: "处理中",
    GATE_ST_APPROVED: "已放行", GATE_ST_REJECTED: "已驳回",
    GATE_ST_TIMEOUT: "超时未处理", GATE_ST_WITHDRAWN: "已撤回",
}


def open_gate(*, thread_id: str, node: str, action: str,
              task_id: str = "", sla_hours: float | None = None,
              note: str = "") -> dict:
    """登记一个卡口（interrupt 之前调用），返回含 gate_id 与到期时间的行。

    **幂等**：interrupt 之前有副作用，而 resume 时 LangGraph 会从头重放这个节点，
    不查直接插会一行变两行——第一行永远停在 pending，超时 worker 就会去推进一个
    早就结束的会话。所以同一 (thread_id, node) 若已有未了结的卡口，直接复用，
    连 requested_at 也不刷新（倒计时从第一次开始等算起才是对的）。
    """
    if thread_id:
        with tx() as conn:
            row = conn.execute(
                "SELECT * FROM pending_gate WHERE thread_id=? AND node=?"
                " AND status IN (?,?) ORDER BY requested_at DESC LIMIT 1",
                (thread_id, node, GATE_ST_PENDING, GATE_ST_PROCESSING)).fetchone()
        if row:
            return dict(row)

    sla = sla_hours if sla_hours is not None else GATE_SLA_HOURS.get(action, 4.0)
    now = datetime.now()
    gate = {
        "gate_id": f"PG-{uuid.uuid4().hex[:10]}",
        "task_id": task_id or "",
        "thread_id": thread_id or "",
        "node": node,
        "action": action,
        "requested_at": now.isoformat(timespec="seconds"),
        "deadline_at": (now + timedelta(hours=sla)).isoformat(timespec="seconds"),
        "sla_hours": sla,
        "status": GATE_ST_PENDING,
        "note": note,
    }
    with tx() as conn:
        conn.execute(
            "INSERT INTO pending_gate (gate_id, task_id, thread_id, node, action,"
            " requested_at, deadline_at, sla_hours, status, note)"
            " VALUES (:gate_id, :task_id, :thread_id, :node, :action,"
            " :requested_at, :deadline_at, :sla_hours, :status, :note)", gate)
    return gate


def claim_gate(gate_id: str) -> bool:
    """把 pending 抢成 processing（乐观锁）。

    返回 False 表示没抢到：要么人工刚批完（已经是 approved），
    要么另一个 worker 先抢到。**超时推进前必须先抢**，否则人工与超时同时
    resume 会让图双推进，一次审批走两遍。
    """
    with tx() as conn:
        cur = conn.execute(
            "UPDATE pending_gate SET status=? WHERE gate_id=? AND status=?",
            (GATE_ST_PROCESSING, gate_id, GATE_ST_PENDING))
        return cur.rowcount == 1


def resolve_gate(gate_id: str, status: str, *,
                 operator_id: str = "", operator_name: str = "",
                 note: str | None = None,
                 from_status: tuple[str, ...] = (GATE_ST_PENDING,)) -> bool:
    """了结一个卡口（人工批完 / 超时推进完 / 撤回）。

    **from_status 是并发防线**，不同来源只能了结自己那种状态：
      · 人工（默认）：只能了结 pending。若状态已是 processing，说明超时 worker
        刚抢到，这次点击迟了一步——返回 False，让调用方提示「卡口已超时处理」，
        而不是两边都推进图（一次审批走两遍）。
      · 超时 worker：只能了结 processing（它自己 claim 出来的），
        传 from_status=(GATE_ST_PROCESSING,)。
    """
    sets = ["status=?", "operator_id=?", "operator_name=?",
            "resolved_at=?"]
    args = [status, operator_id, operator_name,
            datetime.now().isoformat(timespec="seconds")]
    if note is not None:
        sets.append("note=?")
        args.append(note)
    args.append(gate_id)
    allowed = tuple(from_status) or (GATE_ST_PENDING,)
    marks = ",".join("?" * len(allowed))
    with tx() as conn:
        cur = conn.execute(
            f"UPDATE pending_gate SET {', '.join(sets)}"
            f" WHERE gate_id=? AND status IN ({marks})",
            (*args, *allowed))
        return cur.rowcount == 1


def release_gate(gate_id: str, note: str = "") -> None:
    """推进失败时把 processing 放回 pending，等下一轮或人工处理。"""
    with tx() as conn:
        conn.execute(
            "UPDATE pending_gate SET status=?, note=? WHERE gate_id=? AND status=?",
            (GATE_ST_PENDING, note, gate_id, GATE_ST_PROCESSING))


def get_gate(gate_id: str) -> dict | None:
    with tx() as conn:
        row = conn.execute("SELECT * FROM pending_gate WHERE gate_id=?",
                           (gate_id,)).fetchone()
    return dict(row) if row else None


def list_gates(*, status: str | None = None, task_id: str | None = None,
               thread_id: str | None = None, due_before: str | None = None,
               limit: int = 200) -> list[dict]:
    """按条件查卡口。due_before 用于超时扫描（deadline_at <= 该时刻）。"""
    sql = "SELECT * FROM pending_gate WHERE 1=1"
    args: list = []
    if status:
        sql += " AND status=?"; args.append(status)
    if task_id:
        sql += " AND task_id=?"; args.append(task_id)
    if thread_id:
        sql += " AND thread_id=?"; args.append(thread_id)
    if due_before:
        sql += " AND deadline_at<=?"; args.append(due_before)
    sql += " ORDER BY deadline_at LIMIT ?"
    args.append(limit)
    with tx() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def gate_view(row: dict) -> dict:
    """对外视图：补中文状态与剩余时长（分钟，负数表示已超期）。"""
    deadline = row.get("deadline_at") or ""
    remain = None
    if deadline:
        try:
            remain = int((datetime.fromisoformat(deadline) - datetime.now()).total_seconds() // 60)
        except Exception:                            # noqa: BLE001
            remain = None
    return {
        "gate_id": row.get("gate_id"),
        "task_id": row.get("task_id"),
        "thread_id": row.get("thread_id"),
        "node": row.get("node"),
        "action": row.get("action"),
        "status": row.get("status"),
        "status_label": GATE_STATUS_LABELS.get(row.get("status") or "", row.get("status")),
        "requested_at": row.get("requested_at"),
        "deadline_at": deadline,
        "sla_hours": row.get("sla_hours"),
        "remain_minutes": remain,
        "overdue": bool(remain is not None and remain < 0),
        "operator_id": row.get("operator_id"),
        "operator_name": row.get("operator_name"),
        "resolved_at": row.get("resolved_at"),
        "note": row.get("note"),
    }


def find_invoice_no_tasks(invoice_no: str) -> list[str]:
    """按发票号查它出现在哪些任务里。

    用于重复融资查重（用户 2026-11-26 定口径：**按发票号**）。
    同一张发票号在多个任务出现 = 同一笔应收账款被融了两次。
    """
    if not invoice_no:
        return []
    with tx() as conn:
        rows = conn.execute(
            "SELECT DISTINCT um.task_id"
            "  FROM parsed_field pf"
            "  JOIN upload_material um ON um.material_id = pf.material_id"
            " WHERE pf.field_name = 'invoice_no' AND pf.field_value = ?",
            (invoice_no,),
        ).fetchall()
    return [r["task_id"] for r in rows if r.get("task_id")]


# ============================================================================
# 9. 语义对齐层（理解层的落点）
# ---------------------------------------------------------------------------
# 红线：**归一化结果一律写进这三张新表，绝不回写 parsed_field**。
# parsed_field 装的是「原文写了什么」，是证据；理解层产出的是「这条证据属于
# 哪个实体、扮演什么角色」，是推断。两者混在一张表里，审计时就再也分不清
# 「模型看到的」和「原文写的」了。
# ============================================================================

def list_task_elements(task_id: str) -> list[dict]:
    """任务下**全部**感知要素（理解层输入集合的来源）。

    查 parsed_field（原始识别结果层）按材料 join 上材料类型与文件名。
    理解层只拿要素ID + 值 + 来源材料，原文与 bbox 留在库里，需要审计时再关联查。
    """
    with tx() as conn:
        rows = conn.execute(
            "SELECT pf.material_id, um.material_type, um.filename, um.uploaded_at,"
            "       pf.field_name, pf.field_value, pf.confidence, pf.page, pf.bbox"
            "  FROM parsed_field pf"
            "  JOIN upload_material um ON um.material_id = pf.material_id"
            " WHERE um.task_id = ?"
            " ORDER BY um.uploaded_at, pf.material_id, pf.field_name",
            (task_id,),
        ).fetchall()
    out: list[dict] = []
    for r in rows:
        out.append({
            "element_id": f"{r['material_id']}#{r['field_name']}",
            "material_id": r["material_id"],
            "material_type": r["material_type"] or "",
            "filename": r["filename"],
            "field_code": r["field_name"],
            "field_value": r["field_value"],
            "parse_confidence": r["confidence"],
            "page": r["page"],
            "bbox": r["bbox"],
        })
    return out


def list_align_rules(enabled_only: bool = True) -> list[dict]:
    """对齐规则配置（第一层用）。按 priority 升序跑。"""
    sql = "SELECT * FROM align_rule"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY priority, rule_id"
    with tx() as conn:
        rows = conn.execute(sql).fetchall()
    out: list[dict] = []
    for r in rows:
        try:
            params = json.loads(r["params"] or "{}")
        except Exception:                              # noqa: BLE001
            params = {}
        out.append({
            "rule_id": r["rule_id"], "rule_kind": r["rule_kind"], "params": params,
            "priority": r["priority"], "confidence": r["confidence"],
            "enabled": r["enabled"], "description": r["description"],
        })
    return out


def save_align_rules(rules: list[dict]) -> int:
    """覆盖写对齐规则配置（配置页保存用）。返回写入条数。"""
    now = _now()
    with tx() as conn:
        conn.execute("DELETE FROM align_rule")
        for r in rules:
            conn.execute(
                "INSERT INTO align_rule"
                " (rule_id, rule_kind, params, priority, confidence, enabled, description, created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (r["rule_id"], r["rule_kind"],
                 json.dumps(r.get("params") or {}, ensure_ascii=False),
                 int(r.get("priority") or 100), float(r.get("confidence") or 0.9),
                 1 if r.get("enabled", 1) else 0, r.get("description") or "", now),
            )
    return len(rules)


def save_entity(task_id: str, entity: dict) -> str:
    """写业务实体。entity_id 已给就用给定的，否则生成。"""
    eid = entity.get("entity_id") or f"ENT-{uuid.uuid4().hex[:12]}"
    with tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO biz_entity"
            " (entity_id, task_id, canonical_name, entity_kind, uscc, evidence,"
            "  confidence, source, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (eid, task_id, entity.get("canonical_name") or "",
             entity.get("entity_kind") or "", entity.get("uscc") or "",
             json.dumps(entity.get("evidence") or [], ensure_ascii=False),
             float(entity.get("confidence") or 0),
             entity.get("source") or "", _now()),
        )
    return eid


def list_entities(task_id: str) -> list[dict]:
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM biz_entity WHERE task_id=? ORDER BY created_at, entity_id",
            (task_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["evidence"] = json.loads(d.get("evidence") or "[]")
        except Exception:                              # noqa: BLE001
            d["evidence"] = []
        out.append(d)
    return out


def save_binding(task_id: str, binding: dict) -> str:
    """写要素归属映射。field_value 原样存原始识别值，不做任何改写。"""
    bid = binding.get("binding_id") or f"BIND-{uuid.uuid4().hex[:12]}"
    with tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO element_binding"
            " (binding_id, task_id, material_id, field_code, field_value, entity_id,"
            "  role, confidence, source, evidence_refs, conflict, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (bid, task_id, binding.get("material_id") or "",
             binding.get("field_code") or "", binding.get("field_value"),
             binding.get("entity_id"), binding.get("role"),
             float(binding.get("confidence") or 0), binding.get("source") or "",
             json.dumps(binding.get("evidence_refs") or [], ensure_ascii=False),
             1 if binding.get("conflict") else 0, _now()),
        )
    return bid


def list_bindings(task_id: str) -> list[dict]:
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM element_binding WHERE task_id=?"
            " ORDER BY material_id, field_code", (task_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["evidence_refs"] = json.loads(d.get("evidence_refs") or "[]")
        except Exception:                              # noqa: BLE001
            d["evidence_refs"] = []
        d["conflict"] = bool(d.get("conflict"))
        out.append(d)
    return out


def clear_bindings(task_id: str) -> None:
    """清掉本任务的映射与实体（重跑前调用）。冲突表保留 —— 那是人工裁决留痕。"""
    with tx() as conn:
        conn.execute("DELETE FROM element_binding WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM biz_entity WHERE task_id=?", (task_id,))


def save_conflict(task_id: str, conflict: dict) -> str:
    """写语义冲突。默认 open（待人工裁决），不自动拍板。"""
    cid = conflict.get("conflict_id") or f"CF-{uuid.uuid4().hex[:12]}"
    with tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO align_conflict"
            " (conflict_id, task_id, conflict_type, entity_id, subject, detail,"
            "  evidence_refs, sources, status, resolution, resolved_by, resolved_at, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, task_id, conflict.get("conflict_type") or "entity_mismatch",
             conflict.get("entity_id"), conflict.get("subject") or "",
             conflict.get("detail") or "",
             json.dumps(conflict.get("evidence_refs") or [], ensure_ascii=False),
             json.dumps(conflict.get("sources") or [], ensure_ascii=False),
             conflict.get("status") or "open", conflict.get("resolution"),
             conflict.get("resolved_by"), conflict.get("resolved_at"), _now()),
        )
    return cid


def list_conflicts(task_id: str, only_open: bool = False) -> list[dict]:
    """列语义冲突。

    only_open=True 时只取**真冲突**（status='open'），不含 pending（置信不足）。
    两者的处理方式不同：真冲突要人裁决，置信不足可以降级继续。
    """
    sql = "SELECT * FROM align_conflict WHERE task_id=?"
    if only_open:
        sql += " AND status='open'"
    sql += " ORDER BY created_at, conflict_id"
    with tx() as conn:
        rows = conn.execute(sql, (task_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for key in ("evidence_refs", "sources"):
            try:
                d[key] = json.loads(d.get(key) or "[]")
            except Exception:                          # noqa: BLE001
                d[key] = []
        out.append(d)
    return out


def resolve_conflict(conflict_id: str, status: str, resolution: str,
                     operator_id: str = "", operator_name: str = "") -> bool:
    """人工裁决语义冲突。status: resolved / ignored。"""
    with tx() as conn:
        cur = conn.execute(
            "UPDATE align_conflict SET status=?, resolution=?, resolved_by=?, resolved_at=?"
            " WHERE conflict_id=? AND status='open'",
            (status, resolution, operator_id or operator_name or "", _now(), conflict_id),
        )
        return cur.rowcount > 0


# ============================================================================
# 13. 轮次快照与任务生命周期
#     一轮 = 一个 thread + 一份 snapshot。一个 task 同时只一个活跃 thread。
# ============================================================================

def _snap_json(value) -> str:
    """快照 JSON 序列化：消息对象等非纯数据用 str 兜底，不让归档因脏字段挂掉。"""
    return json.dumps(value, ensure_ascii=False, default=str)


def save_snapshot(task_id: str, round_no: int, *, thread_id: str = "",
                  trigger: str = "initial", reason: str = "", status: str = "",
                  verdict: str = "", material_ids=None, fields=None,
                  consistency=None, entities=None, bindings=None, conflicts=None,
                  hit_rules=None, receipts=None, gate_log=None, versions=None) -> str:
    """固化一轮证据；同 (task_id, round_no) 重入则覆盖该行（幂等）。返回 snapshot_id。

    永不删除——历史轮次是「规则升级前后逐轮对比」的唯一依据。
    """
    sid = f"SNAP-{uuid.uuid4().hex[:12]}"
    now = _now()
    payload = (
        task_id, round_no, thread_id or None, trigger, reason or None,
        status or None, verdict or None,
        _snap_json(material_ids or []), _snap_json(fields or {}),
        _snap_json(consistency or {}), _snap_json(entities or []),
        _snap_json(bindings or []), _snap_json(conflicts or []),
        _snap_json(hit_rules or []), _snap_json(receipts or []),
        _snap_json(gate_log or []), _snap_json(versions or {}), now,
    )
    with tx() as conn:
        row = conn.execute("SELECT snapshot_id FROM review_snapshot"
                           " WHERE task_id=? AND round_no=?",
                           (task_id, round_no)).fetchone()
        if row:
            sid = row["snapshot_id"]
            conn.execute(
                "UPDATE review_snapshot SET thread_id=?,trigger=?,reason=?,status=?,"
                " verdict=?,material_ids=?,fields=?,consistency=?,entities=?,bindings=?,"
                " conflicts=?,hit_rules=?,receipts=?,gate_log=?,versions=?,created_at=?"
                " WHERE snapshot_id=?", payload[2:] + (sid,))
        else:
            conn.execute(
                "INSERT INTO review_snapshot (snapshot_id,task_id,round_no,thread_id,"
                " trigger,reason,status,verdict,material_ids,fields,consistency,entities,"
                " bindings,conflicts,hit_rules,receipts,gate_log,versions,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (sid,) + payload)
        # 任务主表记最新快照号、当前轮次与终态
        conn.execute(
            "UPDATE review_task SET snapshot_id=?, check_round=MAX(check_round,?),"
            " status=COALESCE(?,status), verdict=COALESCE(?,verdict), updated_at=?"
            " WHERE task_id=?", (sid, round_no, status or None, verdict or None, now, task_id))
    return sid


def get_snapshot(snapshot_id: str) -> dict | None:
    with tx() as conn:
        row = conn.execute("SELECT * FROM review_snapshot WHERE snapshot_id=?",
                           (snapshot_id,)).fetchone()
    return _decode_snapshot(dict(row)) if row else None


def get_round_snapshot(task_id: str, round_no: int) -> dict | None:
    with tx() as conn:
        row = conn.execute("SELECT * FROM review_snapshot WHERE task_id=? AND round_no=?",
                           (task_id, round_no)).fetchone()
    return _decode_snapshot(dict(row)) if row else None


def list_snapshots(task_id: str) -> list[dict]:
    """按轮次升序列出全部快照（永久留档，不删）。"""
    with tx() as conn:
        rows = conn.execute("SELECT * FROM review_snapshot WHERE task_id=?"
                            " ORDER BY round_no", (task_id,)).fetchall()
    return [_decode_snapshot(dict(r)) for r in rows]


def _decode_snapshot(row: dict) -> dict:
    for key in ("material_ids", "fields", "consistency", "entities", "bindings",
                "conflicts", "hit_rules", "receipts", "gate_log", "versions"):
        try:
            row[key] = json.loads(row.get(key) or ("[]" if key in
                        ("material_ids", "entities", "bindings", "conflicts",
                         "hit_rules", "receipts", "gate_log") else "{}"))
        except Exception:                              # noqa: BLE001
            row[key] = None
    return row


def set_task_status(task_id: str, status: str, verdict: str | None = None,
                    *, force: bool = False) -> None:
    """推进任务生命周期状态；verdict 传 None 表示不动。

    终态（archived）默认不可改回非终态——resume 会重放 intake，那里会写 running，
    不拦就会把已审结任务打回在途。只有 rerun/supplement API 开新轮时显式
    force=True 才允许从终态转出。
    """
    with tx() as conn:
        row = conn.execute("SELECT status FROM review_task WHERE task_id=?",
                           (task_id,)).fetchone()
        if (not force and row and row["status"] == "archived"
                and status != "archived"):
            return
        if verdict is None:
            conn.execute("UPDATE review_task SET status=?, updated_at=? WHERE task_id=?",
                         (status, _now(), task_id))
        else:
            conn.execute("UPDATE review_task SET status=?, verdict=?, updated_at=?"
                         " WHERE task_id=?", (status, verdict, _now(), task_id))


def claim_active_thread(task_id: str, thread_id: str) -> bool:
    """并发闸：抢占本任务的活跃 thread。仅当 active_thread_id 为空时成功（CAS）。"""
    with tx() as conn:
        cur = conn.execute(
            "UPDATE review_task SET active_thread_id=?, updated_at=?"
            " WHERE task_id=? AND (active_thread_id IS NULL OR active_thread_id='')",
            (thread_id, _now(), task_id),
        )
        return cur.rowcount > 0


def release_active_thread(task_id: str, thread_id: str) -> bool:
    """释放活跃 thread：只释放自己持有的，防止 A 误放 B。"""
    with tx() as conn:
        cur = conn.execute(
            "UPDATE review_task SET active_thread_id=NULL, updated_at=?"
            " WHERE task_id=? AND active_thread_id=?", (_now(), task_id, thread_id))
        return cur.rowcount > 0


def list_task_rounds(task_id: str) -> list[dict]:
    """任务聚合视图：状态 + 轮次列表摘要，供 GET /tasks/{id} 一次查全。"""
    task = get_task(task_id)
    if not task:
        return []
    with tx() as conn:
        rows = conn.execute(
            "SELECT snapshot_id,round_no,thread_id,trigger,reason,status,verdict,created_at"
            " FROM review_snapshot WHERE task_id=? ORDER BY round_no", (task_id,)).fetchall()
    return [dict(r) for r in rows]
