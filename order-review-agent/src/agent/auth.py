# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-09
# ============================================================

"""
锋卫 AI 审单 · 身份与授权（LangGraph auth）
=============================================

挂载方式（langgraph.json）：

    "auth": { "path": "./src/agent/auth.py:auth" }

职责只两件：
  1. **认证**：请求带的 token → 是谁。本地账号表（`local_user`）校验，
     token 只存 sha256。客户换成 4A/OAuth2 时，只改 `authenticate` 里的校验逻辑，
     节点侧不用动——节点只认 `config.configurable.langgraph_auth_user`，不关心
     token 从哪来。
  2. **授权**：会话按归属隔离。thread 创建时打 `owner`，读/搜时按 owner 过滤。

两种运行模式（`AGENT_AUTH_MODE`）：
  · `local`：不带 token 也放行，身份记为 `u-local`，`auth_source=local-default`。
    这是给本地开发与演示用的——**审计留痕里能一眼看出「这不是真人登录」**，
    而不是像以前那样默认成 `unknown` 却没人知道。
  · `strict`：不带 token 直接 401，会话按 owner 隔离。给客户试用环境用。

**开关值从哪来**：由 `agent.config` 统一解析，优先级
「环境变量 > config/agent.toml > .env > 代码默认值」。
交付客户改 `config/agent.toml` 即可，不用动这个文件。

一条硬规矩：**审批人只从认证结果取，绝不采信 resume payload 里的 operator**。
payload 是客户端自报的，谁都能写「张行长」。payload 里的名字只在本地模式下
当显示名兜底，且必须与 `auth_source=local-default` 一起记录。
"""

from __future__ import annotations

import asyncio
import os

from langgraph_sdk import Auth

from agent import config
from agent import db

AUTH_MODE = config.AUTH_MODE
IS_STRICT = config.is_strict()

auth = Auth()


def _is_studio(ctx: Auth.types.AuthContext) -> bool:
    """是不是从 LangGraph Studio UI 来的请求。

    Studio（smith.langchain.com）反连本地时会带 `x-auth-scheme: langsmith`，
    langgraph-api 因此绕过自定义 authenticate，用 StudioNoopAuthBackend 给出
    固定身份 `langgraph-studio-user`。它既不在 local_user 表里，也不拥有任何
    thread——strict 的 owner 过滤会让它读会话全部 404，表现为「Studio 打开
    后右侧报 Thread not found」。SDK 支持用 isinstance 精确识别，不用猜用户名。
    """
    return isinstance(ctx.user, Auth.types.StudioUser)


@auth.authenticate
async def authenticate(authorization: str | None = None,
                       headers: dict | None = None) -> Auth.types.MinimalUserDict:
    """token → 身份。头两种都认：`Authorization: Bearer xxx` 与 `X-Api-Key: xxx`。

    JS SDK 的 Client 传 apiKey 时走的是 `X-Api-Key` 头，超时 worker 也是
    `get_client(api_key=...)`——只认 Bearer 会把这两条路全堵死。
    注意：langgraph-api 只注入 `authorization` 与 `headers` 两个参数，
    想拿别的头必须从 `headers` 字典里取（键是小写 bytes）。
    """
    token = (authorization or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token and headers:
        raw = headers.get(b"x-api-key")
        if isinstance(raw, bytes):
            token = raw.decode("utf-8").strip()

    if token:
        await asyncio.to_thread(db.init_db)          # 库操作放线程池，避开 blockbuster
        user = await asyncio.to_thread(db.get_user_by_token, token)
        if not user:
            raise Auth.exceptions.HTTPException(
                status_code=401, detail="账号不存在、口令错误或已停用")
        return {"identity": user["user_id"], "name": user["name"],
                "role": user["role"], "auth_source": "token"}

    if IS_STRICT:
        raise Auth.exceptions.HTTPException(
            status_code=401, detail="未携带访问令牌（Authorization: Bearer <token>）")

    # 本地模式：放行，但身份来源标注清楚，审计里不等于「真人已登录」
    return {"identity": "u-local", "name": "本地操作人",
            "role": "reviewer", "auth_source": "local-default"}


@auth.on.threads.create
async def tag_thread_owner(ctx: Auth.types.AuthContext, value: dict) -> None:
    """建会话时打上归属。owner 取认证身份，不看客户端传的 metadata。"""
    metadata = value.setdefault("metadata", {})
    metadata["owner"] = ctx.user.identity
    metadata["owner_name"] = getattr(ctx.user, "name", None) or ctx.user.identity
    metadata["auth_source"] = getattr(ctx.user, "auth_source", "token")


@auth.on.threads.read
async def only_own_threads(ctx: Auth.types.AuthContext, value: dict):
    """读单个会话：按 owner 过滤，越权表现为读不到（而不是读到别人材料）。

    Studio 是可视化调试器，固定身份不拥有任何 thread；strict 下对它放行只读，
    否则右侧面板必然 404。放行的是「读」，不含任何写操作。
    """
    if not IS_STRICT or _is_studio(ctx):
        return None
    return {"owner": ctx.user.identity}


@auth.on.threads.search
async def only_own_threads_in_search(ctx: Auth.types.AuthContext, value: dict):
    """会话列表：只列自己的；Studio 调试需要能看到全部会话。"""
    if not IS_STRICT or _is_studio(ctx):
        return None
    return {"owner": ctx.user.identity}


@auth.on.threads.create_run
async def own_thread_only_for_run(ctx: Auth.types.AuthContext, value: dict):
    """跑图/审批（resume）也要校验归属，否则猜到 thread_id 就能替别人点同意。"""
    if not IS_STRICT:
        return None
    return {"owner": ctx.user.identity}


@auth.on.threads.update
async def own_thread_only_for_update(ctx: Auth.types.AuthContext, value: dict):
    """改会话（含改 metadata / 改状态）：只允许动自己的。"""
    if not IS_STRICT:
        return None
    return {"owner": ctx.user.identity}


@auth.on.threads.delete
async def own_thread_only_for_delete(ctx: Auth.types.AuthContext, value: dict):
    """删会话：只允许删自己的。"""
    if not IS_STRICT:
        return None
    return {"owner": ctx.user.identity}
