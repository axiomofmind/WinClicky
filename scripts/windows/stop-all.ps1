param(
    [int[]]$Ports = @(8787, 8788, 8789, 8790, 8791, 8080, 8081, 8082, 8092, 2022),
    [switch]$IncludeApp
)

$ErrorActionPreference = "Stop"

$connections = Get-NetTCPConnection -LocalPort $Ports -ErrorAction SilentlyContinue
$processIds = $connections |
    Select-Object -ExpandProperty OwningProcess -Unique |
    Where-Object { $_ -and $_ -ne $PID }

foreach ($processId in $processIds) {
    $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if (-not $process) {
        continue
    }

    Write-Host "Stopping PID $processId ($($process.ProcessName))"
    Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
}

if ($IncludeApp) {
    Get-Process WinLocalClicky.App -ErrorAction SilentlyContinue | ForEach-Object {
        Write-Host "Stopping WinLocalClicky app PID $($_.Id)"
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }
}

Start-Sleep -Seconds 1

$remaining = Get-NetTCPConnection -LocalPort $Ports -State Listen -ErrorAction SilentlyContinue
if ($remaining) {
    Write-Host "Some WinClicky ports are still listening:"
    $remaining | Select-Object LocalPort, OwningProcess | Format-Table
    exit 1
}

Write-Host "No WinClicky service ports are listening."
