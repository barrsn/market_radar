# Market Radar Professional 2.8 — Core Application Package

Standalone, zero-install US equity scanner, cross-sectional feature engine, and HTML5 Canvas charting workstation. Integrates with downstream quantitative research pipelines exclusively through versioned, SHA-256-verified JSON artifacts.

## Running on Windows

From the repository root:

```powershell
.\run.ps1
```

Deterministic offline Demo mode:

```powershell
.\run.ps1 -Demo
```

Graceful stop:

```powershell
.\stop.ps1
```

Full verification suite (unit tests, config validation, and zero-install contract check):

```powershell
.\verify.ps1
```

Default loopback address: `http://127.0.0.1:8765`.

## Direct Cross-Platform CLI

From this directory (`apps/market_radar/`):

```bash
python -m backend --host 127.0.0.1 --port 8765 --runtime-root ./.radar_runtime --instance-token dev --demo
```

## Zero-Install Contract

At runtime, Market Radar requires **none** of the following:

- `pip` or external Python packages
- `venv` or Conda environments
- `Node.js`, `npm`, or `Bun`
- Docker or external databases
- Build steps or compilation
- Administrator privileges

The backend uses the **Python Standard Library** only (with an optional parity-verified `backend/accel/` fast path when Polars/NumPy/Numba are already present in the host interpreter). The frontend is static HTML, CSS, and vanilla JavaScript with a custom HTML5 Canvas OHLCV & indicator engine (`frontend/chart.js`).

## US Market Scanning Modes

### Auto / Yahoo — Full-Market Two-Stage Sweep

1. Resolves the official US-listed security catalog into an external file cache.
2. Runs bounded-batch quote sweeps across ~12,800 symbols alongside an incremental daily close-history cache (`backend/close_history.py`).
3. Filters by instrument type, price, average volume, and dollar volume.
4. Applies deterministic setup-aware prefilter ranking.
5. Fetches full OHLCV bar histories strictly for the bounded shortlist (`max_candidates`).
6. Evaluates multi-bar setup rules on completed bars only (zero lookahead).

Every two-stage scan separately discloses:

- `catalog_count`
- `prefiltered_count`
- `selected_count`
- `scanned_count`
- `market_coverage_ratio`
- `coverage_ratio`

Two-stage scans never claim that every symbol in the market underwent full multi-bar OHLCV evaluation; snapshot vs. detailed bar coverage is explicit in both the UI and JSON exports.

### Local Direct — Full Detailed Scan

When `ALGOTDS_MARKET_DATA` points to a local bars directory, the scanner evaluates detailed OHLCV setups directly across all available symbols (up to 10,000 symbols) with zero network access.

### Local Two-Stage

When local bars are paired with `quotes.json`, `market_snapshot.json`, or `snapshot.json`, prefiltering runs locally offline before detailed OHLCV setup evaluation.

### Automatic Demo Fallback

If an `Auto` scan cannot retrieve live provider data, the engine falls back deterministically to `Demo` under the same `scan_id`. Fallback status is surfaced explicitly across the result banner, provider metadata, and provenance, and Demo runs are never marked research-eligible.

## Setup Catalog

This release includes 42 setups defined as versioned executable specifications in `backend/setups.py` (`tools/generate_setup_catalog.py` generates `configs/setups.json` and `docs/SCANNER_CATALOG.md`, enforced against drift by automated tests). See [`docs/SCANNER_CATALOG.md`](docs/SCANNER_CATALOG.md) for the complete table of categories, directions, supported timeframes, and exact rule definitions.

`setup_quality` is strictly a `heuristic_score` (`0–100`). It is never a probability, confidence interval, expected return, or trading instruction.

## Read-Only Broker Market Data (Alpaca)

Market Radar supports an optional connection to **Alpaca** for real-time market data: historical bars, snapshots, and a live RFC 6455 WebSocket trade/quote stream (`iex` or `sip`). Access is **strictly read-only market data** — no order, position, or account endpoints exist in the codebase, and `tools/verify_contract.py` explicitly forbids trading hosts and routes. Credentials are stored encrypted locally via Windows DPAPI (`python -m backend.secrets_store set alpaca`, executed directly by the user) or read from environment variables (`APCA_API_KEY_ID` / `APCA_API_SECRET_KEY`), and are never written to the repository, logged, or returned by any API endpoint. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for details.

## Workstation UI & Cross-Sectional Views

- **Setup Library** organized by category with presets for Opportunity, Leaders, Contraction, Intraday, and VSA/Wyckoff
- **Radar Grid & Hot-List Grid** (37 cross-sectional hot lists) with stable sorting, post-match DSL filtering, and keyboard navigation
- **Whole-Market Breadth & Group Leadership** — McClellan Oscillator, Zweig Thrust, High-Low Index, `% above 20/50/200 SMA`, and Sector/Industry RS rankings (`1–99` balanced multi-horizon RS)
- **Canvas Charting Workstation** — Candles, Heikin-Ashi, OHLC, Line, Area; EMA/SMA/VWAP/Bollinger/Keltner/Donchian/Supertrend overlays; 10 causal sub-panes; hollow forming-bar display
- **Rule-by-Rule Evidence & Scan Diagnostics** (coverage funnel + per-symbol disposition breakdown)
- **Command Palette** (`Ctrl+K`), Watchlists, Live Price Alerts, Saved Scans, and Scan History
- Explicit UI states for `Demo`, `partial`, `stale`, `provider unavailable`, `rate limited`, and `cancelled`

## External Runtime Storage

All runtime state is written outside the repository under:

```text
%LOCALAPPDATA%\algotds\market_radar\
  cache\
  logs\
  snapshots\
  database\
```

No `.venv`, `node_modules`, SQLite databases, logs, or caches are ever created inside the repository tree.

## Research & Safety Boundaries

- Broker integration (Alpaca) is strictly read-only market data — never order execution
- Credentials never enter the browser, logs, or API responses
- Zero order, position, account, or trade endpoints
- No auto-backtesting, auto-labeling, promotion, or live trading inside the scanner runtime
- Partial (in-progress) bars are excluded from all setup decisions
- All internal timestamps are normalized to UTC; NYSE sessions, holidays, and 13:00 ET early closes are modeled explicitly (`backend/market_calendar.py`)
- Bundled static symbol universes are current snapshots (not point-in-time historical constituents)
- Research export handoffs include an explicit manifest and SHA-256 checksums

## Reference Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- [`docs/SCANNER_CATALOG.md`](docs/SCANNER_CATALOG.md)
- [`docs/PERFORMANCE.md`](docs/PERFORMANCE.md)
- [`docs/DATA_CONTRACT.md`](docs/DATA_CONTRACT.md)
- [`docs/ALGOTDS_INTEGRATION.md`](docs/ALGOTDS_INTEGRATION.md)
- [`docs/OPERATIONS.md`](docs/OPERATIONS.md)
- [`docs/OPEN_SOURCE_REVIEW.md`](docs/OPEN_SOURCE_REVIEW.md)
- [`LICENSES.md`](LICENSES.md)
