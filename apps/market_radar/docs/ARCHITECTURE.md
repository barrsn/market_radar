# Architecture

## Runtime topology

`run.ps1` starts one loopback-only Python process. `ThreadingHTTPServer` serves the static frontend and JSON API. SQLite and file caches live under `%LOCALAPPDATA%`.

```text
Browser
  -> 127.0.0.1:8765
      -> Static frontend
      -> JSON API
      -> ScanManager
          -> ScanEngine
              -> UniverseCatalog
              -> DemoProvider
              -> LocalBarsProvider
              -> YahooProvider
          -> SQLite Storage
          -> Handoff Export
```

No runtime module imports `algotds`. Integration is a versioned artifact boundary.

## Scan paths

### Full-market two-stage

Used for a large online universe:

1. resolve catalog
2. quote snapshot sweep in bounded batches
3. filter instrument type, price and liquidity
4. deterministic setup-aware prefilter ranking
5. evaluate detailed OHLCV only for `max_candidates`
6. stable sort and result limit

This path optimizes latency and provider governance. It explicitly distinguishes market snapshot coverage from detailed OHLCV coverage.

### Local direct

Used when a complete local dataset is available. The provider checks file availability before worker submission, avoiding thousands of predictable missing-file failures. Detailed setup logic is applied to every selected local symbol.

### Local two-stage

Uses a local quote snapshot plus local bars. Provider `local` never falls through to Yahoo.

## Concurrency and isolation

- bounded `ThreadPoolExecutor`
- shared rate limiter
- shared circuit breaker
- provider timeout
- symbol timeout
- scan deadline
- cancellation event
- failure isolation per symbol
- deterministic tie-breaker by symbol
- bounded in-memory scan history

The local direct deadline is longer than the online two-stage deadline because it can intentionally evaluate thousands of detailed histories.

## Frontend

The frontend is static and dependency-free:

- dense terminal layout
- responsive at 1280 and 1920
- Canvas OHLCV renderer
- table virtualization is not required at the default result limit because only matched rows are rendered
- setup library, evidence, diagnostics, workstation and command palette
- no CDN, telemetry or browser credentials

## TVREMIX MCP snapshot boundary

`TvremixSnapshotProvider` reads only validated snapshots under the external
runtime root. The loopback import API and `backend.tvremix_import` normalize
raw `mcp__tvremix__get_ohlcv` structured output into that boundary. The
standalone process never receives MCP credentials and never opens an MCP
transport.

Explicit `tvremix` scans evaluate only symbols with a snapshot for the
requested timeframe and disclose catalog gaps. `Auto` tries TVREMIX before
local/Yahoo for covered symbols and uses it directly when coverage is complete.
Every consumed snapshot contributes a source-tool, resolved-symbol, receipt-time
and SHA-256 receipt to scan provenance.

## Live display layer (2.3)

`backend/live_data.py` serves the chart and the grid's live price column. It never feeds setup decisions.

- `GET /api/chart?symbol&timeframe&provider&limit` returns bars including the forming bar with `is_partial_bar=true`, `last_price`, `last_trade_at`, `market_session` and `freshness`. Yahoo appends the latest trade as an off-grid tick; it is folded into the forming bar. Responses are memoised for 10 s (intraday) or 30 s (daily).
- `GET /api/quotes?symbols=` returns quotes for up to 200 symbols. It uses the Yahoo v7 quote endpoint with a cookie and crumb session (the endpoint answers 401 without one) and falls back to the delayed Nasdaq screener snapshot.
- `GET /api/signals?symbol&timeframe&setups=` returns historical setup markers. Each marker evaluates the setup on bars completed at that bar only, over the last 250 completed bars, with at most 12 setups per request.
- The scanner's quote sweep uses the same Yahoo session, falls back to the Nasdaq snapshot, and borrows sector and industry from that snapshot.
- `FileCache` writes are best effort: a failed write (for example a Windows path-length error) no longer fails the fetch, and file names are 32 hex characters.

## Chart engine (2.3)

`frontend/chart.js` is a dependency-free Canvas engine with a base layer (data, indicators, markers, levels) and an overlay layer (crosshair), so pointer moves do not re-render the series.

