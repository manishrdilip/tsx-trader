param(
    [Parameter(Mandatory)][string]$Lab,
    [Parameter(Mandatory)][string]$Output,
    [Parameter(Mandatory)][string]$Python,
    [int]$CanadaPreparationPid = 0,
    [int]$UnitedStatesPreparationPid = 0
)

$ErrorActionPreference = 'Stop'
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
[System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
$repo = Resolve-Path (Join-Path $PSScriptRoot '..\..')
Set-Location -LiteralPath $repo
New-Item -ItemType Directory -Force -Path $Output | Out-Null
$statusPath = Join-Path $Output 'STATUS.json'
$stage = 'initializing'

function Save-Status([string]$State, [string]$ErrorText = '') {
    $status = [ordered]@{
        state = $State
        stage = $script:stage
        supervisor_pid = $PID
        updated_at = [DateTimeOffset]::Now.ToString('o')
        error = $ErrorText
    }
    $temp = "$statusPath.tmp"
    [IO.File]::WriteAllText($temp, ($status | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
    if ([IO.File]::Exists($statusPath)) {
        [IO.File]::Replace($temp, $statusPath, "$statusPath.previous")
    } else {
        [IO.File]::Move($temp, $statusPath)
    }
}

function Invoke-AuditPython([string[]]$PythonArguments) {
    & $Python @PythonArguments
    if ($LASTEXITCODE -ne 0) { throw "Research command failed with exit code $LASTEXITCODE" }
}

try {
    foreach ($market in @('CA', 'US')) {
        $stage = "prepare_$market"
        Save-Status 'running'
        $ready = Join-Path $Output "inputs_$market.json"
        $prepPid = if ($market -eq 'CA') { $CanadaPreparationPid } else { $UnitedStatesPreparationPid }
        if (Test-Path -LiteralPath $ready) {
            Write-Output "Using checksummed archive panel for $market"
        } elseif ($prepPid -gt 0) {
            if (Get-Process -Id $prepPid -ErrorAction SilentlyContinue) { Wait-Process -Id $prepPid }
            if (-not (Test-Path -LiteralPath $ready)) { throw "Panel preparation did not complete for $market" }
        } else {
            Invoke-AuditPython @('-u', 'research/graham/independent_prepare.py', '--lab', $Lab,
                                '--output', $Output, '--market', $market)
        }

        $stage = "replay_$market"
        Save-Status 'running'
        Invoke-AuditPython @('-u', 'research/graham/independent_run.py', '--output', $Output, '--market', $market)
        $stage = "report_$market"
        Save-Status 'running'
        Invoke-AuditPython @('-u', 'research/graham/independent_report.py', '--input', $Output)
    }
    $stage = 'complete'
    Save-Status 'complete'
} catch {
    Save-Status 'failed' $_.Exception.Message
    throw
}
