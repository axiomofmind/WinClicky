param(
    [string]$Text = "hello from WinClicky Piper smoke test",
    [string]$Output = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Output) {
    $Output = Join-Path $Root "local-router\tmp\piper-test.wav"
}
$Piper = Join-Path $Root "tools\piper\piper.exe"
$Model = Join-Path $Root "models\piper\en_US-hfc_female-medium.onnx"
$Config = Join-Path $Root "models\piper\en_US-hfc_female-medium.onnx.json"
$Espeak = Join-Path $Root "tools\piper\espeak-ng-data"
New-Item -ItemType Directory -Force -Path (Split-Path $Output -Parent) | Out-Null

$Text | & $Piper --model $Model --config $Config --espeak_data $Espeak --output_file $Output --quiet
$item = Get-Item -LiteralPath $Output
Write-Host "Generated $($item.FullName) ($($item.Length) bytes)"
