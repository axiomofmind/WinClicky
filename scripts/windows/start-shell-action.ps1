param(
    [int]$Port = 8791
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ServiceRoot = Join-Path $Root "shell-action"
$VenvPython = Join-Path $ServiceRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $VenvPython)) {
    $SystemPython = (Get-Command python).Source
    if (-not $SystemPython) {
        throw "python was not found and shell-action venv does not exist"
    }
    Push-Location $ServiceRoot
    try {
        & $SystemPython -m venv .venv
        & $VenvPython -m pip install -r requirements.txt
    }
    finally {
        Pop-Location
    }
}

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "shell-action already listening on http://127.0.0.1:$Port"
    exit 0
}

Start-Process -FilePath $VenvPython `
    -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port $Port" `
    -WorkingDirectory $ServiceRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir "shell-action.stdout.log") `
    -RedirectStandardError (Join-Path $LogDir "shell-action.stderr.log")

Write-Host "Started shell-action on http://127.0.0.1:$Port"
