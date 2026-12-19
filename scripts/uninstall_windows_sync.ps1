$ErrorActionPreference = "Stop"
$TaskName = "InvestmentAgent_RobinhoodSync"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Uninstalled Windows Scheduled Task: $TaskName"
} else {
    Write-Host "No scheduled task named '$TaskName' found."
}
