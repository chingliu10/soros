# Create current-user shortcuts only; do not touch scheduled tasks or strategy state.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (-not $desktop -or -not (Test-Path $desktop)) { throw 'The current user desktop is unavailable.' }
$script = Join-Path $PSScriptRoot 'control-center.ps1'
if (-not (Test-Path $script)) { throw 'Control Center script is missing.' }
$shell = New-Object -ComObject WScript.Shell
foreach ($item in @(@{name='SOROS Control Center'; extra=''}, @{name='Start SOROS'; extra=' -AutoStart'})) {
    $link = $shell.CreateShortcut((Join-Path $desktop ($item.name + '.lnk')))
    $link.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $link.Arguments = '-NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $script + '"' + $item.extra
    $link.WorkingDirectory = $root
    $link.Description = 'Open the SOROS background service controls (no trading orders).'
    $link.Save()
}
Write-Host 'Desktop shortcuts created: Start SOROS and SOROS Control Center.'
