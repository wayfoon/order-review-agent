# Frontend start script - Agent Chat UI (Next.js, port 3000).
# Keep this file pure ASCII: Windows PowerShell 5.1 decodes UTF-8 without BOM
# as ANSI, so any non-ASCII comment would be garbled at runtime.
#
# IMPORTANT: use `pnpm --filter web dev` ONLY. Do NOT run root `pnpm dev` --
# that also starts the agents server and steals backend port 2024.

Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force

# A wrapper shell may inject NODE_OPTIONS / safe-delete hooks. They have been
# observed to crash the Next.js dev server, so remove them for this process.
Remove-Item Env:NODE_OPTIONS -ErrorAction SilentlyContinue
Remove-Item Env:CODEBUDDY_SAFE_DELETE_ENABLED -ErrorAction SilentlyContinue

Set-Location $PSScriptRoot

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Write-Error "node.exe not found on PATH."
    exit 1
}
if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
    Write-Error "pnpm not found on PATH."
    exit 1
}

# node_modules must be built in place; it cannot be moved across directories.
if (-not (Test-Path (Join-Path $PSScriptRoot "node_modules"))) {
    Write-Host "node_modules missing, running pnpm install ..."
    pnpm install --store-dir "D:\work\aiwork\.pnpm-store"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

# .env.local tells the UI where the backend lives. Create it if missing.
$envFile = Join-Path $PSScriptRoot "apps\web\.env.local"
if (-not (Test-Path $envFile)) {
    @(
        "NEXT_PUBLIC_API_URL=http://127.0.0.1:2024",
        "NEXT_PUBLIC_ASSISTANT_ID=agent"
    ) | Set-Content -Path $envFile -Encoding ascii
    Write-Host "Created $envFile"
}

Write-Host "Backend must be running on http://127.0.0.1:2024 (order-review-agent\start-dev.ps1)."
Write-Host "Starting web UI on http://localhost:3000 ..."

# 关键命令就下面一行，可手工cmd启动
pnpm --filter web dev
