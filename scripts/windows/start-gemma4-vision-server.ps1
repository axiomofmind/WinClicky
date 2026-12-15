param(
    [int]$Port = 8081,
    [int]$ContextSize = 16384,
    [string]$Model = $(if ($env:WINCLICKY_VISION_MODEL) { $env:WINCLICKY_VISION_MODEL } else { "unsloth/gemma-4-E2B-it-GGUF:Q4_K_M" }),
    [string]$Mmproj = $env:WINCLICKY_VISION_MMPROJ,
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
    Write-Host "Vision server already listening on http://127.0.0.1:$Port"
    exit 0
}

$argList = @()
if (Test-Path -LiteralPath $Model) {
    $argList += @("-m", "`"$Model`"")
    if ($Mmproj) {
        $argList += @("--mmproj", "`"$Mmproj`"")
    }
}
else {
    $argList += @("-hf", "`"$Model`"")
}
$argList += @(
    "--host", "127.0.0.1",
    "--port", "$Port",
    "--alias", "local-vision",
    "-c", "$ContextSize",
    "--parallel", "1",
    "-ngl", "all"
)

Start-Process -FilePath $ServerPath `
    -ArgumentList ($argList -join " ") `
    -WorkingDirectory (Split-Path $ServerPath -Parent) `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "gemma4-vision.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "gemma4-vision.stderr.log")

Write-Host "Started vision server on http://127.0.0.1:$Port (Model: $Model)"
