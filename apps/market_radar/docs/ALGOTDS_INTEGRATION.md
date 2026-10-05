# algotds integration

## Boundary

Place the application under `apps/market_radar`. Do not import its runtime modules into root packages.

The scanner reads local data only through the environment variable:

```text
ALGOTDS_MARKET_DATA=<external bars directory>
```

Supported bar layouts:

```text
<root>/<SYMBOL>/<timeframe>.json
<root>/<SYMBOL>/<timeframe>.csv
<root>/<SYMBOL>_<timeframe>.json
<root>/<SYMBOL>_<timeframe>.csv
<root>/<timeframe>/<SYMBOL>.json
<root>/<timeframe>/<SYMBOL>.csv
```

A JSON file contains either an array of bar objects or `{ "bars": [...] }`.

Optional local two-stage quote files:

```text
<root>/quotes.json
<root>/market_snapshot.json
<root>/snapshot.json
```

The quote payload may be a symbol-keyed object, an array, or `{ "quotes": ... }`.

## Handoff

Explicit export creates:

```text
scanner_handoff/<scan_id>/
  manifest.json
  scan.json
  bars/<symbol>.json
```

The adapter validates:

- required manifest fields
- SHA-256 and byte size
- exact file set
- manifest and scan identity
- coverage counts
- UTC and `as_of`
- monotonic unique bars
- OHLCV validity
- partial-bar exclusion
- decision timestamp presence
- declarations excluding outcomes, future data, backtest and trading

For setup packs, `EventWindow` receives the actual matched setup ID and version, while the original requested pack remains in scan provenance.

The adapter emits `label_status=pending` and `automatic_action=None`. Project-specific `BarFrame` and `EventWindow` factories must be supplied only after confirming their actual constructors.
