param(
    [int]$Port = 2022,
    [string]$Model = $env:WINCLICKY_WHISPER_MODEL,
    [switch]$CpuOnly
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Model) {
    $Model = Join-Path $Root "models\whisper\ggml-small.en.bin"
}
$WhisperRoot = Join-Path $Root "tools\whisper.cpp"
$Server = Join-Path $WhisperRoot "whisper-server.exe"
if (-not (Test-Path -LiteralPath $Server)) {
    $cmd = Get-Command "whisper-server" -ErrorAction SilentlyContinue
    if (-not $cmd) {
        throw "whisper-server.exe not found in $WhisperRoot or on PATH."
    }
    $Server = $cmd.Source
    $WhisperRoot = Split-Path $Server -Parent
}

$Tmp = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "whisper-server already listening on http://127.0.0.1:$Port"
    exit 0
}

$argList = @(
    "--host", "127.0.0.1",
    "--port", "$Port",
    "--model", "`"$Model`"",
    "--language", "en",
    "--inference-path", "/inference",
    "--tmp-dir", "`"$Tmp`""
)
if ($CpuOnly) {
    $argList += @("--no-gpu", "--no-flash-attn")
}

Start-Process -FilePath $Server `
    -ArgumentList ($argList -join " ") `
    -WorkingDirectory $WhisperRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "whisper-server.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "whisper-server.stderr.log")

Write-Host "Started whisper-server on http://127.0.0.1:$Port/inference (Model: $Model)"
