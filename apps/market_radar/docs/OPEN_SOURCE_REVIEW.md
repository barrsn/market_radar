# Open-source review

The following supplied projects were reviewed as references:

- prior Market Radar / scanner workspace
- OpenTerminalUI
- stock-screener
- PKScreener

## Patterns retained

- terminal-style information density
- setup library and presets
- radar grid with sortable evidence columns
- chart workstation
- command palette
- scan diagnostics and history
- broad setup taxonomy
- two-stage discovery and detailed analysis separation

## Patterns rejected for this runtime

- React or Next.js runtime dependency
- npm, Bun or build pipeline
- FastAPI or external Python packages
- Docker, Redis, PostgreSQL or Celery
- TA-Lib and ML dependencies in the application path
- broker connections and order workflows
- hidden telemetry
- CDN assets
- browser credential storage

No source code from the reviewed systems is required at runtime. The current chart is a local Canvas implementation and no third-party JavaScript is bundled.

## Reuse matrix (2026-12-03 review of the bundled archives)

Archives inspected without executing anything: `stock-screener.zip` (xang1234, Apache-2.0),
`PKScreener.zip` (MIT), `OpenTerminalUI.zip` (MIT). Algorithms only; no code copied.

| Component | Source | Decision | Notes |
|---|---|---|---|
| Balanced-horizon RS rating (21/63/126/189/252, 0.20/0.30/0.20/0.15/0.15, 1-99 tie-averaged) | stock-screener `domain/relative_strength/calculator.py` | ADAPTED | `feature_snapshot.balanced_rs_ratings`, whole market via the close-history tier |
| Group ranking (min. 3 constituents, cap-weighted avg RS) | stock-screener `services/group_ranking_calculator.py` | NEXT (roadmap 2b) | no rank-change in the source; add it here |
| RRG with EMA smoothing (EMA5 ratio, 26w z; 4w ROC, EMA3, 13w z) | stock-screener `services/rrg_service.py` | REFERENCE_ONLY | `market_context.rrg_trail` is a plain 14w z-score; consider later |
| Breadth buckets (+/-4% day, 5/10-day ratio, 25%/quarter) | stock-screener `services/breadth_calculator_service.py` | REFERENCE_ONLY | source treats NaN as 0.0 — do NOT copy that; missing stays unknown |
| Circuit breaker (3 x 429 -> open, cooldown, half-open probe) | stock-screener `services/provider_circuit_breaker.py` | ADAPTED (simplified) | `close_history` aborts after 5 consecutive failed batches |
| curl_cffi browser impersonation | stock-screener `services/yf_session.py` | REJECTED | non-stdlib; not needed at measured load (0 x 429) |
| Swing pivots / VCP via centered windows | stock-screener `analysis/patterns/technicals.py`, PKScreener `argrelextrema` | REJECTED as-is | centered windows confirm a pivot only N bars later; lookahead if used at bar t |
| Tiered event states (triggered / near_trigger / invalidated) + per-alert dedupe window | OpenTerminalUI `scanner_engine/detectors.py`, `alerts/scanner_rules.py` | CANDIDATE | maps onto the setup lifecycle; dedupe 15 min default |
| BB-width percentile squeeze (rank over 120 bars) | OpenTerminalUI `detectors.py:51-77` | CANDIDATE | scale-free across tickers |
| Trend-gated NR4, ATR ratchet trailing stop | PKScreener `ScreeningStatistics.py:4465, :7783` | CANDIDATE | small, causal, OHLC only |
| Lorentzian kNN classifier | PKScreener | REJECTED | external dependency, label semantics unverified |
| Fundamental / Indian-market presets | OpenTerminalUI, PKScreener | REJECTED | not US / not OHLCV; some technical presets are stubs |
| Celery, Redis, SQLAlchemy, FastAPI, React | all three | REJECTED | zero-install contract |

## Breadth and hot-list patterns adopted 2026-12-03

| Pattern | Source | Taken as | Not taken |
|---|---|---|---|
| McClellan oscillator (ratio-adjusted) | Sherman & Marian McClellan; public formula | EMA19 - EMA39 of 1000(A-D)/(A+D), warm-up hidden | Summation index (needs a long anchored history) |
| Zweig breadth thrust | Martin Zweig, "Winning on Wall Street" | 10-session EMA of A/(A+D) from <0.40 to >0.615 in 10 sessions; date reported | Any "buy" wording -- shown as context |
| High-low index | common breadth practice | 10-session mean of H/(H+L), closing basis | Intraday official NH/NL counts (no source) |
| +/-4% momentum breadth | Stockbee; xang1234/stock-screener (Apache-2.0) | already in 2d | -- |
| Movers grid with context columns | Finviz / TradingView screener layout (UI pattern only, no code) | one grid, list chooser, sortable columns, chart on select | Velocity lists needing a trade stream |
| Warrant/unit/right symbol conventions | Nasdaq / NYSE symbology | fifth letter W/U/R, .W/.U/.R suffixes | Name keywords other than "warrant" (false positives) |

## Intraday trend patterns adopted 2026-12-03

| Pattern | Source | Taken as | Not taken |
|---|---|---|---|
| U-shaped intraday volume curve | market-microstructure literature (e.g. Jain & Joh 1988; common "volume pace" / projected-volume screens) | one generic cumulative profile to scale a partial day (`rvol_pace`) | per-symbol profiles market-wide (needs intraday history: roadmap 8) |
| Trend day (VWAP side, close near the extreme) | Market Profile trend-day definition; common VWAP practice | `vwap_trend_day` setup + quote-tier trend-day score | any probability or "trend day will continue" claim |
| First pullback to EMA/VWAP, then resumption | common intraday trend-following practice | `intraday_trend_pullback` | discretionary tape-reading criteria |
| HOD/LOD flag break | bull/bear flag convention | `hod_flag_break` (flag >= 6 bars, <= 35% of range, held VWAP, volume > flag) | measured-move targets |
| Gap & Go / gap fade / gap held | common day-trading scan vocabulary (Finviz/TradingView "gap" filters) | `gap_held_pct` and gap lists | pre-market gap data (no pre-market source here) |

