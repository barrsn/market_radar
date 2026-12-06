# Market Radar — Roadmap

Forward-looking plan. `docs/MASTER_PROGRESS.md` is the backward-looking log of what was
done and measured; this file is what is *next* and why. Every item states the evidence
that it is needed, so nothing here is a guess about what might be nice.

Ordering follows the program's standing quality order: **data correctness → freshness →
cross-timeframe coherence → feature state → market/sector/industry → price behaviour →
setups → hot lists and live radar → performance → UI**. An item never jumps the queue
because it is more fun or more visible.

Status vocabulary: **NOW** (next up) · **NEXT** (queued, unblocked) · **LATER**
(valuable, not yet justified) · **BLOCKED** (needs something external).

---

## Standing rules these items must respect

1. Missing is never zero, and unknown is never a fabricated classification.
2. Nothing is claimed to work without an automated test or a measured live check.
3. A capability is measured against the live provider, never inferred from documentation
   or from what a field was called last month.
4. No `pip install`; runtime stays stdlib + static browser code, with the narrow
   `backend/accel/` carve-out for already-installed Polars/NumPy/Numba.
5. The live scanner never takes on backtesting, vectorbt, or the Research Engine's job.

---

## NOW

### 0. ~~Surface the merged multi-timeframe view in the grid~~ — DONE 2026-09-22
TF column (shown only on multi-leg results), per-row timeframe for chart/levels/stream,
symbol+timeframe row keys. Doing it exposed that the chart failed to load for every
multi-timeframe row; see MASTER_PROGRESS.

### 1. Close the remaining 7 hot lists with a cached history tier — PARTLY DONE 2026-12-03
**Done:** `backend/close_history.py` — whole-market daily closes from Yahoo `spark`
(20 symbols/request, measured), disk-cached once per completed session, incremental 5-day
refresh with split re-adjustment detection, circuit breaker, started in the background by a
full-market Yahoo scan. Live: 12,674 series, 639 requests, 0 failures, 92 s cold; instant on
restart. `rs_market`/`rs_sector`/`rs_industry` now cover ~93%/48%/48% of the market (were
0%), plus a new whole-market `rs_rating_market` (balanced 1-99, adapted from
xang1234/stock-screener) and its hot list. 23 of 27 lists available.
**Found and guarded:** Yahoo serves UNADJUSTED reverse splits (spark at every range, chart
v8 at range=2y) — 263 series (2.1%) are now excluded from RS as discontinuous, and daily
bars get a visible `PRICE_DISCONTINUITY` flag.
**Still open:** `atr_pct`, `is_new_20d_high/low` need high/low (spark is close-only) and
`tod_rvol` needs intraday history — a per-symbol chart fetch tier, ~13K requests, not yet
justified.
**Evidence:** `tools/live_diagnostics.py` against a real 12,697-row snapshot shows 19 of
26 lists available — the three 52-week leadership lists added 2026-09-22 cover the whole
market straight from the quote sweep. The 7 gaps — `highest_tod_rvol`,
`largest_atr_pct`, `new_20d_high`, `new_20d_low`, and the three 20-bar RS lists — all need
bar history, which today exists only for the ~25 detail-scanned candidates.
**Shape:** a bounded, disk-backed daily-bar cache for the traded universe, refreshed
incrementally (only bars newer than what is stored), feeding `build_snapshot()` as a
third tier between quote-only and full detail. `backend/cache.py` already provides TTL
file caching to build on.
**Done when:** all 23 lists report `ok` on a live full-market snapshot, the incremental
refresh is measured (not assumed) to cost less than a full refetch, and `feature_tier`
distinguishes cached-history rows from freshly-scanned ones.

### 2. Sector and industry aggregates off the snapshot
**Evidence:** the snapshot now carries `sector`, `industry` and `cap_tier` for the whole
market, but nothing aggregates them; `market_context.py` still computes its own sector
view from a separate path.
**Shape:** group-by over the published snapshot (the query layer already has
`query_groupby`), exposed as breadth per sector/industry/cap tier. Retire the duplicate
computation rather than running two.
**Done when:** one code path answers "how is this sector doing", used by both the Market
tab and the RS lists, with counts that reconcile against the coverage funnel.

---

## NEXT

