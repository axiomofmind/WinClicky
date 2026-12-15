[CmdletBinding()]
param(
    [switch]$SkipLive,
    [switch]$RunLiveActions
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Python = Join-Path $Root "local-router\.venv\Scripts\python.exe"
$Suite = Join-Path $Root "local-router\tests\smoke_suite.py"

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Missing local-router venv at $Python. Create it and install local-router\requirements.txt first."
}

$argsList = @($Suite)
if ($SkipLive) { $argsList += "--skip-live" }
if ($RunLiveActions) { $argsList += "--run-live-actions" }

& $Python @argsList
exit $LASTEXITCODE
