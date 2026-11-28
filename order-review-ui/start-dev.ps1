# Frontend start script - Next.js on port 3000. Pure ASCII for PS 5.1.
# Use `pnpm --filter web dev` only: root `pnpm dev` also starts the backend and steals port 2024.
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force
Set-Location $PSScriptRoot

# Wrapper-injected NODE_OPTIONS / safe-delete hooks can crash the Next.js dev server.
Remove-Item Env:NODE_OPTIONS -ErrorAction SilentlyContinue
Remove-Item Env:CODEBUDDY_SAFE_DELETE_ENABLED -ErrorAction SilentlyContinue

if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Write-Error "node.exe not on PATH"; exit 1 }
if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) { Write-Error "pnpm not on PATH"; exit 1 }

if (-not (Test-Path "node_modules")) {
    Write-Host "node_modules missing, installing..."
    pnpm install --store-dir "D:\work\aiwork\.pnpm-store"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$envFile = "apps\web\.env.local"
if (-not (Test-Path $envFile)) {
    @("NEXT_PUBLIC_API_URL=http://127.0.0.1:2024",
      "NEXT_PUBLIC_ASSISTANT_ID=agent") | Set-Content -Path $envFile -Encoding ascii
}

Write-Host "Backend must be running on http://127.0.0.1:2024; web UI on http://localhost:3000"
pnpm --filter web dev
