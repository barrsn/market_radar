# Scanner Catalog

Every setup is defined in executable code and mirrored in `configs/setups.json`.
The table below is generated, not hand-maintained — see the marker comments.

<!-- BEGIN GENERATED SETUP CATALOG (tools/generate_setup_catalog.py) -->

42 setups, generated from `backend/setups.py` (`SETUPS`). Do not hand-edit the table between the markers below; run `python tools/generate_setup_catalog.py --write`.
| Setup | Category | Direction | Timeframes | Purpose |
|---|---|---:|---|---|
| Opportunity Radar | Setup Packs | Mixed | All | Runs the professional setup catalog and returns the strongest matching setup per symbol. |
| Momentum Acceleration | Momentum | Directional | All | Five-bar momentum acceleration confirmed by relative volume. |
| 20-Bar Breakout | Breakout | Directional | All | Close above the prior 20-bar high with volume confirmation. |
| Near 52-Week High | Leadership | Directional | 1d | Price near its 52-week high and in the upper annual range. |
| Trend Template | Leadership | Directional | 1d | Minervini-style moving-average and 52-week range template. |
| EMA20 Pullback | Pullback | Directional | All | Trend pullback near EMA20 with controlled volume and constructive close. |
| NR4 Contraction | Contraction | Neutral | All | Narrowest completed-bar range in four bars with ATR contraction. |
| NR7 Contraction | Contraction | Neutral | All | Narrowest completed-bar range in seven bars with ATR contraction. |
| Inside Bar | Contraction | Neutral | All | Completed inside bar with meaningful range contraction. |
| Volatility Squeeze | Contraction | Neutral | All | Low Bollinger width and ATR percentage on completed bars. |
| Relative Volume Spike | Volume | Directional | All | Completed-bar volume anomaly relative to the prior 20 bars. |
| Gap Strength | Momentum | Directional | All | Gap with relative-volume confirmation and close-location hold. |
| Trend Strength | Leadership | Directional | All | Positive EMA structure, normalized slope and 20-bar return. |
| Volatility Contraction (VCP) | Base Patterns | Directional | 1d | Successively shallower pullbacks in an uptrend, volume drying up, price near the pivot. |
| Weeks Tight | Base Patterns | Directional | 1d | Three or more weekly closes within a tight band after an advance. |
| High Tight Flag | Base Patterns | Directional | 1d | Sharp advance over the pole window followed by a shallow, quiet flag. |
| Pocket Pivot | Volume | Directional | All | Up bar with volume above every down-bar volume of the prior ten bars, above SMA50 and near EMA10. |
| RSI(2) Pullback | Pullback | Directional | 1d | RSI(2) oversold while price is above SMA200. |
| MACD Bull Cross | Momentum | Directional | All | MACD(12,26,9) histogram turned positive within three bars, price above EMA50. |
| EMA 20/50 Cross | Trend | Directional | All | EMA20 crossed above EMA50 within five bars with price above EMA20. |
| Technical Rating | Composite | Mixed | All | Weighted technical composite; matches strongly bullish or bearish readings. |
| Wyckoff Spring | VSA / Wyckoff | Directional | All | Undercut of a tested trading-range support that closes back inside the range within two bars. |
| Wyckoff Upthrust | VSA / Wyckoff | Directional | All | Overshoot of a tested trading-range resistance that closes back inside the range within two bars. |
| Wyckoff Test | VSA / Wyckoff | Directional | All | Quiet retest that holds above a spring low from the last 3-15 bars. |
| Shakeout | VSA / Wyckoff | Directional | All | Wide, high-volume flush below the 10-bar low in an uptrend that recovers into the upper half of the bar. |
| Climactic Action | VSA / Wyckoff | Mixed | All | Selling climax after a 20-bar decline or buying climax after an advance: ultra volume, wide spread, new extreme, close off the extreme. |
| Effort vs Result | VSA / Wyckoff | Mixed | All | High relative volume with a narrow spread and small change after a directional move (absorption). |
| Stopping Volume | VSA / Wyckoff | Directional | All | High-volume wide down bar or new low after a decline that closes away from its low. |
| No Supply | VSA / Wyckoff | Directional | All | Narrow down bar on volume below the prior two bars and the 20-bar average, during a pullback in an uptrend. |
| No Demand | VSA / Wyckoff | Directional | All | Narrow up bar on volume below the prior two bars and the 20-bar average, during a rally in a downtrend. |
| Opening Range Breakout | Intraday | Mixed | 5m, 15m | First completed close above or below the 30-minute opening range of the regular session, with volume. |
| VWAP Trend Day | Intraday | Mixed | 5m, 15m | Trend day in progress: at least 80% of session closes on one side of VWAP, EMA9 over EMA20, rising lows (falling highs) and the close in the top (bottom) quarter of the day's range. |
| Intraday Trend Pullback | Intraday | Mixed | 5m, 15m | Inside an intraday trend (70%+ of closes on one side of VWAP, EMA9 over EMA20), a pullback in the last six bars tags EMA20 or VWAP without closing through VWAP, then a close beyond the prior bar's high (low). |
| HOD / LOD Flag Break | Intraday | Mixed | 5m, 15m | First close through the high (low) of day after a flag of at least six bars that stays within 35% of the day's range and above (below) VWAP, on more volume than the flag's average. |
| VWAP Reclaim / Reject | Intraday | Mixed | 5m, 15m | Close back through session VWAP after at least three bars on the other side, with volume. |
| Stage 2 Breakout | Structure | Directional | 1d | Weinstein stage 1->2: close above the 20-bar base, above a 150-day average that is no longer falling, on 1.5x volume. |
| Cup with Handle | Base Patterns | Directional | 1d | Prior 25% advance, 12-65% rounded cup over 30-250 bars, 5-30 bar handle no deeper than 15% in the upper half, lighter handle volume. |
| Double Bottom | Reversal | Directional | 1d, 1h | Two lows within 3% at least 10 bars apart with a 10% rally between, confirmed by a close above the middle high. |
| Ichimoku Bullish | Trend | Directional | All | Price above the cloud and tenkan above kijun, with a fresh cross or cloud break on this bar. |
| Aroon Cross | Trend | Directional | All | Aroon(14) up crosses above Aroon down, up >= 70 and down <= 30. |
| Parabolic SAR Flip | Trend | Mixed | All | Wilder parabolic SAR (0.02/0.2) flips direction on this bar, with price at least 0.3 ATR from the new SAR. |
| Volume Dry-Up | Contraction | Directional | 1d, 1h | Lowest volume of the last 30 bars inside a 5-bar range under 4%, above SMA50. |
<!-- END GENERATED SETUP CATALOG -->

