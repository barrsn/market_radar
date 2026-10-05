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

### 1. Close the remaining 7 hot lists with a cached history tier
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
