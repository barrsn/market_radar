[CmdletBinding()]
param([int]$Port = 8765, [switch]$NoBrowser, [switch]$Demo)
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'apps\market_radar\run.ps1'
if (-not (Test-Path $target -PathType Leaf)) { throw "Market Radar launcher not found: $target" }
$arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $target, '-Port', "$Port")
if ($NoBrowser) { $arguments += '-NoBrowser' }
if ($Demo) { $arguments += '-Demo' }
& powershell.exe @arguments
exit $LASTEXITCODE
