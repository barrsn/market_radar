"""Live diagnostics for a RUNNING Market Radar instance.

Answers, against real data rather than fixtures:
  * freshness  -- is every timeframe as current as the market calendar says it should be,
                  across several symbol types, not just one mega cap?
  * provider   -- which quote fields does the provider ACTUALLY return right now? (A
                  capability must be measured before it is relied on; several defects in
                  this codebase came from assuming a field was present or absent.)
  * hotlists   -- which ranked lists are available off the published feature snapshot,
                  and which are capability-gated, with the exact missing field named?

    python tools/live_diagnostics.py                     # all checks, default symbols
    python tools/live_diagnostics.py --check freshness
    python tools/live_diagnostics.py --symbols AAPL,SPY --json report.json

Exit code is 1 if any check reports a problem, so this can gate a release or a cron.
Nothing here writes to the app: every call is a GET.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# A deliberately mixed default set: mega caps, index ETFs, a sector ETF and a
# lower-liquidity name. One stock is never evidence about the whole system.
DEFAULT_SYMBOLS = ("AAPL", "MSFT", "NVDA", "SPY", "QQQ", "IWM", "XLK", "PLUG")

# States that mean "the data is as current as it can be", versus states that are worth a
# human's attention. PROVIDER_DELAYED is expected for a daily bar shortly after the close
# (Yahoo leaves it unfinalised for hours), so it is reported but not treated as a failure.
HEALTHY_FRESHNESS = {"CURRENT", "CURRENT_WITH_PARTIAL", "SESSION_CLOSED"}
EXPECTED_FRESHNESS = HEALTHY_FRESHNESS | {"PARTLY_STALE", "PROVIDER_DELAYED"}

# Fields a full-market snapshot should be able to answer for most symbols, because the
# quote sweep itself supplies them. If one of these collapses toward zero coverage, a
# provider changed its payload -- exactly the failure that published every ETF with a
# fabricated $0 market cap until it was measured.
EXPECTED_BROAD_COVERAGE = ("last", "change_pct", "volume", "previous_close", "session_open",
                           "session_high", "session_low", "high_52w", "low_52w", "sma50", "sma200",
                           "name", "return_52w_pct", "rs_52w_rank")
BROAD_COVERAGE_FLOOR = 0.50


def get_json(base_url: str, path: str, timeout: float = 30.0):
    request = urllib.request.Request(f"{base_url.rstrip('/')}{path}", headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - local instance only
        return json.loads(response.read().decode("utf-8"))


def check_freshness(base_url: str, symbols: tuple[str, ...]) -> dict:
    timeframes = ("5m", "15m", "1h", "1d")
    rows, problems = [], []
    for symbol in symbols:
        for timeframe in timeframes:
            try:
                chart = get_json(base_url, f"/api/chart?symbol={symbol}&timeframe={timeframe}&limit=200")
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
                rows.append({"symbol": symbol, "timeframe": timeframe, "state": "REQUEST_FAILED", "detail": str(exc)[:120]})
                problems.append(f"{symbol} {timeframe}: request failed ({str(exc)[:80]})")
                continue
            state = (chart.get("freshness_state") or {})
            name = state.get("state", "MISSING")
            row = {
                "symbol": symbol, "timeframe": timeframe, "state": name,
                "bars_behind": state.get("bars_behind"), "bars": len(chart.get("bars") or []),
                "provisional": len(chart.get("provisional_close_bars") or []),
                "latest_bar": (chart.get("bars") or [{}])[-1].get("timestamp") if chart.get("bars") else None,
            }
            rows.append(row)
            if name not in EXPECTED_FRESHNESS:
                problems.append(f"{symbol} {timeframe}: freshness {name} (bars_behind={row['bars_behind']})")
            if not row["bars"]:
                problems.append(f"{symbol} {timeframe}: no bars returned")
    return {"check": "freshness", "rows": rows, "problems": problems}


def check_provider_fields(base_url: str) -> dict:
    """Measures what the published snapshot actually knows, field by field, rather than
    assuming a provider still returns what it returned last month."""
    try:
        payload = get_json(base_url, "/api/feature-snapshot")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        return {"check": "provider", "problems": [f"request failed: {str(exc)[:120]}"], "coverage": {}}
    if payload.get("status") == "no_snapshot_published_yet":
        return {"check": "provider", "problems": ["no feature snapshot published yet -- run a scan first"], "coverage": {}}

    coverage = payload.get("field_coverage", {})
    problems = []
    for field in EXPECTED_BROAD_COVERAGE:
        ratio = (coverage.get(field) or {}).get("ratio")
        if ratio is None:
            problems.append(f"field {field!r} is missing from the snapshot registry entirely")
        elif ratio < BROAD_COVERAGE_FLOOR:
            problems.append(
                f"field {field!r} covers only {ratio:.1%} of rows (expected >= {BROAD_COVERAGE_FLOOR:.0%}) -- "
                "the provider payload may have changed, OR this snapshot was built from cached quotes "
                "predating a code change (quote rows cache for provider.cache_ttl_seconds): rescan with a "
                "fresh runtime root before concluding the provider changed")
    return {"check": "provider", "coverage": coverage, "row_count": payload.get("row_count"),
            "metadata": payload.get("metadata"), "problems": problems}


def print_provider(result: dict) -> None:
    coverage = result.get("coverage") or {}
    if not coverage:
        return
    print(f"rows in snapshot: {result.get('row_count'):,}" if result.get("row_count") else "")
    ranked = sorted(coverage.items(), key=lambda item: item[1]["ratio"])
    empty = [name for name, stats in ranked if stats["ratio"] == 0.0]
    print(f"{'FIELD':<26}{'COVERAGE':>10}{'ROWS':>12}")
    for name in EXPECTED_BROAD_COVERAGE:
        stats = coverage.get(name)
        if stats:
            print(f"{name:<26}{stats['ratio']:>9.1%}{stats['present']:>12,}")
    print(f"\nfields with zero coverage ({len(empty)}): {', '.join(empty) if empty else 'none'}")


def check_hotlists(base_url: str) -> dict:
    try:
        payload = get_json(base_url, "/api/hotlists")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        return {"check": "hotlists", "problems": [f"request failed: {str(exc)[:120]}"], "available": [], "unavailable": []}
    if payload.get("status") == "no_snapshot_published_yet":
        return {"check": "hotlists", "problems": ["no feature snapshot published yet -- run a scan first"],
                "available": [], "unavailable": []}
    lists = payload.get("lists", {})
    available = [(name, result.get("eligible_count", 0)) for name, result in lists.items() if result.get("status") == "ok"]
    unavailable = [(name, ", ".join(result.get("missing_capabilities") or [])) for name, result in lists.items()
                   if result.get("status") != "ok"]
    problems = [] if available else ["a snapshot is published but every hot list is unavailable"]
    return {"check": "hotlists", "snapshot_id": payload.get("snapshot_id"), "generated_at": payload.get("generated_at"),
            "available": available, "unavailable": unavailable, "problems": problems}


def print_freshness(result: dict) -> None:
    print(f"{'SYMBOL':<8}{'TF':<6}{'STATE':<22}{'BEHIND':>7}{'BARS':>7}{'PROV':>6}  LATEST BAR")
    for row in result["rows"]:
        print(f"{row['symbol']:<8}{row['timeframe']:<6}{row['state']:<22}"
              f"{str(row.get('bars_behind', '-')):>7}{str(row.get('bars', '-')):>7}"
              f"{str(row.get('provisional', '-')):>6}  {row.get('latest_bar') or '-'}")


def print_hotlists(result: dict) -> None:
    print(f"snapshot {result.get('snapshot_id')} generated {result.get('generated_at')}")
    print(f"\nAVAILABLE ({len(result['available'])}):")
    for name, count in result["available"]:
        print(f"  {name:<34}{count:>10,} eligible")
    print(f"\nUNAVAILABLE ({len(result['unavailable'])}):")
    for name, missing in result["unavailable"]:
        print(f"  {name:<34}needs {missing}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8765", help="running instance (default: %(default)s)")
    parser.add_argument("--check", choices=("all", "freshness", "provider", "hotlists"), default="all")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS), help="comma separated")
    parser.add_argument("--json", dest="json_path", help="also write the full report to this path")
    args = parser.parse_args()

    symbols = tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip())
    try:
        status = get_json(args.base_url, "/api/status", timeout=10)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        print(f"FAIL cannot reach {args.base_url}: {exc}")
        print("Start the app first (run.ps1), or pass --base-url.")
        return 1

    print(f"Market Radar {status.get('version')} at {args.base_url}")
    print(f"mode={status.get('mode')} session={status.get('market_session')} checked_at={datetime.now(timezone.utc).isoformat(timespec='seconds')}\n")

    results = []
    if args.check in ("all", "freshness"):
        print("== FRESHNESS ==")
        result = check_freshness(args.base_url, symbols)
        print_freshness(result)
        results.append(result)
        print()
    if args.check in ("all", "provider"):
        print("== SNAPSHOT FIELD COVERAGE ==")
        result = check_provider_fields(args.base_url)
        print_provider(result)
        results.append(result)
        print()
    if args.check in ("all", "hotlists"):
        print("== HOT LISTS ==")
        result = check_hotlists(args.base_url)
        if result.get("available") or result.get("unavailable"):
            print_hotlists(result)
        results.append(result)
        print()

    problems = [problem for result in results for problem in result.get("problems", [])]
    report = {"base_url": args.base_url, "status": status, "checked_at": datetime.now(timezone.utc).isoformat(),
              "results": results, "problems": problems}
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"report written to {args.json_path}")

    if problems:
        print(f"FAIL {len(problems)} problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("PASS every live check reported an expected state")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
