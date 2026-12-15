[CmdletBinding()]
param(
    [switch]$SkipLocate,
    [switch]$SkipKokoro
)

$ErrorActionPreference = "Stop"
$ScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent (Split-Path -Parent $ScriptRoot)
$EnvFile = Join-Path $RepoRoot "local-router\.env"

# Load local-router\.env into process environment (existing shell env vars take precedence)
if (Test-Path -LiteralPath $EnvFile) {
    Get-Content -LiteralPath $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#")) { return }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { return }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if ($key -and $val -and -not (Get-Item -Path "Env:$key" -ErrorAction SilentlyContinue)) {
            Set-Item -Path "Env:$key" -Value $val
        }
    }
}

if ($env:WINCLICKY_WHISPER_DIR -and (Test-Path -LiteralPath $env:WINCLICKY_WHISPER_DIR)) {
    $env:PATH = "$($env:WINCLICKY_WHISPER_DIR);$($env:PATH)"
}

& (Join-Path $ScriptRoot "start-router.ps1")
& (Join-Path $ScriptRoot "start-d1-server.ps1")
& (Join-Path $ScriptRoot "start-whisper-server.ps1")
& (Join-Path $ScriptRoot "start-llama-server.ps1")

if (-not $SkipKokoro -and $env:WINCLICKY_KOKORO_ROOT) {
    & (Join-Path $ScriptRoot "start-kokoro-server.ps1")
}
else {
    Write-Host "Skipping Kokoro TTS (set WINCLICKY_KOKORO_ROOT to enable, or use Piper CPU fallback)."
}

if (-not $SkipLocate -and $env:WINCLICKY_LOCATE_ROOT) {
    & (Join-Path $ScriptRoot "start-locate3b-server.ps1")
}
else {
    Write-Host "Skipping Locate3b visual grounder (set WINCLICKY_LOCATE_ROOT to enable)."
}

& (Join-Path $ScriptRoot "start-desktop-action.ps1")
