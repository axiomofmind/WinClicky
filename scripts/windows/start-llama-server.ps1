param(
    [int]$Port = 8080,
    [int]$ContextSize = $(if ($env:WINCLICKY_MAIN_CTX) { [int]$env:WINCLICKY_MAIN_CTX } else { 16384 }),
    [int]$Parallel = 1,
    [string]$Model = $(if ($env:WINCLICKY_MAIN_MODEL) { $env:WINCLICKY_MAIN_MODEL } else { "LiquidAI/LFM3-Omni-2B-GGUF:Q4_K_M" }),
    [string]$Mmproj = $env:WINCLICKY_MAIN_MMPROJ,
    [string]$SplitMode = $(if ($env:WINCLICKY_MAIN_SPLIT_MODE) { $env:WINCLICKY_MAIN_SPLIT_MODE } else { "none" }),
    [string]$ServerPath = $env:WINCLICKY_LLAMA_SERVER
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Tmp = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null

if (-not $ServerPath) {
    $cmd = Get-Command "llama-server" -ErrorAction SilentlyContinue
    if (-not $cmd) {
        throw "llama-server not found on PATH. Set WINCLICKY_LLAMA_SERVER or pass -ServerPath."
    }
    $ServerPath = $cmd.Source
}

$existing = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "llama-server already listening on http://127.0.0.1:$Port"
    exit 0
}

$argList = @()
if (Test-Path -LiteralPath $Model) {
    $argList += @("-m", "`"$Model`"")
    if ($Mmproj -and (Test-Path -LiteralPath $Mmproj)) {
        $argList += @("--mmproj", "`"$Mmproj`"")
    }
}
else {
    $argList += @("-hf", "`"$Model`"")
}

$argList += @(
    "--host", "127.0.0.1",
    "--port", "$Port",
    "--alias", "local-main",
    "-c", "$ContextSize",
    "--parallel", "$Parallel",
    "--no-reasoning-preserve",
    "-sm", "$SplitMode",
    "-ngl", "all"
)
if ($SplitMode -eq "none") {
    $argList += @("-mg", "0")
}

Start-Process -FilePath $ServerPath `
    -ArgumentList ($argList -join " ") `
    -WorkingDirectory (Split-Path $ServerPath -Parent) `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "llama-server.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "llama-server.stderr.log")

Write-Host "Started llama-server on http://127.0.0.1:$Port (Model: $Model, SplitMode: $SplitMode)"
