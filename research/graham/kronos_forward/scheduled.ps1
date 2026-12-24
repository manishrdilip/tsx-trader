param([Parameter(Mandatory = $true)][string]$Lab)

$ErrorActionPreference = 'Stop'
[System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
$state = Join-Path $Lab 'kronos-research-v1'
$system = Get-CimInstance Win32_OperatingSystem
$minimumFreeKiB = [math]::Max(2.5 * 1MB, 0.15 * $system.TotalVisibleMemorySize)
if ($system.FreePhysicalMemory -lt $minimumFreeKiB) {
    "$(Get-Date -Format o) Paused for available RAM" | Set-Content -LiteralPath (Join-Path $state 'LATEST_RUN.log')
    exit 0
}
$python = Join-Path $Lab 'venv-kronos/Scripts/python.exe'
$runner = Join-Path $PSScriptRoot 'run.py'
& $python $runner --lab $Lab *> (Join-Path $state 'LATEST_RUN.log')
exit $LASTEXITCODE
