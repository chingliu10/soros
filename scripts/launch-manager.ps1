$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$log = Join-Path $root "manager-data"
New-Item -ItemType Directory -Force $log | Out-Null
# Local logs are not sent to the web UI.
& node.exe manager/manager.js *>> (Join-Path $log "manager.log")
exit $LASTEXITCODE