### 2b. ~~Industry/sector group ranking off the history tier~~ — DONE 2026-12-03
`backend/group_rank.py` + `/api/groups?dimension=sector|industry` + four Market-tab tables
(sector ranking, strongest / fastest-rising / weakest industries). Median
`rs_rating_market` of rated members (min. 3), rank change vs 5 and 20 sessions ago from
prefix-only closes (`CloseHistory.market_ratings`, computed once per session), leaders gated
to price >= $5 and >= $5M average dollar volume. Live: 12 sectors, 140 industries over
9,853 rated of 12,773 stocks. Unavailable (with reason) below 1,000 snapshot symbols: a
68-symbol scan replaced the full-market snapshot during testing and produced a "1/6 sectors"
table. Scan rows carry `rs_rating_market` (sortable, filterable, "RS Mkt" column); the RS
Leaders preset uses it in live mode. The 1-day "Leading industries today" tables remain
alongside — retiring them is a separate decision.
**Publish rule — DONE 2026-12-03:** a scan covering < 50% of the current snapshot's symbols
no longer replaces it while that snapshot is < 4 h old (`ScanEngine._should_publish`); the
outcome is recorded in `provenance.feature_snapshot`.

### 2d. ~~Whole-market breadth with history~~ — DONE 2026-12-03
`backend/market_breadth.py` + `CloseHistory.market_breadth` + `/api/breadth` + Market-tab
panel (6 tiles, % above 50/200-day chart, A/D line). Closing basis, 60 sessions, today's
EQUITY >= $1 universe, unknown never counted as down, discontinuous series excluded,
survivorship disclosed. The scan "Breadth" KPI now shows whole-market breadth; before, it
was computed over the 40-80 candidates the scan had selected for strength. The regime label
uses whole-market % above 50/200-day instead of one day's Nasdaq advancers. Live
2026-12-02: 5,704 measured of 6,003, 207 discontinuous excluded, 42% > 50d, 37% > 200d,
124 / 106 closing 52-week highs/lows. Ranking tie-break: quality, then `rs_rating_market`,
then dollar volume.
**Extended 2026-12-03 (same day):** 120-session window, McClellan oscillator, Zweig
breadth thrust, 10-session high-low index, per-sector breadth table, a dedicated Breadth tab
(6 charts) and a clickable Breadth KPI card with a sparkline. 52-week highs/lows are null,
not 0, on sessions without 252 prior closes.

### 2e. ~~Hot lists in the grid; scan status honesty~~ — DONE 2026-12-03
Hot lists are a second source of the Radar Grid (Scan results | Hot lists): full context
columns, sortable, click or arrow keys chart the symbol. Defects found live and fixed with
tests: warrants/units/rights (Yahoo labels many EQUITY) topped the movers lists and entered
scans (now excluded by symbol convention, `instruments=all` to include); a zero pre-trade
open printed "Gap Down -100%" (zero prices are unknown); young listings tripped the Yahoo
circuit breaker and failed 45 healthy symbols in one scan (the breaker now counts only
429/5xx/network/timeouts); unquoted derivatives and too-young symbols made every
full-market scan PARTIAL (now exclusions with counts). Live: failures 156 -> 4. New lists:
Unusual Volume, Unusual Volume · Up, RS Leaders Near Highs.
**Open:** `dist_52w_high_pct` near -100% for some reverse-split names (Yahoo's 52-week high
is not split-adjusted) -- flag or drop; a symbol whose chart has no bars is still a failure
rather than an exclusion.

### 2f. ~~Intraday trend tooling on the hot lists~~ — DONE 2026-12-03
Session-time features on every snapshot row (quote tier, no extra provider call):
`session_elapsed_pct`, `rvol_pace` (volume vs an average day's volume BY THIS TIME, from a
generic U-shaped intraday profile -- an estimate, unknown in the first 15 minutes),
`range_position`, `gap_held_pct`, and a 0-100 `trend_up_score` / `trend_down_score` (a priori
weights: from open 25, range position 25, volume pace 20, change 10, RS rating 10, daily
trend 10; unknown parts carry no weight; under 60 of 100 weight known -> unknown). New lists:
Intraday Trend Up/Down, Gap & Go, Gap Fade, Gap Down Reclaim, Holding Highs on Volume,
Volume Pace Leaders. New 5m/15m setups: VWAP Trend Day, Intraday Trend Pullback, HOD/LOD Flag
Break. The hot grid's "Intraday setups" button scans exactly its own symbols on 5m/15m.
Defects found and fixed with tests: (1) after a 5m/15m/1h scan, a detail-scanned row's
previous close, today's open/high/low, 20-day and 52-week levels and 50/100/200-day averages
came from the last 5-minute bar (change_pct was a 5-minute return; "New 52W High" fired on a
few days of 5m bars); (2) every scan request with a `universe` object failed at start
(`spec_version` did not round-trip). Live: the Trend Up list's top 50 ($5, $5M) -> 24 confirm
VWAP Trend Day on 5m bars. The score is a ranking aid, not tested as a forecast.
**Open:** the trend-day score saturates at 100 for big movers (ties broken by volume pace);
VWAP Trend Day quality saturates similarly; an event study of the new lists/setups against
matched controls is the only basis on which any threshold may change.

