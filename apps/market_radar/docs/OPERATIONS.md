# Operations

## Commands

- start: `run.ps1`
- forced offline: `run.ps1 -Demo`
- stop: `stop.ps1`
- verify: `verify.ps1` (tests, then the configuration contract, then the zero-install contract)

## Checking a running instance

`verify.ps1` proves the code is self-consistent. It cannot tell you whether the data the
app is serving right now is current, or whether a provider quietly changed its payload.
That is what the live diagnostics are for:

```powershell
python tools\live_diagnostics.py                      # freshness, field coverage, hot lists
python tools\live_diagnostics.py --check freshness    # one section
python tools\live_diagnostics.py --base-url http://127.0.0.1:8801 --json report.json
```

It only issues GETs, exits non-zero if any check reports a problem, and covers a mixed
symbol set across every supported timeframe — one symbol is never evidence about the
whole system. Field coverage is the check that catches a provider dropping a field:
anything that should be broadly populated but is not gets named.

Configuration alone:

```powershell
python tools\validate_configs.py
```

Every problem in `configs/` is reported at once, with the offending key and its bound, so
a bad value fails here rather than mid-scan.

## Scan history retention

Every scan -- including each auto-rescan and each leg of a multi-timeframe scan -- stores
its full result (~85 KB) in the runtime database. History is capped at
`scanner.max_stored_scans` in `configs/app.json` (default 2000); the oldest runs beyond it
are pruned when a new scan is saved. Saved scans (named presets) are a separate table and
are never pruned.

## Runtime paths

- logs: `%LOCALAPPDATA%\algotds\market_radar\logs`
- database: `%LOCALAPPDATA%\algotds\market_radar\database`
- provider cache: `%LOCALAPPDATA%\algotds\market_radar\cache`
- handoffs: `%LOCALAPPDATA%\algotds\market_radar\snapshots\scanner_handoff`

## Python resolution

1. `ALGOTDS_PYTHON`
2. `C:\conda_envs\algotds\python.exe`
3. `py -3.12`
4. `python`

Supported: Python 3.10 through 3.13, 64-bit Windows recommended.

## Failure behavior

- occupied port: startup stops before creating a process
- backend startup failure: launcher terminates only the process it created
- stale `instance.json`: stop script removes it only when the PID no longer exists
- PID reuse or identity mismatch: stop script refuses to terminate the process
- provider outage in Auto: transparent Demo fallback
- provider outage in explicit Yahoo: partial or failed Live result, no fake substitution
- local two-stage without snapshot: explicit fallback to local direct
- single-symbol failure: isolated and reported

## Acceptance checklist on Windows

1. run from a path containing spaces
2. run without Administrator
3. verify browser opens once
4. verify runtime stays outside the repository
5. run Demo offline
6. run Auto with network disabled and confirm marked Demo fallback
7. run `stop.ps1` and confirm unrelated Python processes remain
8. run `verify.ps1`

## Browser end-to-end check (2.3)

Demo data, offline, as an opt-in unittest (needs node and Chrome or Edge):

```powershell
$env:MARKET_RADAR_BROWSER_E2E='1'; python -m unittest tests.test_browser_e2e -v
```

Against a running live instance (real market data, writes screenshots and `e2e_report.json`):

```powershell
node tests\js\browser_e2e.cjs http://127.0.0.1:8765 "C:\Program Files\Google\Chrome\Application\chrome.exe" <output-dir> live
```

The script checks the scan rows, chart render, tooltip, indicator selection, VSA markers, chart timeframe, log and Heikin-Ashi, live refresh, live quotes, evidence, light theme, 1280 px overflow, the workstation, and that the console has no errors.
