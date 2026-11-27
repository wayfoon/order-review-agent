# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-05-11
# ============================================================

# -*- coding: utf-8 -*-
"""从 db.DICTIONARY + 真实库结构生成《数据库数据字典.md》，避免文档与代码漂移。

用法（任意工作目录均可）：
    order-review-agent\\.venv\\Scripts\\python.exe order-review-agent\\scripts\\gen_dict.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # scripts/gen_dict.py → order-review-agent
sys.path.insert(0, str(ROOT / "src"))
from agent import db  # noqa: E402

OUT = ROOT / "docs" / "数据库数据字典.md"

# 表顺序 = 编号顺序（0 字典 → 1a/1b 模板 → 2 任务 → 3/3b 材料 → 4 要素 → 5 校验）
ORDER = ["db_dictionary", "checklist_version", "checklist_item", "review_task",
         "upload_material", "material_status_log", "parsed_field", "check_result"]

TABLE_PURPOSE = {
    "review_task": "2 任务主表",
    "upload_material": "3 上传材料表",
    "material_status_log": "3b 状态留痕（附加）",
    "parsed_field": "4 结构化要素表",
    "check_result": "5 校验结果表",
    "checklist_version": "1a 材料清单模板 · 版本头",
    "checklist_item": "1b 材料清单模板 · 清单项",
    "db_dictionary": "0 库自述（数据字典）",
}


def main() -> None:
    db.init_db()
    conn = db.connect()
    conn.row_factory = None

    lines = [
        "# 数据库数据字典",
        "",
        "锋卫 AI 审单 · 感知层内嵌库（SQLite 单文件 `data/order_review.db`）。",
        "",
        "> 本文件由 `src/agent/db.py` 的 `DICTIONARY` 常量自动生成，**不要手改**。",
        "> 改字段的流程：改 DDL → 改 `DICTIONARY` → 重跑 `scripts/gen_dict.py`。",
        "> 任一环节漏掉，`db.check_dictionary()` 会返回差异并在启动日志里打印。",
        "",
        "## 一、材料清单模板是哪个表",
        "",
        "**两张表合起来才是「材料清单模板」**，缺一不可：",
        "",
        "| 表 | 角色 | 一句话 |",
        "|---|---|---|",
        "| `checklist_version` | 版本头 | 一版一行，记版本号、状态（draft/active/retired）、生效日、发布人 |",
        "| `checklist_item` | 清单项 | 一版多行，每行 = 一个必传附件类型 + 适用三元组 + 是否必传 + 最少份数 |",
        "",
        "为什么不合成一张表：模板要带版本号，且 active 版发布后不可改。"
        "版本信息（发布人、生效日、状态）若混在项表里，每行重复存一遍，"
        "改一次状态就要更新 N 行，做不到「一版发布后冻结」。",
        "",
        "查当前生效模板：",
        "",
        "```sql",
        "-- 当前生效版本",
        "SELECT version, name, effective_from FROM checklist_version WHERE status = 'active';",
        "",
        "-- 该版本的全部清单项（含通配行）",
        "SELECT item, label, product, structure, stage, required, min_count, trigger_tags",
        f"  FROM checklist_item WHERE version = '{db.CHECKLIST_VERSION}' ORDER BY sort_no;",
        "```",
        "",
        "**必传级别 `required` 是三值**，不是布尔：",
        "",
        "| 值 | 含义 | 没上传时结论 | 影响齐套 |",
        "|---|---|---|---|",
        "| `1` | 固定必传 | 缺失 | 是 |",
        "| `2` | 可选（非必传，传了就校验） | 不适用（reason 注明「可选项，本单未上传」） | 否 |",
        "| `0` | 条件必传，看 `trigger_tags` | 标签未命中 → 不适用；命中未传 → 缺失 | 命中时是 |",
        "",
        "当前生效版 `" + db.CHECKLIST_VERSION + "` 只有**合同、发票**是固定必传，"
        "OA审批单/确权函/中登/征信为可选，报关单/物流单为条件必传。",
        "早前两版 `" + db.LEGACY_VERSION + "` / `" + db.PRIOR_VERSION + "` 已置 retired，"
        "只供历史任务按建单时锁定的版本回溯。",
        "",
        "运行时**不要**直接查这两张表做判断，要调 `db.resolve_checklist()` / "
        "`db.get_task_checklist()`：三元组匹配、通配优先级、条件触发都在那一个函数里收敛，"
        "散着写必然漂移。",
        "",
        "## 二、表清单与关系",
        "",
        "```",
        "checklist_version 1 ──< N checklist_item          模板版本 → 版本下的清单项",
        "",
        "review_task 1 ──< N upload_material               一张申请单 → 多份材料",
        "review_task 1 ──< N check_result                  一张申请单 → 多轮校验结果",
        "review_task N ──> 1 checklist_version             建单即锁定当时的模板版本",
        "",
        "upload_material 1 ──< N material_status_log       一份材料 → 多条状态留痕",
        "upload_material 1 ──< N parsed_field              一份材料 → 多个结构化要素",
        "",
        "check_result N ──> 1 upload_material              结论引用「依据材料」（可空）",
        "```",
        "",
        "| # | 表名 | 职责 |",
        "|---|---|---|",
    ]
    for t in ORDER:
        d = next(x for x in db.DICTIONARY if x["table"] == t)
        lines.append(f"| {TABLE_PURPOSE[t].split()[0]} | `{t}` | {d['comment']} |")

    lines += ["", "## 三、字段明细", ""]

    for t in ORDER:
        d = next(x for x in db.DICTIONARY if x["table"] == t)
        cols = {r[1]: r for r in conn.execute(f"PRAGMA table_info({t})")}
        lines += [f"### {TABLE_PURPOSE[t]} `{t}`", "", f"**表说明**：{d['comment']}", "",
                  "| 字段 | 类型 | 可空 | 默认值 | 说明 |", "|---|---|---|---|---|"]
        for col, comment in d["columns"]:
            r = cols.get(col) or (None,) * 6
            typ, notnull, dflt, pk = r[2], r[3], r[4], r[5]
            # SQLite 的 TEXT PRIMARY KEY 允许 NULL（历史怪癖，与标准 SQL 不同），
            # 直接按 PRAGMA 输出会显示「可空=是」，容易被误读成主键可以不填。
            nullable = "否" if (notnull or pk) else "是"
            if pk:
                nullable += "（主键）"
            lines.append(
                f"| `{col}` | {typ or '—'} | {nullable} "
                f"| {('`' + str(dflt) + '`') if dflt is not None else '—'} | {comment} |"
            )

        idxs = [row[0] for row in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=?"
            " AND sql IS NOT NULL", (t,))]
        if idxs:
            lines += ["", "索引 / 唯一约束：", "", "```sql"]
            lines += [s + ";" for s in idxs]
            lines += ["```"]
        lines.append("")

    lines += [
        "## 四、约束与业务口径（写死在设计里，别改回去）",
        "",
        "1. **同一任务内同内容只算一份材料**：`ux_material_task_sha (task_id, sha256)`。"
        "重复上传返回已有行，不新增、不重复留痕。",
        "2. **清单项 `item` 就是附件类型**：与 `upload_material.material_type` 同一套编码，"
        "校验时直接相等比对，不做第二层映射（避免双写不一致）。",
        "3. **材料状态只描述材料自己**：`已上传 → 已分类 → 已解析`，另有 `解析失败` `待确认`。"
        "「齐套 / 缺失 / 无效 / 不适用」是 `check_result` 的结论，不是材料状态。",
        "   > 例：传了报关单但本单不跨境 —— 材料照样是「已解析」，校验结论记「不适用」。",
        "4. **多份同类取最新**：`ORDER BY uploaded_at DESC`，同秒用 `material_id` 兜底。"
        "最新那份解析失败即判「无效」，不回退旧版。",
        "5. **模板 active 后不可改**：只能发新版本，旧版置 `retired`。"
        "`review_task.checklist_version` 建单时锁定，历史任务永远按当时口径回溯。",
        "6. **状态必须留痕**：每次变更写 `material_status_log` 一行，首次入库 `from_status` 为 NULL；"
        "留痕按 `material_id` 归档，**不挂 task_id**（材料会跨任务复用，历史属于材料自己）。",
        "9. **结论覆盖写**：`check_result` 每任务只存当前一轮，补件重跑整批覆盖、`material_id` 指向最新材料；"
        "轮次记在 `review_task.check_round`。要回溯材料沿革看 `material_status_log`，不要指望结论表存历史。",
        "10. **旧版标已失效**：同类多份以最新那份为准，其余材料状态置「已失效」、留在 `upload_material` "
        "且保留 task_id 便于审计，但不进 `check_result`。「已失效」=被顶替，「无效」=本身不合格，两者不同。",
        "7. **增量幂等键**：`(upload_material.sha256, parsed_field.engine_version)`，"
        "同一份文件换名重传不重跑解析。",
        "8. **可选项不阻塞齐套**：`required=2` 的项没传记「不适用」，传了但解析失败记「无效」，"
        "两种都不进缺口、不触发补件；审单员在明细里能看到，但放款不被卡。",
        "",
        "## 五、常用查询",
        "",
        "```sql",
        "-- 查全库注释（SQLite 没有 COMMENT ON，注释存在这里）",
        "SELECT table_name, column_name, comment FROM db_dictionary",
        " WHERE table_name = 'checklist_item' ORDER BY rowid;",
        "",
        "-- 某任务当前齐套概览（结论表按任务覆盖写，表里就只有这一轮）",
        "SELECT item, conclusion, trigger_reason, material_id, round_no",
        "  FROM check_result WHERE task_id = :task ORDER BY item;",
        "",
        "-- 某份材料的完整状态链",
        "SELECT from_status, to_status, reason, operator, changed_at",
        "  FROM material_status_log WHERE material_id = :mat ORDER BY log_id;",
        "",
        "-- 谁传了什么、什么时候传的、解析到哪一步",
        "SELECT filename, material_type, confidence, status, uploaded_at, size_bytes",
        "  FROM upload_material WHERE task_id = :task ORDER BY uploaded_at DESC;",
        "```",
        "",
    ]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")

    gaps = db.check_dictionary()
    print(f"已生成 {OUT}")
    print(f"表 {len(ORDER)} 张，字段注释 {sum(len(next(x for x in db.DICTIONARY if x['table']==t)['columns']) for t in ORDER)} 条")
    print("一致性校验：", "通过" if not gaps else gaps)
    conn.close()


if __name__ == "__main__":
    main()
