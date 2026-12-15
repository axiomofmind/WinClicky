param(
    [int]$Port = 8788,
    [string]$KokoroRoot = $env:WINCLICKY_KOKORO_ROOT
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $KokoroRoot) {
    throw "Set WINCLICKY_KOKORO_ROOT or pass -KokoroRoot to your Kokoro checkout."
}
$Python = Join-Path $KokoroRoot ".venv\Scripts\python.exe"
$ServerScript = Join-Path $Root "local-router\kokoro_tts_server.py"
$Tmp = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Missing Kokoro Python venv at $Python"
}

if (-not (Test-Path -LiteralPath $ServerScript)) {
    throw "Missing Kokoro server wrapper at $ServerScript"
}

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Kokoro TTS server already listening on http://127.0.0.1:$Port"
    exit 0
}

Start-Process -FilePath $Python `
    -ArgumentList "`"$ServerScript`" --host 127.0.0.1 --port $Port --kokoro-root `"$KokoroRoot`"" `
    -WorkingDirectory $KokoroRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "kokoro-server.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "kokoro-server.stderr.log")

Write-Host "Started Kokoro TTS server on http://127.0.0.1:$Port"
Write-Host "Kokoro logs: $Tmp\kokoro-server.stderr.log"
