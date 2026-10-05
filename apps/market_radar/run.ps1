[CmdletBinding()]
param([int]$Port = 8765, [switch]$NoBrowser, [switch]$Demo)

$ErrorActionPreference = 'Stop'
$AppRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RuntimeBase = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { $env:TEMP }
if (-not $RuntimeBase) { throw 'Neither LOCALAPPDATA nor TEMP is available.' }
$RuntimeRoot = Join-Path $RuntimeBase 'algotds\market_radar'

function Resolve-Python {
  $candidates = @()
  if ($env:ALGOTDS_PYTHON) {
    $candidates += [pscustomobject]@{ Exe = $env:ALGOTDS_PYTHON; Prefix = @() }
  }
  $candidates += [pscustomobject]@{ Exe = 'C:\conda_envs\algotds\python.exe'; Prefix = @() }
  $candidates += [pscustomobject]@{ Exe = 'py'; Prefix = @('-3.12') }
  $candidates += [pscustomobject]@{ Exe = 'python'; Prefix = @() }

  foreach ($candidate in $candidates) {
    $prefix = @($candidate.Prefix)
    try {
      $version = & $candidate.Exe @prefix -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,13) else 2)" 2>$null
      if ($LASTEXITCODE -eq 0) {
        return [pscustomobject]@{ Exe = $candidate.Exe; Prefix = @($candidate.Prefix); Version = $version }
      }
    } catch {}
  }
  throw 'Compatible Python not found. Set ALGOTDS_PYTHON or provide Python 3.10-3.13.'
}

function Test-PortFree([int]$PortNumber) {
  $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $PortNumber)
  try { $listener.Start(); return $true }
  catch { return $false }
  finally { try { $listener.Stop() } catch {} }
}

function Quote-ProcessArg([string]$Value) {
  return '"' + ($Value -replace '"', '\"') + '"'
}

if ($Port -lt 1024 -or $Port -gt 65535) { throw 'Port must be in [1024, 65535].' }
$AppVersion = (Get-Content (Join-Path $AppRoot 'VERSION')).Trim()
if (-not (Test-PortFree $Port)) {
  # A Market Radar instance may still be running from an older build: its Python
  # code stays loaded while the frontend is served from disk, so the two drift apart.
  $running = $null
  try { $running = Invoke-RestMethod -TimeoutSec 2 -Uri "http://127.0.0.1:$Port/api/status" } catch {}
  if (-not $running -or -not $running.version) { throw "Port $Port is already in use by another program." }
  $sameMode = ($running.mode -eq 'demo') -eq [bool]$Demo
  if ($running.version -eq $AppVersion -and $sameMode) {
    Write-Host "Market Radar v$AppVersion is already running at http://127.0.0.1:$Port."
    if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
    exit 0
  }
  Write-Host "Replacing running Market Radar v$($running.version) ($($running.mode)) with v$AppVersion."
  & (Join-Path $AppRoot 'stop.ps1')
  for ($i = 0; $i -lt 20 -and -not (Test-PortFree $Port); $i++) { Start-Sleep -Milliseconds 250 }
  if (-not (Test-PortFree $Port)) { throw "Port $Port is still in use; run stop.ps1 and try again." }
}

$python = Resolve-Python
@('cache', 'logs', 'snapshots', 'database') | ForEach-Object {
  New-Item -ItemType Directory -Force -Path (Join-Path $RuntimeRoot $_) | Out-Null
}

$Token = [guid]::NewGuid().ToString('N')
$arguments = @($python.Prefix) + @(
  '-m', 'backend', '--host', '127.0.0.1', '--port', "$Port",
  '--runtime-root', $RuntimeRoot, '--instance-token', $Token
)
if ($Demo) { $arguments += '--demo' }
$quotedArguments = @($arguments | ForEach-Object { Quote-ProcessArg ([string]$_) })
$argumentLine = $quotedArguments -join ' '

$stdout = Join-Path $RuntimeRoot 'logs\launcher.out.log'
$stderr = Join-Path $RuntimeRoot 'logs\launcher.err.log'
$proc = Start-Process -FilePath $python.Exe -ArgumentList $argumentLine -WorkingDirectory $AppRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr

$ok = $false
for ($i = 0; $i -lt 40; $i++) {
  Start-Sleep -Milliseconds 250
  if ($proc.HasExited) { break }
  try {
    $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 -Uri "http://127.0.0.1:$Port/api/status"
    if ($response.StatusCode -eq 200) { $ok = $true; break }
  } catch {}
}
if (-not $ok) {
  if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
  throw "Market Radar failed to start. Check $stderr"
}

Write-Host "Market Radar v$AppVersion running at http://127.0.0.1:$Port using Python $($python.Version)."
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
