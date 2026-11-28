# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-10
# ============================================================

"""
锋卫 AI 审单 · 登记接口（文件上传 / 清单 / 留痕查询）
====================================================

挂载方式：langgraph.json 的 http.app 指向本模块的 app，与 LangGraph 自带路由共存。

    "http": { "app": "agent.api:app" }

只做这几件事，不做别的：
    POST /perception/upload                        收文件 → 算哈希 → 去重 → 落库
    GET  /perception/tasks/{task_id}/materials     查该任务已登记材料
    GET  /perception/tasks/{task_id}/checklist     查该任务解析后的适用清单（模板视角）
    GET  /perception/tasks/{task_id}/check-results 查最新一轮校验结果（哪个在/哪个缺）
    GET  /perception/files/{material_id}           取原件（inline，可直接在浏览器打开）
    GET  /perception/materials/{material_id}/log   查该材料的状态变更留痕
    PATCH /perception/materials/{material_id}      人工纠正材料类型（解决「待确认」无入口的死路）
    POST /perception/materials/{material_id}/reparse  单份材料重新解析（走通道降级链）
    GET  /perception/checklist                     查模板（可按三元组解析）
    GET  /perception/health                        健康检查

两个实现约束（都踩过）：
  1. 用 Starlette 而不是 FastAPI：本机 venv 已有 starlette（langgraph-api 依赖），
     没装 fastapi。少一个包，接口行为一样。python-multipart 已具备。
  2. 所有 SQLite 操作必须 `await asyncio.to_thread(...)`：langgraph dev 内置
     blockbuster，在 async 处理函数里直接做同步 IO（连 os.mkdir 都算）会被拦截，
     接口直接返回 500。库操作放线程池，既不阻塞事件循环，也不触发检测。
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import secrets
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from agent import db

# 允许前端（Next.js dev server）与 LangGraph Studio 跨域调用。
# Studio 实际运行在 https://smith.langchain.com，浏览器从该页面请求本机 2024，
# 若不放行其 Origin，OPTIONS 预检会返回 400 Disallowed CORS origin，
# 页面表现就是 "Failed to initialize Studio / Failed to fetch"。
#
# state-viewer.html（本地 State/图结构验收页）也走这条链路，且**必须带
# Authorization 头**——strict 模式下不带就是 401。而带 Authorization 属于
# 非简单请求，浏览器会先发 OPTIONS 预检；预检不被放行就直接 Failed to fetch，
# 请求根本到不了后端（这跟 401 是两层独立的坑，必须同时解）。
#   · "null"：file:// 双击打开时浏览器发的 Origin 就是 null
#   · 8080   ：交付文档里写的静态服务备选路径（python -m http.server 8080）
# 放宽 null 的代价：任意本地文件页面都能读后端。缓解条件是 strict 模式仍要求
# 有效口令（越权读不到他人会话），且本服务只监听 127.0.0.1。
ALLOW_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    # 3000 被占用时 Next dev 会自动退到 3001，本地开发同样要放行
    "http://localhost:3001",
    "http://127.0.0.1:3001",
    "https://smith.langchain.com",
    # file:// 双击打开 state-viewer.html 时的 Origin
    "null",
    # state-viewer.html 的静态服务备选路径
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]


def _err(msg: str, code: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=code)


def _mat_view(row: dict) -> dict:
    """对外只暴露必要字段，storage_path 给相对路径，不暴露磁盘绝对路径。"""
    attempts = row.get("parse_attempts")
    if isinstance(attempts, str):
        try:
            attempts = json.loads(attempts)
        except Exception:                        # noqa: BLE001
            attempts = []
    return {
        "material_id": row["material_id"],
        # 主图从 uploads[0].task_id 取审单任务号（建单入参），缺了直接报错，
        # 不再用固定号兜底——那会把不同会话的材料串到同一任务下。
        "task_id": row["task_id"],
        "filename": row["filename"],
        "ext": row.get("ext"),
        "size": row["size_bytes"],
        "sha256": row["sha256"],
        "storage_path": row.get("storage_path"),
        "material_type": row.get("material_type"),
        "confidence": row.get("confidence"),
        "status": row["status"],
        "uploaded_at": row.get("uploaded_at"),
        "duplicate": bool(row.get("duplicate", False)),
        # 解析尝试留痕：通道降级链逐级结果，「为什么失败」不用翻日志
        "parse_attempts": attempts or [],
    }


def _register_files(task_id: str, uploader: str, forced_type: str | None,
                    payloads: list[tuple[str, str | None, bytes]],
                    scene: dict | None = None) -> dict:
    """同步落库（在线程池里跑）。

    · 扩展名白名单 + 单文件大小上限，挡住误拖的可执行文件
    · sha256 去重：同一任务内重复上传返回原记录（duplicate=true），不新增行
    · 原始文件落 data/uploads/<sha 前2位>/<sha>.<ext>，库内只存相对路径
    · scene 决定用哪套清单模板（产品/结构/阶段/tags），没传就用应收融资默认口径
    """
    db.init_db()
    db.ensure_task(task_id, **(scene or {}))

    items, skipped = [], []
    for name, mime, data in payloads:
        ext = Path(name).suffix.lower()
        if ext not in db.ALLOWED_EXT:
            skipped.append({"filename": name,
                            "reason": f"不支持的类型 {ext or '(无扩展名)'}"})
            continue
        if not data:
            skipped.append({"filename": name, "reason": "空文件"})
            continue
        if len(data) > db.MAX_FILE_MB * 1024 * 1024:
            skipped.append({"filename": name,
                            "reason": f"超过 {db.MAX_FILE_MB} MB 上限"})
            continue

        sha, rel = db.save_bytes(data, name)
        row = db.insert_material(
            task_id=task_id, filename=name, sha256=sha, size_bytes=len(data),
            storage_path=rel, mime=mime, uploader=uploader,
            material_type=forced_type,
        )
        items.append(_mat_view(row))

    return {"items": items, "skipped": skipped}


async def upload(request: Request) -> JSONResponse:
    """接收一个或多个文件，逐个登记。"""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        return _err("请用 multipart/form-data 上传")

    form = await request.form()
    files = form.getlist("files")
    if not files:
        return _err("没有收到文件字段 files")

    # 与图节点 uploads 分支口径一致：任务号必须显式，拒绝默认号兜底（防串单）。
    task_id = (form.get("task_id") or "").strip()
    if not task_id:
        return _err("task_id 必填：上传材料必须显式指定审单任务号，不接受默认任务号")
    uploader = (form.get("uploader") or "client").strip()
    forced_type = (form.get("material_type") or "").strip() or None
    tags = [t for t in (form.get("tags") or "").replace("，", ",").split(",") if t.strip()]

    scene = {
        "product": (form.get("product") or "").strip() or "应收账款融资",
        "structure": (form.get("structure") or "").strip() or "应收账款转让",
        "stage": (form.get("stage") or "").strip() or "融资放款前",
        "tags": tags,
    }

    # 先把文件读进内存（异步），再把落库整体丢线程池（同步）
    payloads: list[tuple[str, str | None, bytes]] = []
    for up in files:
        name = getattr(up, "filename", None)
        if not name:
            continue
        payloads.append((name, getattr(up, "content_type", None), await up.read()))

    result = await asyncio.to_thread(_register_files, task_id, uploader,
                                     forced_type, payloads, scene)
    items = result["items"]
    return JSONResponse({
        "ok": True,
        "task_id": task_id,
        "count": len(items),
        "new": sum(1 for i in items if not i["duplicate"]),
        "items": items,
        "skipped": result["skipped"],
    })


def _list_materials(task_id: str) -> list[dict]:
    db.init_db()
    return db.list_materials(task_id)


async def list_materials(request: Request) -> JSONResponse:
    task_id = request.path_params["task_id"]
    rows = await asyncio.to_thread(_list_materials, task_id)
    return JSONResponse({
        "ok": True,
        "task_id": task_id,
        "count": len(rows),
        "items": [_mat_view(r) for r in rows],
    })


def _resolve_file(material_id: str) -> tuple[dict | None, Path | None, str]:
    """material_id → (库行, 磁盘绝对路径, 错误说明)。同步，跑在线程池里。"""
    db.init_db()
    row = db.get_material(material_id)
    if not row:
        return None, None, "材料不存在"
    rel = (row.get("storage_path") or "").strip()
    if not rel or rel.startswith("demo://"):
        return row, None, "演示材料没有原件（仅用于流程演示）"
    path = (db.DATA_DIR / rel).resolve()
    # 防目录穿越：解析后必须仍在 data/ 目录下
    if db.DATA_DIR.resolve() not in path.parents:
        return row, None, "存储路径非法"
    if not path.exists():
        return row, None, "原件已丢失，请重新上传"
    return row, path, ""


async def download(request: Request) -> FileResponse | JSONResponse:
    """取原件：默认 inline，PDF/图片直接在浏览器打开；带 ?download=1 改为下载。"""
    material_id = request.path_params["material_id"]
    row, path, err = await asyncio.to_thread(_resolve_file, material_id)
    if row is None:
        return _err(err, 404)
    if path is None:
        return _err(err, 410)

    as_attachment = (request.query_params.get("download") or "").lower() in (
        "1", "true", "yes",
    )
    media_type = (row.get("mime")
                  or mimetypes.guess_type(row["filename"])[0]
                  or "application/octet-stream")
    return FileResponse(
        path,
        media_type=media_type,
        filename=row["filename"],
        content_disposition_type="attachment" if as_attachment else "inline",
        headers={"Cache-Control": "private, max-age=300"},
    )


def _read_checklist(version: str | None = None, scene: dict | None = None) -> dict:
    """不带场景 → 返回模板原始行（后台配置页看）；带场景 → 返回解析后的适用清单。"""
    db.init_db()
    ver = db.get_version(version) or db.get_version()
    if scene:
        items = db.resolve_checklist(version=version, **scene)
        mode = "resolved"
    else:
        items = db.list_template_items(version)
        mode = "raw"
    return {"version": (ver or {}).get("version") or db.CHECKLIST_VERSION,
            "meta": ver, "mode": mode, "items": items}


async def checklist(request: Request) -> JSONResponse:
    q = request.query_params
    scene = None
    if any(q.get(k) for k in ("product", "structure", "stage", "tags")):
        scene = {
            "product": q.get("product") or "应收账款融资",
            "structure": q.get("structure") or "应收账款转让",
            "stage": q.get("stage") or "融资放款前",
            "tags": [t.strip() for t in (q.get("tags") or "").split(",") if t.strip()],
        }
    data = await asyncio.to_thread(_read_checklist, q.get("version"), scene)
    return JSONResponse({"ok": True, **data, "count": len(data["items"])})


def _read_task_checklist(task_id: str) -> list[dict]:
    db.init_db()
    return db.get_task_checklist(task_id)


async def task_checklist(request: Request) -> JSONResponse:
    """该任务按建单时锁定的版本 + 三元组/tags 解析出的清单，带适用性与触发原因。"""
    task_id = request.path_params["task_id"]
    items = await asyncio.to_thread(_read_task_checklist, task_id)
    task = await asyncio.to_thread(db.get_task, task_id)
    return JSONResponse({"ok": True, "task_id": task_id, "task": task,
                         "count": len(items), "items": items})


def _read_completeness(task_id: str) -> dict:
    db.init_db()
    return db.get_task_completeness(task_id)


async def task_check_results(request: Request) -> JSONResponse:
    """按 taskId 查最新一轮校验结果：整体状态 + 逐项「哪个在、哪个缺」。

    与 /checklist 的区别：那个返回模板要求（必传/可选/条件），这个返回实际结论。
    传了合同还没审单时也能查——逐项标「未校验」，不会返回空数组。
    """
    task_id = request.path_params["task_id"]
    data = await asyncio.to_thread(_read_completeness, task_id)
    return JSONResponse({"ok": True, **data})


def _read_log(material_id: str) -> list[dict]:
    db.init_db()
    return db.list_status_log(material_id)


async def material_log(request: Request) -> JSONResponse:
    """状态留痕：每次变更一行，answer「谁在什么时候把它从哪一步推到哪一步」。"""
    material_id = request.path_params["material_id"]
    rows = await asyncio.to_thread(_read_log, material_id)
    return JSONResponse({"ok": True, "material_id": material_id,
                         "count": len(rows), "items": rows})


# ===========================================================================
# 人工纠正材料类型 / 单份重解析
# 这两条解决的是同一个死路：分类判「待确认」时提示「请人工指定类型」，
# 但此前既没有改类型的接口，也没有重解析的入口——用户除了改名重传无路可走。
# ===========================================================================

def _patch_material(material_id: str, payload: dict) -> tuple[dict, str, int]:
    """人工纠正材料类型（同步，跑在线程池里）。

    改类型 = 旧要素作废 + 状态回到「已分类」+ 强制留痕（谁改的、从哪改到哪）。
    为什么必须清要素：不同清单项的抽取规则不同（合同抽合同编号/到期日，
    发票抽发票号码/购买方），旧要素混进来会直接污染理解层与决策。
    """
    db.init_db()
    row = db.get_material(material_id)
    if not row:
        return {}, "材料不存在", 404
    task = db.get_task(row.get("task_id") or "")
    if task and task.get("status") == "archived":
        return {}, "任务已归档，材料类型与要素已固化在快照中；请走补件重审或发起新申请", 409

    operator = str(payload.get("operator") or "client").strip() or "client"
    mtype = str(payload.get("material_type") or "").strip()
    if not mtype:
        return {}, "缺少 material_type", 400

    labels = {it["item"]: (it.get("label") or it["item"])
              for it in db.list_template_items()}
    if mtype not in labels:
        return {}, f"未知材料类型 {mtype}；可选：{ '/'.join(sorted(labels)) }", 400

    if row.get("status") == db.ST_SUPERSEDED:
        return {}, "该材料已被同类新版本取代，改类型没有意义，请改最新那份", 409

    old_type = row.get("material_type") or "待确认"
    old_label = labels.get(old_type, old_type)
    if old_type == mtype and row.get("status") == db.ST_CLASSIFIED:
        return _mat_view(row), "", 200          # 幂等：没变就直回，不刷留痕

    db.clear_fields(material_id)                # 旧要素按旧类型抽的，全部作废
    db.set_material_status(
        material_id, db.ST_CLASSIFIED,
        material_type=mtype, confidence=1.0,
        task_id=row.get("task_id"), operator=operator, force_log=True,
        reason=f"人工指定类型：{labels[mtype]}（原 {old_label}）",
    )
    return _mat_view(db.get_material(material_id) or row), "", 200


async def patch_material(request: Request) -> JSONResponse:
    """人工纠正材料类型（PATCH /perception/materials/{id}）。

    只改类型，不重解析——改完调用 /reparse，或下次审单时由解析节点自动重解。
    分开做是为了让前端能先给用户看「改了会影响哪些要素」，再决定是否立即重解析。
    请求体带 material_type 与可选 operator。
    """
    material_id = request.path_params["material_id"]
    try:
        payload = await request.json()
    except Exception:                            # noqa: BLE001
        payload = {}
    if not isinstance(payload, dict):
        return _err("请求体必须是 JSON 对象")
    view, err, code = await asyncio.to_thread(_patch_material, material_id, payload)
    if err:
        return _err(err, code)
    return JSONResponse({"ok": True, "material": view})


def _reparse(material_id: str, payload: dict) -> tuple[dict, str, int]:
    """单份材料重新解析：走完整通道降级链，不跑整张图（同步，线程池里跑）。

    与审单时的解析是同一份实现（agent.parser），所以「接口里重试成功、
    审单却还是失败」这种不一致不会发生。
    """
    from agent import parser                        # 局部导入：避免接口层启动期连图

    db.init_db()
    row = db.get_material(material_id)
    if not row:
        return {}, "材料不存在", 404
    task = db.get_task(row.get("task_id") or "")
    if task and task.get("status") == "archived":
        return {}, "任务已归档，材料与要素已固化在快照中；请走补件重审或发起新申请", 409
    if row.get("status") == db.ST_SUPERSEDED:
        return {}, "该材料已被同类新版本取代，不再解析", 409

    mtype = row.get("material_type") or ""
    if not mtype or mtype == db.ST_UNCERTAIN:
        return {}, "材料类型未确定，请先用 PATCH 指定类型再重解析", 409

    operator = str(payload.get("operator") or "client").strip() or "client"
    parsed, channel, attempts, reason = parser.parse_material(
        {"doc_id": material_id, "demo": "real",
         "storage_path": row.get("storage_path")}, mtype)

    db.set_parse_attempts(material_id, attempts)
    if parsed:
        db.save_fields(material_id, parsed, channel=channel,
                       engine_version=parser.ENGINE_VERSION)
        db.set_material_status(
            material_id, db.ST_PARSED, task_id=row.get("task_id"), operator=operator,
            reason=f"人工重解析：{parser.CHANNEL_LABELS.get(channel, channel)}"
                   f"抽出 {len(parsed)} 个要素",
        )
    else:
        db.set_material_status(
            material_id, db.ST_PARSE_FAILED, task_id=row.get("task_id"), operator=operator,
            reason=f"人工重解析：{reason or '未产出要素'}",
        )

    return {"material": _mat_view(db.get_material(material_id) or row),
            "channel": channel, "field_count": len(parsed),
            "attempts": attempts, "reason": reason}, "", 200


async def reparse_material(request: Request) -> JSONResponse:
    """单份材料重新解析（POST /perception/materials/{id}/reparse）。

    请求体 operator 可空（缺省 client）。
    """
    material_id = request.path_params["material_id"]
    try:
        payload = await request.json()
    except Exception:                            # noqa: BLE001
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    data, err, code = await asyncio.to_thread(_reparse, material_id, payload)
    if err:
        return _err(err, code)
    return JSONResponse({"ok": True, **data})


def _health() -> dict:
    db.init_db()
    ver = db.get_version() or {}
    return {"ok": True, "db": db.DB_PATH.name,
            "checklist_version": ver.get("version"),
            "checklist_items": len(db.list_template_items()),
            "materials": _count_materials()}


def _count_materials() -> int:
    with db.tx() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM upload_material").fetchone()
    return row["n"]


def _list_gates(status: str | None, task_id: str | None,
                thread_id: str | None) -> list[dict]:
    db.init_db()
    rows = db.list_gates(status=status or None, task_id=task_id or None,
                         thread_id=thread_id or None)
    return [db.gate_view(r) for r in rows]


async def gates(request: Request) -> JSONResponse:
    """卡口清单：对外回答「现在有哪些单子在等人批、还剩多久」。

    数据源是 pending_gate 表，不是遍历 thread——超时 worker 与这张表是同一份
    真相，界面显示什么、worker 推进什么，口径一致。
    常用：`?status=pending`（待办）、`?task_id=TASK-xxx`（这单卡在哪）。
    """
    q = request.query_params
    rows = await asyncio.to_thread(_list_gates, q.get("status"),
                                   q.get("task_id"), q.get("thread_id"))
    pending = sum(1 for r in rows if r["status"] in ("pending", "processing"))
    overdue = sum(1 for r in rows if r["overdue"])
    return JSONResponse({"ok": True, "count": len(rows),
                         "pending": pending, "overdue": overdue,
                         "items": rows})


async def health(request: Request) -> JSONResponse:
    """健康检查顺带确认库可读，避免「端口通但库坏了」的假活。"""
    try:
        return JSONResponse(await asyncio.to_thread(_health))
    except Exception as exc:                      # noqa: BLE001 - 探测接口要吞异常
        return _err(f"数据库不可用: {exc}", 500)


# ============================================================================
# 任务聚合与轮次（/tasks/*）
# 一个任务多个轮次，一轮一个 thread + 一份 snapshot。所有库操作走 to_thread。
# 这些路由不在 LangGraph auth 中间件覆盖内，读操作放行、写操作（建单）校验 token。
# ============================================================================

def _sync_task_aggregate(task_id: str) -> dict | None:
    db.init_db()
    task = db.get_task(task_id)
    if not task:
        return None
    return {
        "task": task,
        "rounds": db.list_task_rounds(task_id),
        "check_results": db.list_check_results(task_id),
    }


async def task_detail(request: Request) -> JSONResponse:
    """查任务聚合：当前状态/轮次/活跃 thread + 历史轮次摘要 + 最新校验结论。"""
    task_id = request.path_params["task_id"]
    data = await asyncio.to_thread(_sync_task_aggregate, task_id)
    if data is None:
        return _err(f"任务 {task_id} 不存在", 404)
    return JSONResponse({"ok": True, **data})


def _sync_rounds(task_id: str) -> list[dict]:
    db.init_db()
    return db.list_task_rounds(task_id)


async def task_rounds(request: Request) -> JSONResponse:
    """列任务全部轮次（按轮次升序），供界面渲染「一笔任务的多次审理」。"""
    rows = await asyncio.to_thread(_sync_rounds, request.path_params["task_id"])
    return JSONResponse({"ok": True, "task_id": request.path_params["task_id"],
                         "count": len(rows), "rounds": rows})


def _sync_round_detail(task_id: str, round_no: int) -> dict | None:
    db.init_db()
    return db.get_round_snapshot(task_id, round_no)


async def task_round_detail(request: Request) -> JSONResponse:
    """查单轮快照详情（证据/规则/实体/冲突/卡口回执/版本组合）。"""
    task_id = request.path_params["task_id"]
    try:
        round_no = int(request.path_params["round_no"])
    except (TypeError, ValueError):
        return _err("轮次号必须是整数")
    row = await asyncio.to_thread(_sync_round_detail, task_id, round_no)
    if row is None:
        return _err(f"任务 {task_id} 第 {round_no} 轮快照不存在", 404)
    return JSONResponse({"ok": True, "snapshot": row})


def _sync_create_task(task_id: str, body: dict) -> dict:
    db.init_db()
    return db.ensure_task(
        task_id, org_id=body.get("org_id") or "ORG-BYTTER-001",
        product=body.get("product") or "应收账款融资",
        structure=body.get("structure") or "应收账款转让",
        stage=body.get("stage") or "融资放款前", tags=body.get("tags"),
    )


async def create_task(request: Request) -> JSONResponse:
    """建单：显式给 task_id 建一条任务，状态置 draft，等材料上传后开始审单。"""
    token = _extract_token(request)
    if not token:
        return _err("建单需携带访问令牌", 401)
    user = await asyncio.to_thread(_sync_lookup_user, token)
    if not user:
        return _err("令牌无效或账号已停用", 401)
    try:
        body = await request.json()
    except Exception:                              # noqa: BLE001
        return _err("请求体必须是 JSON")
    task_id = str(body.get("task_id") or "").strip()
    if not task_id:
        return _err("task_id 必填")
    task = await asyncio.to_thread(_sync_create_task, task_id, body)
    return JSONResponse({"ok": True, "task": task}, status_code=201)


# ---------- 重跑：补件重审 / 重新评判 ----------
# 一轮 = 一个 thread + 一份 snapshot。重跑只做「状态准备」，不在这里阻塞跑图：
#   ① 并发闸校验（active_thread_id 必须为空）
#   ② 旧 thread 打 readonly metadata（保留只读，不删）
#   ③ round+1，用 langgraph client 新建 thread（metadata 带 task_id/round_no）
#   ④ 占住 active_thread_id，返回新 thread_id 给前端，由前端发消息触发新一轮图
# 这样复用首轮的 HITL 交互，API 不被长流程挂住。

def _api_url() -> str:
    import os
    return os.getenv("LANGGRAPH_API_URL", "http://127.0.0.1:2024")


def _sync_mark_thread_readonly(thread_id: str, token: str) -> bool:
    """给旧 thread 打 readonly 标记。metadata 是替换语义，必须合并原值再写回。"""
    if not thread_id:
        return False
    from langgraph_sdk import get_sync_client
    client = get_sync_client(url=_api_url(), api_key=token or None)
    try:
        info = client.threads.get(thread_id)
        meta = dict(info.get("metadata") or {})
        meta.update({"readonly": True, "readonly_at": db._now()})
        client.threads.update(thread_id, metadata=meta)
        return True
    except Exception:                              # noqa: BLE001 - thread 不存在也算标记完成
        return False


def _sync_prepare_rerun(task_id: str, trigger: str, reason: str,
                        token: str) -> tuple[str, str, int] | None:
    """准备新一轮：返回 (新thread_id, 错误码, 新轮次)；失败时第二位是错误码。"""
    db.init_db()
    task = db.get_task(task_id)
    if not task:
        return "", "NOT_FOUND", 0
    old_thread = task.get("active_thread_id") or ""
    # 并发闸：active_thread_id 非空 = 还有一轮在跑（归档节点会主动释放），拒绝双跑
    if old_thread:
        return "", "BUSY", 0
    if trigger == "rerun" and not reason.strip():
        return "", "REASON_REQUIRED", 0
    new_round = db.next_check_round(task_id)
    # 旧 thread 只读归档（失败不阻断，但会在 DB 留痕由调用方知悉）
    _sync_mark_thread_readonly(old_thread, token)
    from langgraph_sdk import get_sync_client
    client = get_sync_client(url=_api_url(), api_key=token or None)
    new_thread = client.threads.create(metadata={
        "task_id": task_id, "round_no": new_round, "trigger": trigger,
        "readonly": False, "owner": task.get("org_id") or "",
    })
    tid = new_thread.get("thread_id") or ""
    # 开轮即建：先落一条 running 行，业务库从这一刻起就能查到「本轮在途」。
    # 放在抢闸之前——建行失败直接抛 500，不会留下已占闸却无快照的半成品。
    db.open_round(task_id, new_round, thread_id=tid, trigger=trigger, reason=reason)
    if not db.claim_active_thread(task_id, tid):
        return "", "BUSY", 0
    # 唯一允许从 archived 转出的入口：显式开新一轮，旧轮只读保留。
    db.set_task_status(task_id, "draft", force=True)
    return tid, "", new_round


async def _rerun(request: Request, trigger: str) -> JSONResponse:
    token = _extract_token(request)
    if not token:
        return _err("重跑需携带访问令牌", 401)
    user = await asyncio.to_thread(_sync_lookup_user, token)
    if not user:
        return _err("令牌无效或账号已停用", 401)
    try:
        body = await request.json()
    except Exception:                              # noqa: BLE001
        body = {}
    task_id = request.path_params["task_id"]
    reason = str(body.get("reason") or "").strip()
    result = await asyncio.to_thread(_sync_prepare_rerun, task_id, trigger, reason, token)
    tid, err, new_round = result
    if err == "NOT_FOUND":
        return _err(f"任务 {task_id} 不存在", 404)
    if err == "BUSY":
        return _err(f"任务 {task_id} 已有活跃轮次，拒绝并发重跑", 409)
    if err == "REASON_REQUIRED":
        return _err("重新评判必须给出 reason（升级了什么规则/版本）")
    return JSONResponse({"ok": True, "task_id": task_id, "round_no": new_round,
                         "thread_id": tid, "trigger": trigger,
                         "next": "在新 thread 上发送消息即可开始本轮审单"})


async def rerun_task(request: Request) -> JSONResponse:
    """重新评判：材料不变，规则/引擎/对齐配置升级后重跑。必带 reason。"""
    return await _rerun(request, "rerun")


async def supplement_task(request: Request) -> JSONResponse:
    """补件重审：材料有增减时开新一轮；材料仍上传到同一 task_id。"""
    return await _rerun(request, "supplement")


# ============================================================================
# 账号与登录（/auth/*）
# 自定义路由不在 LangGraph auth 中间件覆盖范围里，所以这里的每个接口都
# **自行**校验 token——别以为挂了 auth.py 就自动有保护。
# 口令永不回传：明文只在建号/重置时出现一次（管理员要转交给本人）。
# ============================================================================

def _extract_token(request: Request) -> str:
    """从请求头里取 token，兼容 Authorization Bearer 与 X-Api-Key（SDK 用后者）。"""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (request.headers.get("x-api-key") or "").strip()


def _user_view(row: dict) -> dict:
    return {"user_id": row["user_id"], "name": row["name"],
            "role": row["role"], "disabled": bool(row.get("disabled"))}


# ---------- 同步段：库操作集中在这几个函数里，统一被 to_thread 调用 ----------
# （langgraph dev 内置 blockbuster，async 里裸调 db.init_db() 会被 os.mkdir 拦下）

def _sync_lookup_user(token: str) -> dict | None:
    db.init_db()
    return db.get_user_by_token(token)


def _sync_user_exists(user_id: str) -> bool:
    db.init_db()
    return db.get_local_user(user_id) is not None


def _sync_upsert_user(user_id: str, name: str, role: str, token: str | None) -> dict:
    db.init_db()
    return db.upsert_local_user(user_id, name, role, token)


def _sync_user_by_id(user_id: str) -> dict | None:
    db.init_db()
    return db.get_local_user(user_id)


def _sync_set_disabled(user_id: str, disabled: bool) -> bool:
    db.init_db()
    return db.set_user_disabled(user_id, disabled)


async def _current_user(request: Request) -> dict | None:
    token = _extract_token(request)
    if not token:
        return None
    return await asyncio.to_thread(_sync_lookup_user, token)


async def _require_admin(request: Request) -> tuple[dict | None, JSONResponse | None]:
    """有身份且是 admin → (user, None)；否则 → (None, 错误响应)。"""
    user = await _current_user(request)
    if not user:
        return None, _err("未携带访问令牌（Authorization: Bearer <token>）", 401)
    if user.get("role") != "admin":
        return None, _err("需要管理员权限", 403)
    return user, None


async def auth_mode(request: Request) -> JSONResponse:
    """前端据此决定要不要弹登录页：strict 必须登录，local 免登录。"""
    from agent.auth import AUTH_MODE, IS_STRICT
    return JSONResponse({"ok": True, "mode": AUTH_MODE,
                         "login_required": IS_STRICT})


async def auth_login(request: Request) -> JSONResponse:
    """token 换身份。登录失败的文案统一，不区分「账号不存在/口令错」，
    避免给撞库的人递探针。"""
    try:
        body = await request.json()
    except Exception:                             # noqa: BLE001
        return _err("请求体不是合法 JSON")
    token = str((body or {}).get("token") or "").strip()
    if not token:
        return _err("请输入访问令牌")
    user = await asyncio.to_thread(_sync_lookup_user, token)
    if not user:
        return _err("令牌无效或账号已停用", 401)
    return JSONResponse({"ok": True, "user": _user_view(user)})


async def auth_me(request: Request) -> JSONResponse:
    """拿头里的 token 换当前身份，前端用来校验本地缓存的令牌还有效。"""
    user = await _current_user(request)
    if not user:
        return _err("令牌无效或账号已停用", 401)
    return JSONResponse({"ok": True, "user": _user_view(user)})


async def auth_users(request: Request) -> JSONResponse:
    """账号清单（管理端）。token 哈希永不出现。"""
    _, denied = await _require_admin(request)
    if denied:
        return denied
    rows = await asyncio.to_thread(db.list_local_users)
    return JSONResponse({"ok": True, "count": len(rows),
                         "items": [_user_view(r) for r in rows]})


async def auth_users_create(request: Request) -> JSONResponse:
    """建号。不给 token 就由服务端生成随机口令，明文只在本次响应里出现一次。"""
    _, denied = await _require_admin(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:                             # noqa: BLE001
        return _err("请求体不是合法 JSON")
    user_id = str((body or {}).get("user_id") or "").strip()
    if not user_id:
        return _err("user_id 不能为空")
    role = str((body or {}).get("role") or "reviewer").strip()
    if role not in ("reviewer", "admin"):
        return _err("role 只能是 reviewer 或 admin")
    if await asyncio.to_thread(_sync_user_exists, user_id):
        return _err(f"账号 {user_id} 已存在", 409)
    token = str((body or {}).get("token") or "").strip() or secrets.token_urlsafe(24)
    created = await asyncio.to_thread(
        _sync_upsert_user, user_id,
        str((body or {}).get("name") or user_id).strip(), role, token)
    user = await asyncio.to_thread(_sync_user_by_id, user_id)
    return JSONResponse({"ok": True, "user": _user_view(user),
                         "changed": created.get("token_changed", True),
                         # 明文只在这里出现这一次
                         "token": token})


async def auth_user_patch(request: Request) -> JSONResponse:
    """改号：姓名/角色/停用启用/重置口令。重置后的明文只回这一次。"""
    _, denied = await _require_admin(request)
    if denied:
        return denied
    user_id = request.path_params["user_id"]
    try:
        body = await request.json()
    except Exception:                             # noqa: BLE001
        return _err("请求体不是合法 JSON")
    body = body or {}
    row = await asyncio.to_thread(_sync_user_by_id, user_id)
    if not row:
        return _err(f"账号 {user_id} 不存在", 404)
    new_token: str | None = None
    if body.get("reset_token"):
        new_token = secrets.token_urlsafe(24)
    name = str(body.get("name") or row["name"]).strip()
    role = str(body.get("role") or row["role"]).strip()
    if role not in ("reviewer", "admin"):
        return _err("role 只能是 reviewer 或 admin")
    if row["user_id"] == "u-admin" and role != "admin":
        return _err("内置管理员 u-admin 不能降级为普通角色")
    await asyncio.to_thread(_sync_upsert_user, user_id, name, role, new_token)
    if "disabled" in body:
        await asyncio.to_thread(_sync_set_disabled, user_id, bool(body["disabled"]))
    user = await asyncio.to_thread(_sync_user_by_id, user_id)
    resp: dict = {"ok": True, "user": _user_view(user)}
    if new_token:
        resp["token"] = new_token                 # 明文只在这里出现这一次
    return JSONResponse(resp)


app = Starlette(
    routes=[
        Route("/auth/mode", auth_mode, methods=["GET"]),
        Route("/auth/login", auth_login, methods=["POST"]),
        Route("/auth/me", auth_me, methods=["GET"]),
        Route("/auth/users", auth_users, methods=["GET"]),
        Route("/auth/users/create", auth_users_create, methods=["POST"]),
        Route("/auth/users/{user_id}", auth_user_patch, methods=["PATCH"]),
        Route("/perception/upload", upload, methods=["POST"]),
        Route("/perception/tasks/{task_id}/materials", list_materials, methods=["GET"]),
        Route("/perception/tasks/{task_id}/checklist", task_checklist, methods=["GET"]),
        Route("/perception/tasks/{task_id}/check-results", task_check_results, methods=["GET"]),
        Route("/perception/files/{material_id}", download, methods=["GET"]),
        Route("/perception/materials/{material_id}/log", material_log, methods=["GET"]),
        Route("/perception/materials/{material_id}", patch_material, methods=["PATCH"]),
        Route("/perception/materials/{material_id}/reparse", reparse_material,
              methods=["POST"]),
        Route("/perception/gates", gates, methods=["GET"]),
        Route("/perception/checklist", checklist, methods=["GET"]),
        Route("/perception/health", health, methods=["GET"]),
        Route("/tasks", create_task, methods=["POST"]),
        Route("/tasks/{task_id}", task_detail, methods=["GET"]),
        Route("/tasks/{task_id}/rounds", task_rounds, methods=["GET"]),
        Route("/tasks/{task_id}/rounds/{round_no}", task_round_detail, methods=["GET"]),
        Route("/tasks/{task_id}/rerun", rerun_task, methods=["POST"]),
        Route("/tasks/{task_id}/supplement", supplement_task, methods=["POST"]),
    ],
    middleware=[
        # 公网 https 页面访问 localhost 属于 Private Network Access，
        # Chrome 预检会带 Access-Control-Request-Private-Network，需显式回 true。
        Middleware(CORSMiddleware, allow_origins=ALLOW_ORIGINS,
                   allow_methods=["*"], allow_headers=["*"],
                   allow_private_network=True),
    ],
)