### 2c. Bar-tier split guard for setups
`PRICE_DISCONTINUITY` is only a flag today; 1d setups still evaluate such series. Decide
whether to refetch with a shorter range (chart v8 was adjusted at <=1y for MKDW) or exclude.

### 3. Scheduled snapshot refresh
**Evidence:** a snapshot is only published when a scan happens, so the Hot lists tab is
exactly as old as the last scan and says so. A professional scanner refreshes on its own.
**Shape:** an opt-in interval refresh that runs the quote sweep and republishes, bounded
by the provider rate limits already declared in `PROVIDER_CAPABILITIES`, off by default.
**Risk to respect:** must never silently hammer a provider, and must degrade to "last
good snapshot" rather than an empty one.

### 4. Cap-tier and sector filters in the scan request
**Evidence:** `UniverseSpec` supports sectors, industries and exchanges; `cap_tier` is
now a snapshot field but no request can filter on it.
**Shape:** extend `UniverseSpec` with a cap-tier bound, surfaced in the UI beside the
existing min price / min volume controls.

### 5. Surface company names and cap tier in the grid
**Evidence:** `name` was at 0% coverage until this cycle and is now populated; the radar
grid still shows bare tickers.
**Shape:** name as a column (in the preset vocabulary, so layouts control it), cap tier
as a compact badge.

---

## LATER

### 5b. HTTP connection reuse in the provider layer
**Evidence (measured 2026-09-22, full-market `opportunity_radar` scan, 80 candidates,
~20 s wall):** the time is network, not compute — ~7.5 s quote sweep, ~10 s detail bar
fetch, and `build_snapshot` on the real 12,496 quote rows is 0.28 s in isolation (a
whole-scan cProfile showed ~10 s against it, which is a multi-thread accounting artifact:
always time a suspect in isolation before optimising it). Every request opens a fresh
connection: 48 DNS lookups (~95 ms each), 48 TCP connects and 48 TLS handshakes per scan.
**Shape:** per-worker keep-alive connections in the HTTP session, preserving Yahoo's
cookie/crumb flow and the existing rate limiters.
**Expected:** roughly 2-3 s off a 20 s scan — worth doing, but only with a measured
before/after, since the network layer currently works.

### 6. Non-time bars (range, volume, dollar)
Only worth building once the cached-history tier exists, since every non-time bar type
needs a trade or fine-grained bar stream this app does not currently hold.

### 7. Grid virtualisation
**Evidence not yet present:** the grid renders a `result_limit`-bounded page today, so
there is no measured slowness. Build it when a measurement shows a problem, not before.

### 8. Intraday relative-volume curves (`tod_rvol` market-wide)
Needs per-symbol intraday history for the whole universe — a much larger data commitment
than item 1. Keep the list capability-gated and honest until then.

---

## BLOCKED

### 9. Trade-level features (`dollar_rvol`, `trade_rate`, `quote_rate`)
**Blocker:** no provider configured here supplies per-symbol trade-level data across a
full-market sweep. Alpaca's SIP feed would, but that is a paid plan and a credentials
decision only the owner can make. These lists stay registered-but-unavailable rather
than faked; see the note in `backend/hot_lists.py`.

---

## Health checks that should stay green

| Check | Command |
|---|---|
| Unit and integration tests | `python -m unittest discover -s tests` |
| Configuration contract | `python tools/validate_configs.py` |
| Zero-install contract + checksums | `python tools/verify_contract.py` |
| Everything above, one command | `verify.ps1` |
| Live behaviour against a running instance | `python tools/live_diagnostics.py` |
| Browser end-to-end (opt-in) | `MARKET_RADAR_BROWSER_E2E=1 python -m unittest tests.test_browser_e2e` |
