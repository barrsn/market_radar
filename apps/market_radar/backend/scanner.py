from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import Counter
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from statistics import fmean, median
from typing import Any, Callable

from .coverage_funnel import build_funnel
from .cross_section import breadth_snapshot, rs_ratings
from .data_contracts import build_symbol_masters, classification_coverage, is_derivative_listing
from .disposition import build_dispositions
from .feature_snapshot import FeatureSnapshotStore, build_snapshot
from .feature_store import apply_liquidity_tier, rank_and_filter_quotes
from .universe_spec import UniverseSpec, resolve_universe
from .indicators import percent_return
from .intraday import time_of_day_rvol
from .market_context import NASDAQ_SECTOR_ETF
from .data_quality import bar_quality_flags
from .filters import evaluate as evaluate_filter, parse_filter
from .market_calendar import data_lag, expected_latest_bar_end, freshness_seconds
from .schemas import ScanRequest, ScanState, iso_utc, parse_utc, utc_now, validate_scan_result
from .setups import SETUPS, SetupDefinition, build_custom_pack, get_setup

ProgressCallback = Callable[[dict[str, Any]], None]
NEAR_MISS_LIMIT = 12
# Nasdaq Trader lists warrants (.W), units (.U) and rights (.R) next to the shares; Yahoo
# quotes almost none of them. A missing quote there is expected, not a provider failure:
# measured 98 of 100 itemised quote_missing in a live full-market scan (2026-12-03), which
# made every full-market scan read PARTIAL.



def freshness_summary(rows: list[dict], exclusions: Counter, timeframe: str, as_of: str) -> dict:
    lagging = [row["bars_behind"] for row in rows if row.get("bars_behind")]
    stale = int(exclusions.get("stale_data", 0))
    latest = max((row["bar_end_ts"] for row in rows if row.get("bar_end_ts")), default=None)
    if not rows and not stale:
        state = "no_rows"
    elif stale or lagging:
        state = "partial" if rows and len(lagging) < len(rows) else "stale"
    else:
        state = "fresh"
    return {
        "state": state,
        "expected_bar_end": iso_utc(expected_latest_bar_end(timeframe, parse_utc(as_of))),
        "latest_bar_end": latest,
        "rows_lagging": len(lagging),
        "max_bars_behind": max(lagging, default=0),
        "stale_excluded": stale,
        "rule": "bars missing versus the NYSE calendar (holidays and early closes included)",
    }


def sector_summary(quote_rows: list[dict]) -> list[dict]:
    groups: dict[str, list[float]] = {}
    for row in quote_rows:
        sector = row.get("sector")
        change = row.get("change_percent")
        if sector and change is not None:
            groups.setdefault(str(sector), []).append(float(change))
    out = [
        {"sector": sector, "count": len(values), "median_change": round(median(values), 6), "advancers_pct": round(sum(v > 0 for v in values) / len(values), 4)}
        for sector, values in groups.items() if len(values) >= 5
    ]
    return sorted(out, key=lambda item: (-item["median_change"], item["sector"]))


