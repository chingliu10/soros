# Run as the same Windows user who is logged into the MT5 terminal.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $root "engine")
$logDir = Join-Path $env:USERPROFILE "soros_worker"
New-Item -ItemType Directory -Force $logDir | Out-Null
$python = (Get-Command py -ErrorAction SilentlyContinue)
if ($python) {
  & $python.Source -m soros_engine.agent --env worker.env *>> (Join-Path $logDir "supervisor.log")
} else {
  & python -m soros_engine.agent --env worker.env *>> (Join-Path $logDir "supervisor.log")
}
exit $LASTEXITCODE
