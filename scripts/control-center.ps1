# Local Windows launcher, independent of the Node dashboard. No trading commands.
param([switch]$AutoStart)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$managerName = 'SOROS Dashboard Manager'
$workerName = 'SOROS Trading Worker'
$settingsDir = Join-Path $env:LOCALAPPDATA 'SOROS'
$settingsFile = Join-Path $settingsDir 'control-center.json'
$port = 4080
try {
    $rawPort = & node.exe -e "require('dotenv').config({quiet:true});process.stdout.write(String(Number(process.env.PORT||4080)))" 2>$null
    $parsed = 0
    if ([int]::TryParse([string]($rawPort | Select-Object -Last 1), [ref]$parsed) -and $parsed -gt 0 -and $parsed -le 65535) { $port = $parsed }
} catch {}
$localUrl = "http://127.0.0.1:$port"
$defaultUrl = "$localUrl/system"
try { if (Test-Path $settingsFile) { $defaultUrl = [string](Get-Content $settingsFile -Raw | ConvertFrom-Json).dashboardUrl } } catch {}
function Valid-Url([string]$value) {
    $uri = $null
    return ([Uri]::TryCreate($value, [UriKind]::Absolute, [ref]$uri) -and $uri.Scheme -in @('http','https') -and -not $uri.UserInfo -and $uri.Host)
}
if (-not (Valid-Url $defaultUrl)) { $defaultUrl = "$localUrl/system" }

