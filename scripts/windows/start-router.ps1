param(
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$RouterRoot = Join-Path $Root "local-router"
$Python = Join-Path $RouterRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $RouterRoot "tmp"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Router already listening on http://127.0.0.1:$Port"
    exit 0
}

Start-Process -FilePath $Python `
    -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port $Port" `
    -WorkingDirectory $RouterRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir "router.stdout.log") `
    -RedirectStandardError (Join-Path $LogDir "router.stderr.log")

Write-Host "Started router on http://127.0.0.1:$Port"
