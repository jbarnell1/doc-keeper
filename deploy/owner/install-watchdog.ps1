# install-watchdog.ps1 (optional)
# Registers a Scheduled Task that checks Doc Keeper every 5 minutes and restarts it only if its
# health check fails (`keeper.sh watchdog`, ADR-010). The boot task starts Keeper; this covers a
# crash or a WSL restart between reboots. Restarts are logged in
# ~/.local/share/doc-keeper/logs/watchdog.log inside WSL.
# RUN THIS IN AN ELEVATED POWERSHELL:  right-click PowerShell -> "Run as administrator", then:
#     C:\doc_keeper\deploy\owner\install-watchdog.ps1
# It asks for your Windows password (stored with the task so it runs hidden, logged on or not).
# Remove it any time:  Unregister-ScheduledTask -TaskName 'Doc Keeper watchdog'

$cred = Get-Credential -UserName $env:USERNAME `
    -Message "Enter the Windows password for $env:USERNAME so the task can run without login"

$action = New-ScheduledTaskAction -Execute 'wsl.exe' `
    -Argument '-d Ubuntu -e bash -lc "/mnt/c/doc_keeper/deploy/keeper.sh watchdog"'
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) `
    -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 4)

Register-ScheduledTask -TaskName 'Doc Keeper watchdog' `
    -Description 'Every 5 min: restart Doc Keeper (WSL :8021) if its health check fails.' `
    -Action $action -Trigger $trigger -Settings $settings `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password `
    -RunLevel Limited -Force

Write-Host ''
Write-Host 'Registered "Doc Keeper watchdog".' -ForegroundColor Green
Write-Host 'It does nothing while Keeper is healthy. To see it work: wsl -d Ubuntu -e bash -lc'
Write-Host '"/mnt/c/doc_keeper/deploy/keeper.sh down", wait 5 minutes, then open /docs/ again.'
