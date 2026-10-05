# TVREMIX MCP data loading

Market Radar supports `tvremix` as a first-class, snapshot-backed provider.

The standalone server does not receive MCP credentials and does not invoke the
MCP server itself. An MCP-capable operator resolves a TradingView symbol,
calls `mcp__tvremix__get_ohlcv`, and imports the structured result. Market
Radar validates and stores the normalized snapshot under its external runtime
directory.

## Operator flow

1. Resolve every requested symbol with `mcp__tvremix__search_symbols`.
2. Request raw bars with `mcp__tvremix__get_ohlcv` using `summary=false`.
3. Import the returned `structuredContent`.
4. Select `TVREMIX MCP` in Market Radar, or use `Auto`. Auto prefers TVREMIX
   for a symbol/timeframe when a validated snapshot is available.

The recommended detailed-history count is at least the setup warm-up plus 20
bars. A count of 320 covers the current daily setup catalog.

## Import API

With Market Radar running, send one MCP result at a time:

```http
POST /api/tvremix/import
Content-Type: application/json

{
  "structuredContent": {
    "success": true,
    "symbol": "NASDAQ:AAPL",
    "interval": "1D",
    "count": 320,
    "bars": [
      {"t": 1760000000, "o": 100, "h": 102, "l": 99, "c": 101, "v": 1200000}
    ]
  }
}
```

The endpoint returns a receipt containing the Market Radar symbol, resolved
TradingView symbol, timeframe, receipt time, bar count, payload SHA-256, and
partial-bar count.

## Import CLI

The same validation is available without a running server:

```powershell
Get-Content .\tvremix-aapl.json -Raw |
  python -m backend.tvremix_import
```

Use the command from the retained application root:
`apps/market_radar/apps/market_radar`.

The default destination is:

```text
%LOCALAPPDATA%\algotds\market_radar\snapshots\tvremix\<SYMBOL>\<timeframe>.json
```

`--runtime-root` can point to an isolated runtime directory for tests or
controlled operations.

## Validation and provenance

Import fails closed when any of the following is present:

- an unresolved symbol without the `EXCHANGE:TICKER` TradingView form
- an unsupported interval
- missing, non-finite, malformed, duplicate, unordered, or future bars
- OHLC values outside the high-low range or negative volume
- a count mismatch or more than 5,000 bars
- credential, authorization, cookie, password, secret, or token fields

Snapshots are identity-checked with SHA-256 every time they are loaded.
Timestamps are normalized to UTC. A bar identified as partial at import is
never promoted later; fetch a fresh MCP snapshot after it closes. Scan results
record per-symbol source-tool, resolved-symbol, receipt-time, and payload-hash
receipts.

TVREMIX snapshots are research inputs. They are not point-in-time universe
evidence, alpha, confidence, recommendations, alerts, paper trades, or orders.
