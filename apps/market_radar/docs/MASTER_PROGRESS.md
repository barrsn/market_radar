# Market Radar — Master Progress Tracker

Compact, English, session-continuity tracker for the "professional scanner" master
program (Sections 1-55 of the 2026-09-17 master prompt; phase order per Section 50).
This file exists so work survives context compaction across many sessions — it is not
a restatement of `docs/RELEASE_2.7_SPEC_COVERAGE_HE.md` (the narrative Hebrew
spec-coverage deliverable, which stays the place for detailed contradiction/fix tables).
Update this file's "Current phase" / "Next task" after each phase, not every edit.

## Current phase

**Full-market hot lists are live, correct and now visible in the app. Tier A coverage
(quote-sourced session/level/trend features for all ~12.8K symbols) took hot lists from
6 of 23 available to 16 of 23; five real defects found by inspecting live values rather
than statuses are fixed with regression tests (fabricated ETF market caps, a +1.5e17%
ranking from a non-price denominator, sub-penny warrants dominating every leaderboard, a
+37412.59% render from a percent-points/fraction unit mismatch, and hot-list results not
carrying their own labels). `market_cap`/`cap_tier` are now snapshot fields. The Hot
lists tab is browser-verified end to end against the live server.
Next candidates, in QUALITY ORDER: (a) the 3 RS lists are the largest remaining gap —
`rs_market`/`rs_sector`/`rs_industry` need return history the quote tier cannot supply,
so they need either a cached per-symbol return series or an explicit "needs detail tier"
contract; (b) `is_new_20d_high/low` and `atr_pct` are similarly bars-only, so a modest
cached-history tier would unlock the remaining 7 lists at once; (c) hot lists are
computed only when a two-stage scan happens — there is no scheduled refresh, so the
panel is as old as the last scan; (d) nothing surfaces `cap_tier` in the UI yet.**

**Previously (still accurate): Phase 2 — FeatureSnapshot
is now wired into the real scan pipeline as a byproduct of live two-stage scans — no
longer a standalone, fixture-only subsystem. `ScanEngine.run()` builds and publishes a
`Snapshot` from the same `quote_rows`/`bars_by_symbol` a scan already fetched (zero
extra provider calls), gated to `scan_scope in {full_market_two_stage, fallback_direct}`
so a small watchlist-style `direct_detail` scan never clobbers a real full-market
snapshot. A new `/api/hotlists` (+ `/api/hotlists/<id>`) endpoint serves HotListEngine
results off the published snapshot. Live-verified against a real 12,832-symbol Yahoo
scan (not a fixture): this surfaced and fixed a real, previously-hidden coverage bug —
`build_snapshot()` sourced `previous_close` from bars ONLY, so `change_pct` (and every
list derived from it, e.g. Top % Gainers/Losers) was `unavailable` for the ~99% of a
full-market snapshot that has a quote but no detail-scanned bars. Fixed by
reconstructing `previous_close` from the quote's own provider-reported `change_percent`
when bars aren't available (the provider's own computed change, not a fabricated
number) — `top_pct_gainers`/`top_pct_losers`/`most_active_shares`/etc. now report `ok`
with real eligible counts (12,694 on the live run); bar-dependent lists (`new_hod`,
`gap_up`, RS leaders, `tod_rvol`, ATR%, …) correctly stay `unavailable` since only the
~25 detail-scanned symbols actually have bars — this is the intended Tier A (quote-only)
vs Tier B (bar-derived) capability split, not a bug. Next: Phase 0's remaining items
(explicit universe-count/provider-state audit), then Phase 2 acceptance / snapshot-build
bottleneck profiling, feature tiering (A/B/C/D), incremental features, performance
library re-benchmarking, and the rest of the 112-section prompt's phase order (MTF,
market/sector/industry breadth, price-behavior/setup audit, Stocks in Play, streaming
robustness, professional UI, chaos/security, final acceptance report) — none started yet.**

## Completed work (this program, dated)

- 2026-12-03 (roadmap 2f, intraday trend tooling): session-time features and a transparent
  trend-day score on every snapshot row, 7 new hot lists, 3 intraday trend-following setups
  (42 setups), "Intraday setups" scan of the hot grid's own symbols, score breakdown in the
  Evidence tab. Fixed: sub-daily scans read day-level fields off the last 5m bar; `universe`
  scan requests always failed (spec_version round-trip). Tests 453 OK on both interpreters
  (new: tests/test_intraday_trend.py). Live: browser hot-grid check 13/13, no console errors.
- 2026-12-03 (roadmap 2e, hot lists in the grid + scan honesty + breadth dashboard): grid
  source toggle with a hot-list grid that charts on click/arrow; Breadth tab (McClellan,
  Zweig thrust, high-low index, % above 20/50/200, net highs, +/-4% bars, per-sector table);
  scan fixes (circuit breaker scope, derivative listings, young listings as exclusions, zero
  open price). Tests 435 OK on both interpreters (new: test_scan_status_honesty,
  test_hot_list_quality, indicator tests). Live: full-market scan failures 156 -> 4; browser
  e2e 28/28 and a focused hot-grid/breadth check 9/9, no console errors.
- 2026-12-03 (roadmap 2d, whole-market breadth + publish rule): `market_breadth.py`,
  `/api/breadth`, Market-tab breadth panel, scan Breadth KPI switched from the biased scan
  sample to the whole market (sample fallback labelled "Scan sample"), regime participation
  from whole-market % above 50/200-day, narrow-scan publish rule, RS-market tie-break.
  Tests 419 OK on both interpreters (`tests/test_market_breadth.py` new). Live: history 639
  requests / 0 failed / 100 s; breadth 5,704 measured; browser e2e 28/28 and a focused
  breadth-UI check PASS (dark, light, 1180 px), no console errors. Setups: no change to
  thresholds — the event study (72/72 FAIL, Holm p ~ 1) gives no basis for tuning.
- 2026-12-03 (roadmap 2b, group RS ranking): `group_rank.py`, `/api/groups`, Market-tab
  tables, `rs_rating_market` on scan rows + "RS Mkt" column + market-scoped RS Leaders preset.
  Live browser checks (CDP, Chrome headless): live e2e 28/28, focused group-UI check PASS,
  demo e2e OK, no console errors. Defects found while looking at screenshots, all fixed with
  tests: a narrow 68-symbol scan made a "1/6 sectors" ranking (now `universe_too_narrow`),
  group tables stayed stale after a scan (now reload after scan + 20 s retry while history
  loads), illiquid preferreds/warrants as group leaders (now liquidity-gated), GET
  `/api/groups` with a bad dimension returned 500 (now 400), long industry names pushed
  columns out of the pane. 410 tests OK on both interpreters.
- 2026-12-03 (close-history tier + reference-repo review): baseline 383 tests OK. New
  `backend/close_history.py` (Yahoo spark, 20/request, measured) gives whole-market daily
  closes; RS fields now cover 93% of a live 12,773-row snapshot (were 0%); new
  `rs_rating_market` + `rs_rating_leaders`; 23/27 hot lists available (was 19/26).
  **Data defect found by reading values:** the top RS leaders were +1,000% "moves" that are
  Yahoo-unadjusted reverse splits (MKDW 1:20, TOPS 1:10, COSM 1:20; spark unadjusted at all
  ranges, chart v8 at range=2y only). Guard: series with a one-session x3 jump in the RS
  window are excluded (263 = 2.1%), daily bars get `PRICE_DISCONTINUITY`. 400 tests OK on
  both interpreters; reuse matrix in `docs/OPEN_SOURCE_REVIEW.md`.
- 2026-09-22 (full review cycle: three parallel code reviews + live measurement):
  **Operational fix first.** The user's instance on 8765 was down: the previous session
  had restarted it as an agent background task, which dies with the session. Relaunched
  through the app's own `run.ps1`, created via WMI (`Win32_Process.Create`) so it runs
  outside any agent session's process tree; the lesson is now in the market-radar skill.
  **A bug in last cycle's own multi-timeframe feature**: the grid, chart, levels and
  stream read `state.result.timeframe`, which for a multi-leg scan is the display label
  "1h+1d" — so the chart failed to load for every row of a multi-timeframe scan. All seven
  sites now go through `rowTimeframe(row)`; rows key on symbol+timeframe (one symbol can
  appear once per leg); a TF column shows only on multi-leg results. Browser-verified:
  clicking `COST|1h` requests the 1h chart, and the COST 1d/1h legs highlight separately.
  **12-month leadership for the whole market.** Measured first: Yahoo's quote sweep
  carries `fiftyTwoWeekChangePercent` for 96.3% of symbols, in PERCENT POINTS (SPY 16.63),
  while the similarly named `fiftyTwoWeekHighChangePercent` is a fraction. The existing
  RS is a 20-bar excess return only the ~25 detail-scanned symbols have, so the 12-month
  version gets its own fields (`return_52w_pct`, `rs_52w_rank`, sector/industry ranks,
  min. 5 per group) and three new hot lists — two horizons never share a field. The rank
  uses an O(n log n) mid-rank percentile proven identical to `percentile_rank`, which is
  O(n^2) (~170M comparisons at 13K rows). Live: 96.7% coverage over 12,697 rows; the top
  names (BWET +5,401%, MGRT +2,804%) were checked against their split-adjusted daily
  history and are real moves, not artifacts.
  **Review findings, each re-verified before fixing (3 reviewers, 12 findings):**
  - `market_calendar.data_lag` (CONFIRMED, serious): intraday lag used wall-clock time, so
    overnight/weekend hours counted as bars — a 5m feed 2 bars behind at 09:41 ET came
    out 212 behind, went STALE, and the scanner's stale gate dropped it, every session
    until the provider delivered the opening bars. Now counts only bar ends inside
    sessions (holidays and early closes included). 7 regression tests.
  - `tvremix._quote_snapshot`: fabricated `change_percent = 0.0` for a one-bar series and,
    worse, when no daily file existed it derived the DAILY fields from the first intraday
    file alphabetically — a 15-minute "change" and a 15-minute average volume (~1/26 of a
    day) that the prefilter then rejected as low volume. Daily fields now come only from
    daily data.
  - `market_context`: a sector whose members all lack market cap ranked as flat (0.0) —
    a -8% sector sorted between +1% and -1%; now falls back to its median, with a
    deterministic tie-break.
  - `server.Handler` had no socket timeout: a POST withholding its body pinned a thread
    forever, and an SSE client that stops reading without closing (a frozen browser tab)
    blocked the tick write forever and never released its slot — four such tabs killed
    live streaming for everyone. Now a 60 s per-operation timeout (never an idle-stream
    limit), with the stalled POST dropped quietly rather than as a traceback.
  - `patterns.cup_with_handle`: for 200-249 bars (accepted by its own guard) the left-lip
    offset went negative and the scan walked the wrong bars; `right == 0` was treated as
    "no rim"; and with no rim the handle-volume rule passed on a fabricated 0.0.
  - `setups.technical_rating`: a zero prior close (schema-legal) raised ZeroDivisionError.
  - `watch.add_symbols`: the 500-symbol cap was checked outside the lock (10 threads took
    a 497 list to 507), and re-adding a symbol already on a full list was rejected.
  - `security.safe_static_path`: an embedded NUL returned 500 instead of 404.
  - `storage`: scan history had no retention; measured 119 runs = 10.1 MB (~85 KB each),
    and auto-rescan can run ~288 a day. Now capped (`scanner.max_stored_scans`, default
    2000, validated) — the user's existing history is untouched; saved scans never pruned.
  - **Declined after checking:** `volume_dry_up`'s 29 prior bars matches the codebase's own
    NR-n convention (`nr7` compares a 7-bar window including today), so it is not a bug;
    the EMA seeding concern was not shown to flip any match, so EMA math is unchanged.
  **Performance, measured not assumed:** a full-market 80-candidate scan is ~20 s, almost
  all network (7.5 s sweep, 10 s bar fetch). A whole-scan cProfile blamed `build_snapshot`
  for ~10 s; timed in isolation on the real 12,496 rows it is 0.28 s — a threading artifact.
  The real waste is 48 fresh DNS+TCP+TLS setups per scan; logged in ROADMAP 5b with
  evidence rather than changed without a before/after.
  Opt-in browser E2E passes; live freshness matrix at 09:30:02 ET (the open) is 32/32
  CURRENT/CURRENT_WITH_PARTIAL — which shows no regression at the open; the lag bug itself
  is proven by the deterministic tests, since a lagging provider cannot be forced live.
  383/383 tests on both interpreters; configs + contract + manifest (140 files) +
  `verify.ps1` green.

