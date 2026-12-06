# Market Radar Professional

![Version](https://img.shields.io/badge/version-2.8.0-0ea5e9)
![Python](https://img.shields.io/badge/python-3.10--3.13-3776ab)
![Dependencies](https://img.shields.io/badge/runtime_dependencies-zero_(stdlib_%2B_canvas)-10b981)
![License](https://img.shields.io/badge/license-Apache--2.0-64748b)

**Market Radar Professional** is a standalone, zero-install US equity scanner, cross-sectional feature engine, market-breadth dashboard, and interactive charting workstation built on the **Python Standard Library** and **native HTML5 Canvas**.

It is engineered for fast cross-sectional market discovery under strict quantitative research discipline: completed-bar-only evaluation (zero lookahead), explicit coverage-funnel accounting across ~12,800 US-listed securities, strict missing-data semantics (*missing is never zero*), and an AST-enforced read-only boundary with zero order-execution endpoints.

---

## Key Capabilities & Engineering Highlights

- **True Zero-Install Runtime** — Powered by a loopback `ThreadingHTTPServer`, SQLite storage, a minimal RFC 6455 WebSocket client (`ws_client.py`), Windows DPAPI secret encryption via `ctypes`, and a custom dual-layer Canvas chart renderer (`chart.js`). Requires **no** `pip`, `venv`, `Node.js`, `npm`, Docker, bundlers, or external CDNs.
- **Optional Accelerated Compute Tier** — When run inside a scientific Python interpreter (`backend/accel/`), cross-sectional feature snapshots and prefiltering transparently accelerate via Polars, NumPy, and Numba, backed by deterministic parity tests against the pure-stdlib implementation.
- **Two-Stage Full-Market Sweep (~12,800 Symbols)** — Separates broad market discovery (batch quote sweeps + disk-cached incremental daily close history) from deep OHLCV bar evaluation on a ranked shortlist. Every scan separately discloses `catalog_count`, `prefiltered_count`, `selected_count`, and `scanned_count`.
- **42 Versioned Technical, Intraday & VSA/Wyckoff Setups** — Executable definitions in `backend/setups.py` spanning Momentum, Breakouts, Leadership (Minervini Trend Template, Stage 2, VCP, High Tight Flag, Cup with Handle), Contractions (NR4/NR7, Squeeze, Volume Dry-Up), Intraday (ORB, VWAP Trend Day, HOD/LOD Flag Break, VWAP Reclaim), and Volume Spread Analysis / Wyckoff (Spring, Upthrust, Stopping Volume, Effort vs. Result). Every rule publishes boolean pass/fail evidence for near-miss inspection.
- **37 Cross-Sectional Hot Lists & Scan DSL** — Zero-network ranked views computed directly over published `FeatureSnapshot` tables across Price, Activity, Volatility, Key Levels, Intraday Trend, Gaps, and Multi-Horizon Relative Strength (`1–99` balanced RS rating). Lists lacking underlying field coverage explicitly return `unavailable` with the missing capability named rather than rendering misleading empty tables.
- **Whole-Market Breadth & Sector/Industry Leadership** — Ratio-adjusted McClellan Oscillator, Zweig Breadth Thrust, High-Low Index, `% above 20/50/200-day SMA`, net highs, `±4%` daily breadth, and Sector/Industry RS group rankings (`group_rank.py`) with 5-session and 20-session rank-delta tracking.
- **Dependency-Free Canvas Charting Workstation** — Supports Candlestick, Heikin-Ashi, OHLC, Line, and Area charts (linear & logarithmic scales), 7 price overlays (EMA, SMA, Session VWAP, Bollinger, Keltner, Donchian, Supertrend), 10 causal indicator panes (Volume+MA20, RSI, MACD, Stochastic, ADX/DMI, ATR, MFI, OBV, RVOL, RS vs. SPY), hollow forming-bar rendering, and historical setup markers.
- **Static Contract & Security Enforcement** — `tools/verify_contract.py` statically inspects the Python AST to reject third-party imports outside `backend/accel/`, forbid dynamic execution (`eval`/`exec`), block any broker order/position/account routes, and verify the repository against `SOURCE_SHA256SUMS.json`.

---

## Architecture

```mermaid
flowchart LR
    UI["Static Browser UI + Canvas Chart Engine<br/>(127.0.0.1:8765)"] <--> API["Loopback JSON & SSE API<br/>(ThreadingHTTPServer)"]
    API --> SM["ScanManager & ScanEngine"]
    API --> FS["FeatureSnapshot Store<br/>Hot Lists · Group RS · Market Breadth"]
    API --> LD["Live Display & Alert Stream"]
    SM --> Providers["Data Providers (Read-Only)<br/>Yahoo · Nasdaq · Local OHLCV · Alpaca · Offline Demo"]
    SM --> Storage["External Runtime State<br/>(SQLite · TTL Cache · Export Handoffs)"]
```

All mutable runtime state (caches, SQLite database, logs, and exported research artifacts) lives strictly outside the repository under `%LOCALAPPDATA%\algotds\market_radar` (or a user-supplied `--runtime-root`).

---

## Quickstart

### Windows (PowerShell)

Launch in deterministic offline **Demo** mode (instant, zero network calls):

```powershell
.\run.ps1 -Demo
```

Launch in **Auto / Live** mode:

```powershell
.\run.ps1
```

Stop the server or run the full verification suite (unit tests + config schema checks + AST/SHA-256 contract verification):

```powershell
.\stop.ps1
.\verify.ps1
```

Default local URL: `http://127.0.0.1:8765`

### Cross-Platform CLI (Python 3.10–3.13)

From [`apps/market_radar/`](apps/market_radar):

```bash
python -m backend --host 127.0.0.1 --port 8765 --runtime-root ./.radar_runtime --instance-token local-dev --demo
```

Remove `--demo` to enable live market-data providers.

---

## Market Data Providers & Read-Only Broker Boundary

| Mode | Source | Capabilities | Notes |
|---|---|---|---|
| **Auto / Yahoo** | Yahoo Finance + Nasdaq fallback | Full-market quote sweep, incremental close history, shortlist OHLCV | Free public endpoints, rate-limited & circuit-breaker guarded |
| **Alpaca (Read-Only)** | Alpaca Markets (`iex` / `sip`) | Real-time REST bars, snapshots & RFC 6455 WebSocket stream | Market data **only**; credentials stored via Windows DPAPI (`python -m backend.secrets_store set alpaca`) or env vars |
| **Local** | `ALGOTDS_MARKET_DATA` directory | Direct or two-stage offline scan across up to 10,000 local symbol files | Strictly isolated from network calls |
| **Demo** | Bundled deterministic fixtures | Full UI, setups, charts, and workflows offline | Explicitly badged as `Demo` and marked non-eligible for research export |

---

## Quantitative Rigor & Empirical Honesty

Market Radar enforces a strict boundary between **descriptive market scanning** and **validated trading alpha**:

1. **No-Lookahead Guarantee** — Setup evaluators operate exclusively on completed bars (`is_partial_bar=False`), verified by prefix-invariance tests across both Python (`tests/test_no_lookahead.py`) and JavaScript (`tests/js/chart_math_check.cjs`). Forming intrabar ticks appear visually on the chart as hollow candles and never feed setup triggers.
2. **Missing Is Never Zero** — Unavailable provider fields (such as ETF market caps on Yahoo or uncomputed bar-tier metrics on quote-only rows) remain `None` with explicit disposition reasons, preventing silent ranking corruption.
3. **Out-of-Sample Event Study (`research/setup_event_study.py`)** — An accompanying 10-year event study evaluates daily catalog setups out-of-sample (2022+ holdout, 5 bps/side transaction costs, date-clustered *t*-statistics, Holm multiple-testing correction across 72 setup × horizon tests). Because `0 / 72` standalone daily triggers beat an unconditional same-universe baseline after costs and multiple-testing adjustment, `setup_quality` (`0–100`) is explicitly documented and surfaced as a **deterministic heuristic ranking score**, never a probability, expected return, or trade recommendation.

---

## Repository Structure

The root scripts delegate cleanly to the core application package retained under [`apps/market_radar/`](apps/market_radar):

```text
.
├── apps/market_radar/          # Core zero-install scanner package
│   ├── backend/                # Stdlib HTTP/SSE server, scanner, setups, breadth, snapshots, Alpaca WS
│   │   └── accel/              # Optional Polars / NumPy / Numba parity-checked accelerators
│   ├── frontend/               # Dependency-free terminal UI & dual-layer HTML5 Canvas chart engine
│   ├── configs/                # Validated app, universe, column-preset, and generated setup catalogs
│   ├── schemas/                # JSON Schemas for bars, scan requests/results, and research handoffs
│   ├── tests/                  # 450+ Python unit/contract tests + JS indicator math & browser E2E checks
│   ├── tools/                  # AST/SHA-256 contract verifier, config validator, benchmarks, diagnostics
│   └── docs/                   # Architecture, setup catalog, data contracts, and performance notes
├── research/
│   └── setup_event_study.py    # Offline 10-year out-of-sample event study (Polars + vectorbt)
├── run.ps1                     # Root launcher
├── stop.ps1                    # Safe instance shutdown
├── verify.ps1                  # End-to-end test & contract verification runner
└── LICENSE                     # Apache License 2.0
```

### Further Documentation

- [System Architecture](apps/market_radar/docs/ARCHITECTURE.md)
- [Generated 42-Setup Catalog](apps/market_radar/docs/SCANNER_CATALOG.md)
- [Data & Handoff Contracts](apps/market_radar/docs/DATA_CONTRACT.md)
- [Performance Model & Benchmarks](apps/market_radar/docs/PERFORMANCE.md)
- [Operations Runbook](apps/market_radar/docs/OPERATIONS.md)
- [Third-Party Attribution & Zero-Vendor Policy](apps/market_radar/LICENSES.md)

---

## License

Licensed under the [Apache License, Version 2.0](LICENSE). For personal educational and quantitative research use only; nothing in this repository constitutes financial advice or trade execution software.
