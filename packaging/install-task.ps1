# Registers DraftVault to start at logon for the current user (per-user agent, not a service).
# Run from the folder containing draftvault.exe (PyInstaller build). Requires no admin rights.
param(
    [string]$ExePath = (Join-Path $PSScriptRoot "draftvault.exe")
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path $ExePath)) { throw "draftvault.exe not found at $ExePath" }
$action  = New-ScheduledTaskAction -Execute $ExePath -Argument "run"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "DraftVault Agent" -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName "DraftVault Agent"
Write-Host "DraftVault agent registered and started."