Rule-based setups publish every rule as a boolean in `evidence`, so failed rules are visible for near misses.

## Quality scale (2.3)

Momentum Acceleration, 20-Bar Breakout, Relative Volume Spike, Gap Strength and Trend Strength use a common threshold scale: 50 means every threshold is just met and 100 means each component is at three times its threshold. Earlier versions saturated at 100 for most matches. Rule-based setups score rule completion (80) plus bounded bonuses. Quality is always a heuristic, never a probability.

VSA / Wyckoff levels are measured on bars before the event bar. `evidence.levels` carries the prices the chart draws, and `event_status` is `candidate` on the event bar and `confirmed` once a later bar closes beyond the event bar.

## Scan-level enrichment (2.2-2.3)

- `rs_rating` on every row: percentile (1-99) of the 0.4/0.2/0.2/0.2 weighted 63/126/189/252-bar return among the symbols with bars in the same scan. Needs at least 5 symbols. In two-stage scans the sample is the shortlist, not the whole market.
- `breadth`: share above SMA50/SMA200, 52-week new highs/lows, advancers/decliners and a heuristic participation label (needs at least 20 symbols).
- `filter_expression`: post-match clauses joined by `and`, for example `rs_rating >= 80 and evidence.volume_dry_up == true`. Parsed without `eval`; missing values fail the clause; removed rows are counted under `filter_not_met`.
- `near_misses`: up to 12 highest-quality non-matching symbols with their failed rules.
- `rs_change_5` / `rs_change_20`: the same RS ranking computed on the bars complete 5 and 20 bars earlier.
- `dq_flags` on every row: `GAP`, `OUTLIER`, `ZERO_VOLUME`, `CORRUPT`, `DEMO`.
- `breadth.pct_above_sma20` and `market_summary.sectors` (median change and advancers per sector when the quote snapshot carries sectors).

## Setup contract

Each definition contains:

- `setup_id`
- `setup_version`
- `display_name`
- `category`
- `description`
- `supported_timeframes`
- `required_history_bars`
- `decision_window_bars`
- `directional`
- `features`
- `thresholds`
- `exclusion_rules`
- `quality_score_definition`
- `prefilter_hint`

All calculations use completed bars at or before `as_of`. The quality score is heuristic and setup-specific. Scores are suitable for ranking within a scan, not for comparing calibrated probabilities across setups.
