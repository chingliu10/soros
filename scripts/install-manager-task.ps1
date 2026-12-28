# One-time installation on the existing Windows SOROS host.
# Run in the SAME Windows account as the MT5 terminal.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not (Test-Path ".env")) { throw "Configure the existing SOROS .env first." }
if (-not (Test-Path "node_modules")) { throw "Install SOROS dependencies before running Manager setup." }
$node = (Get-Command node.exe).Source
$git = (Get-Command git.exe).Source
if (-not (Test-Path "manager/manager.js")) { throw "Update the checkout to the release containing Manager first." }
$taskName = "SOROS Dashboard Manager"
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and $existing.State -eq "Running") {
    & $node db/migrate.js
    if ($LASTEXITCODE -ne 0) { throw "Database migration failed." }
    & (Join-Path $PSScriptRoot "install-control-center.ps1")
    Write-Host "Manager is already running. Open SOROS and choose System Manager."
    exit 0
}
# The old manual dashboard must be closed intentionally; do not kill arbitrary processes.
& $node -e "require('dotenv').config();const n=require('net');const s=n.connect(Number(process.env.PORT||4080),'127.0.0.1');s.on('connect',()=>{s.destroy();process.exit(1)});s.on('error',e=>process.exit(e.code==='ECONNREFUSED'?0:2));s.setTimeout(3000,()=>process.exit(2));"
if ($LASTEXITCODE -ne 0) { throw "Stop/drain all strategy runs, then close the old dashboard manually (not MT5). The dashboard port must be free." }
& $node db/migrate.js
if ($LASTEXITCODE -ne 0) { throw "Database migration failed. No task registered." }
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $node -Argument ('"'+(Join-Path $root "manager/manager.js")+'"') -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Hidden -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
# Launch through a hidden PowerShell host so the Node console does not remain visible.
$launch = Join-Path $PSScriptRoot "launch-manager.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "'+$launch+'"') -WorkingDirectory $root
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
& (Join-Path $PSScriptRoot "install-control-center.ps1")
Write-Host "SOROS Manager task registered and start requested."
Write-Host "Open your usual SOROS URL and select System Manager. Check that Dashboard and Manager are online."
Write-Host "Existing worker and MT5 tasks were not modified."
