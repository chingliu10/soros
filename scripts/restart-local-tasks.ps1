# Only the two known scheduled tasks belonging to this checkout are managed.
# No arbitrary process-name kill, no terminal restart, no new task or token.
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$manager = 'SOROS Dashboard Manager'
$worker = 'SOROS Trading Worker'
$specs = @(@{name=$worker;launcher=(Join-Path $PSScriptRoot 'launch-worker.ps1')},@{name=$manager;launcher=(Join-Path $PSScriptRoot 'launch-manager.ps1')})
foreach ($spec in $specs) {
    $task = Get-ScheduledTask -TaskPath '\' -TaskName $spec.name -ErrorAction SilentlyContinue
    if (-not $task) { throw "Existing task missing: $($spec.name). Install that task once using the existing SOROS installer." }
    if ($task.State -eq 'Disabled') { throw "Task is disabled: $($spec.name)." }
    $actions = @($task.Actions)
    $pattern = '(?i)(?:^|\s)-File\s+"' + [regex]::Escape($spec.launcher) + '"\s*$'
    if ($actions.Count -ne 1 -or [IO.Path]::GetFileName($actions[0].Execute) -ne 'powershell.exe' -or $actions[0].Arguments -notmatch $pattern) {
        throw "Task belongs to a different launcher: $($spec.name). Nothing was changed."
    }
}
if ($CheckOnly) { Write-Host 'Verified registered SOROS tasks.'; exit 0 }

# Capture only descendants of the exact SOROS launcher command lines before
# stopping scheduled tasks. Some Windows task hosts leave child interpreters
# alive. Re-check creation time and command line before stopping those exact
# orphaned supervisor/dashboard processes, never an arbitrary PID or MT5.
$all = @(Get-CimInstance Win32_Process)
$owned = @()
foreach ($spec in $specs) {
    $pattern = '(?i)(?:^|\s)-File\s+"' + [regex]::Escape($spec.launcher) + '"(?:\s|$)'
    $roots = @($all | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -match $pattern })
    $ids = @($roots | ForEach-Object { $_.ProcessId })
    for ($level=0; $level -lt 8; $level++) {
        $next = @($all | Where-Object { $ids -contains $_.ParentProcessId -and $ids -notcontains $_.ProcessId })
        if (-not $next.Count) { break }
        foreach ($p in $next) {
            $ids += $p.ProcessId
            if (($p.Name -eq 'node.exe' -and $p.CommandLine -match '(?:manager[\\/]manager\.js|dashboard[\\/]server\.js)') -or
                ($p.Name -match '^(python.*|py)\.exe$' -and $p.CommandLine -match '(?:^|\s)-m\s+soros_engine\.agent(?:\s|$)')) {
                $owned += @{process=$p;depth=$level}
            }
        }
    }
}
$stopped = @()
try {
    foreach ($spec in $specs) {
        $task = Get-ScheduledTask -TaskPath '\' -TaskName $spec.name
        $stopped += $spec.name
        if ($task.State -in @('Running','Queued')) { Stop-ScheduledTask -TaskPath '\' -TaskName $spec.name }
    }
    Start-Sleep -Seconds 2
    foreach ($item in ($owned | Sort-Object -Property depth -Descending)) {
        $old = $item.process
        $current = Get-CimInstance Win32_Process -Filter "ProcessId=$($old.ProcessId)" -ErrorAction SilentlyContinue
        if ($current -and $current.CreationDate -eq $old.CreationDate -and $current.CommandLine -eq $old.CommandLine -and $current.Name -eq $old.Name) {
            Stop-Process -Id $old.ProcessId -ErrorAction Stop
            Write-Host "Stopped verified old SOROS process $($old.ProcessId)."
        }
    }
} finally {
    # Restart in manager/worker order even if one stop fails.
    foreach ($name in @($manager,$worker)) {
        if ($stopped -contains $name) {
            $task = Get-ScheduledTask -TaskPath '\' -TaskName $name
            if ($task.State -ne 'Running') { Start-ScheduledTask -TaskPath '\' -TaskName $name }
            Write-Host "Start requested: $name"
        }
    }
}
