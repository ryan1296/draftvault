# Stops the agent, removes the logon task, and (with -WipeVault) deletes the local vault.
param([switch]$WipeVault)
Unregister-ScheduledTask -TaskName "DraftVault Agent" -Confirm:$false -ErrorAction SilentlyContinue
if ($WipeVault) {
    Remove-Item -Recurse -Force (Join-Path $env:LOCALAPPDATA "DraftVault") -ErrorAction SilentlyContinue
}
Write-Host "DraftVault removed."