$form = New-Object Windows.Forms.Form
$form.Text = 'SOROS Control Center'
$form.ClientSize = New-Object Drawing.Size(620, 380)
$form.MinimumSize = New-Object Drawing.Size(636, 419)
$form.StartPosition = 'CenterScreen'
$form.Font = New-Object Drawing.Font('Segoe UI', 10)
$layout = New-Object Windows.Forms.TableLayoutPanel
$layout.Dock = 'Fill'; $layout.Padding = New-Object Windows.Forms.Padding(18)
$layout.ColumnCount = 1; $layout.RowCount = 8; $layout.AutoSize = $true
$form.Controls.Add($layout)
function Add-Label([string]$value, [bool]$heading = $false) {
    $label = New-Object Windows.Forms.Label
    $label.Text = $value; $label.AutoSize = $true; $label.Margin = New-Object Windows.Forms.Padding(0, 5, 0, 5)
    $label.MaximumSize = New-Object Drawing.Size(560, 0)
    if ($heading) { $label.Font = New-Object Drawing.Font('Segoe UI', 17, [Drawing.FontStyle]::Bold) }
    $layout.Controls.Add($label)
    return $label
}
[void](Add-Label 'SOROS' $true)
[void](Add-Label 'Background services - separate from strategy trading.')
$managerLabel = Add-Label 'Dashboard Manager: checking'
$workerLabel = Add-Label 'Registered worker task: checking'
[void](Add-Label 'Dashboard address (your usual SOROS URL, or the local address below)')
$urlBox = New-Object Windows.Forms.TextBox
$urlBox.Text = $defaultUrl; $urlBox.Dock = 'Top'
$layout.Controls.Add($urlBox)
$buttons = New-Object Windows.Forms.FlowLayoutPanel
$buttons.Dock = 'Top'; $buttons.AutoSize = $true; $buttons.WrapContents = $true
$layout.Controls.Add($buttons)
function Add-Button([string]$name) {
    $b = New-Object Windows.Forms.Button; $b.Text = $name; $b.AutoSize = $true
    $b.Height = 34; $b.Margin = New-Object Windows.Forms.Padding(0, 4, 8, 4)
    $buttons.Controls.Add($b); return $b
}
$start = Add-Button 'Start & open SOROS'
$open = Add-Button 'Open dashboard'
$logs = Add-Button 'Open local logs'
$info = Add-Label 'Use System Manager to start the registered worker, restart the dashboard, sync or view logs. Use Worker Manager for strategy runs.'
$clock = New-Object Windows.Forms.Timer
$clock.Interval = 1500
$script:waiting = $false
$script:deadline = [DateTime]::MinValue
function Read-TaskState([string]$name) {
    try {
        $task = Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
        if ($task) { return [string]$task.State }
        return 'Not registered'
    } catch { return 'Unavailable' }
}
function Refresh-Tasks {
    $managerLabel.Text = 'Dashboard Manager task: ' + (Read-TaskState $managerName)
    $workerLabel.Text = 'Registered worker task: ' + (Read-TaskState $workerName)
}
function Save-Address {
    if (-not (Valid-Url $urlBox.Text.Trim())) { throw 'Enter a valid http:// or https:// dashboard address without embedded credentials.' }
    New-Item -ItemType Directory -Force -Path $settingsDir | Out-Null
    @{dashboardUrl=$urlBox.Text.Trim()} | ConvertTo-Json -Compress | Set-Content -LiteralPath $settingsFile -Encoding UTF8
}
function Open-Dashboard {
    Save-Address
    Start-Process ($urlBox.Text.Trim())
}
function Start-Dashboard {
    try {
        Save-Address
        $task = Get-ScheduledTask -TaskPath '\' -TaskName $managerName -ErrorAction SilentlyContinue
        if (-not $task) { throw 'Manager task is not installed. Run scripts\install-manager.cmd once.' }
        if ($task.State -eq 'Disabled') { throw 'The Manager task is disabled. Re-enable it locally.' }
        $expected = '(?i)(?:^|\s)-File\s+"' + [regex]::Escape((Join-Path $PSScriptRoot 'launch-manager.ps1')) + '"\s*$'
        $actions = @($task.Actions)
        if ($actions.Count -ne 1 -or [IO.Path]::GetFileName($actions[0].Execute) -ne 'powershell.exe' -or $actions[0].Arguments -notmatch $expected) {
            throw 'Manager task points to a different checkout. Nothing was started.'
        }
        if ($task.State -ne 'Running') { Start-ScheduledTask -TaskPath '\' -TaskName $managerName }
        $script:waiting = $true; $script:deadline = [DateTime]::UtcNow.AddSeconds(35)
        $start.Enabled = $false
        $info.Text = 'Start requested. Waiting for the local dashboard to respond...'
        Refresh-Tasks
    } catch { $info.Text = $_.Exception.Message; $start.Enabled = $true }
}
$start.Add_Click({ Start-Dashboard })
$open.Add_Click({ try { Open-Dashboard; $info.Text = 'Browser opened. If the dashboard is offline, choose Start & open SOROS.' } catch { $info.Text = $_.Exception.Message } })
$logs.Add_Click({
    $log = Join-Path $root 'manager-data'
    if (Test-Path $log) { Start-Process explorer.exe -ArgumentList ('"' + $log + '"') }
    else { $info.Text = 'No manager log directory yet. Start the dashboard manager first.' }
})
$clock.Add_Tick({
    Refresh-Tasks
    if ($script:waiting) {
        $ready = $false
        try {
            $result = Invoke-RestMethod -Uri "$localUrl/healthz" -TimeoutSec 2
            $ready = ($result.status -eq 'ok' -and (Read-TaskState $managerName) -eq 'Running')
        } catch {}
        if ($ready -or [DateTime]::UtcNow -ge $script:deadline) {
            $script:waiting = $false; $start.Enabled = $true
            if ($ready) {
                try { Open-Dashboard; $info.Text = 'Local dashboard responded. Browser opened; check System Manager for actual service health.' }
                catch { $info.Text = $_.Exception.Message }
            } else { $info.Text = 'Dashboard did not respond in 35 seconds. Open local logs or check the configured URL. No worker or trade was started.' }
        }
    }
})
$form.Add_Shown({ Refresh-Tasks; $clock.Start(); if ($AutoStart) { Start-Dashboard } })
$form.Add_FormClosed({ $clock.Stop(); $clock.Dispose() })
[void]$form.ShowDialog()
