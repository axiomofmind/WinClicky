param(
    [int]$Port = 8789,
    [string]$LocateRoot = $env:WINCLICKY_LOCATE_ROOT
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $LocateRoot) {
    throw "Set WINCLICKY_LOCATE_ROOT or pass -LocateRoot to your Locate3b checkout."
}
$Python = Join-Path $LocateRoot ".venv-locate\Scripts\python.exe"
$ServerScript = Join-Path $Root "local-router\locate3b_server.py"
$Tmp = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Missing Locate3b Python venv at $Python"
}

if (-not (Test-Path -LiteralPath $ServerScript)) {
    throw "Missing Locate3b server wrapper at $ServerScript"
}

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Locate3b server already listening on http://127.0.0.1:$Port"
    exit 0
}

Start-Process -FilePath $Python `
    -ArgumentList "`"$ServerScript`" --host 127.0.0.1 --port $Port --locate-root `"$LocateRoot`"" `
    -WorkingDirectory $LocateRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "locate3b-server.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "locate3b-server.stderr.log")

Write-Host "Started Locate3b server on http://127.0.0.1:$Port"
Write-Host "Locate3b logs: $Tmp\locate3b-server.stderr.log"
