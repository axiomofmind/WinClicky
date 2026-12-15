param(
    [int]$Port = 8082,
    [int]$ContextSize = 4096,
    [string]$Model = $(if ($env:WINCLICKY_SMALL_LLM_MODEL) { $env:WINCLICKY_SMALL_LLM_MODEL } else { "LiquidAI/LFM2.5-1.2B-Instruct-GGUF:Q4_K_M" }),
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
    Write-Host "small llama-server already listening on http://127.0.0.1:$Port"
    exit 0
}

$modelArg = if (Test-Path -LiteralPath $Model) { "-m `"$Model`"" } else { "-hf `"$Model`"" }
$args = @(
    $modelArg,
    "--host", "127.0.0.1",
    "--port", "$Port",
    "--alias", "local-router-small",
    "-c", "$ContextSize",
    "-ngl", "all"
) -join " "

Start-Process -FilePath $ServerPath `
    -ArgumentList $args `
    -WorkingDirectory (Split-Path $ServerPath -Parent) `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "small-llm-server.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "small-llm-server.stderr.log")

Write-Host "Started small llama-server on http://127.0.0.1:$Port (Model: $Model)"
