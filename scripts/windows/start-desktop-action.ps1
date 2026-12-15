param(
    [int]$Port = 8790
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ActionRoot = Join-Path $Root "desktop-action"
$Python = Join-Path $ActionRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Python)) {
    throw "Desktop action venv not found at $Python. Create it and install desktop-action\requirements.txt first."
}

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Desktop action service already listening on http://127.0.0.1:$Port"
    exit 0
}

Start-Process -FilePath $Python `
    -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port $Port" `
    -WorkingDirectory $ActionRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir "desktop-action.stdout.log") `
    -RedirectStandardError (Join-Path $LogDir "desktop-action.stderr.log")

Write-Host "Started desktop action service on http://127.0.0.1:$Port"