- Chart types: candles, Heikin-Ashi, OHLC, line, area. Linear or log scale. Wheel zoom, drag pan, keyboard pan and zoom, PNG export.
- Overlays: EMA 9/20/50/200, SMA 50/150/200, session VWAP, Bollinger 20/2, Keltner 20/2xATR10, Donchian 20 (prior bars), Supertrend 10/3.
- Panes: Volume + MA20, RSI 14, MACD 12/26/9, Stochastic 14/3, ADX/DMI 14, ATR 14, MFI 14, OBV, RVOL 20, RS line vs SPY.
- All indicator maths is causal. `tests/js/chart_math_check.cjs` checks prefix invariance for every indicator and parity with the Python RSI/SMA.
- The forming bar is drawn hollow and labelled. The chart timeframe is independent of the scan timeframe. Live refresh (10/30/60 s) pauses while the tab is hidden.
- Settings persist in `localStorage`. Dark and light themes share tokens (`--chart-*`, `--series-*`). Dynamic styles go through the CSSOM because the CSP forbids inline style attributes.

## Data freshness and calendar (2.4)

- `backend/market_calendar.py` is a rule-based NYSE calendar: weekends, full-day holidays with weekend observance (a Saturday New Year is not observed), and 13:00 early closes. Unscheduled closures are not modelled.
- Bar completion: a daily bar is complete at that session's close, so today's bar enters scans right after 16:00 ET (2.3 waited until the next morning). An intraday bar ends at `start + step`, capped at the close, so the 15:30 hourly bar completes at 16:00.
- Staleness is counted in missing bars against the calendar (`data_lag`), with tolerances in `configs/app.json` `scanner.stale_bars_tolerance`. 2.3 counted seconds since bar start, which rejected complete intraday feeds overnight, on weekends and on holidays.
- Rows carry `bar_end_ts` and `bars_behind`. Results carry `data_freshness` (`fresh`, `partial`, `stale` or `no_rows`, plus the expected bar end).
- Yahoo history cache keys include the calendar's expected latest bar, so a cached history expires exactly when a newer bar is due. A feed that is still behind is not cached. Quote snapshots expire after 60 s in session and 15 min otherwise. At start-up the app evicts its own cache entries older than 3 days.
- `/api/status` adds the session, holiday, early close, next open or close, the last completed close, `data.state` (`live`, `idle`, `demo`, `degraded` or `quotes_fallback`), per-feed last success and error, and cache stats. The UI polls it every 30 s and shows a session countdown.
- The workspace `fdata/` catalog was reviewed as a source. It holds 11 historical CSV assets loaded through pandas and YAML (`shared/infra/data/fdata.py`), so it cannot provide current bars and is outside the stdlib-only runtime. Use `ALGOTDS_MARKET_DATA` with the Local provider for exported files.

## Speed, market context, streaming and evidence (2.5)

Measured on this workstation (Windows, 28 threads):

| Path | Before | After |
|---|---|---|
| Full-market quote sweep | 80 symbols per Yahoo request, about 160 requests | 800 per request (Yahoo accepts about 1,000), about 16 requests |
| `volatility_squeeze` per symbol | 2.4 ms (O(n^2) Bollinger history) | O(n) running sums |
| Chart markers on refresh | 580 ms recomputed on every request | memoised per completed bar |
| Market context build | 9.2 s (16 separate chart requests) | 1.8 s (one Yahoo spark request plus the Nasdaq snapshot) |

- `backend/market_context.py` (`GET /api/market`) provides:
  - a heuristic regime label from SPY versus SMA50/200, the VIX level and whole-market breadth (about 7,000 Nasdaq-listed and NYSE stocks, delayed);
  - index and sector ETF performance;
  - an independent RRG-style rotation (weekly z-scores versus SPY, 8-week trails);
  - sector and industry breadth with cap-weighted change.
- Scan rows carry `sector_etf`, `return_5` and `return_20`. The Evidence tab compares each stock with its sector ETF and SPY.
- `backend/stream.py` (`GET /api/stream`) is a Server-Sent Events stream. It pushes quotes for the visible rows and the selected chart's latest bars every 2-30 s. There are at most 4 concurrent streams, each capped at 15 minutes (the browser reconnects). When a bar completes, the chart reloads history and markers. The stream pauses while the tab is hidden. The data is only as fresh as Yahoo's delayed snapshots; this is not an exchange tick feed.
- Yahoo sometimes returns an open or close outside the high-low range. The range is widened instead of discarding the whole history. The closing print that Yahoo emits exactly at 16:00 is folded into the last session bar.
- `research/setup_event_study.py` (package root, algotds, polars, vectorbt and yfinance) evaluates every daily setup out of sample:
  - catalog thresholds, prefix evaluation, entry at the next open, 5 bps per side;
  - comparison with an unconditional baseline, a date-clustered t-test and Holm correction;
  - holdout from 2022.
  `GET /api/setup-evidence` shows the latest verdicts in the setup definition dialog. Run 20260916T231334Z (68 liquid stocks, 10 years) passed 0 of 58 tests, and no setup's median vectorbt Sharpe beat buy-and-hold (0.75). The setups describe context; they are not validated edges.
