[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'apps\market_radar\verify.ps1'
if (-not (Test-Path $target -PathType Leaf)) { throw "Market Radar verifier not found: $target" }
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $target
exit $LASTEXITCODE
