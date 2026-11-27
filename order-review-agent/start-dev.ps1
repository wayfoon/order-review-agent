# Backend start script (no junction dependency; all paths relative to this script).
# Moved 2026-11-21 from D:\work\order-review-agent to this directory.
# Old junctions were removed, which broke the old venv launchers and .pth,
# so the venv was rebuilt in place. This script calls python.exe -m langgraph_cli
# directly to avoid any PATH / launcher issues.

Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force

# Windows CP936: langgraph_api reads its openapi.json without an encoding arg,
# so UTF-8 mode is required to avoid UnicodeDecodeError: 'gbk' codec ...
$env:PYTHONUTF8 = "1"
# Child processes inherit the mirror index (langgraph dev reinstalls the package
# via dependencies: ["."]), avoiding pypi.org timeouts.
$env:PIP_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"

# Any PYTHONPATH inherited from a wrapper shell (sandbox shim, IDE helper) is
# prepended to sys.path and can hook os.remove / os.unlink. langgraph dev
# persists state by writing a .tmp file and renaming it over the old one; if that
# unlink is intercepted the persistence thread blocks, .langgraph_api stops being
# updated, and every thread created afterwards is lost on the next restart.
# This project needs no PYTHONPATH, so clear it.
$env:PYTHONPATH = ""

# Auth settings live in config/agent.toml (edit that file to change them).
# This script does NOT hardcode the mode or the token anymore: the values it
# used to set here would take priority over the config file and silently
# override whatever the customer configured.
# For a one-off override, set the env var in the parent shell BEFORE launching:
#   $env:AGENT_AUTH_MODE = "local"    # no-login demo mode
# Resolution order (highest first): env var > config/agent.toml > .env > default.

Set-Location $PSScriptRoot

$Python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Write-Error "Python not found: $Python`nRebuild the venv first (see the integration guide)."
    exit 1
}

# Report the effective auth settings so the operator sees what is actually in
# force. The resolver lives in src/agent/config.py - single source of truth.
# PYTHONPATH is cleared right after: the block above needs it for the lookup,
# but langgraph dev must not inherit it (see the note above).
$env:PYTHONPATH = Join-Path $PSScriptRoot "src"
$AuthInfo = & $Python -c "from agent import config; print(config.AUTH_MODE); print(config.BOOTSTRAP_TOKEN)"
$env:PYTHONPATH = ""
if (-not $AuthInfo -or $AuthInfo.Count -lt 2) {
    Write-Error "Cannot resolve auth settings from config/agent.toml."
    exit 1
}
Write-Host "Auth mode: $($AuthInfo[0])   (source: config/agent.toml, env var overrides it)"
if ($AuthInfo[0] -ne "local") {
    Write-Host "Bootstrap token (first run only, account table empty): $($AuthInfo[1])"
}

& $Python -m langgraph_cli dev --no-browser
