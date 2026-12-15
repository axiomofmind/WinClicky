[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

$pythonCmd = Get-Command "python" -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    throw "Python 3.11+ was not found on PATH. Install Python first."
}
$python = $pythonCmd.Source

foreach ($service in @("local-router", "desktop-action")) {
    $serviceDir = Join-Path $Root $service
    $venvDir = Join-Path $serviceDir ".venv"
    $venvPip = Join-Path $venvDir "Scripts\pip.exe"
    $reqFile = Join-Path $serviceDir "requirements.txt"

    if (-not (Test-Path -LiteralPath $venvPip)) {
        Write-Host "Creating virtual environment in $venvDir ..."
        & $python -m venv $venvDir
        if ($LASTEXITCODE -ne 0) { throw "Failed to create venv in $venvDir" }
    }

    Write-Host "Installing dependencies for $service ..."
    & $venvPip install -r $reqFile
    if ($LASTEXITCODE -ne 0) { throw "pip install failed for $service" }
}

$envExample = Join-Path $Root "local-router\.env.example"
$envTarget = Join-Path $Root "local-router\.env"
if (-not (Test-Path -LiteralPath $envTarget)) {
    Copy-Item -LiteralPath $envExample -Destination $envTarget
    Write-Host "Created $envTarget from .env.example — edit it with your local tool/model paths if needed."
}
else {
    Write-Host "Keeping existing $envTarget."
}

Write-Host ""
Write-Host "Setup complete! Next steps:"
Write-Host "  1. Edit local-router\.env if you want custom paths (HF_HOME, WINCLICKY_LLAMA_SERVER, WINCLICKY_KOKORO_ROOT, WINCLICKY_LOCATE_ROOT)."
Write-Host "  2. Launch WinClicky: .\scripts\windows\start-wpf-app.ps1 (services start automatically)."