- 2026-09-18 (stale-backend failure mode fixed at the root, v2.8.0): A live scan failed
  with `unknown request fields: ['setup_ids', 'timeframes']`. Cause: the frontend is
  served from disk on every request, but the backend only loads Python at START time, so
  a page carrying the new multi-setup/multi-timeframe controls met a process started
  before that code existed. **The app's own guard could not catch it**: it compares
  `config.version` with `FRONTEND_VERSION`, and a stale process reports the same version
  number, so the "restart Market Radar" banner never fired.
  Two fixes, because the version bump alone would only have covered this one instance:
  (1) `VERSION` 2.7.0 → **2.8.0** (with `FRONTEND_VERSION` in step), so the existing
  mismatch banner does its job for anyone still running the older process;
  (2) `/api/config` now publishes `request_capabilities` — the actual field list the
  RUNNING backend accepts, taken from the single `ScanRequest.ACCEPTED_FIELDS` set — and
  the UI sends an optional field only when the running backend says it accepts it,
  hiding the multi-setup chooser with "Restart Market Radar to scan several setups at
  once" instead of failing the scan. Version numbers cannot express this; a capability
  list can.
  Verified on the user's own restarted instance against live data: version 2.8.0,
  `setup_ids`/`timeframes` advertised, and a real 3-setup x 2-timeframe scan returned 38
  merged rows (23 daily, 15 hourly) with all three setups matching.
  344/344 tests pass on both interpreters; configs + contract + manifest (136 files) +
  `verify.ps1` green.

- 2026-09-18 (multi-setup / multi-timeframe scanning + a data-fabrication audit):
  **Scan any chosen setups, across any chosen timeframes.** A scan was previously one
  setup and one timeframe, with multi-setup available only through the single fixed
  `opportunity_radar` pack. `backend/setups.py::build_custom_pack()` now assembles any
  subset of the catalog into an ordinary pack `SetupDefinition`, so the existing,
  already-tested pack machinery (`_eligible_pack_members`, `_evaluate_setup`) selects the
  members each timeframe supports and returns the strongest match per symbol -- no second
  evaluation mechanism. `supported_timeframes` is the union of the members, warm-up and
  decision window take the maximum, and the pack version fingerprints its exact
  membership (order-independent) so two differently-composed custom packs are never
  confused in provenance. Nested packs, unknown ids and empty selections are rejected.
  `ScanRequest` gained `setup_ids` and `timeframes`; both follow the precedent set by
  `universe` -- when given they are authoritative, and a conflicting non-default
  `setup_id` is a hard error rather than a silent precedence rule.
  `ScanEngine.run_timeframes()` runs one real scan per timeframe and merges the rankings.
  Each leg is a complete, individually validated and individually stored scan result, so
  counts, dispositions and the coverage funnel keep meaning exactly what they mean for
  one timeframe; the merged document only adds a cross-timeframe ranking (each row
  carrying its `timeframe`) and keeps the legs under `timeframe_results`. A leg whose
  setups cannot run at that timeframe is reported as `timeframe_not_supported` without
  losing the other legs. The repeated catalog sweep is served from the provider cache, so
  the extra cost is the per-timeframe bar fetch, which is genuinely different data.
  UI: a setup chooser (packs excluded, since a pack cannot nest) and timeframe buttons
  that now toggle, never dropping below one. Browser-verified against a live instance:
  3 setups x 2 timeframes produced 33 merged rows spanning both legs with all three
  setups matching and no console errors.
  **Data-fabrication audit, measured first.** Probed 600 real symbols to establish what
  is actually missing rather than assuming: `regularMarketPrice`, `ChangePercent` and
  `Volume` were present 100% of the time, `averageDailyVolume3Month` missing 9.2%,
  `marketCap` 37.5%, `longName` 1.0%. Fixed every remaining `or 0.0` fabrication in the
  quote producers: Alpaca snapshots published a hardcoded `avg_volume: 0.0` (an active
  bug for that provider -- the endpoint carries no trailing average at all); the live
  quote path fabricated volume and avg_volume, which feeds the grid's RVOL; the batch
  path fabricated change_percent (a fabricated 0.0% ranks as a real flat quote in every
  gainers/losers list), volume, and dollar volume; the local snapshot provider turned a
  row with no price into a $0.00 security. All now report `None`, and a row with no
  usable price is skipped rather than published.
  Consumers updated to match: the prefilter gained `missing_dollar_volume`, mirroring the
  existing `missing_avg_volume` rule in both the stdlib and Polars paths so parity holds
  -- unknown is NO_DATA, never "failed a floor it was never measured against" -- and the
  market summary now reports `change_known_count` so unknown changes can no longer pad
  the "unchanged" bucket.
  **A flaky test, found and fixed rather than retried.** `verify.ps1` failed roughly one
  run in four while the direct suite passed. It was one of this cycle's own new tests:
  it called `manager.start()`, which spawns a background scan thread, then immediately
  deleted the temp directory the thread was still writing SQLite into. Rewritten to run
  synchronously and assert the routing outcome; `verify.ps1` then passed 6 of 6.
  342/342 tests pass on both interpreters; configs + contract + manifest (136 files) +
  `verify.ps1` green.

- 2026-09-18 (configuration contract, permanent diagnostics, plan, skill): A full audit of
  the configs, tools, docs and skills surrounding the scanner, then fixes for what it found.
  **Configuration contract** (`backend/config_contract.py`, `tools/validate_configs.py`):
  `schemas/` covered the wire formats but nothing validated the files the app boots from,
  so a typo surfaced as a KeyError mid-scan and an out-of-range value (`max_workers: 0`,
  a `stale_bars_tolerance` for a timeframe the calendar does not know) surfaced as
  silently wrong behaviour. Now every key has a declared type and operational bounds,
  every problem is reported at once rather than one per fix cycle, `research_only` and
  `order_execution` are pinned so config can never turn this into an order-capable build,
  cross-file references are checked (`default_setup`/`default_universe` must exist), and
  `AppContext` refuses to start on an invalid config. Wired into `verify.ps1`. 15 tests.
  **Dead config made real**: `configs/column_presets.json` was referenced by nothing and
  its column names had drifted out of any relationship with the grid. Rewritten as five
  named radar layouts (Full/Momentum/Liquidity/Evidence/Compact) over the real column
  vocabulary, served in `/api/config`, with a layout selector in the column chooser. A
  test asserts the config's column list and `COLUMNS` in `frontend/app.js` match exactly
  in both directions, so the drift that killed it cannot recur silently.
  **Diagnostics promoted from throwaway scripts to a tool** (`tools/live_diagnostics.py`):
  the freshness matrix, provider-capability probe and hot-list audit written during the
  data-correctness cycles lived in a temp folder and were lost each time. Now one command
  checks freshness across a mixed symbol set and every supported timeframe, per-field
  snapshot coverage, and hot-list availability, exits non-zero on a problem, and can write
  a JSON report. Supported by a new `Snapshot.field_coverage()` and a read-only
  `/api/feature-snapshot` endpoint (metadata and coverage, never rows).
  **A defect the new tool found within minutes of existing**: `name` had **0% coverage
  across all 12,691 rows** — Yahoo returns `longName`/`shortName` in every quote response
  and the code discarded them, so the scanner knew no company names at all. Fixed; live
  re-verified at **99.9% coverage (12,675 of 12,691)**.
  **A trap that made the first reading lie**: the fix appeared not to work because the
  snapshot had been built from disk-cached quote rows predating it (`provider.cache_ttl_seconds`).
  A provider-payload change is invisible until that cache expires. The tool now says so in
  its own failure message, so the next person does not chase a phantom provider change.
  **Universes** expanded from 4 to 7 with sector ETFs, index/style ETFs and a mega-cap
  list, matching capabilities the backend already had.
  **Plan and skill**: `docs/ROADMAP.md` is a real forward plan (NOW/NEXT/LATER/BLOCKED,
  each item stating the evidence it is needed and what "done" means), replacing a stale
  July improvement plan as the place to look for what is next; `.claude/skills/market-radar/`
  encodes the working rules that actually catch bugs here, the verification ladder, and
  where things live.
  314/314 tests pass on both interpreters; configs + contract + manifest (134 files) +
  `verify.ps1` green.