class ScanEngine:
    def __init__(self, universes, providers, storage, app_version: str, config: dict, feature_snapshot_store: FeatureSnapshotStore | None = None,
                 close_history=None):
        self.universes = universes
        self.providers = providers
        self.storage = storage
        self.version = app_version
        self.config = config
        self.feature_snapshot_store = feature_snapshot_store
        # Optional whole-market daily-close tier (backend/close_history.py). Only ever used
        # for scans whose quotes came from Yahoo: provider `local` must never trigger a
        # network call, and Demo must never be mixed with live history.
        self.close_history = close_history

    # A snapshot built from a narrow universe must not replace a broad one: the hot lists, the
    # group ranking and market breadth all read the CURRENT snapshot, and a 68-symbol watchlist
    # scan once turned the sector table into "1/6 sectors" (2026-12-03). A narrower snapshot
    # replaces a broader one only once the broader one is this old.
    NARROW_SNAPSHOT_SHARE = 0.5
    BROAD_SNAPSHOT_MAX_AGE_SECONDS = 4 * 3600

    def _should_publish(self, symbol_count: int) -> tuple[bool, str]:
        current = self.feature_snapshot_store.current() if self.feature_snapshot_store is not None else None
        if current is None:
            return True, "no_snapshot_yet"
        if symbol_count >= self.NARROW_SNAPSHOT_SHARE * current.metadata.symbol_count:
            return True, "comparable_or_broader_universe"
        try:
            age = (utc_now() - parse_utc(current.metadata.created_at)).total_seconds()
        except ValueError:
            age = float("inf")
        if age > self.BROAD_SNAPSHOT_MAX_AGE_SECONDS:
            return True, "broader_snapshot_expired"
        return False, f"kept_broader_snapshot_{current.metadata.symbol_count}_symbols"

    def _build_snapshot(self, quote_rows, bars_by_symbol, provider: str, as_of: str, timeframe: str,
                        history, symbols, snapshot_id: str | None = None, require_history: bool = False):
        daily = history.closes_if_current(symbols) if history is not None else None
        ratings = history.market_ratings() if daily is not None else None
        if require_history and (daily is None or ratings is None):
            return None
        breadth = None
        if daily is not None:
            from .market_breadth import breadth_groups, breadth_universe
            breadth = history.market_breadth(breadth_universe(quote_rows), breadth_groups(quote_rows))
        return build_snapshot(quote_rows, bars_by_symbol, (provider,), as_of, timeframe, snapshot_id=snapshot_id,
                              daily_closes=daily, rs_ratings_by_lag=ratings["ratings"] if ratings else None,
                              history_session=ratings["session"] if ratings else None, market_breadth=breadth)

    def _publish_snapshot(self, quote_rows, bars_by_symbol, provider: str, as_of: str, timeframe: str, scan_id: str | None) -> dict:
        publish, reason = self._should_publish(len({row["symbol"] for row in quote_rows}))
        if not publish:
            return {"published": False, "reason": reason}
        history = self.close_history if provider == "yahoo" else None
        symbols = sorted({row["symbol"] for row in quote_rows} | {"SPY"}) if history is not None else []
        snapshot = self._build_snapshot(quote_rows, bars_by_symbol, provider, as_of, timeframe, history, symbols)
        self.feature_snapshot_store.publish(snapshot)
        outcome = {"published": True, "reason": reason, "snapshot_id": snapshot.metadata.snapshot_id,
                   "close_history": "used" if snapshot.groups is not None else ("not_applicable" if history is None else "loading")}
        if history is None or snapshot.groups is not None:
            return outcome
        published_id = snapshot.metadata.snapshot_id

        def republish() -> None:
            # Only upgrade the snapshot this scan published; a newer scan's snapshot wins.
            current = self.feature_snapshot_store.current()
            if current is None or current.metadata.snapshot_id != published_id:
                return
            upgraded = self._build_snapshot(quote_rows, bars_by_symbol, provider, as_of, timeframe, history, symbols,
                                            snapshot_id=f"{published_id}_h", require_history=True)
            if upgraded is not None:
                self.feature_snapshot_store.publish(upgraded)
                logging.getLogger(__name__).info("snapshot %s republished with close history", published_id)

        history.refresh_async(symbols, on_ready=republish)
        return outcome

    def new_scan_id(self) -> str:
        return f"scan_{utc_now().strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(6)}"

    @staticmethod
    def _emit(callback: ProgressCallback | None, stage: str, completed: int, total: int, message: str, **extra) -> None:
        if not callback:
            return
        percent = 0.0 if total <= 0 else round(min(1.0, completed / total) * 100.0, 2)
        callback({"stage": stage, "completed": completed, "total": total, "percent": percent, "message": message, **extra})

    @staticmethod
    def _eligible_pack_members(setup: SetupDefinition, timeframe: str) -> list[SetupDefinition]:
        if not setup.pack_members:
            return [setup]
        return [SETUPS[setup_id] for setup_id in setup.pack_members if timeframe in SETUPS[setup_id].supported_timeframes]

    @staticmethod
    def _evaluate_setup(setup: SetupDefinition, eligible: list[SetupDefinition], bars) -> tuple[SetupDefinition, Any]:
        if not setup.pack_members:
            return setup, setup.evaluator(bars, setup.thresholds)
        matches = []
        nearest = None
        for child in eligible:
            if len(bars) < child.required_history_bars:
                continue
            result = child.evaluator(bars, child.thresholds)
            if result.matched:
                matches.append((child, result))
            elif result.exclusion != "insufficient_history" and (nearest is None or (-result.quality, child.setup_id) < (-nearest[1].quality, nearest[0].setup_id)):
                nearest = (child, result)
        if not matches:
            from .schemas import SetupResult
            if nearest is None:
                return setup, SetupResult(False, "neutral", 0.0, {}, "no_pack_member_matched", "No setup in the opportunity pack matched")
            child, result = nearest
            evidence = {**result.evidence, "nearest_setup_id": child.setup_id, "nearest_exclusion": result.exclusion}
            return child, SetupResult(False, result.side, result.quality, evidence, "no_pack_member_matched", f"No pack member matched; closest was {child.display_name}")
        matches.sort(key=lambda item: (-item[1].quality, item[0].setup_id))
        child, result = matches[0]
        secondary = [item[0].setup_id for item in matches[1:4]]
        result.evidence = {
            **result.evidence,
            "matched_setup_id": child.setup_id,
            "matched_setup_version": child.setup_version,
            "matched_setup_category": child.category,
            "secondary_matches": secondary,
        }
        result.matched_setup_id = child.setup_id
        result.matched_setup_version = child.setup_version
        result.matched_setup_name = child.display_name
        result.matched_setup_category = child.category
        return child, result

    def _prepare_symbols(self, request: ScanRequest, spec: UniverseSpec, setup: SetupDefinition, universe: dict, cancel_event, progress_callback):
        symbols = list(dict.fromkeys(universe["symbols"]))
        unmatched_spec_symbols: list[str] = []
        if spec.symbols:
            catalog_set = set(symbols)
            unmatched_spec_symbols = sorted(set(spec.symbols) - catalog_set)
            symbols = [s for s in symbols if s in set(spec.symbols)]
        catalog_count = len(symbols)
        scanner_config = self.config["scanner"]
        local_provider = self.providers.get("local")
        local_available = bool(local_provider and getattr(local_provider, "available", False))
        local_symbols = local_provider.filter_available(symbols, request.timeframe) if local_available and hasattr(local_provider, "filter_available") else []
        local_complete = bool(catalog_count and len(local_symbols) == catalog_count)
        local_snapshot = bool(local_provider and getattr(local_provider, "has_quote_snapshot", False))
        tvremix_provider = self.providers.get("tvremix")
        tvremix_available = bool(tvremix_provider and getattr(tvremix_provider, "available", False))
        tvremix_symbols = tvremix_provider.filter_available(symbols, request.timeframe) if tvremix_available and hasattr(tvremix_provider, "filter_available") else []
        tvremix_complete = bool(catalog_count and len(tvremix_symbols) == catalog_count)
        direct_limit = int(scanner_config.get("max_direct_symbols", 500))
        if request.provider == "local":
            sweep_provider_id = "local"
        elif request.provider == "tvremix":
            sweep_provider_id = "tvremix"
        else:
            sweep_provider_id = "yahoo"
        sweep_provider = self.providers.get(sweep_provider_id)
        explicit_two_stage_supported = bool(
            sweep_provider
            and hasattr(sweep_provider, "fetch_quotes")
            and (sweep_provider_id != "local" or local_snapshot)
            and (sweep_provider_id != "tvremix" or tvremix_available)
        )
        use_two_stage = (request.scan_mode == "two_stage" and explicit_two_stage_supported) or (
            request.scan_mode == "auto"
            and request.provider in {"auto", "yahoo"}
            and catalog_count > direct_limit
            and hasattr(self.providers.get("yahoo"), "fetch_quotes")
            and not (request.provider == "auto" and (tvremix_complete or local_complete))
        )
        if request.provider == "demo":
            use_two_stage = False

        failures: list[dict] = []
        if request.provider == "local" and request.scan_mode == "two_stage" and not local_snapshot:
            failures.append({"symbol": "*", "code": "local_quote_snapshot_missing", "message": "Falling back to local direct scan because no local quote snapshot is available"})
        quotes: list[dict] = []
        prefilter_meta: dict[str, Any] = {"applied": False, "hint": setup.prefilter_hint}
        if use_two_stage:
            self._emit(progress_callback, "market_sweep", 0, catalog_count, "Loading full-market quote snapshot")
            sweep_provider = self.providers[sweep_provider_id]
            quotes, quote_failures = sweep_provider.fetch_quotes(
                symbols,
                cancel_event,
                lambda completed, total: self._emit(progress_callback, "market_sweep", completed, total, f"Market sweep {completed}/{total}"),
            )
            not_quoted = [f for f in quote_failures if f.get("code") == "quote_missing" and is_derivative_listing(f.get("symbol", ""))]
            quote_failures = [f for f in quote_failures if not (f.get("code") == "quote_missing" and is_derivative_listing(f.get("symbol", "")))]
            derivative_not_quoted = len(not_quoted)
            if len(quote_failures) > 100:
                failures.extend(quote_failures[:100])
                failures.append({"symbol": "*", "code": "quote_failures_truncated", "message": f"{len(quote_failures) - 100} additional quote failures omitted from detail"})
            else:
                failures.extend(quote_failures)
            # market_coverage (below) and classification_coverage stay defined over the FULL
            # sweep, before any liquidity-tier narrowing: "the provider gave us no quote" (a
            # NO_DATA symbol) and "the liquidity tier excluded this symbol" (an EXCLUDED symbol)
            # are different states and must not be conflated into one shrunken denominator.
            quote_by_symbol = {row["symbol"]: row for row in quotes}
            tiered_quotes = apply_liquidity_tier(quotes, spec.liquidity_limit) if spec.liquidity_limit else quotes
            # Symbols the liquidity tier cut never reach rank_and_filter_quotes, so they need
            # their own explicit disposition here -- otherwise they would be silently
            # unaccounted for (neither selected, nor a rejection_counts reason, nor a
            # failure), breaking the exhaustive catalog-symbol partition build_dispositions
            # relies on downstream.
            tier_excluded_count = 0
            tier_excluded_samples: list[str] = []
            if spec.liquidity_limit:
                kept_ids = {row["symbol"] for row in tiered_quotes}
                tier_excluded_count = len(quotes) - len(tiered_quotes)
                tier_excluded_samples = [row["symbol"] for row in quotes if row["symbol"] not in kept_ids][:20]
            # require_classified is a pre-pass, not a 4th allowed_* parameter to
            # rank_and_filter_quotes: that keeps the function's signature (and the bit-for-bit
            # stdlib/Polars parity contract in tests/test_feature_store_parity.py) untouched.
            unclassified_excluded = 0
            unclassified_samples: list[str] = []
            if spec.require_classified:
                masters_for_pass = build_symbol_masters(tiered_quotes, sweep_provider_id)
                keep_symbols = set()
                for master in masters_for_pass:
                    flags = master.coverage_flags()
                    if all(flags.get(dim, False) for dim in spec.require_classified):
                        keep_symbols.add(master.symbol)
                    elif len(unclassified_samples) < 20:
                        unclassified_samples.append(master.symbol)
                unclassified_excluded = len(tiered_quotes) - len(keep_symbols)
                tiered_quotes = [row for row in tiered_quotes if row["symbol"] in keep_symbols]
            allowed_quote_types = spec.allowed_quote_types(list(scanner_config.get("allowed_quote_types", ["EQUITY", "ETF"])))
            allowed_sectors = spec.allowed_sectors
            allowed_industries = spec.allowed_industries
            allowed_exchanges = spec.allowed_exchanges
            filtered, rejection_counts, rejection_samples, prefilter_backend = rank_and_filter_quotes(
                tiered_quotes, setup.prefilter_hint, spec.min_price, spec.max_price,
                spec.min_avg_volume, spec.min_dollar_volume, allowed_quote_types,
                allowed_sectors, allowed_industries, allowed_exchanges,
            )
            if unclassified_excluded:
                rejection_counts["unclassified"] = rejection_counts.get("unclassified", 0) + unclassified_excluded
                rejection_samples["unclassified"] = unclassified_samples
            if tier_excluded_count:
                rejection_counts["liquidity_tier_excluded"] = rejection_counts.get("liquidity_tier_excluded", 0) + tier_excluded_count
                rejection_samples["liquidity_tier_excluded"] = tier_excluded_samples
            selected_quotes = filtered[: request.max_candidates]
            selected = [row["symbol"] for row in selected_quotes]
            if not selected:
                fallback_count = min(request.max_candidates, direct_limit, catalog_count)
                selected = symbols[:fallback_count]
                failures.append({"symbol": "*", "code": "market_sweep_fallback", "message": "Batch quote sweep unavailable or returned no eligible symbols; using deterministic direct fallback"})
                scope = "fallback_direct"
                prefiltered_count = catalog_count
            else:
                scope = "full_market_two_stage"
                prefiltered_count = len(filtered)
            # SymbolMaster (backend/data_contracts.py) is the canonical classification type;
            # coverage is computed from it, not from ad-hoc `row.get("sector")` checks, so every
            # caller sees the same sector/industry/exchange/security_type coverage definition.
            symbol_masters = build_symbol_masters(quotes, sweep_provider_id)
            prefilter_meta = {
                "derivative_not_quoted": derivative_not_quoted,
                "applied": True,
                "hint": setup.prefilter_hint,
                "backend": prefilter_backend,
                "quotes_received": len(quotes),
                "liquidity_tier": {
                    "requested": spec.liquidity_limit,
                    "universe_before_tier": len(quotes),
                    "universe_after_tier": len(tiered_quotes),
                } if spec.liquidity_limit else None,
                "eligible_after_liquidity": len(filtered),
                "candidate_limit": request.max_candidates,
                "allowed_quote_types": sorted(allowed_quote_types),
                "allowed_sectors": sorted(allowed_sectors),
                "allowed_industries": sorted(allowed_industries),
                "allowed_exchanges": sorted(allowed_exchanges),
                "classification_coverage": classification_coverage(symbol_masters),
                "rejection_counts": dict(sorted(rejection_counts.items())),
                "rejection_samples": {key: value for key, value in sorted(rejection_samples.items())},
                "selected_quote_snapshot": selected_quotes[: min(100, len(selected_quotes))],
            }
            quote_sources = {str(row.get("quote_source") or "") for row in quotes}
            resolved = resolve_universe(spec, universe, scan_scope_supports_sweep=True, quote_sources=quote_sources)
            prefilter_meta["universe_spec"] = resolved.to_dict()
            prefilter_meta["observed_exchanges"] = sorted({row["exchange"] for row in quotes if row.get("exchange")})
            if unmatched_spec_symbols:
                prefilter_meta["unmatched_spec_symbols"] = unmatched_spec_symbols[:50]
            market_coverage = len(quote_by_symbol) / catalog_count if catalog_count else 0.0
            quotable = catalog_count - prefilter_meta.get("derivative_not_quoted", 0)
            prefilter_meta["quotable_coverage"] = round(len(quote_by_symbol) / quotable, 6) if quotable > 0 else 0.0
            return symbols, selected, prefiltered_count, market_coverage, scope, failures, quotes, prefilter_meta

        if request.provider == "tvremix":
            cap = min(len(tvremix_symbols), int(scanner_config.get("max_local_symbols", 10000)))
            selected = tvremix_symbols[:cap]
            missing = catalog_count - len(tvremix_symbols)
            if missing:
                failures.append({"symbol": "*", "code": "tvremix_catalog_gap", "message": f"TVREMIX MCP snapshots cover {len(tvremix_symbols)}/{catalog_count} catalog symbols at {request.timeframe}"})
            if cap < len(tvremix_symbols):
                failures.append({"symbol": "*", "code": "direct_scan_cap", "message": f"TVREMIX direct scan capped at {cap} symbols"})
        elif request.provider == "local":
            cap = min(len(local_symbols), int(scanner_config.get("max_local_symbols", 10000)))
            selected = local_symbols[:cap]
            missing = catalog_count - len(local_symbols)
            if missing:
                failures.append({"symbol": "*", "code": "local_catalog_gap", "message": f"Local data is available for {len(local_symbols)}/{catalog_count} catalog symbols at {request.timeframe}"})
            if cap < len(local_symbols):
                failures.append({"symbol": "*", "code": "direct_scan_cap", "message": f"Local direct scan capped at {cap} symbols"})
        elif request.provider == "auto" and tvremix_complete:
            cap = min(catalog_count, int(scanner_config.get("max_local_symbols", 10000)))
            selected = tvremix_symbols[:cap]
            if cap < catalog_count:
                failures.append({"symbol": "*", "code": "direct_scan_cap", "message": f"TVREMIX direct scan capped at {cap} symbols"})
        elif request.provider == "auto" and local_complete:
            cap = min(catalog_count, int(scanner_config.get("max_local_symbols", 10000)))
            selected = local_symbols[:cap]
            if cap < catalog_count:
                failures.append({"symbol": "*", "code": "direct_scan_cap", "message": f"Local direct scan capped at {cap} symbols"})
        else:
            cap = min(catalog_count, int(scanner_config.get("max_direct_symbols", 500)))
            selected = symbols[:cap]
            if cap < catalog_count:
                failures.append({"symbol": "*", "code": "direct_scan_cap", "message": f"Direct scan capped at {cap} symbols; use two-stage mode or snapshot bulk data"})
        market_coverage = len(selected) / catalog_count if catalog_count else 0.0
        resolved = resolve_universe(spec, universe, scan_scope_supports_sweep=False, quote_sources=set())
        prefilter_meta["universe_spec"] = resolved.to_dict()
        if unmatched_spec_symbols:
            prefilter_meta["unmatched_spec_symbols"] = unmatched_spec_symbols[:50]
        return symbols, selected, catalog_count, market_coverage, "direct_detail", failures, quotes, prefilter_meta

    def run(self, request: ScanRequest, cancel_event: threading.Event, scan_id: str | None = None, progress_callback: ProgressCallback | None = None):
        setup = build_custom_pack(request.setup_ids) if request.setup_ids else get_setup(request.setup_id)
        if request.timeframe not in setup.supported_timeframes:
            raise ValueError("setup does not support timeframe")
        universe = self.universes.get(request.universe_id)
        eligible_setups = self._eligible_pack_members(setup, request.timeframe)
        if not eligible_setups:
            raise ValueError("setup pack has no members for timeframe")
        required_history = max(item.required_history_bars for item in eligible_setups)
        decision_window = max(item.decision_window_bars for item in eligible_setups)
        as_of = request.as_of or iso_utc(utc_now())
        scan_id = scan_id or self.new_scan_id()
        created = iso_utc(utc_now())
        started = time.monotonic()
        exclusions = Counter()
        exclusion_details: list[dict] = []
        rows: list[dict] = []
        bars_by_symbol: dict[str, list] = {}
        provider_success = Counter()
        provider_receipts: dict[str, dict] = {}

        # One canonical UniverseSpec regardless of how the caller expressed universe
        # selection: an explicit `universe` object (already validated/materialized by
        # ScanRequest.from_dict) reconstructs the full spec including fields with no legacy
        # scalar equivalent (symbols/security_types/require_classified/...); a request built
        # from plain legacy scalars (the API's older shape, or a test constructing
        # ScanRequest directly) derives an equivalent spec from those scalars.
        spec = UniverseSpec.from_dict(request.universe) if request.universe else UniverseSpec.from_request(request)
        symbols, selected, prefiltered_count, market_coverage, scan_scope, failures, quote_rows, prefilter_meta = self._prepare_symbols(
            request, spec, setup, universe, cancel_event, progress_callback
        )
        quote_by_symbol = {row["symbol"]: row for row in quote_rows}
        max_workers = int(self.config["scanner"].get("max_workers", 12))
        snapshot_direct = scan_scope == "direct_detail" and request.provider in {"local", "tvremix", "auto"} and any(
            provider and getattr(provider, "available", False)
            for provider in (self.providers.get("tvremix"), self.providers.get("local"))
        )
        deadline_key = "local_scan_deadline_seconds" if snapshot_direct else "scan_deadline_seconds"
        deadline = float(self.config["scanner"].get(deadline_key, 300 if snapshot_direct else 60))
        symbol_timeout = float(self.config["scanner"].get("symbol_timeout_seconds", 12))
        filter_clauses = parse_filter(request.filter_expression)
        near_misses: list[dict] = []
        self._emit(progress_callback, "detail_scan", 0, len(selected), f"Evaluating {len(selected)} detailed candidates")

        def evaluate(symbol):
            symbol_started = time.monotonic()
            if cancel_event.is_set():
                raise RuntimeError("cancelled")
            if request.provider == "auto":
                order = []
                tvremix = self.providers.get("tvremix")
                local = self.providers.get("local")
                if tvremix and getattr(tvremix, "available", False):
                    order.append("tvremix")
                if local and getattr(local, "available", False):
                    order.append("local")
                alpaca = self.providers.get("alpaca")
                if alpaca and getattr(alpaca, "available", False):
                    order.append("alpaca")
                order.append("yahoo")
                if request.universe_id == "demo":
                    order.append("demo")
            else:
                order = [request.provider]
            last = None
            bars = None
            used = None
            for provider_id in order:
                provider = self.providers.get(provider_id)
                if provider is None:
                    continue
                try:
                    bars = provider.fetch_bars(symbol, request.timeframe, as_of, required_history, cancel_event)
                    used = provider_id
                    break
                except Exception as exc:
                    last = exc
            if bars is None:
                raise RuntimeError(str(last or "provider unavailable"))
            provider_metadata = provider.metadata(symbol, request.timeframe) if hasattr(provider, "metadata") else None
            elapsed = time.monotonic() - symbol_started
            if elapsed > symbol_timeout:
                raise TimeoutError(f"symbol_timeout:{symbol_timeout}s")
            latest = bars[-1]
            avg_volume = fmean(bar.volume for bar in bars[-20:])
            price = latest.close
            dollar_volume = price * avg_volume
            if avg_volume < request.min_avg_volume:
                return {"symbol": symbol, "exclusion": "low_liquidity", "avg_volume": avg_volume, "provider": used, "provider_metadata": provider_metadata, "bars": bars}
            if dollar_volume < request.min_dollar_volume:
                return {"symbol": symbol, "exclusion": "low_dollar_volume", "dollar_volume": dollar_volume, "provider": used, "provider_metadata": provider_metadata, "bars": bars}
            if not request.min_price <= price <= request.max_price:
                return {"symbol": symbol, "exclusion": "price_out_of_range", "price": price, "provider": used, "provider_metadata": provider_metadata, "bars": bars}
            latest_dt = parse_utc(latest.timestamp)
            freshness = freshness_seconds(latest_dt, parse_utc(as_of))
            # Staleness is measured in missing bars against the NYSE calendar, so nights,
            # weekends and holidays do not make a complete feed look stale.
            lag = data_lag(latest_dt, request.timeframe, parse_utc(as_of))
            tolerance = int(self.config["scanner"].get("stale_bars_tolerance", {}).get(request.timeframe, 1))
            if spec.exclude_stale and lag["bars_behind"] > tolerance and used not in {"demo", "local"}:
                return {"symbol": symbol, "exclusion": "stale_data", "freshness": freshness, "bars_behind": lag["bars_behind"], "provider": used, "provider_metadata": provider_metadata, "bars": bars}
            matched_setup, result = self._evaluate_setup(setup, eligible_setups, bars)
            return {
                "symbol": symbol,
                "result": result,
                "matched_setup": matched_setup,
                "provider": used,
                "bars": bars,
                "provider_metadata": provider_metadata,
                "avg_volume": avg_volume,
                "dollar_volume": dollar_volume,
                "freshness": freshness,
                "lag": lag,
                "elapsed_ms": round(elapsed * 1000, 2),
            }

        executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="market-radar")
        future_map = {executor.submit(evaluate, symbol): symbol for symbol in selected}
        scanned = 0
        scanned_symbols: set[str] = set()
        cancelled = False
        try:
            for future in as_completed(future_map, timeout=deadline):
                symbol = future_map[future]
                if cancel_event.is_set():
                    cancelled = True
                    break
                scanned += 1
                scanned_symbols.add(symbol)
                try:
                    item = future.result()
                    provider_success[item["provider"]] += 1
                    bars_by_symbol[symbol] = item["bars"]
                    if item.get("provider_metadata"):
                        provider_receipts[f"{symbol}:{request.timeframe}"] = item["provider_metadata"]
                    if item.get("exclusion"):
                        code = item["exclusion"]
                        exclusions[code] += 1
                        detail = {"symbol": symbol, "code": code}
                        for key in ("avg_volume", "dollar_volume", "freshness", "price", "bars_behind"):
                            if key in item:
                                detail[key] = round(float(item[key]), 6)
                        exclusion_details.append(detail)
                    else:
                        result = item["result"]
                        if not result.matched:
                            code = result.exclusion or "not_matched"
                            exclusions[code] += 1
                            exclusion_details.append({"symbol": symbol, "code": code, "evidence": result.evidence, "explanation": result.explanation})
                            if code != "insufficient_history":
                                near_misses.append({
                                    "symbol": symbol,
                                    "setup_id": item["matched_setup"].setup_id,
                                    "setup_name": item["matched_setup"].display_name,
                                    "setup_quality": result.quality,
                                    "code": code,
                                    "failed_rules": sorted(key for key, value in result.evidence.items() if value is False),
                                    "explanation": result.explanation,
                                })
                        else:
                            bars = item["bars"]
                            latest = bars[-1]
                            matched_setup = item["matched_setup"]
                            evidence = result.evidence
                            change_1 = evidence.get("change_1")
                            relative_volume = evidence.get("relative_volume")
                            price = float(evidence.get("price") or latest.close)
                            dollar_volume = float(evidence.get("dollar_volume") or item["dollar_volume"])
                            row = {
                                "symbol": symbol,
                                "bar_timestamp": latest.timestamp,
                                "event_start_ts": bars[-min(matched_setup.decision_window_bars, len(bars))].timestamp,
                                "decision_ts": latest.timestamp,
                                "setup_side": result.side,
                                "setup_quality": result.quality,
                                "setup_quality_type": "heuristic_score",
                                "research_eligible": bool(universe.get("point_in_time", False) and item["provider"] not in {"demo"}),
                                "is_partial_bar": False,
                                "data_quality": "demo" if item["provider"] == "demo" else "local" if item["provider"] == "local" else "tvremix_mcp_snapshot" if item["provider"] == "tvremix" else "good",
                                "required_history_bars": matched_setup.required_history_bars,
                                "evidence": evidence,
                                "explanation": result.explanation,
                                "provider": item["provider"],
                                "avg_volume_20": round(item["avg_volume"], 2),
                                "data_provenance": item.get("provider_metadata"),
                                "price": round(price, 4),
                                "change_1": None if change_1 is None else round(float(change_1), 6),
                                "relative_volume": None if relative_volume is None else round(float(relative_volume), 4),
                                "dollar_volume": round(dollar_volume, 2),
                                "matched_setup_id": result.matched_setup_id or matched_setup.setup_id,
                                "matched_setup_version": result.matched_setup_version or matched_setup.setup_version,
                                "matched_setup_name": result.matched_setup_name or matched_setup.display_name,
                                "matched_setup_category": result.matched_setup_category or matched_setup.category,
                                "quote_snapshot": quote_by_symbol.get(symbol),
                                "bar_end_ts": iso_utc(item["lag"]["latest_bar_end"]),
                                "bars_behind": item["lag"]["bars_behind"],
                            }
                            rows.append(row)
                except Exception as exc:
                    message = str(exc)
                    if message.startswith("insufficient_history"):
                        # Too young for this setup: an exclusion with its reason, not a failure.
                        exclusions["insufficient_history"] += 1
                        exclusion_details.append({"symbol": symbol, "code": "insufficient_history", "message": message[:80]})
                    elif isinstance(exc, TimeoutError) or message.startswith("symbol_timeout:"):
                        code = "symbol_timeout"
                    elif "429" in message or "rate_limited" in message:
                        code = "rate_limited"
                    elif "provider_unavailable" in message or "provider_circuit_open" in message:
                        code = "provider_unavailable"
                    elif "insufficient_history" in message:
                        code = "insufficient_history"
                    elif "local_symbol_missing" in message:
                        code = "local_symbol_missing"
                    elif "tvremix_snapshot" in message:
                        code = "tvremix_snapshot_missing"
                    elif message == "cancelled":
                        code = "cancelled"
                    else:
                        code = "symbol_failed"
                    if not message.startswith("insufficient_history"):
                        failures.append({"symbol": symbol, "code": code, "message": message[:300]})
                self._emit(progress_callback, "detail_scan", scanned, len(selected), f"Evaluated {scanned}/{len(selected)} candidates", matched=len(rows))
        except FuturesTimeoutError:
            failures.append({"symbol": "*", "code": "scan_deadline_exceeded", "message": f"deadline {deadline}s exceeded"})
        finally:
            if cancel_event.is_set():
                cancelled = True
            for future in future_map:
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)

        rs_by_symbol, rs_meta = rs_ratings(bars_by_symbol)
        breadth = breadth_snapshot(bars_by_symbol)
        # Whole-market rating from the close-history tier, Yahoo rows only (never for
        # local/demo data). `rs_rating` above stays the scan-relative rank it always was.
        market_ratings = self.close_history.market_ratings() if self.close_history is not None else None
        market_now = (market_ratings or {}).get("ratings", {}).get(0, {})
        rs_meta["market_rating"] = {
            "field": "rs_rating_market",
            "status": "ok" if market_ratings else "unavailable",
            "session": market_ratings["session"] if market_ratings else None,
            "rated_symbols": len(market_now),
            "scope": "whole market, Yahoo daily-close history tier" if market_ratings else None,
        }
        for row in rows:
            rs = rs_by_symbol.get(row["symbol"], {})
            row["rs_rating_market"] = market_now.get(row["symbol"]) if row.get("provider") == "yahoo" else None
            row["rs_rating"] = rs.get("rs_rating")
            row["rs_score"] = rs.get("rs_score")
            row["rs_change_5"] = rs.get("rs_change_5")
            row["rs_change_20"] = rs.get("rs_change_20")
            flags = bar_quality_flags(bars_by_symbol[row["symbol"]], request.timeframe)
            if row["provider"] == "demo":
                flags.append("DEMO")
            row["dq_flags"] = flags
            quote = row.get("quote_snapshot") or {}
            row["sector"] = quote.get("sector")
            row["industry"] = quote.get("industry")
            row["sector_etf"] = NASDAQ_SECTOR_ETF.get(row["sector"] or "")
            closes = [bar.close for bar in bars_by_symbol[row["symbol"]]]
            row["return_5"] = None if percent_return(closes, 5) is None else round(percent_return(closes, 5), 6)
            row["return_20"] = None if percent_return(closes, 20) is None else round(percent_return(closes, 20), 6)
            row["spark"] = [round(value, 4) for value in closes[-30:]]
            tod = time_of_day_rvol(bars_by_symbol[row["symbol"]]) if request.timeframe in ("5m", "15m") else None
            row["tod_rvol"] = tod["tod_rvol"] if tod else None
        raw_match_count = len(rows)
        filter_excluded = 0
        if filter_clauses:
            kept = []
            for row in rows:
                failed = evaluate_filter(filter_clauses, row)
                if failed:
                    filter_excluded += 1
                    exclusions["filter_not_met"] += 1
                    exclusion_details.append({"symbol": row["symbol"], "code": "filter_not_met", "failed_filters": failed})
                else:
                    kept.append(row)
            rows = kept
        near_misses.sort(key=lambda item: (-float(item["setup_quality"]), item["symbol"]))
        for item in near_misses[:NEAR_MISS_LIMIT]:
            item["rs_rating"] = rs_by_symbol.get(item["symbol"], {}).get("rs_rating")

        numeric_desc = {"setup_quality", "avg_volume_20", "dollar_volume", "price", "change_1", "relative_volume", "rs_rating", "rs_rating_market"}
        sort_key = request.sort_by
        # Ties used to fall through to the ticker, so among equal setup_quality scores (the
        # score saturates at 100) "AAPL" outranked "ZS" for no reason but the alphabet. Ties
        # now go to whole-market RS, then liquidity; the ticker is only the final, stable key.
        def tie_break(row):
            market_rs = row.get("rs_rating_market")
            dollar_volume = row.get("dollar_volume")
            return (market_rs is None, -(float(market_rs) if market_rs is not None else 0.0),
                    dollar_volume is None, -(float(dollar_volume) if dollar_volume is not None else 0.0), row["symbol"])

        if sort_key == "symbol":
            rows.sort(key=lambda row: row["symbol"])
        elif sort_key in numeric_desc:
            rows.sort(key=lambda row: (row.get(sort_key) is None, -(float(row[sort_key])) if row.get(sort_key) is not None else 0.0,
                                       -float(row["setup_quality"]), *tie_break(row)))
        else:
            rows.sort(key=lambda row: (-float(row["setup_quality"]), *tie_break(row)))
        rows = rows[: request.result_limit]
        effective_provider = "mixed" if len(provider_success) > 1 else next(iter(provider_success), request.provider)
        resolved_universe = prefilter_meta.get("universe_spec") or {}
        requested_but_not_applicable = [c["field"] for c in resolved_universe.get("capabilities", []) if c["status"] == "not_applicable"]
        coverage_for_status = prefilter_meta.get("quotable_coverage", market_coverage)
        incomplete = bool(failures or scanned < len(selected) or coverage_for_status < 0.999 or requested_but_not_applicable)
        if prefilter_meta.get("derivative_not_quoted"):
            exclusions["derivative_not_quoted"] += prefilter_meta["derivative_not_quoted"]
        status = "cancelled" if cancelled else "partial" if incomplete else "completed"
        # A quote with no change figure is unknown, not unchanged: counting it as 0.0
        # would pad the "unchanged" bucket with symbols nobody measured.
        quote_changes = [float(row["change_percent"]) for row in quote_rows if row.get("change_percent") is not None]
        market_summary = {
            "quote_count": len(quote_rows),
            "change_known_count": len(quote_changes),
            "advancers": sum(value > 0 for value in quote_changes),
            "decliners": sum(value < 0 for value in quote_changes),
            "unchanged": sum(value == 0 for value in quote_changes),
            "median_change": round(median(quote_changes), 6) if quote_changes else None,
            "average_change": round(fmean(quote_changes), 6) if quote_changes else None,
            "quote_sources": dict(Counter(str(row.get("quote_source") or "provider") for row in quote_rows)),
            "sectors": sector_summary(quote_rows),
        }
        matched_symbols = {row["symbol"] for row in rows}
        disposition_counts, disposition_samples, disposition_records = build_dispositions(
            catalog_symbols=symbols, selected_symbols=selected, scanned_symbols=scanned_symbols,
            matched_symbols=matched_symbols, rejection_counts=prefilter_meta.get("rejection_counts", {}),
            rejection_samples=prefilter_meta.get("rejection_samples", {}), exclusion_details=exclusion_details,
            failures=failures, rows=rows,
        )
        coverage_funnel = build_funnel(
            result_counts={"catalog_count": len(symbols), "prefiltered_count": prefiltered_count,
                            "selected_count": len(selected), "scanned_count": scanned, "matched_count": len(rows)},
            disposition_counts=disposition_counts, scan_scope=scan_scope,
            quotes_received=prefilter_meta.get("quotes_received"), liquidity_tier=prefilter_meta.get("liquidity_tier"),
            history_available_count=len(bars_by_symbol), raw_match_count=raw_match_count,
            notes=[item["code"] for item in failures if item.get("symbol") == "*"],
        )
        result = {
            "schema_version": "1.3.0",
            "scan_id": scan_id,
            "status": status,
            "created_at": created,
            "as_of": as_of,
            "app_version": self.version,
            "provider": effective_provider,
            "provider_counts": dict(provider_success),
            "timeframe": request.timeframe,
            "setup_id": setup.setup_id,
            "setup_version": setup.setup_version,
            "universe_id": request.universe_id,
            "universe_source_status": universe.get("source_status"),
            "universe_catalog_quality": universe.get("catalog_quality"),
            "point_in_time_universe": bool(universe.get("point_in_time", False)),
            "partial_bar_policy": "excluded",
            "scan_scope": scan_scope,
            "coverage_disclosure": "Two-stage scans cover the catalog with quote snapshots, then evaluate full OHLCV setup logic only on the selected shortlist." if scan_scope == "full_market_two_stage" else "Direct scans evaluate full OHLCV setup logic on the selected symbols.",
            "catalog_count": len(symbols),
            "prefiltered_count": prefiltered_count,
            "selected_count": len(selected),
            "scanned_count": scanned,
            "raw_match_count": raw_match_count,
            "matched_count": len(rows),
            "coverage_ratio": round(scanned / len(selected), 6) if selected else 0.0,
            "market_coverage_ratio": round(market_coverage, 6),
            "failures": sorted(failures, key=lambda item: (item["symbol"], item["code"])),
            "exclusions": dict(sorted(exclusions.items())),
            "exclusion_details": sorted(exclusion_details, key=lambda item: (item["symbol"], item["code"])),
            "rows": rows,
            "duration_ms": round((time.monotonic() - started) * 1000, 2),
            "market_summary": market_summary,
            "breadth": breadth,
            "data_freshness": freshness_summary(rows, exclusions, request.timeframe, as_of),
            "relative_strength": rs_meta,
            "filter": {
                "expression": request.filter_expression,
                "clauses": [clause.text() for clause in filter_clauses],
                "excluded_count": filter_excluded,
                "post_filter_match_count": raw_match_count - filter_excluded,
            },
            "near_misses": near_misses[:NEAR_MISS_LIMIT],
            "prefilter": prefilter_meta,
            "universe_spec": resolved_universe,
            "disposition_counts": disposition_counts,
            "disposition_samples": disposition_samples,
            "dispositions": disposition_records,
            "coverage_funnel": coverage_funnel,
            "provenance": {
                "application": "market_radar",
                "application_version": self.version,
                "setup_config": "configs/setups.json",
                "universe_config": "configs/universes.json",
                "setup_definition": setup.public_dict(),
                "eligible_pack_members": [item.public_dict() for item in eligible_setups] if setup.pack_members else [],
                "request": request.__dict__,
                "determinism": {
                    "stable_sort": True,
                    "partial_bars_excluded": True,
                    "warmup_separate_from_decision_window": True,
                    "prefilter_tie_breaker": "symbol_ascending",
                },
                "outcome_data_included": False,
                "future_data_included": False,
                "provider_snapshot_receipts": dict(sorted(provider_receipts.items())),
            },
        }
        if request.provider == "auto" and request.universe_id != "demo" and not cancelled and not provider_success:
            self._emit(progress_callback, "demo_fallback", 0, 24, "Live providers unavailable; starting deterministic Demo fallback")
            fallback_request = ScanRequest(
                setup_id=request.setup_id,
                timeframe=request.timeframe,
                universe_id="demo",
                provider="demo",
                result_limit=request.result_limit,
                min_avg_volume=0.0,
                sort_by=request.sort_by,
                as_of=request.as_of,
                scan_mode="direct",
                max_candidates=min(max(request.max_candidates, 24), 1000),
                min_price=0.0,
                max_price=request.max_price,
                min_dollar_volume=0.0,
                filter_expression=request.filter_expression,
            )
            fallback_result, fallback_bars = self.run(fallback_request, cancel_event, scan_id, progress_callback)
            fallback_result["status"] = "partial"
            fallback_result["fallback"] = {
                "mode": "automatic_demo",
                "reason": "live_provider_unavailable",
                "requested_provider": request.provider,
                "requested_universe_id": request.universe_id,
                "requested_scan_mode": request.scan_mode,
            }
            fallback_result["failures"] = sorted([
                *fallback_result["failures"],
                {"symbol": "*", "code": "automatic_demo_fallback", "message": "Live market data was unavailable; deterministic Demo data is shown instead"},
            ], key=lambda item: (item["symbol"], item["code"]))
            fallback_result["provenance"]["requested_live_request"] = request.__dict__
            fallback_result["provenance"]["automatic_demo_fallback"] = True
            validate_scan_result(fallback_result)
            self.storage.save_result(fallback_result)
            return fallback_result, fallback_bars

        swept_the_catalog = scan_scope in ("full_market_two_stage", "fallback_direct")
        # A catalog sweep always publishes. A narrower scan publishes only when nothing
        # has been published yet, so it can never replace a real full-market snapshot
        # with a tiny one -- but a session that only ever runs narrow scans (demo mode,
        # where every scan is direct_detail) still gets a snapshot instead of a Hot Lists
        # panel permanently stuck on "no snapshot published yet".
        if self.feature_snapshot_store is not None and (swept_the_catalog or self.feature_snapshot_store.current() is None):
            # Reuses this scan's own quote sweep + detail-scanned bars -- zero extra
            # provider calls.
            try:
                result["provenance"]["feature_snapshot"] = self._publish_snapshot(quote_rows, bars_by_symbol, effective_provider, as_of, request.timeframe, scan_id)
            except Exception:  # snapshot publication must never break the scan itself
                logging.getLogger(__name__).exception("feature_snapshot publish failed for scan %s", scan_id)

        validate_scan_result(result)
        self.storage.save_result(result)
        self._emit(progress_callback, "completed", scanned, len(selected), f"Completed with {len(rows)} matches", matched=len(rows))
        return result, bars_by_symbol


    def run_timeframes(self, request: ScanRequest, cancel_event, scan_id: str | None = None,
                       progress_callback: ProgressCallback | None = None):
        """Runs one real scan per requested timeframe and returns a merged view.

        Each timeframe produces a complete, individually-validated and individually-saved
        scan result -- this method never fabricates a single scan that did not happen, so
        counts, dispositions and the coverage funnel keep meaning exactly what they mean
        for one timeframe. The merged document adds a cross-timeframe ranking on top and
        keeps every per-timeframe result under `timeframe_results`.

        The repeated catalog quote sweep is served from the provider cache after the
        first timeframe (`provider.cache_ttl_seconds`), so the extra cost is the detailed
        bar fetch per timeframe, which is genuinely different data.
        """
        timeframes = list(dict.fromkeys(request.timeframes or [request.timeframe]))
        scan_id = scan_id or self.new_scan_id()
        started = time.monotonic()
        results: dict[str, dict] = {}
        bars_by_timeframe: dict[str, dict] = {}
        failures: list[dict] = []

        for index, timeframe in enumerate(timeframes):
            if cancel_event and cancel_event.is_set():
                break
            self._emit(progress_callback, "timeframe", index, len(timeframes),
                       f"Scanning {timeframe} ({index + 1} of {len(timeframes)})", timeframe=timeframe)
            leg = replace(request, timeframe=timeframe, timeframes=None)
            try:
                result, bars = self.run(leg, cancel_event, f"{scan_id}_{timeframe}",
                                        lambda progress, tf=timeframe: self._emit(
                                            progress_callback, progress.get("stage", "scanning"),
                                            progress.get("completed", 0), progress.get("total", 0),
                                            f"{tf}: {progress.get('message', '')}", timeframe=tf))
            except ValueError as exc:
                # A setup that does not support this timeframe is a real, reportable
                # outcome for that leg, not a reason to abandon the other timeframes.
                failures.append({"symbol": "*", "code": "timeframe_not_supported",
                                 "message": f"{timeframe}: {str(exc)[:160]}"})
                continue
            results[timeframe] = result
            bars_by_timeframe[timeframe] = bars

        merged_rows: list[dict] = []
        for timeframe, result in results.items():
            for row in result["rows"]:
                merged_rows.append({**row, "timeframe": timeframe})
        merged_rows.sort(key=lambda row: (-float(row.get("setup_quality") or 0.0), row["symbol"], row["timeframe"]))
        merged_rows = merged_rows[: request.result_limit]

        completed = [result for result in results.values()]
        statuses = {result["status"] for result in completed}
        status = "cancelled" if "cancelled" in statuses else "partial" if (statuses - {"completed"} or failures or len(results) != len(timeframes)) else "completed"
        symbols_matched = {row["symbol"] for row in merged_rows}
        return {
            "schema_version": "1.0.0",
            "multi_timeframe": True,
            "scan_id": scan_id,
            "status": status,
            "created_at": iso_utc(utc_now()),
            "as_of": completed[0]["as_of"] if completed else (request.as_of or iso_utc(utc_now())),
            "app_version": self.version,
            "timeframe": "+".join(timeframes),
            "timeframes": timeframes,
            "timeframes_completed": list(results),
            "provider": completed[0]["provider"] if completed else request.provider,
            "setup_id": completed[0]["setup_id"] if completed else request.setup_id,
            "setup_version": completed[0]["setup_version"] if completed else "",
            "universe_id": request.universe_id,
            "scan_scope": completed[0]["scan_scope"] if completed else "none",
            "point_in_time_universe": bool(completed and completed[0]["point_in_time_universe"]),
            "partial_bar_policy": "excluded",
            # Counts are per symbol-timeframe evaluation, summed over the legs that ran;
            # catalog_count is summed the same way so the ratios below stay comparable.
            "catalog_count": sum(result["catalog_count"] for result in completed),
            "prefiltered_count": sum(result["prefiltered_count"] for result in completed),
            "selected_count": sum(result["selected_count"] for result in completed),
            "scanned_count": sum(result["scanned_count"] for result in completed),
            "raw_match_count": sum(result["raw_match_count"] for result in completed),
            "matched_count": len(merged_rows),
            "matched_symbol_count": len(symbols_matched),
            "coverage_ratio": round(sum(r["scanned_count"] for r in completed) / sum(r["selected_count"] for r in completed), 6) if sum(r["selected_count"] for r in completed) else 0.0,
            "market_coverage_ratio": round(min(result["market_coverage_ratio"] for result in completed), 6) if completed else 0.0,
            "rows": merged_rows,
            "failures": sorted(failures + [f for result in completed for f in result["failures"]],
                               key=lambda item: (item["symbol"], item["code"])),
            "exclusions": dict(sum((Counter(result["exclusions"]) for result in completed), Counter())),
            "exclusion_details": [detail for result in completed for detail in result["exclusion_details"]],
            "near_misses": sorted((item for result in completed for item in result["near_misses"]),
                                  key=lambda item: -float(item["setup_quality"]))[:NEAR_MISS_LIMIT],
            "duration_ms": round((time.monotonic() - started) * 1000, 2),
            "timeframe_results": results,
            "provenance": {
                "application": "market_radar",
                "application_version": self.version,
                "request": request.__dict__,
                "outcome_data_included": False,
                "future_data_included": False,
                "per_timeframe_scan_ids": {tf: result["scan_id"] for tf, result in results.items()},
                "note": "Each timeframe is a complete scan, validated and stored on its own; this document only merges their rows.",
            },
        }, (bars_by_timeframe.get(timeframes[0]) or next(iter(bars_by_timeframe.values()), {}))