- Order execution stays out of scope by contract. The runtime has no broker or order path.

## Broker data, watchlists, alerts and new setups (2.6)

### Real-time broker market data (read-only)

- `backend/ws_client.py` is a stdlib RFC 6455 client: TLS, masked frames, fragmentation, ping/pong and fast XOR masking.
- `backend/broker_alpaca.py` provides the Alpaca data API:
  - REST bars with pagination and snapshots;
  - a background WebSocket for trades and quotes with authentication, subscription diffing, 60 s interest expiry, symbol caps (iex 30, sip 1000) and exponential reconnect up to 30 s;
  - a `LiveBook` that builds 5m, 15m and 1h forming bars from regular-session trades (extended-hours prints update the last price only).
- Credentials come only from `APCA_API_KEY_ID`/`APCA_API_SECRET_KEY` (or `ALPACA_API_KEY`/`ALPACA_SECRET_KEY`), with `ALPACA_DATA_FEED` set to `iex` (default) or `sip`. They are never stored, logged or returned.
- When configured:
  - `auto` charts and quotes use Alpaca, and scans try Alpaca before Yahoo;
  - `/api/stream` accepts intervals down to 0.5 s;
  - the status shows `broker_streaming`.
- The free IEX feed contains only IEX trades, so its volume is a small share of consolidated volume.
- There is no order path: `tools/verify_contract.py` rejects the Alpaca trading host and order, position and account paths.
- `/api/status` publishes a provider capability matrix (spec A05.4).

### Watchlists and alerts

- `backend/watch.py` (SQLite, spec A23/A24):
  - watchlists can be scanned as `watchlist:<name>` universes;
  - alerts cover price above/below and day change above/below;
  - an alert fires once per false-to-true transition and then respects its cooldown;
  - a 15 s background monitor evaluates the alerts, and events reach the browser through the stream as toasts and optional desktop notifications.
- The UI adds a Watch tab, a ☆ button and a quick Alert button on the chart.

### Grid

- 30-bar sparklines;
- time-of-day RVOL on intraday scans (cumulative volume today versus the median at the same time on prior sessions, spec A39.4);
- a persistent column chooser;
- gzip for JSON responses over 2 KB.

### New daily setups (`backend/patterns.py`)

Stage 2 breakout (Weinstein), cup with handle, double bottom, Ichimoku bullish, Aroon cross, parabolic SAR flip and volume dry-up. The ideas come from the PKScreener and stock-screener menus; the implementations are independent.

## Encrypted broker credentials (2.7)

`backend/secrets_store.py` stores broker credentials with Windows DPAPI
(`CryptProtectData`/`CryptUnprotectData` via `ctypes`, stdlib only — no
third-party dependency), scoped to the current Windows account, under
`%LOCALAPPDATA%\algotds\market_radar\secrets\*.dpapi`, outside the repo.

Set up (run this yourself, in your own terminal, never through a coding agent):

```powershell
python -m backend.secrets_store set alpaca
python -m backend.secrets_store status
python -m backend.secrets_store remove alpaca
```

`set` reads each field with `getpass` (no echo, not in shell history) and
encrypts it before it ever touches disk. `backend/broker_alpaca.py`'s
`credentials()` checks the store first, then falls back to
`APCA_API_KEY_ID`/`APCA_API_SECRET_KEY` environment variables for
compatibility. `/api/status` reports which source is active
(`encrypted local store (DPAPI)` or `environment variables`) but never a
value; the server logs never contain a secret.

**What this defends against, and what it does not.** A copy of the repo, a
backup, a shared zip, or a different Windows account all see ciphertext only
— `CryptUnprotectData` fails outside the encrypting Windows logon. It does
**not** sandbox the secret from code that runs as this same Windows account
and calls the same decrypt API this module calls — that includes this server
process, and it includes a coding agent with file/shell access to this
machine in an interactive session. The property that actually holds is:
run `set` yourself, in a terminal you control, and the plaintext never
appears in a file an agent reads or writes, a command an agent issues, or a
conversation transcript — regardless of how the file is encrypted afterwards.
