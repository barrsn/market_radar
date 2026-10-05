# Data contract

## Scan result

Current scan schema: `1.1.0`.

Required coverage fields:

- `catalog_count`
- `prefiltered_count`
- `selected_count`
- `scanned_count`
- `matched_count`
- `coverage_ratio`
- `market_coverage_ratio`
- `scan_scope`

`coverage_ratio = scanned_count / selected_count`.

`market_coverage_ratio` describes quote or detailed catalog coverage according to `scan_scope`. It must not be interpreted as detailed setup coverage in a two-stage scan.

## Time and bars

- all timestamps are explicit UTC strings ending in `Z`
- bars are strictly increasing and unique
- bars after `as_of` are rejected
- partial bars are excluded before setup evaluation
- `event_start_ts <= decision_ts <= as_of`
- the decision timestamp must exist in exported bars

## Rows

Each matched row includes:

- requested scan setup identity
- actual matched setup identity
- setup side
- heuristic quality score
- price, one-bar change, relative volume and dollar volume
- evidence
- provider and data quality
- research eligibility

`setup_quality_type` is always `heuristic_score`.

## Diagnostics

- `failures` represents operational inability to evaluate
- `exclusions` aggregates valid non-matches and data filters
- `exclusion_details` gives symbol-level reasons
- broad prefilter rejection counts and bounded samples live under `prefilter`
- large provider failure sets are bounded to prevent oversized API results

## Research eligibility

Demo data and non-point-in-time universes are not research eligible. Export does not change eligibility and does not trigger downstream actions.

## TVREMIX MCP snapshots

TVREMIX imports require a successful raw OHLCV payload with a resolved
`EXCHANGE:TICKER` symbol, supported interval, exact count and finite OHLCV
bars. Import normalizes epochs to UTC, rejects future/duplicate/unordered bars,
marks live partial bars, and writes a SHA-256 identity receipt.

A bar marked partial at import remains excluded from all later scans. A fresh
MCP snapshot is required after the bar closes. Matched rows use
`data_quality=tvremix_mcp_snapshot` and carry source metadata; result provenance
contains the receipt for every TVREMIX snapshot evaluated.
