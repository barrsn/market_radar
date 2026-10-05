[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$RuntimeBase = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { $env:TEMP }
if (-not $RuntimeBase) { throw 'Neither LOCALAPPDATA nor TEMP is available.' }
$RuntimeRoot=Join-Path $RuntimeBase 'algotds\market_radar'
$Instance=Join-Path $RuntimeRoot 'instance.json'
if(-not (Test-Path $Instance)){Write-Host 'Market Radar is not running.';exit 0}
$meta=Get-Content $Instance -Raw | ConvertFrom-Json
$proc=Get-CimInstance Win32_Process -Filter "ProcessId=$($meta.pid)" -ErrorAction SilentlyContinue
if(-not $proc){Remove-Item $Instance -Force;Write-Host 'Removed stale Market Radar state.';exit 0}
$cmd=[string]$proc.CommandLine
if($cmd -notlike "*--instance-token*$($meta.instance_token)*" -or $cmd -notlike '*-m*backend*') { throw 'PID identity check failed. Refusing to stop an unrelated process.' }
Stop-Process -Id $meta.pid
for($i=0;$i -lt 20;$i++){Start-Sleep -Milliseconds 150;if(-not (Get-Process -Id $meta.pid -ErrorAction SilentlyContinue)){break}}
if(Get-Process -Id $meta.pid -ErrorAction SilentlyContinue){throw 'Market Radar did not stop cleanly.'}
Remove-Item $Instance -Force -ErrorAction SilentlyContinue
Write-Host 'Market Radar stopped.'
