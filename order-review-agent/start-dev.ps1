# Backend start script - LangGraph dev on port 2024. Pure ASCII for PS 5.1.
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force
Set-Location $PSScriptRoot

# Three env guards: UTF-8 for openapi.json, mirror index for dev reinstall,
# empty PYTHONPATH so the wrapper shim cannot intercept os.remove and stall checkpoint writes.
$env:PYTHONUTF8 = "1"
$env:PIP_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
$env:PYTHONPATH = ""

$Python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { Write-Error "venv missing: $Python"; exit 1 }

# Auth: process env > config/agent.toml > .env > default (single source: src/agent/config.py).
$env:PYTHONPATH = Join-Path $PSScriptRoot "src"
$AuthInfo = & $Python -c "from agent import config; print(config.AUTH_MODE); print(config.BOOTSTRAP_TOKEN)"
$env:PYTHONPATH = ""
if (-not $AuthInfo -or $AuthInfo.Count -lt 2) { Write-Error "auth config unresolved"; exit 1 }

Write-Host "Auth: $($AuthInfo[0])"
if ($AuthInfo[0] -ne "local") { Write-Host "Bootstrap token: $($AuthInfo[1])" }
& $Python -m langgraph_cli dev --no-browser