- 2026-09-18 (Hot Lists UI + market-cap tier, browser-verified): The hot-list engine had
  no surface in the app — all of it was reachable only via `curl`. Added a **Hot lists
  tab** to the analysis panel (`frontend/index.html` / `app.js` / `styles.css`): lists
  grouped by category, each showing rank/symbol/last/ranking value with the eligible
  count, a snapshot provenance line, and per-request `min price` / `rows` controls.
  Clicking a symbol filters the radar grid, reusing the existing `data-symbol-filter`
  interaction. Capability-gated lists stay VISIBLE with the exact missing field named
  ("Highest TOD RVOL · needs tod_rvol") rather than being hidden — NO DATA must not look
  like an empty result. The panel invalidates itself when a new scan publishes a snapshot.
  Backend support: `HotListResult` now carries `display_name`/`category`/`ranking_field`
  so a client can label and format a list without keeping its own copy of the registry
  (which would silently drift), and `run_all_hot_lists()` honours a `limit`.
  Also added `market_cap` + `cap_tier` as FeatureSnapshot fields (conventional US bands,
  defined once in `CAP_TIERS`), now that the sweep reports market cap honestly — a symbol
  whose cap the provider omits gets `cap_tier=None`, never "nano".
  **Verified in a real headless-Chrome session against the live server**, not only by
  contract tests: 16 blocks render across Price/Activity/Volatility/Levels/Gaps, 7
  unavailable lists show their reasons, symbol click-through populates the radar search,
  no console errors, no horizontal overflow.
  **Bug the browser run caught that every passing test missed**: the first render showed
  `+37412.59%` for AEMD. FeatureSnapshot reports `*_pct` in percent POINTS while the
  app's `pct()`/`fmtPercent()` helpers multiply by 100 for scan rows, which carry
  fractions. Fixed with a dedicated `pctPoints()` formatter for snapshot fields plus a
  contract test asserting the hot-list formatters never reuse the scan-row helper; the
  panel now shows `+374.13%`, matching the provider's own number exactly. Raw field names
  in column headers were also replaced with readable labels.
  **Demo-mode dead end, found by noticing a locally-running instance was in demo mode**:
  publication was gated purely on a catalog sweep, but demo mode only ever runs
  `direct_detail` scans, so the Hot Lists tab would sit on "no snapshot published yet"
  forever with no user action able to change it. The gate is now "a catalog sweep, OR
  nothing has been published yet", which still prevents a narrow scan from replacing a
  real full-market snapshot but never leaves the panel permanently empty. Verified on a
  separate demo server (port 8799, so the user's own running instance was left alone):
  after one demo scan, 19 of 23 lists are available — more than the live run, because
  every demo symbol carries bars and therefore the bar-tier features (ATR%, 20-day
  extremes, RS) that a quote-only full-market sweep cannot supply.
  292/292 tests pass on both interpreters; contract + manifest (128 files) + `verify.ps1`
  green.

  Operational note: a locally running `python -m backend` serves Python code as loaded at
  START time, but static frontend files from disk per request — so after a backend change
  the instance must be restarted, while frontend edits appear on reload. Check for an
  instance the USER started (`Get-CimInstance Win32_Process`, compare instance tokens and
  flags) before stopping anything on port 8765.

- 2026-09-18 (Tier A full-market features + two data-correctness fixes, all live-measured):
  Follow-on to the FeatureSnapshot wiring below. Probed the LIVE Yahoo v7 quote endpoint
  directly (`AAPL/SPY/XLK/PLUG`) to establish what it actually returns rather than
  assuming, and found the sweep already carries `regularMarketOpen`, `regularMarketDayHigh`,
  `regularMarketDayLow`, `regularMarketPreviousClose`, `fiftyTwoWeekHigh/Low` and
  `fiftyDay/twoHundredDayAverage` for every symbol — all of which the pipeline fetched
  and then discarded.
  **Fix 1 — a third data-fabrication defect of the class already fixed twice**: the probe
  showed Yahoo genuinely omits `marketCap` for ETFs (SPY, XLK), while
  `backend/market_data.py` wrote `float(raw.get("marketCap") or 0.0)` and
  `backend/live_data.py` wrote `_number(...) or 0.0` — publishing every ETF as a real
  zero-capitalisation company. Both now emit `None`. Consumers in `market_context.py`
  already guard with `or 0`, so behaviour is unchanged there and the data layer is
  simply honest. Regression test added.
  **Fix 2 — Tier A features for the whole market**: `_compute_row_features()` now falls
  back to those provider-reported quote fields for `previous_close`, `session_open`,
  `session_high`, `session_low`, `high_52w`, `low_52w`, `sma50`, `sma200` when a symbol
  has no bars. Locally-computed values from bars ALWAYS win; the quote only fills a gap.
  Every row carries a new `feature_tier` field (`"bars"` or `"quote"`) so a provider's
  trailing average is never silently indistinguishable from one computed here, and the
  registry's `source` metadata now reads `bars_or_quote` for the affected fields.
  Fields with no honest quote equivalent (20-day extremes, ATR, RSI/ADX, RS, intraday
  RVOL) stay `None` — never invented. **Measured effect on a live 12,832-symbol scan:
  available hot lists went from 6 of 23 to 16 of 23**, with `from_open_pct_*`,
  `gap_up`/`gap_down`, `new_hod`/`new_lod`, `new_52w_high`/`low`, `near_52w_high` and
  `largest_session_range_pct` all going from "unavailable" to real full-market rankings
  at zero extra network cost. The 7 still unavailable (`tod_rvol`, `atr_pct`,
  `is_new_20d_high/low`, the three RS lists) genuinely require bar history only the
  detail-scanned tier has.
  **Fix 3 — found by inspecting values, not statuses**: the first live run of the newly
  available lists ranked `BSMA` #1 in both `gap_up` and `top_pct_gainers` with
  `gap_pct = +1.5e17` (150 quadrillion percent). Yahoo reported `previousClose` of
  ~1.667e-14 for it — not a price. `_pct_diff()` guarded only `b == 0`, and the result
  is a *finite* float, so the existing is-finite test passed it through. Added a
  documented `MIN_PRICE_DENOMINATOR = 1e-4` floor (the finest US quote increment):
  a percentage computed against a non-price denominator is unknown (`None`), never a
  huge number. Cheap-but-real stocks are unaffected (a $0.01 → $0.02 move still reports
  +100%).
  **Fix 4 — leaderboard quality**: even with valid arithmetic, sub-penny warrants (a
  $0.0035 warrant printing a +13,772% gap) outranked every genuine mover. Added an
  explicit tradability floor to the hot-list endpoints — `min_price` (defaults to 1.0,
  matching `ScanRequest.min_price` so lists and scans agree on what counts as tradable)
  and `min_dollar_volume` — overridable per request (`min_price=0` disables) and always
  echoed back as `tradability_filter` in the response, so it is never a hidden filter.
  Rows with an unknown price/dollar volume are excluded rather than assumed tradable.
  **End-to-end ground-truth verification**: after both fixes, the live `top_pct_gainers`
  head is AEMD +374.13% at $6.78 with `gap_pct` +497.20%; querying Yahoo directly for
  AEMD returns `previousClose=1.43, open=8.54, last=6.78` → change +374.13%, gap
  +497.20% — an exact digit-for-digit match, so the whole path (provider → snapshot →
  hot list → API) is verified against the provider's own numbers, not merely plausible.
  288/288 tests pass on both interpreters; contract + manifest (128 files) + `verify.ps1`
  green.

- 2026-09-18 (Phase 2: FeatureSnapshot wired into the real scan pipeline, live-verified):
  Continuing the 112-section master prompt's Phase 0 (live diagnostic) then Phase 2
  (wire FeatureSnapshot into the real pipeline) in mandated order.
  **Phase 0**: ran a diagnostic script against the live `/api/chart` endpoint for 8
  symbols (AAPL, MSFT, NVDA, SPY, QQQ, IWM, XLK, PLUG — large caps, index ETFs, a
  sector ETF, a lower-liquidity name) across all 4 actually-supported timeframes
  (`backend/api.py::CHART_TIMEFRAMES = {"5m","15m","1h","1d"}`) = 32 combinations, all
  clean and internally consistent: intraday uniformly `SESSION_CLOSED`/`bars_behind=0`;
  daily uniformly `PROVIDER_DELAYED`/`bars_behind=1`/`is_partial_bar=True` with
  `provisional_close_bars` populated. Confirms the previous cycle's freshness/provisional-
  close fix generalizes system-wide, not an AAPL-specific coincidence, and additionally
  revealed Yahoo had not yet finalized ANY symbol's daily close at test time — an
  honestly-detected, system-wide provider delay, not a per-symbol anomaly.
  **Phase 2**: `backend/scanner.py::ScanEngine` now takes an optional
  `feature_snapshot_store: FeatureSnapshotStore` (wired from `AppContext.feature_snapshots`
  in `backend/server.py`). At the end of `run()`, right before `validate_scan_result`,
  a real two-stage scan's already-fetched `quote_rows`/`bars_by_symbol` are passed to
  `build_snapshot()` and published — publish is wrapped in try/except (logged, never
  fails the scan itself) and gated to `scan_scope in {"full_market_two_stage",
  "fallback_direct"}` so a small `direct_detail` scan can't overwrite a real full-market
  snapshot with a tiny one. New `/api/hotlists` (all lists) and `/api/hotlists/<id>`
  (single list, `?limit=`) endpoints in `backend/api.py`, serving
  `backend/hot_lists.py`'s existing registry off `app.feature_snapshots.current()`;
  honestly reports `{"status": "no_snapshot_published_yet", ...}` before any qualifying
  scan has run.
  **Bug found via live verification (not caught by any existing fixture-based test)**:
  a real 12,832-symbol live Yahoo two-stage scan showed `top_pct_gainers` and every
  other change_pct-derived hot list reporting `unavailable` — traced to
  `_compute_row_features()` sourcing `previous_close` exclusively from `bars[-2]`,
  which only the ~25 detail-scanned candidates have; the other ~12,800 quote-only rows
  therefore had `previous_close=None` forever, even though Yahoo's own quote payload
  already reports `change_percent` for every one of them (used elsewhere in
  `market_summary`). Fixed in `backend/feature_snapshot.py::_compute_row_features()`:
  when no bar-derived `previous_close` exists, reconstruct it from the quote's own
  `price`/`change_percent` (`previous_close = price / (1 + change_percent)`, guarded
  against a -100% change to avoid a division by zero) — this is the provider's own
  already-computed change, not a fabricated number. Re-verified live after the fix:
  `top_pct_gainers`/`top_pct_losers`/`most_active_shares`/`most_active_dollar_volume`
  now report `status="ok"` with `eligible_count=12694`; bar-dependent lists
  (`from_open_pct_*`, `tod_rvol`, `atr_pct`, `new_hod`/`new_lod`, 52w/20d high-low, RS
  leaders, `gap_up`/`gap_down`) correctly stay `unavailable` since they genuinely need
  bars only the detail-scanned tier has — this is the intended Tier A/B capability
  split, not a regression.
  5 new tests in `tests/test_full_market_pipeline.py::FeatureSnapshotWiringTests`
  (publish-on-two-stage-scan, version increments on republish, a small direct scan
  never clobbers a full-market snapshot, and an `/api/hotlists` API-level test), 1 new
  test in `tests/test_api.py` (no-snapshot-yet state over real HTTP), 3 new tests in
  `tests/test_feature_snapshot.py::CanonicalPriceFormulaTests` (reconstruction from
  quote change_percent, no-change_percent still yields None, -100% never divides by
  zero). 282/282 tests pass (both `python` and `C:\conda_envs\algotds\python.exe`).
  Contract + manifest (128 files) + `verify.ps1` green. Verified end-to-end against the
  live running server (restarted twice — once for the wiring, once for the
  previous_close fix): a real full-market scan now leaves a queryable, correct
  FeatureSnapshot behind, and `/api/hotlists` serves real gainers/losers/most-active
  off it.
  **Bottleneck re-measurement, corrects the earlier ~25.6s/13K figure's applicability**:
  cycle 3's `build_snapshot()` benchmark (~25.6s at 13,000 symbols) assumed every
  symbol has bars — a shape that never occurs in the real wired pipeline, since only
  `max_candidates` (typically 25-100) symbols ever get detail-scanned bars; the other
  ~13,000 stay quote-only. Re-measured at the REAL shape (12,832 quote rows, 25 with
  300-bar histories, same code path the live server now uses): `build_snapshot()`
  takes **~0.19s**, not ~25.6s — negligible next to the live scan's own ~10.75s total
  (quote sweep + detail fetch dominate, not snapshot build). The ~25.6s figure remains
  accurate only for the hypothetical all-symbols-have-bars case, which this
  architecture never actually produces; do not cite it as the wired pipeline's cost.

## Known gap: prompt truncation beyond ~Section 30

The current 112-section master prompt was cut off by the platform at 50,000
characters; only sections through roughly "PERFORMANCE LIBRARY DECISION" (~Section
30) were received in full. Everything from Phase 3 (MTF, Section 37+) onward —
market/sector/industry breadth expansion, price-behavior/setup audit, Stocks in Play,
LiveBook/streaming robustness, non-time bars, professional UI/grid virtualization,
security/chaos testing, feature tiering (A/B/C/D) exact semantics, incremental
features, and the final acceptance report format — has NOT been implemented this
cycle, because its exact requirements are not known (only inferable from prior
cycles' similarly-numbered sections, which this program's own discipline — "never
claim a provider capability that was inferred" — argues against building from
guesswork). Do not silently invent behavior for these sections; get the remaining
prompt text (or explicit confirmation of scope) before implementing them.

- 2026-09-18 (P0 cycle, live-server investigation): **Found and fixed the actual
  data-loss bug behind the freshness symptom**, by testing against the real running
  server (`python -m backend` on port 8765) instead of relying on synthetic tests
  alone. Sequence: (1) queried the live app's `/api/chart?symbol=AAPL&timeframe=1d`
  and found the last daily bar was Sept 16 while `/api/chart?timeframe=5m` correctly
  reached Sept 17's close; (2) queried Yahoo's own v8 chart endpoint directly,
  repeatedly, and confirmed it DOES have Sept 17's daily bar — ruling out a
  provider-side gap; (3) restarted the server (it had been running 11 hours, since
  before the freshness_state fix) and re-checked — the gap persisted, ruling out
  "stale process" as the sole explanation; (4) inspected Yahoo's raw JSON response at
  the exact index for Sept 17 and found `open`/`high`/`low`/`volume` present but
  `close: null` — a real, observed, reproducible Yahoo behavior (the daily close for
  the most recent session can stay null for hours after the close). `parse_live_chart()`
  required all four OHLC fields non-null and silently dropped the whole bar otherwise
  — deleting the entire most recent trading day from the 1D chart. Fixed: a bar with
  a null close but a valid open/high/low now keeps `meta.regularMarketPrice` as a
  stand-in close, is marked `is_partial_bar=True` (so it is displayed but never
  evaluated by a setup, same existing safety guarantee), and its timestamp is listed
  in a new `provisional_close_bars` response field so the substitution is fully
  traceable, never silent. 2 new regression tests reproducing the exact observed
  payload shape. Verified end-to-end against the live server after restart: the daily
  chart now shows Sept 17 (partial, provisional), and `freshness_state` honestly
  reports `PROVIDER_DELAYED` for it (Yahoo still hasn't finalized the close) while the
  5m chart, fully caught up through the real session close, reports `SESSION_CLOSED`
  — the two timeframes now report genuinely different, individually correct answers
  instead of one silently hiding data.
  Operational note for future sessions: a locally running `python -m backend` server
  does not pick up code changes until restarted — always restart and re-verify
  against the live instance when a fix touches a path the running server actually
  serves, not just the test suite.
  273/273 tests pass, both interpreters. Contract + manifest (128 files) + verify.ps1
  green.

- 2026-09-18 (P0 data-correctness cycle): **Diagnosed and fixed the daily-vs-5m
  freshness symptom.** Investigated `backend/market_calendar.py` first (the module
  that owns session/calendar math) and found it was ALREADY correct and well-tested
  (12 pre-existing tests covering holidays, DST, early closes, `data_lag`,
  `expected_latest_bar_end`) — `backend/scanner.py` already uses this correctly for
  staleness-based symbol exclusion in scans. The bug was NOT in the calendar, NOT in
  caching, and NOT a genuine data-lag problem in the common case. It was in
  `backend/live_data.py::LiveService.chart()`: the `freshness` field returned to the
  chart API was a hardcoded, purely descriptive per-provider/feed/mode STRING
  (`"live_delayed_up_to_15m"` for every Yahoo chart regardless of timeframe or actual
  bar age; `f"alpaca_{feed}_streaming"` for Alpaca) — never a value computed from how
  far the actual returned bars trail what the calendar expects. A 1D chart correctly
  showing yesterday's close during today's regular session (which IS correct —
  today's daily bar is still forming) was therefore visually indistinguishable from a
  1D chart that was genuinely stale, because nothing ever computed the difference.
  **Fix**: `backend/market_calendar.py::freshness_state()` (new, reuses the existing,
  already-correct `data_lag()`/`market_session()` — no duplicated calendar logic) —
  computes one of 9 explicit states (CURRENT, CURRENT_WITH_PARTIAL, PARTLY_STALE,
  STALE, NO_DATA, PROVIDER_DELAYED, SESSION_CLOSED, UNSUPPORTED, ERROR) plus a
  human-readable reason and the underlying `bars_behind`/`expected_bar_end`/
  `latest_bar_end`. A documented `DAILY_FINALIZATION_GRACE_SECONDS` (20 minutes, a
  chosen constant, not a claimed provider SLA) distinguishes "daily bar not finalized
  yet, normal" (PARTLY_STALE) from "daily bar has been missing well past the close, a
  real problem" (PROVIDER_DELAYED) for the specific one-bar-behind-on-1d case. Wired
  into `LiveService.chart()`'s response as a new `freshness_state` object (the old
  `freshness` string is kept, unchanged, for backward compatibility — it still
  usefully describes which provider/feed/mode served the data, just not whether the
  data is current). Frontend (`frontend/app.js`/`index.html`): added a `chartFreshness`
  status pill next to the existing chart-updated text, color-coded (green for
  CURRENT/CURRENT_WITH_PARTIAL/SESSION_CLOSED, amber for PARTLY_STALE, red for
  STALE/PROVIDER_DELAYED/NO_DATA/ERROR) with the full reason in its tooltip — this is
  the actual fix to the REPORTED symptom, since the underlying calendar math was
  already right; the problem was that nothing ever showed the user the computed
  answer. 14 new tests: 11 unit tests on `freshness_state()` itself (every state,
  including the exact "yesterday's close mid-session = CURRENT, not STALE" scenario,
  grace-period boundary, weekend/holiday SESSION_CLOSED, unsupported timeframe, NO_DATA),
  2 end-to-end integration tests proving `LiveService.chart()` actually wires it in
  (mocking `utc_now()` to a controlled mid-session instant so the assertion is
  deterministic), 1 frontend-contract test proving the computed state (not just the
  old label) is what gets rendered. All 271 tests pass on both interpreters.
- 2026-09-17 (Phase-2 cycle): **Provider-fabrication fixes (Phase-2 prerequisite).**
  `NasdaqSnapshot.rows()` (`backend/live_data.py`) and `LocalBarsProvider.fetch_quotes`
  (`backend/market_data.py`) fabricated `quote_type="EQUITY"` and `avg_volume=0.0` for
  rows with no real classification/volume data; Yahoo's `_quote_batch` fabricated
  `avg_volume=0.0` the same way. All three now leave the field genuinely `None`.
  `feature_store.py`'s prefilter (both stdlib and Polars) gained a `missing_avg_volume`
  rejection reason, distinct from `low_average_volume`, applied only when a real floor
  (`min_avg_volume > 0`) was actually requested — a missing value is never silently
  treated as a known zero, and never silently passes a floor it can't be verified
  against either. `liquidity_rank_key` already ranked missing volume last
  deterministically (no change needed there, just a new explicit test).
  `classification_coverage` now correctly reflects reality on the previously-fabricated
  paths instead of a fake 100%. 9 new tests (`tests/test_provider_fabrication_fixes.py`)
  plus assertions added to the existing `test_nasdaq_rows_are_normalized`. Verified: the
  Polars/stdlib prefilter parity test suite (extended with a `None`-avg_volume synthetic
  case) still passes bit-for-bit on both backends.
- 2026-09-17 (Phase-2 cycle): **FeatureSnapshot (`backend/feature_snapshot.py`) — the
  primary architectural object, per this cycle's instructions.** Immutable
  `SnapshotMetadata`/`FeatureRow`/`Snapshot` (frozen dataclasses,
  `MappingProxyType`-wrapped feature dicts so a published row's data can never be
  mutated after the fact); a `FeatureDescriptor` registry (`FEATURE_REGISTRY`, ~65
  fields across identity/price/activity/volatility/trend/momentum/velocity/levels/
  leadership/quality) so field names are not scattered string literals; `build_snapshot()`
  computes every family from data the CALLER already fetched (a `quotes` list + a
  `bars_by_symbol` map) — it never calls a provider itself. Reuses existing indicator
  functions (`backend/indicators.py`: sma/ema/rsi/macd/atr/percent_return/
  percentile_rank) rather than duplicating them; added ONE new indicator,
  `average_directional_index` (Wilder ADX, 14-period), since no Python ADX existed in
  this repo (only a JS copy in the chart). Canonical price formulas
  (change_pct/change_dollar/from_open_pct/gap_pct) never divide by a zero/missing
  denominator and never emit inf/nan (tested explicitly). Coverage is
  numerator/denominator (`CoverageMetric.valid`/`.eligible`/`.ratio`), never a bare
  percentage, and never claims 100% by omitting ineligible rows from the denominator.
  `FeatureSnapshotStore`: `current()`/`publish()`/`version()`, build-off-to-the-side +
  short-lock atomic reference swap — proven under real concurrency (8 reader threads +
  a repeated publisher, 30 published versions, zero observed metadata/row-count
  mismatches). Query layer (`query_filter`/`query_sort`/`query_multi_sort`/
  `query_groupby`/`query_project`) is pure Python over an already-published snapshot;
  a dedicated test monkeypatches `urllib.request.urlopen` and `socket.socket.connect`
  to raise `AssertionError` and proves every query still succeeds. Scan DSL: the
  EXISTING safe grammar (`backend/filters.py::parse_filter`/`evaluate`, no eval/exec/
  SQL) now takes an optional `allowed_fields` parameter (default unchanged, fully
  backward compatible) so it compiles against FeatureSnapshot's field vocabulary
  instead of duplicating the parser. RS: `rs_market` (vs SPY, 20D), `rs_sector`/
  `rs_industry` (vs an in-snapshot synthetic equal-weight group, only computed with
  >=3 real constituents — never a 1-2-member "group"), `rs_percentile` (cross-sectional,
  only with >=5 valid values in the snapshot). 19 new tests
  (`tests/test_feature_snapshot.py`).
  **Accelerated backend**: `backend/accel/feature_snapshot_polars.py::PolarsSnapshot`
  builds ONE Polars DataFrame per Snapshot (not per query) and every method reuses it —
  the corrected design, contrasting with the 2.8 prefilter's per-call-conversion
  antipattern. Kept entirely inside `backend/accel/`; standalone mode never imports it.
  **Benchmark** (`tools/bench_feature_snapshot.py`, real measured numbers, not
  estimated — see Benchmark results below): a genuine crossover point exists and grows
  with scale, AND a separate, non-obvious finding: converting a small (20-row) result
  slice to API dicts is 16-17x SLOWER through Polars than through stdlib at every size
  tested, so a hybrid strategy (Polars for bulk filter/sort/groupby, stdlib for the
  final small-result-set conversion) is what the evidence actually supports — not "pick
  one backend." The dominant cost by far, however, is snapshot BUILD time itself
  (pure-Python indicator computation): ~25.6 seconds for 13,000 symbols. That is the
  real next optimization target, not the query layer.
- 2026-09-17 (Phase-2 cycle): **HotListEngine (Phase 3), initial registry**
  (`backend/hot_lists.py`). `HotListSpec`/`HotListResult`, `run_hot_list()`/
  `run_all_hot_lists()` operate on an already-published Snapshot only (zero-network
  proven the same way as the query layer). 20 lists registered across price/activity/
  volatility/levels/gap/leadership — ONLY for fields FeatureSnapshot actually computes
  with real coverage; velocity lists (fastest_1m/5m/...) and `highest_dollar_rvol` are
  deliberately NOT registered because no provider here supplies per-symbol intraday
  trade-rate/dollar-RVOL data across a full sweep — registering them would mean always
  returning "unavailable," which isn't worth shipping until a provider actually
  supports it. A list whose required fields have near-zero coverage in the current
  snapshot returns `status="unavailable"` with the missing fields named, never an
  empty "no matches" result — proven distinct from a real zero-row result in tests.
  Found and fixed a real bug while testing: the `new_hod`/`new_lod`/`new_20d_high/low`/
  `new_52w_high/low` lists initially ranked by distance-to-level without actually
  filtering for the boolean flag being true, so they'd rank "closest to a new high"
  rows instead of "actually at a new high" rows — fixed by adding an explicit
  `is_new_* == true` Scan DSL filter to each. 12 new tests
  (`tests/test_hot_lists.py`), including UniverseSpec-predicate obedience and a
  zero-network guard across every registered list.
  **Also found and fixed a real contract violation while building the benchmark
  script**: `tools/bench_feature_snapshot.py` initially had a direct `import polars`
  outside the `backend/accel/` carve-out the zero-install contract checker enforces —
  caught immediately by `tests/test_release_contract.py`, not silently missed. Fixed
  by moving that one Polars expression into a new `PolarsSnapshot.filter_gt_then_sort`
  method inside `backend/accel/`, so the benchmark script only ever calls methods, never
  imports Polars itself.
- 2026-09-17 (this cycle): **Step 0 reverification** — targeted tests (stream lifecycle,
  broker stream, WebSocket close, secrets isolation: 31 tests) plus one full-suite run
  (198 tests, pre-cycle baseline) both green; zero tracebacks/ResourceWarnings/thread
  exceptions; real secrets directory confirmed still absent via PowerShell. No 30x
  stress rerun performed (none of those files had changed since the last one; per this
  cycle's own instruction, that's correct, not a shortcut).
- 2026-09-17 (this cycle): **Step 0.1** — narrowed secret-store test isolation.
  `backend/secrets_store.py::secrets_root()` now honors `MARKET_RADAR_SECRETS_ROOT`
  (checked first; falls back to the real `%LOCALAPPDATA%`-based path when unset — this
  app's own runtime code never sets it). `tests/__init__.py` now sets only that variable
  instead of redirecting `LOCALAPPDATA` globally. Added
  `OnlyMarketRadarSecretsAreRedirectedTests` (3 tests) proving `LOCALAPPDATA` itself
  stays the real, untouched profile path and that an unrelated `LOCALAPPDATA` consumer
  (`backend/tvremix_import.py::default_runtime_root`) is unaffected by the secrets
  redirect. All existing secrets tests updated to the new variable. 14/14 secrets tests
  pass; stress-run 20x (these files changed) with zero failures. Full suite: 201/201.
- 2026-09-17 (this cycle): **Phase 1 — canonical UniverseSpec, explicit disposition,
  coverage funnel — DONE.** Architecture reviewed by an Opus-xhigh design pass before
  implementation (see "Architecture decisions" below for its key rulings). Three new
  modules, all additive — nothing existing was rewritten:
  - `backend/universe_spec.py` — `UniverseSpec` (immutable dataclass: universe_id,
    symbols, security_types, exchanges, sectors, industries, min/max_price,
    min_avg_volume, min_dollar_volume, liquidity_limit, exclude_stale,
    require_classified, plus max_spread_bps/sessions/minimum_quality which are declared
    but always rejected as unsupported — see below), `SpecCapability`,
    `ResolvedUniverse`, `resolve_universe()`. `watchlist_id` and seven
    include_etf/adr/preferred/warrant/unit/otc/common_stock booleans from the user's
    suggested field list were deliberately dropped, not implemented: `watchlist_id`
    duplicates the existing `universe_id="watchlist:<name>"` mechanism, and the type
    booleans duplicate the strictly-more-expressive `security_types` set while implying
    ADR/preferred/warrant/unit tagging no provider here can actually supply. `as_of`
    stays on `ScanRequest`, not the spec, because honoring it would imply a
    point-in-time catalog reconstruction NASDAQ Trader's live directory cannot give.
  - `backend/disposition.py` — closed `Disposition` enum (MATCH/NO_MATCH/EXCLUDED/
    NO_DATA/ERROR/ELIGIBLE) + `Reason` codes, layered over the scanner's EXISTING open
    rejection/exclusion/failure strings via `classify()`/`CODE_MAP` (a code not in the
    map falls back to a per-origin default rather than raising — `setups.py`'s
    exclusion vocabulary is intentionally open and must never need an edit here for a
    new setup). `build_dispositions()` derives an exhaustive per-catalog-symbol
    partition once, at the end of `ScanEngine.run()` — never inside the hot per-symbol
    loop.
  - `backend/coverage_funnel.py` — `build_funnel()`, additive over the five legacy
    count fields (`catalog_count`/`prefiltered_count`/`selected_count`/`scanned_count`/
    `matched_count`), each funnel stage that corresponds to one of them carrying
    `bound_to` naming that field. `FUNNEL_BINDINGS` is shared with
    `schemas.py::validate_scan_result` so the binding is enforced by every real scan,
    not just documented.
  - Wired into `backend/scanner.py` (`_prepare_symbols` now takes a `spec` parameter
    and reads `spec.*` instead of `request.*` directly for every universe-selection
    field — behavior-identical for legacy callers, since `UniverseSpec.from_request`
    mirrors those exact fields) and `backend/schemas.py` (`ScanRequest.universe: dict |
    None` — authoritative when given, with an explicit conflict error if a legacy
    scalar is ALSO supplied at a non-default value; schema_version bumped to `"1.3.0"`,
    which requires and cross-validates `universe_spec`/`disposition_counts`/
    `coverage_funnel` including the exhaustive-partition assertion).
  - `require_classified` is applied as a pre-pass filtering `tiered_quotes` before
    `rank_and_filter_quotes` is called — NOT a new parameter to that function — so its
    signature and the bit-for-bit stdlib/Polars parity contract in
    `tests/test_feature_store_parity.py` stayed completely untouched (that test passed
    unchanged, confirming the "additive evolution" premise held).
  - Fixed two real gaps found while wiring this in (not part of the original design,
    found by actually testing it): liquidity-tier-excluded symbols and
    `require_classified`-excluded symbols were previously silently unaccounted for
    (neither selected, nor a rejection reason, nor a failure) — now tracked as
    `EXCLUDED_LIQUIDITY`/`EXCLUDED_UNCLASSIFIED` respectively so the exhaustive
    partition actually holds. Also added a residual safety net in
    `build_dispositions()`: any catalog symbol that still isn't accounted for (e.g. the
    pre-existing `quote_failures_truncated` behavior past 100 individual failures)
    becomes one explicit, visible `NO_DATA` bucket rather than silently under-reporting.
  - 16 new tests (`tests/test_universe_spec_phase1.py`). Every existing test needed
    exactly one fixed assertion (a hardcoded `"1.2.0"` schema-version literal).
    **201 -> 217** (see Test status below).
- 2026-09-17: P0A — fixed the SQLite lifecycle race (`backend/stream.py` ->
  `build_tick` -> `watch.events` -> `sqlite3.OperationalError: unable to open
  database file`) that was printing a caught-and-logged traceback into otherwise-green
  test runs. Root cause: `ThreadingHTTPServer(daemon_threads=True)` never waits for
  in-flight request threads on `server_close()` (socketserver only joins non-daemon
  threads), so a `/api/stream` handler thread could still be polling
  `watch.events()` after a test's `tearDown()` deleted its temp `runtime_root` (and
  the SQLite file in it). Fix: `backend/server.py::StreamLifecycle` (a
  `shutdown_event` + in-flight counter + `wait_for_streams_drained()`), wired into
  `backend/stream.py::serve_stream` so the loop exits within one poll interval of
  shutdown instead of on the next failed socket write, and into
  `tests/test_stream_and_market.py::StreamHttpTests.tearDown` so cleanup actually
  waits for the thread to exit before deleting the runtime directory. `sqlite3.
  OperationalError` is still raised and logged (not swallowed) when the directory
  disappears *without* a graceful shutdown — proven by
  `StreamLifecycleRegressionTests` (2 new tests: graceful shutdown produces zero
  log records, unexpected deletion produces exactly one, contained). Also found and
  fixed two more lifecycle bugs while in this code, both surfaced by literally
  running the suite repeatedly per P0A's own requirement: (1)
  `FakeAlpacaServer.serve()` in `tests/test_broker_stream.py` leaked its listening
  and accepted sockets when `conn.sendall()` raised (client already gone) — wrapped
  in try/finally; (2) `AlpacaStream.stop()` didn't join its background thread, and
  `WebSocket.close()` (`backend/ws_client.py`) had a non-atomic check-then-act on
  `self.sock` that let two threads race tearing down the same socket
  (`AttributeError: 'NoneType' object has no attribute 'close'`, observed directly
  in 1/20 repeated full-suite runs) — fixed with an atomic swap under the existing
  send lock, `stop()` now joins with a bounded timeout, and
  `WebSocketCloseRaceRegressionTests` reproduces the race deterministically (200
  reps x 4 concurrent closers) rather than relying on timing luck. Verified: 30
  consecutive full-suite runs, zero tracebacks, zero ResourceWarnings, zero
  uncaught thread exceptions (bare interpreter); one more full run under algotds.
- 2026-09-17: P0B — found and fixed a real (not hypothetical) test-isolation gap:
  every test that builds an `AppContext` also builds an `AlpacaProvider`, whose
  `credentials()` unconditionally calls `secrets_store.load_secret("alpaca")` — a
  real DPAPI read against `%LOCALAPPDATA%\algotds\market_radar\secrets\alpaca.dpapi`
  — *unless* that test happens to patch `LOCALAPPDATA` itself. Most tests in this
  suite don't, so the entire test run was reading the developer's real Alpaca
  credential file (if one exists) on every invocation; `tests/test_secrets_store.py`
  additionally wrote and deleted a real secret named "alpaca" in its CLI test. Fixed
  by redirecting `LOCALAPPDATA` for the whole test process in
  `tests/__init__.py` (runs once, before `unittest discover` imports any test
  module), so every test — not just the ones that mention secrets — is isolated by
  default. Added `ProductionStoreIsolationTests` (2 new tests) that snapshot the
  real (pre-redirect) secrets directory, exercise the store hard through dummy
  values including a real `AppContext` construction, and assert the real directory
  is byte-for-byte unchanged. Verified manually with PowerShell before and after a
  full suite run: the real secrets directory does not exist on this machine and
  still doesn't after running the tests. No confirmed real secret existed here to
  put at risk, but the isolation gap was real and would have mattered the moment a
  developer set up live Alpaca credentials.
- 2026-09-17: Phase 1 (partial) — `backend/data_contracts.py::SymbolMaster` extended
  (additively; nothing referenced the old shape yet) with the full field set the
  master prompt requires (`name`, `primary_exchange`, `security_type`, `active`,
  `tradable`, `sector_id`/`industry_id`, `sub_industry`, `effective_from`,
  `last_verified_at`, `provenance`, `quality_flags`) plus an `asset_id` property.
  `asset_id` is documented as `== symbol` today, honestly, because no provider this
  app talks to supplies a ticker-independent stable ID — not fabricated, not
  silently claimed as permanent identity. `build_symbol_masters()` /
  `classification_coverage()` are now what `backend/scanner.py` calls to compute
  `prefilter.classification_coverage` (sector/industry/exchange/security_type, all
  four now, not just sector/industry) — replacing the ad-hoc `row.get("sector")`
  checks from the prior slice. `security_type` coverage mirrors the existing
  prefilter convention exactly (missing quote_type -> `""`, never a fabricated
  `"EQUITY"` default) rather than inventing a second definition of "unknown".
  8 new tests (`tests/test_data_contracts.py`) covering full/partial/empty coverage
  and per-dimension independence.
  Also added deterministic liquidity-tier universe presets (Top 500/1,000/3,000/
  5,000/Custom N): `backend/feature_store.py::liquidity_rank_key` /
  `apply_liquidity_tier` (average dollar volume = price x avg_volume, descending;
  average share volume descending as tie-break; symbol ascending as the final
  tie-break — documented in the docstring, not just in this log), wired into
  `ScanRequest.liquidity_tier` and `ScanEngine._prepare_symbols`. Applied to the
  quote snapshot *before* scoring/classification filtering, but
  `market_coverage_ratio` and `classification_coverage` are still computed over the
  full sweep, not the tier-narrowed subset — proven by a dedicated test
  (`LiquidityTierScanIntegrationTests`) so a symbol the liquidity tier excluded is
  never confused with one the provider simply never quoted (NO_DATA vs EXCLUDED).
  8 new tests (`tests/test_liquidity_tier.py`). Benchmarked:
  `apply_liquidity_tier` over 13,000 rows takes ~4.7ms (stdlib `sorted()`; no
  Polars needed at this shape/scale, consistent with the existing finding for
  single-pass operations). 198/198 tests pass, both interpreters. Manifest
  regenerated (117 files), `verify.ps1` green.
  **Not done yet** (see gap matrix — updated): a single canonical `UniverseSpec`
  dataclass consolidating `universe_id` + all filters (still separate `ScanRequest`
  fields, added incrementally); ADR/warrant/preferred/OTC/extended-session/
  data-quality/stale-exclusion toggles; NO_DATA/EXCLUDED/NO_MATCH as named, exposed
  states (the underlying distinction is real and tested — market_coverage vs
  rejection_counts vs matched_count — but there is no single field naming the three
  states explicitly, e.g. for a UI to render "no data" vs "excluded" vs "no match"
  without inferring it from three separate counters).
- 2026-09-17: Phase 0 audit performed by direct repo inspection (not a full agent
  swarm — most of it was fast enough to do directly). Gap matrix below.
- 2026-09-17: Phase 1 slice — sector/industry/exchange filters added to the shared
  prefilter path (`backend/feature_store.py`, `backend/accel/polars_prefilter.py`),
  wired into `ScanRequest` (`sectors`/`industries`/`exchanges` fields,
  `backend/schemas.py`) and `ScanEngine._prepare_symbols` (`backend/scanner.py`).
  Classification coverage (`prefilter.classification_coverage.sector/industry`) now
  reported on every two-stage scan result. Unclassified rows never silently pass an
  active classification filter (tested). 5 new tests (parity + pipeline + schema
  validation). 177/177 tests pass on both interpreters (bare + algotds). Manifest
  regenerated, `verify.ps1` green.
- (Prior session, same program) P0 docs/contract reconciliation, accelerated-backend
  scaffold (`backend/accel/`), prefilter loop extracted to `backend/feature_store.py`
  with proven stdlib/Polars parity — see `docs/RELEASE_2.7_SPEC_COVERAGE_HE.md` for
  the detailed before/after and the measured Polars-is-slower-here finding.

## Architecture decisions

- `backend="auto"` in `rank_and_filter_quotes` stays on stdlib even with Polars
  installed — measured 2-20x slower for this one-shot filter+score+sort call shape at
  every scale tested up to 13,000 rows (`tools/bench_prefilter.py`). Do not flip this
  default without a new benchmark; the reasoning is documented in the function's
  docstring.
- Classification filters (sector/industry/exchange) reject an unclassified
  (`None`/missing) row when the filter is active, mirroring Section 7's "never
  silently assign a sector" — an unknown-sector symbol does not slip through a
  sector-scoped list. This differs from the pre-existing `quote_type` filter, which
  lets an empty `quote_type` bypass the filter; that asymmetry is intentional
  (quote_type is almost always populated; sector/industry frequently is not, and
  silently admitting unknowns there would make "sector filter" lie).
- No second research engine was created or touched; `vectorbt` stays confined to
  `research/setup_event_study.py`. Existing rule, reconfirmed, not re-litigated.
- (This cycle) Secret-store test isolation narrowed to a Market-Radar-specific
  `MARKET_RADAR_SECRETS_ROOT` override instead of redirecting global `LOCALAPPDATA` —
  the latter would also silently redirect unrelated LOCALAPPDATA-based paths (e.g.
  `tvremix_import.py`'s runtime root). Production code path (`secrets_store.py`) never
  sets this variable itself; only a test harness or a human operator does.
- (This cycle) `UniverseSpec` is additive, not a `ScanRequest` rewrite: a new
  `universe: dict | None` field is authoritative when given (with a hard conflict
  error if a legacy scalar is ALSO supplied non-default), and materializes back onto
  the existing scalar fields so `ScanEngine._prepare_symbols` has exactly one thing to
  read regardless of which shape the caller used. Rejected an alternative of rewriting
  `ScanRequest` outright: `validate_scan_result` and any stored/saved scan snapshots
  pin its current shape.
- (This cycle) `Disposition`/`Reason` is a closed enum layered over the scanner's
  existing OPEN rejection-string vocabulary (`rejection_counts`, `exclusion_details`,
  `SetupResult.exclusion`) via `classify()`, not a second parallel taxonomy — an
  unrecognized code (in particular, any new per-setup exclusion string) falls back to
  a sane per-origin default instead of raising, so adding a new setup never requires
  touching `disposition.py`.
- (This cycle) `require_classified` is a pre-pass in `ScanEngine._prepare_symbols`,
  not a fifth `allowed_*` parameter to `rank_and_filter_quotes` — keeps that function's
  signature, and the bit-for-bit stdlib/Polars parity contract in
  `tests/test_feature_store_parity.py`, completely untouched. Confirmed: that test
  suite passed unchanged through this whole cycle.
- (This cycle) `coverage_funnel`'s stage counts are bound to the five legacy count
  fields by field name (`FUNNEL_BINDINGS`) and asserted equal by
  `validate_scan_result` on every real scan (schema_version "1.3.0") — not merely
  documented as "should match." A drift between the funnel and the legacy counts is a
  hard validation failure, not a silent inconsistency.
- (This cycle, real bug found and fixed while wiring the above, not part of the
  original design) Two categories of catalog symbol were previously silently
  unaccounted for in the scan's own bookkeeping: symbols a liquidity tier excluded
  before `rank_and_filter_quotes` even ran, and symbols `require_classified` would
  exclude. Both now get explicit `EXCLUDED_LIQUIDITY`/`EXCLUDED_UNCLASSIFIED`
  disposition entries. A residual safety-net bucket in `build_dispositions()` catches
  anything still unaccounted for (e.g. the pre-existing `quote_failures_truncated`
  behavior past 100 individual failures) as one explicit `NO_DATA` entry rather than
  letting the partition silently under-report.
- (This cycle) A design review found three real, pre-existing fabrication bugs
  matching the exact anti-pattern this app's own principles forbid: `backend/
  live_data.py::NasdaqSnapshot.rows()` invents `quote_type="EQUITY"` and
  `avg_volume=0.0` for every row instead of leaving them absent, and
  `backend/market_data.py`'s local provider does the same for `quote_type`. **Not
  fixed this cycle** (deliberately deferred — see gap matrix and next task): fixing
  the source would change what `classification_coverage`/`security_types` filtering
  report for those paths, which needs its own dedicated pass, not a drive-by edit
  buried inside Phase 1. In the meantime, `resolve_universe()` marks `security_types`/
  `min_avg_volume` as `"not_applicable"` (not `"applied"`) whenever the sweep used the
  `nasdaq_screener_delayed` source, so a scan does not silently claim to have honored
  a filter against fabricated data.

## Benchmark results

`tools/bench_prefilter.py` (measured, prior cycle):

| n symbols | old inline loop | feature_store(stdlib) | feature_store(polars, algotds) |
|---|---|---|---|
| 500 | ~0.3ms | ~0.3ms | ~4-8ms (11-20x slower) |
| 3,000 | ~1.7ms | ~2.0ms | ~10-16ms (5-8x slower) |
| 13,000 | ~7-15ms | ~8-14ms | ~30-36ms (3-4x slower) |

UniverseSpec/disposition/funnel overhead (measured this cycle, ad hoc script, not yet
a committed `tools/` benchmark — see next task):

| n symbols | build_symbol_masters+coverage | resolve_universe | build_dispositions | build_funnel | total |
|---|---|---|---|---|---|
| 500 | ~2.5ms | ~0.02ms | ~0.05ms | ~0.003ms | ~2.5ms |
| 3,000 | ~15.1ms | ~0.08ms | ~0.09ms | ~0.003ms | ~15.3ms |
| 13,000 | ~67.0ms | ~0.48ms | ~0.27ms | ~0.003ms | ~67.7ms |

**Honest finding, not hidden**: `build_symbol_masters` (constructing one 18-field
frozen `SymbolMaster` dataclass per quote row, to compute `classification_coverage`)
dominates this cost and roughly doubles the total cross-sectional overhead at 13K
symbols versus the prefilter alone (~10ms -> ~78ms combined). This is a real,
measured regression in per-scan CPU cost, not assumed negligible. It is very likely
still small relative to a real two-stage scan's dominant cost (network I/O fetching
quotes for up to 13K symbols), but that comparison has NOT been measured end-to-end
this cycle — flagged as a next-task item rather than asserted safe.

**FeatureSnapshot benchmark (`tools/bench_feature_snapshot.py`, measured this cycle,
algotds, real Polars 1.32.3) — persistent-columnar design, built ONCE per snapshot,
queried repeatedly, contrasting with the 2.8 prefilter's per-call-conversion shape:**

| n symbols | stdlib snapshot build | 1 query (stdlib / polars) | 20-query batch | 100-query batch | groupby (sector) | 4/3-key multi-sort | 20-row projection |
|---|---|---|---|---|---|---|---|
| 500 | 348.8ms | 0.19ms / 0.47ms (**0.41x**, Polars slower) | 3.96ms / 13.78ms (0.29x) | 21.3ms / 71.1ms (0.30x) | 0.146ms / 1.34ms (0.11x) | 0.59ms / 0.25ms (**2.36x, Polars faster**) | 0.008ms / 0.126ms (0.07x) |
| 3,000 | 3,109ms | 1.55ms / 0.57ms (**2.71x faster**) | 33.4ms / 26.8ms (1.25x) | 187ms / 140ms (1.33x) | 0.92ms / 2.60ms (0.35x) | 6.37ms / 0.81ms (**7.83x**) | 0.009ms / 0.149ms (0.06x) |
| 13,000 | 25,603ms | 9.86ms / 1.37ms (**7.19x faster**) | 198ms / 34.0ms (**5.83x**) | 1,161ms / 188ms (**6.17x**) | 4.72ms / 2.63ms (1.80x) | 30.8ms / 1.39ms (**22.1x**) | 0.008ms / 0.122ms (0.06x) |

Measured crossover, not assumed: stdlib wins everything at 500 symbols except
multi-sort. Polars overtakes on single/batch queries and multi-sort somewhere between
500 and 3,000 symbols, and the margin grows sharply by 13,000 (up to 22x on multi-sort).
**Groupby is the one bulk op where Polars stays behind stdlib at every size tested**
(0.11x-1.80x) — plausible cause: per-call Rust dispatch/aggregation-object overhead not
amortized by this operation's shape; not fully explained, flagged rather than papered
over. **20-row projection (converting a small result slice to API dicts) is 16-17x
SLOWER through Polars at every single size tested**, including 13,000 — this is the
one place where the answer is unambiguously "always use stdlib regardless of backend
choice for the bulk query," not something scale changes.

**The dominant cost by far is snapshot BUILD time, not the query layer**: 25.6 seconds
of pure-Python indicator computation (SMA/EMA/RSI/MACD/ADX/ATR over up to 300-bar
histories) for 13,000 symbols. Every query-layer number above is milliseconds by
comparison. The Polars accelerated path's own "build" step (178ms at 13K) is cheap only
because it builds from the ALREADY-COMPUTED stdlib Snapshot's rows — it does not
compute a single indicator itself. **This means the real next optimization target is
vectorizing the indicator computation (e.g. NumPy/Numba across all symbols' bar arrays
at once), not swapping the query backend** — stated as a measured finding, not
attempted this cycle (out of scope/time for this pass).

`tools/bench_prefilter.py` (measured, prior cycle, unchanged this cycle):

| n symbols | old inline loop | feature_store(stdlib) | feature_store(polars, algotds) |
|---|---|---|---|
| 500 | ~0.3ms | ~0.3ms | ~4-8ms (11-20x slower) |
| 3,000 | ~1.7ms | ~2.0ms | ~10-16ms (5-8x slower) |
| 13,000 | ~7-15ms | ~8-14ms | ~30-36ms (3-4x slower) |

UniverseSpec/disposition/funnel overhead (measured prior cycle, ad hoc script, still
not a committed `tools/` benchmark):

| n symbols | build_symbol_masters+coverage | resolve_universe | build_dispositions | build_funnel | total |
|---|---|---|---|---|---|
| 500 | ~2.5ms | ~0.02ms | ~0.05ms | ~0.003ms | ~2.5ms |
| 3,000 | ~15.1ms | ~0.08ms | ~0.09ms | ~0.003ms | ~15.3ms |
| 13,000 | ~67.0ms | ~0.48ms | ~0.27ms | ~0.003ms | ~67.7ms |

No other subsystem (MTF, bar types, live engine, UI) has been benchmarked yet. Hot
Lists were tested for correctness but not yet benchmarked at scale (next task).

## Test status

271/271 unit tests pass, both interpreters (bare Python — 7 skipped, Polars/browser
gated; algotds — 1 skipped, browser E2E opt-in only). Zero-install contract passes
(`python tools/verify_contract.py`, 128 files). `verify.ps1` green. Browser E2E was
NOT run this cycle (opt-in, needs `MARKET_RADAR_BROWSER_E2E=1` + node + a real
browser) despite touching the frontend — the chart-freshness-pill change was verified
via a static frontend-contract test (the element and wiring exist in the shipped
HTML/JS) and the backend integration tests, not via an actual rendered screenshot.
That is a real, stated gap, not a claimed visual verification.

Stress-run status: P0A/P0B lifecycle files unchanged this cycle, so relied on the
prior cycle's verified baseline rather than repeating a 30x loop (per the standing
instruction: only re-stress-run when a relevant file changed or a flaky result
appeared). This cycle's new code (feature_snapshot.py, hot_lists.py,
feature_snapshot_polars.py) was verified with normal targeted + full-suite runs,
including a REAL concurrency test (8 reader threads + a repeated publisher racing for
real, not simulated) — that is a stronger guarantee for this specific file than a
repeated single-threaded rerun would be, since the property under test is concurrency
itself, not flakiness.

No dedicated MTF, bar-type, live-radar, or UI chaos test suites exist yet (Sections
46-47) — there is nothing to test because those subsystems are not built. FeatureSnapshot
and HotListEngine now have real, passing test suites (31 tests combined).

## Phase 0 gap matrix (CURRENT / PARTIAL / MISSING / DUPLICATE / STALE DOC)

| Area (spec section) | Status | Note |
|---|---|---|
| Universe presets (5-6) | PARTIAL (canonical spec now exists) | `backend/universe.py` still has only 4 catalog presets (demo/us_all/us_large_cap/us_liquid). But universe SELECTION is now one canonical, immutable `UniverseSpec` (`backend/universe_spec.py`): universe_id/symbols/security_types/exchanges/sectors/industries/price/volume/liquidity_limit/exclude_stale/require_classified, all capability-reported per scan (`SpecCapability`: applied/default/not_applicable/unsupported — never silent). `max_spread_bps`/`sessions`/`minimum_quality` are declared and always rejected (real providers here cannot implement them), not silently accepted. `watchlist_id` and 7 include_* booleans were deliberately NOT added — they duplicate `universe_id="watchlist:<name>"` and `security_types` respectively. Still missing: more catalog-level presets (NYSE/NASDAQ/AMEX/ARCA/ETFS as first-class `universe_id` values — the exchange/security_type spec fields can already filter a sweep down to these, but there's no named preset shortcut yet). |
| SymbolMaster (7) | WIRED (canonical, additively extended) | `backend/data_contracts.py::SymbolMaster` now has the full field set (name/primary_exchange/security_type/active/tradable/sector_id/industry_id/sub_industry/effective_from/last_verified_at/provenance/quality_flags) and is the actual source of `prefilter.classification_coverage` in `backend/scanner.py` (sector/industry/exchange/security_type, all four, now also gated by `UniverseSpec.require_classified`). `exchange` is still `None` on the Nasdaq-screener-only path. `asset_id` is documented as `== symbol` (no stable ID available from any provider here) rather than fabricated. **Known real bug, found this cycle, not yet fixed**: `NasdaqSnapshot.rows()`/the local provider fabricate `quote_type="EQUITY"` and (Nasdaq path) `avg_volume=0.0` instead of leaving them absent — `resolve_universe()` works around this by marking `security_types`/`min_avg_volume` `not_applicable` on that source rather than trusting it, but the source itself still needs fixing (next task). |
| Explicit symbol disposition + coverage funnel (new, this cycle) | DONE | `backend/disposition.py` (closed Disposition/Reason enum over the scanner's existing open rejection vocabulary) + `backend/coverage_funnel.py` (funnel stages bound to and validated against the 5 legacy count fields). Every real scan's disposition partition is proven exhaustive (sums to catalog_count) by `validate_scan_result` itself, not just by a test. `require_classified`/liquidity-tier exclusions get their own disposition entries; a residual bucket catches any still-unaccounted-for symbol (e.g. the pre-existing >100-failures truncation) rather than under-reporting. |
| Sector/industry hierarchy + drilldown (8, 33) | PARTIAL | Data exists (`market_context.py::snapshot_breadth` builds sector/industry tables with cap-weighted change, advancers_pct, top_by_cap); no click-through UI drilldown, no sector/industry RANK or rank-change fields, no per-stock sector/industry RS. |
| RS engine (9) | PARTIAL | `cross_section.py::rs_ratings` is a scan-scoped percentile rank (IBD-style weighting) with 5/20-bar rank change — real and tested, but ranks only against symbols in the current scan, not against SPY/sector/industry benchmarks. No stock-vs-sector, stock-vs-industry, or intraday (1m-1h) RS yet. |
| Market context / breadth (10) | PARTIAL | SPY/QQQ/IWM/DIA + VIX + regime label (risk_on/mixed/risk_off) + sector RRG (independent z-score, correctly not claiming JdK parity) all exist and work. Missing: A/D line as a time series, new-highs/lows at full-market scope (cross_section.py's version is scan-scoped only), breadth by market-cap bucket, %>EMA20/SMA50/100/200 at full-market scope, explicit UNCERTAIN/abstain regime state. |
| Hot List Engine (11) | PARTIAL (real, not stubbed) | `backend/hot_lists.py` — 20 lists registered (price/activity/volatility/levels/gap/leadership), operating on a published FeatureSnapshot with zero network calls, tested (12 tests). Velocity lists and highest_dollar_rvol are capability-gated out (no provider supplies the underlying data), not stubbed as fake results. Not yet: benchmarked at scale, wired into the live scan pipeline, or exposed via the API. |
| Stocks in Play (21) | MISSING | Zero matches. Nothing built. |
| MTF column engine (13-14) | MISSING | Only 4 fixed scan-level timeframes (5m/15m/1h/1d); no per-column timeframe, no MTF causality test suite. |
| Bar type registry (15-16) | MISSING | Time/OHLC bars only. No Renko/P&F/Range/Tick/Volume/Dollar bars, no BarSpec/provenance/exact-vs-approximate flag. |
| Setup capability matrix (17) | PARTIAL | Setups already declare `supported_timeframes`; no `supported_bar_types`/`live_capable`/`partial_bar_capable` fields since bar types don't exist yet. |
| Tiered hot-set / LiveBook (18-19) | MISSING (hardening tracked, not tiering) | `backend/stream.py`/`backend/broker_alpaca.py` exist (SSE + Alpaca WS with reconnect backoff) but no TIER1/2/3 architecture, no ref-counted subscription/interest-TTL, no jitter/coalescing/heartbeat/bar-revision/gap-reconciliation — same P0 gap already flagged in `RELEASE_2.7_SPEC_COVERAGE_HE.md`. |
| Live Radar state machine (20) | MISSING | Zero matches for DISCOVERED/WATCHING/ARMED/TRIGGERED. Nothing built. |
| Event Stream (31) | MISSING | Only a tick/candle SSE stream exists; no discrete, timestamped, append-only event log independent of Hot Lists. |
| Feature Snapshot (22) | PARTIAL (core built, tested, benchmarked; not wired into live scans) | `backend/feature_snapshot.py` — immutable rows, atomic publication (concurrency-tested), ~65-field registry across all required families, canonical price formulas, coverage numerator/denominator, zero-network query layer, Scan DSL compiled against it, persistent Polars accel backend, real measured benchmark with a genuine crossover point. Not yet: `setup_state`/`matched_setup_ids` fields (deferred -- needs per-setup evaluation, a scanner.py concern), full RS horizon matrix, wiring into `ScanEngine.run()` as a live byproduct of real scans. |
| Secrets / feed service isolation (38) | DESIGN ONLY | DPAPI storage under the same Windows account exists and is explicitly documented as insufficient against a same-identity coding agent with shell access. The dedicated-service-account architecture is not implemented — building it requires Windows admin rights the coding agent does not have. |
| Data contracts (36) | BUILT, NOT WIRED | `backend/data_contracts.py` (SymbolMaster/QuoteSnapshot/TradeEvent/Bar/FeatureSnapshot/MarketContextSnapshot/ProviderHealth/ClassificationSnapshot) exists from a prior session but nothing calls it yet. `LiveSymbolState`/`LiveRadarEvent` don't exist (their subsystems don't exist). |
| UI workstation (25-34) | MISSING | Current `frontend/app.js` (1,576 lines) has no row virtualization, no column groups/presets, no saved layouts, no sector/industry heatmap, no unified "Why Now" inspector. Single `requestAnimationFrame` call exists for chart tab switching only. |
| Data Status panel (35) | MISSING | The underlying data (provider/feed/freshness/queue-depth) is scattered across API responses; no dedicated panel. |
| Provider capability matrix, PROVIDER_LIMIT vs INTERNAL_SAFETY_CAP (37) | DONE (prior session) | `backend/server.py::PROVIDER_CAPABILITIES` already separates these; tested. |
| Safe Scan DSL (41) | EXISTS | `backend/filters.py`, already used for `filter_expression` on `ScanRequest`; not yet extended to smart watchlists (39) or Polars-compiled expressions. |
| Model registry / no unvalidated RL (24, final criteria) | COMPLIANT | Nothing in the live ranking path uses a model; all research artifacts are `RESEARCH_ONLY` per prior falsification (see `market-radar-setup-event-study-fail` memory). No registry file exists yet, but there is also nothing to gate — low priority. |
| No second Research Engine (program preamble) | COMPLIANT | Confirmed — `vectorbt` stays in `research/setup_event_study.py`; no duplicate backtest/validation system exists inside `apps/market_radar`. |

## Open blockers

- None that block further implementation. The one genuine blocker (Windows
  admin/service-account rights for Section 38's isolated feed service) is a
  standing, honestly-documented limitation, not something to keep re-raising each
  session.

## Next task

The P0 data-freshness diagnosis/fix is DONE this cycle (see above) — that was the
mandatory first objective and gates everything else per this cycle's explicit
instruction. Phase 1, the Phase-2 prerequisite (fabrication fixes), Phase 2
(FeatureSnapshot), and Phase 3's initial HotListEngine registry remain DONE from the
prior cycle. In priority order:

1. **Apply the same computed-freshness_state fix to the SCAN/status paths, not just
   the chart.** `freshness_state()` now exists and is proven correct, but it's only
   wired into `LiveService.chart()` so far. `/api/status`'s market-strip freshness
   pill (`frontend/app.js` line ~313, `setStatusPill('freshness', ...)`) and any
   per-row freshness shown in the Radar grid still don't use it — Section 53's "Data
   Status Panel" (per-timeframe latest/expected timestamps, delay, stale symbols)
   is not built at all yet. This is the natural continuation of the P0 fix, not a new
   feature.
2. **Cross-timeframe coherence check** (Sections 8-9): aggregate verified intraday
   bars into a daily bar and compare against the provider's native daily bar, only
   when session/adjustment/timezone semantics are actually comparable — report
   NOT_COMPARABLE otherwise. Not built this cycle; the freshness fix solved the
   "looks different" symptom, but didn't build the cross-check that would catch a
   genuine OHLC mismatch between timeframes.
3. **Data validation test battery** (Section 14): duplicate/out-of-order/future-
   timestamp/negative-price/adjustment-mismatch tests as a dedicated, consolidated
   suite. Partially covered piecemeal by existing tests (schemas.py's `Bar.validate`,
   market_calendar's DST/holiday tests) but not consolidated or exhaustive per
   Section 14's list.
4. **Wire FeatureSnapshot into the live scan pipeline.** It is currently a fully
   real, tested, standalone subsystem, but `ScanEngine.run()` does not yet build/
   publish one as a byproduct of a real two-stage scan (it has only been exercised
   against synthetic fixtures). The integration point: `run()` already has `quotes`
   and `bars_by_symbol` in hand after the detail-scan loop — call `build_snapshot()`
   there and `FeatureSnapshotStore.publish()` the result, reusing data already
   fetched, adding zero network calls. This is what turns "FeatureSnapshot exists and
   is correct" into "FeatureSnapshot is what the running app actually uses."
2. **Vectorize snapshot build.** Measured this cycle: 25.6 seconds of pure-Python
   indicator computation for 13,000 symbols dwarfs every query-layer number. Before
   reaching for NumPy/Numba, profile `_compute_row_features` at 13K scale to find the
   actual hot loop (candidate suspects: `average_directional_index`'s Wilder
   smoothing loop, `true_ranges`, `ema_series` -- all currently O(n) pure Python per
   symbol, called ~8 times per row). Measure before optimizing, per this program's
   own standing rule.
3. **HotListEngine benchmark** (Section 33 of this cycle's instructions): single-list,
   all-lists, 50-sequential, 100-sequential timings at 500/3K/13K, from an
   already-published snapshot. Not done this cycle -- correctness was proven,
   performance was not measured.
4. Expand RS beyond `rs_market`/`rs_sector`/`rs_industry`/`rs_percentile`: rank,
   rank_change, slope, acceleration, additional horizons (5D/63D/126D/252D, intraday
   from_open/5m/15m/30m/60m) -- this cycle implemented only the 20D horizon and the
   percentile, per Section 25's "start with" list, not its full scope.
5. Velocity Hot Lists (fastest_1m/5m/15m/30m/60m_pct) and `highest_dollar_rvol`
   remain unregistered -- they need per-symbol intraday trade data no provider here
   supplies across a full sweep. Revisit only if/when such a provider is added; do
   not fabricate them to fill the list.
6. Phase 4 (MTF) is explicitly gated on Phase 2 AND Phase 3 being accepted with a
   green full suite and recorded benchmarks -- items 1-3 above are what "accepted"
   is still waiting on. Do not start the full MTF system before then; at most, sketch
   the `MetricKey(metric_id, timeframe, bar_type)` contract skeleton once items 1-3
   land.

Do not add new setups. Do not touch the Research Engine.
