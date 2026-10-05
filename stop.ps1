[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'apps\market_radar\stop.ps1'
if (-not (Test-Path $target -PathType Leaf)) { throw "Market Radar stop script not found: $target" }
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $target
exit $LASTEXITCODE
