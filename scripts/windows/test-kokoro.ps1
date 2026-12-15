param(
    [string]$Text = "hello from WinClicky Kokoro smoke test",
    [string]$Output = "",
    [int]$Port = 8788,
    [string]$Voice = "af_sarah",
    [double]$Speed = 1.0
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Output) {
    $Output = Join-Path $Root "local-router\tmp\kokoro-test.wav"
}
$Uri = "http://127.0.0.1:$Port/tts"
New-Item -ItemType Directory -Force -Path (Split-Path $Output -Parent) | Out-Null

$Body = @{
    text = $Text
    voice = $Voice
    speed = $Speed
    lang = "en-us"
} | ConvertTo-Json

Invoke-WebRequest `
    -Uri $Uri `
    -Method Post `
    -ContentType "application/json" `
    -Body $Body `
    -OutFile $Output | Out-Null

$item = Get-Item -LiteralPath $Output
Write-Host "Generated $($item.FullName) ($($item.Length) bytes)"
