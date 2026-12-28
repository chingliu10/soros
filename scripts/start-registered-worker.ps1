# Fixed, existing task only. No arbitrary task names, new registration or stop operation.
$ErrorActionPreference = "Stop"
$taskName = "SOROS Trading Worker"
$task = Get-ScheduledTask -TaskPath '\' -TaskName $taskName -ErrorAction SilentlyContinue
if (-not $task) { Write-Output "not-installed"; exit 0 }
if ($task.State -eq "Disabled") { Write-Output "disabled"; exit 0 }
$launcher = Join-Path $PSScriptRoot "launch-worker.ps1"
$actions = @($task.Actions)
$expected = '(?i)(?:^|\s)-File\s+"' + [regex]::Escape($launcher) + '"\s*$'
if ($actions.Count -ne 1 -or [IO.Path]::GetFileName($actions[0].Execute) -ne "powershell.exe" -or $actions[0].Arguments -notmatch $expected) {
    Write-Output "unexpected-action"; exit 0
}
if ($task.State -eq "Running") { Write-Output "running"; exit 0 }
Start-ScheduledTask -TaskPath '\' -TaskName $taskName
for ($i=0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    if ((Get-ScheduledTask -TaskPath '\' -TaskName $taskName).State -eq "Running") {
        Write-Output "started"; exit 0
    }
}
Write-Output "not-running"
