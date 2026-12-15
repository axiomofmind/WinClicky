$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$DotNetCmd = Get-Command "dotnet" -ErrorAction SilentlyContinue
if (-not $DotNetCmd) {
    throw "dotnet SDK not found on PATH."
}
$DotNet = $DotNetCmd.Source
$Project = Join-Path $Root "src\WinLocalClicky.App\WinLocalClicky.App.csproj"

& $DotNet build $Project
if ($LASTEXITCODE -ne 0) {
    throw "WPF app build failed."
}

Start-Process -FilePath $DotNet `
    -ArgumentList "run --project `"$Project`"" `
    -WorkingDirectory $Root `
    -WindowStyle Hidden

Write-Host "Started WinLocalClicky WPF app."
