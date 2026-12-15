[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))

$files = Get-ChildItem -LiteralPath $repoRoot -Recurse -File | Where-Object {
    $_.FullName -notmatch '\\(\.git|bin|obj|\.venv|venv|__pycache__|tmp|models|tools)\\'
}

$forbiddenExtensions = @('.log', '.wav', '.gguf', '.onnx', '.safetensors', '.pt', '.pth', '.pfx', '.key', '.pem', '.db')
$forbiddenFiles = $files | Where-Object {
    $_.Extension -in $forbiddenExtensions -or $_.Name -eq '.env'
}
if ($forbiddenFiles) {
    throw "Forbidden runtime/secret files detected: $($forbiddenFiles.FullName -join ', ')"
}

$textExtensions = @('.py', '.cs', '.xaml', '.csproj', '.slnx', '.ps1', '.json', '.md', '.txt', '.yml', '.yaml', '.example')
$textFiles = $files | Where-Object {
    $_.Extension -in $textExtensions -and $_.Name -ne 'Test-RepositoryHygiene.ps1'
}

$developerPatterns = @(
    'C:\\Users\\[A-Za-z0-9._-]+',
    'E:\\WinClicky(?![A-Za-z])',
    'D:\\huggingface',
    'E:\\Vision Projects',
    'E:\\Voice Projects',
    'WinGet\\Packages'
) -join '|'

$hits = $textFiles | Select-String -Pattern $developerPatterns
if ($hits) {
    $summary = ($hits | ForEach-Object { "$($_.Path):$($_.LineNumber): $($_.Line.Trim())" }) -join [Environment]::NewLine
    throw "Machine-specific path detected:`n$summary"
}

Write-Host "Repository hygiene check passed for $($files.Count) files."
