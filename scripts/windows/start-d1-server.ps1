[CmdletBinding()]
param(
    [string]$Model = $(if ($env:WINCLICKY_D1_MODEL) { $env:WINCLICKY_D1_MODEL } else { "LiquidAI/d1-2B-GGUF:Q4_K_M" }),
    [string]$ServerPath = $env:WINCLICKY_LLAMA_SERVER,
    [int]$Port = 8092,
    [int]$ContextSize = $(if ($env:WINCLICKY_D1_CTX) { [int]$env:WINCLICKY_D1_CTX } else { 4096 }),
    [int]$Parallel = 1,
    [int]$GpuLayers = 99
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
    Write-Host "d1 decision server already listening on http://127.0.0.1:$Port"
    exit 0
}

$args = @(
    "-hf", "`"$Model`"",
    "--host", "127.0.0.1",
    "--port", "$Port",
    "-c", "$ContextSize",
    "--parallel", "$Parallel",
    "--cache-ram", "1024",
    "-sm", "none",
    "-mg", "0",
    "-ngl", "$GpuLayers"
) -join " "

Start-Process -FilePath $ServerPath `
    -ArgumentList $args `
    -WorkingDirectory (Split-Path $ServerPath -Parent) `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Tmp "d1-server.stdout.log") `
    -RedirectStandardError (Join-Path $Tmp "d1-server.stderr.log")

Write-Host "Started d1 decision server on http://127.0.0.1:$Port (Model: $Model)"