class ScanManager:
    def __init__(self, engine, max_entries=25):
        self.engine = engine
        self.max_entries = max(1, int(max_entries))
        self.lock = threading.Lock()
        self.states: dict[str, ScanState] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self.bars: dict[str, dict] = {}

    def _prune_locked(self):
        completed = [state for state in self.states.values() if state.status not in {"running", "queued"}]
        completed.sort(key=lambda state: (state.created_at, state.scan_id))
        overflow = max(0, len(self.states) - self.max_entries)
        for state in completed[:overflow]:
            self.states.pop(state.scan_id, None)
            self.cancel_events.pop(state.scan_id, None)
            self.bars.pop(state.scan_id, None)

    def start(self, request):
        scan_id = self.engine.new_scan_id()
        state = ScanState(scan_id=scan_id, status="running", progress={"stage": "starting", "completed": 0, "total": 0, "percent": 0.0, "message": "Starting scan"})
        event = threading.Event()
        with self.lock:
            self._prune_locked()
            self.states[scan_id] = state
            self.cancel_events[scan_id] = event
        thread = threading.Thread(target=self._execute, args=(scan_id, request, event), daemon=True, name=f"scan-{scan_id}")
        thread.start()
        return state

    def _set_progress(self, scan_id: str, progress: dict[str, Any]):
        with self.lock:
            state = self.states.get(scan_id)
            if state:
                state.progress = progress

    def _execute(self, scan_id, request, event):
        try:
            runner = self.engine.run_timeframes if getattr(request, "timeframes", None) and len(request.timeframes) > 1 else self.engine.run
            result, bars = runner(request, event, scan_id, lambda progress: self._set_progress(scan_id, progress))
            state = ScanState(scan_id, status=result["status"], created_at=result["created_at"], result=result, progress={"stage": "completed", "completed": result["scanned_count"], "total": result["selected_count"], "percent": 100.0, "message": "Completed"})
            with self.lock:
                self.bars[scan_id] = bars
        except Exception as exc:
            state = ScanState(scan_id, status="failed", error=str(exc), progress={"stage": "failed", "completed": 0, "total": 0, "percent": 0.0, "message": str(exc)[:200]})
        with self.lock:
            self.states[scan_id] = state
            self.cancel_events.pop(scan_id, None)
            self._prune_locked()

    def get(self, scan_id):
        with self.lock:
            return self.states.get(scan_id)

    def cancel(self, scan_id):
        with self.lock:
            event = self.cancel_events.get(scan_id)
            if not event:
                return False
            event.set()
            state = self.states.get(scan_id)
            if state:
                state.progress = {**state.progress, "stage": "cancelling", "message": "Cancellation requested"}
            return True

    def get_bars(self, scan_id):
        with self.lock:
            return self.bars.get(scan_id, {})
