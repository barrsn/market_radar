[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$AppRoot=Split-Path -Parent $MyInvocation.MyCommand.Path

function Resolve-Python {
  $candidates=@()
  if($env:ALGOTDS_PYTHON){$candidates += [pscustomobject]@{Exe=$env:ALGOTDS_PYTHON;Prefix=@()}}
  $candidates += [pscustomobject]@{Exe='C:\conda_envs\algotds\python.exe';Prefix=@()}
  $candidates += [pscustomobject]@{Exe='py';Prefix=@('-3.12')}
  $candidates += [pscustomobject]@{Exe='python';Prefix=@()}
  foreach($candidate in $candidates){
    $prefix=@($candidate.Prefix)
    try{
      & $candidate.Exe @prefix -c "import sys; raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,13) else 2)" 2>$null
      if($LASTEXITCODE -eq 0){return $candidate}
    }catch{}
  }
  throw 'Compatible Python not found.'
}

$python=Resolve-Python
Push-Location $AppRoot
try {
  $prefix=@($python.Prefix)
  & $python.Exe @prefix -m unittest discover -s tests -v
  if($LASTEXITCODE -ne 0){throw 'Tests failed'}
  & $python.Exe @prefix tools\validate_configs.py
  if($LASTEXITCODE -ne 0){throw 'Configuration validation failed'}
  & $python.Exe @prefix tools\verify_contract.py
  if($LASTEXITCODE -ne 0){throw 'Contract verification failed'}
} finally {
  Get-ChildItem -Path $AppRoot -Directory -Recurse -Filter '__pycache__' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
  Pop-Location
}
