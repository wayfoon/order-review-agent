# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-03
# ============================================================

"""
锋卫 AI 审单 · 运行配置加载
=============================

**为什么要有这个文件**：登录开关（`AGENT_AUTH_MODE`）和初始管理员口令
（`AGENT_BOOTSTRAP_TOKEN`）以前只写在 `start-dev.ps1` 里。问题是交付客户时，
客户拿到的是一个 PowerShell 脚本 —— 要改开关得动脚本，而且脚本里的值会被
「已存在的环境变量优先」这条规则架空（见下面的优先级）。

所以改成：**一个专门的配置文件 `config/agent.toml`**，客户改它就行。

优先级（从高到低）
------------------
    1. 进程环境变量      —— 临时改一次生效，不动文件
    2. config/agent.toml —— 常态配置，交付客户改这个
    3. 项目根 .env        —— 兼容已有密钥配置（langgraph dev 会自动加载）
    4. 代码内置默认值      —— 兜底

第 2 条在第 3 条之前的理由：`.env` 是「密钥文件」，已经在 gitignore 里，
不适合放交付时要改的开关；而 `config/agent.toml` 是要跟着代码走的配置。
第 1 条高于所有文件，是为了保留「临时切 local 模式做演示」这种用法，
脚本和 README 里都是这么教的，不能因为加了配置文件就废掉。

**只读一次**：本模块在 import 时把值定格。改配置要重启后端。
`langgraph dev` 的热重载不覆盖本模块——因为热重载的是图节点代码，
配置是启动期参数，热重载时读到的还是旧值，重启才准。
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

# 项目根：src/agent/config.py → 上三级
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = PROJECT_ROOT / "config" / "agent.toml"
ENV_FILE = PROJECT_ROOT / ".env"

# 与 auth.py / db.py 保持一致的键名。都带 AGENT_ 前缀，避免和别的变量撞名。
ENV_AUTH_MODE = "AGENT_AUTH_MODE"
ENV_BOOTSTRAP_TOKEN = "AGENT_BOOTSTRAP_TOKEN"

DEFAULT_AUTH_MODE = "local"
DEFAULT_BOOTSTRAP_TOKEN = "dev-token-change-me"


def _parse_env_file() -> dict[str, str]:
    """读项目根 .env，返回键值对。

    自己解析而不是用 python-dotenv：这个模块要在**任何**上下文都能 import
    （包括直接跑 scripts/ 下的脚本），多一个依赖就多一处装不上就炸的风险。
    格式只支持 KEY=VALUE，够用。
    """
    if not ENV_FILE.exists():
        return {}
    out: dict[str, str] = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                out[key] = val
    except Exception:                                  # noqa: BLE001
        pass
    return out


def _parse_toml_file() -> dict[str, str]:
    """读 config/agent.toml，取出 [auth] 段。

    文件不存在或格式错都退回空 dict —— 配置文件是可选增强项，
    不能因为它坏了就让整个服务起不来（那等于把配置错误变成停机事故）。
    """
    if not CONFIG_FILE.exists():
        return {}
    try:
        data = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:                                  # noqa: BLE001
        return {}
    auth = data.get("auth") or {}
    if not isinstance(auth, dict):
        return {}
    out: dict[str, str] = {}
    for key in ("mode", "bootstrap_token"):
        val = auth.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    return out


def _resolve(env_key: str, toml_key: str, default: str) -> str:
    """按「环境变量 > 配置文件 > .env > 默认值」取一个值。"""
    val = os.environ.get(env_key, "").strip()
    if val:
        return val

    toml = _parse_toml_file()
    val = toml.get(toml_key, "").strip()
    if val:
        return val

    val = _parse_env_file().get(env_key, "").strip()
    if val:
        return val

    return default


# 定格一次：import 时读，读完不再变（改配置需重启）。
AUTH_MODE = _resolve(ENV_AUTH_MODE, "mode", DEFAULT_AUTH_MODE).strip().lower()
BOOTSTRAP_TOKEN = _resolve(
    ENV_BOOTSTRAP_TOKEN, "bootstrap_token", DEFAULT_BOOTSTRAP_TOKEN
)


def is_strict() -> bool:
    """是否强制登录。"""
    return AUTH_MODE == "strict"


def describe() -> str:
    """给启动脚本/人看的当前配置摘要（不含口令明文）。"""
    src = "环境变量"
    if not os.environ.get(ENV_AUTH_MODE, "").strip():
        src = "config/agent.toml" if _parse_toml_file().get("mode") else "默认值"
    return f"auth_mode={AUTH_MODE} (来源: {src})"
