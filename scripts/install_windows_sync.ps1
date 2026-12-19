param(
    [int]$Hour = 13,
    [int]$Minute = 30
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path
$TaskName = "InvestmentAgent_RobinhoodSync"
$LogDir = Join-Path $RepoDir "data\logs"
$LogFile = Join-Path $LogDir "robinhood_sync.log"
$ErrFile = Join-Path $LogDir "robinhood_sync.err.log"

$UvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $UvCmd) {
    $Candidates = @(
        (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe")
    )
    foreach ($c in $Candidates) {
        if (Test-Path $c) {
            $UvPath = $c
            break
        }
    }
} else {
    $UvPath = $UvCmd.Source
}

if (-not $UvPath) {
    Write-Error "Error: 'uv' executable not found. Install uv first or add it to PATH."
    exit 1
}

if (-not (Test-Path (Join-Path $RepoDir ".env"))) {
    Write-Warning "${RepoDir}\.env not found. Make sure SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are set."
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$RunnerCmd = "`"$UvPath`" run python -m investment_agent sync-robinhood --backend robin-stocks --save-supabase --live-prices 1> `"$LogFile`" 2> `"$ErrFile`""
$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c $RunnerCmd" -WorkingDirectory $RepoDir

$TimeStr = "{0:D2}:{1:D2}" -f $Hour, $Minute
$Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $TimeStr
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null

Write-Host "Installed Windows Scheduled Task: $TaskName"
Write-Host "  Schedule: Mon-Fri at $TimeStr (runs on wake if missed)"
Write-Host "  Logs:     $LogFile"
Write-Host ""
Write-Host "Test run right now:"
Write-Host "  Start-ScheduledTask -TaskName $TaskName"
