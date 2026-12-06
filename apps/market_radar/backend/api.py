from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from .export import export_handoff
from .setup_evidence import latest_setup_evidence
from .watch import ALERT_KINDS
from .live_data import LiveDataError
from .hot_lists import HOT_LIST_REGISTRY, run_all_hot_lists, run_hot_list
from .feature_snapshot import TREND_SCORE_WEIGHTS, session_progress, trend_score_components
from .schemas import Bar
from .signals import parse_setup_ids, signal_markers
from .market_data import ProviderError
from .tvremix import TvremixSnapshotError
from .schemas import ScanRequest, iso_utc, utc_now
from .setups import SETUPS, build_custom_pack, get_setup


SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
CHART_TIMEFRAMES = {"5m", "15m", "1h", "1d"}
CHART_PROVIDERS = {"auto", "demo", "yahoo", "local", "tvremix", "alpaca"}

# Hot lists rank the whole market, so without a floor they are dominated by sub-penny
# warrants whose percentage moves are arithmetically real but untradable: a $0.0035
# warrant printing a +13,772% gap outranks every genuine mover. The default matches
# ScanRequest.min_price so hot lists and scans agree on what counts as tradable; both
# bounds are overridable per request (0 disables) and always echoed back in the
# response, so this is never a hidden filter.
HOT_LIST_DEFAULT_MIN_PRICE = 1.0
HOT_LIST_DEFAULT_MIN_DOLLAR_VOLUME = 0.0


def _tradability_predicate(tradability: dict):
    min_price = tradability["min_price"]
    min_dollar_volume = tradability["min_dollar_volume"]
    include_derivatives = tradability.get("include_derivatives", True)
    if not min_price and not min_dollar_volume and include_derivatives:
        return None

    def predicate(row) -> bool:
        if not include_derivatives and row.get("is_derivative"):
            return False
        # Missing is not zero: a row whose price or dollar volume is unknown cannot be
        # asserted to clear the bar, so it is excluded rather than assumed tradable.
        if min_price:
            last = row.get("last")
            if last is None or last < min_price:
                return False
        if min_dollar_volume:
            dollar_volume = row.get("dollar_volume")
            if dollar_volume is None or dollar_volume < min_dollar_volume:
                return False
        return True

    return predicate


class API:
    def __init__(self, app):
        self.app = app
        # Markers only change when a new bar completes, so they are memoised per completed bar.
        self._marker_memo: dict[tuple, list] = {}

    @staticmethod
    def _hot_list_tradability(query: dict) -> dict:
        def bound(name: str, default: float) -> float:
            raw = (query.get(name) or [None])[0]
            if raw is None:
                return default
            try:
                value = float(raw)
            except ValueError:
                raise ValueError(f"{name} must be a number")
            if value < 0:
                raise ValueError(f"{name} cannot be negative")
            return value

        instruments = (query.get("instruments") or ["shares"])[0]
        if instruments not in ("shares", "all"):
            raise ValueError("instruments must be 'shares' or 'all'")
        return {
            "min_price": bound("min_price", HOT_LIST_DEFAULT_MIN_PRICE),
            "min_dollar_volume": bound("min_dollar_volume", HOT_LIST_DEFAULT_MIN_DOLLAR_VOLUME),
            # Warrants, units and rights are left out unless asked for (instruments=all).
            "include_derivatives": instruments == "all",
        }

    @staticmethod
    def _with_group_rank(snapshot, result: dict) -> dict:
        """Adds each row's industry RS rank (from the same snapshot's group ranking) so a
        hot-list row shows whether its industry leads or lags. Null when unranked."""
        groups = getattr(snapshot, "groups", None) or {}
        industries = {g["name"]: g for g in groups.get("industry") or []}
        if not industries:
            return result
        rows = []
        for row in result.get("rows", []):
            group = industries.get(row.get("industry"))
            rows.append({**row, "industry_rank": group["rank"] if group else None,
                         "industry_count": group["group_count"] if group else None})
        return {**result, "rows": rows}

    @staticmethod
    def _with_trend_breakdown(row: dict) -> dict:
        """Per-component 0..1 credit behind trend_up_score / trend_down_score, so the
        score is never a black box. Null components were unknown and carry no weight."""
        parts = {side: trend_score_components(row, direction) for side, direction in (("up", 1), ("down", -1))}
        return {**row, "trend_components": {side: {k: None if v is None else round(v, 3) for k, v in comp.items()} for side, comp in parts.items()}}

    def get(self, path):
        parsed = urlparse(path)
        route = parsed.path
        query = parse_qs(parsed.query)
        if route == "/api/status":
            return 200, self.app.status()
        if route == "/api/config":
            return 200, {
                "version": self.app.version,
                "setups": [setup.public_dict() for setup in SETUPS.values()],
                "universes": self.app.universes.list(),
                "app": self.app.config["app"],
                "scanner": self.app.config["scanner"],
                "column_presets": self.app.column_presets,
                # What THIS running backend accepts in a scan request. A page served from
                # disk can be newer than the process serving it (the process only reloads
                # Python on restart), so the UI gates optional fields on this list instead
                # of sending them blindly and failing the scan with "unknown request
                # fields". Version numbers alone cannot catch it -- a stale process with
                # the same version number reports the same version.
                "request_capabilities": sorted(ScanRequest.ACCEPTED_FIELDS),
                "providers": {"tvremix": self.app.providers["tvremix"].status()},
            }
        if route == "/api/setups":
            return 200, [setup.public_dict() for setup in SETUPS.values()]
        if route == "/api/universes":
            return 200, self.app.universes.list()
        if route == "/api/snapshots":
            return 200, self.app.storage.list_snapshots()
        if route == "/api/feature-snapshot":
            # Metadata and per-field coverage only, never the rows: this is the
            # "what does the current snapshot actually know" endpoint that diagnostics
            # and the UI use to tell missing data from absent data.
            snapshot = self.app.feature_snapshots.current()
            if snapshot is None:
                return 200, {"status": "no_snapshot_published_yet", "version": self.app.feature_snapshots.version()}
            return 200, {
                "status": "ok",
                "version": self.app.feature_snapshots.version(),
                "metadata": snapshot.metadata.to_dict(),
                "row_count": len(snapshot.rows),
                "field_coverage": snapshot.field_coverage(),
            }
        if route == "/api/groups":
            # Sector / industry RS ranking off the published snapshot. Never computed on
            # demand from the network: without the close-history tier it is unavailable,
            # and says why, rather than an empty table that looks like "no strong groups".
            dimension = (query.get("dimension") or ["industry"])[0]
            if dimension not in ("sector", "industry"):
                return 400, {"error": "invalid_group_query", "message": "dimension must be sector or industry"}
            snapshot = self.app.feature_snapshots.current()
            history = self.app.close_history.status() if getattr(self.app, "close_history", None) else {"state": "disabled"}
            if snapshot is None or not snapshot.groups:
                reason = "no_snapshot_published_yet" if snapshot is None else "close_history_not_ready"
                return 200, {"status": "unavailable", "reason": reason, "dimension": dimension, "close_history": history}
            groups = snapshot.groups
            from .group_rank import MIN_UNIVERSE_SYMBOLS
            if groups.get("universe_symbols", 0) < MIN_UNIVERSE_SYMBOLS:
                return 200, {"status": "unavailable", "reason": "universe_too_narrow", "dimension": dimension,
                             "universe_symbols": groups.get("universe_symbols"), "min_universe_symbols": MIN_UNIVERSE_SYMBOLS,
                             "snapshot_id": snapshot.metadata.snapshot_id, "close_history": history}
            return 200, {
                "status": "ok", "dimension": dimension, "snapshot_id": snapshot.metadata.snapshot_id,
                "session": groups["session"], "method": groups["method"], "leader_rule": groups.get("leader_rule"), "classification": groups["classification"],
                "universe_symbols": groups.get("universe_symbols"), "rated_symbols": groups.get("rated_symbols"),
                "lags": groups["lags"], "count": len(groups[dimension]), "groups": groups[dimension],
            }
        if route == "/api/hotlists" or route.startswith("/api/hotlists/"):
            snapshot = self.app.feature_snapshots.current()
            if snapshot is None:
                return 200, {"status": "no_snapshot_published_yet", "snapshot_id": None, "generated_at": None, "lists": {}}
            try:
                tradability = self._hot_list_tradability(query)
            except ValueError as exc:
                return 400, {"error": "invalid_hot_list_query", "message": str(exc)[:200]}
            predicate = _tradability_predicate(tradability)
            limit_param = (query.get("limit") or [None])[0]
            limit: int | str | None = None
            if limit_param is not None:
                if limit_param == "ALL":
                    limit = "ALL"
                elif limit_param.isdigit():
                    limit = int(limit_param)
                else:
                    return 400, {"error": "invalid_hot_list_query", "message": "limit must be an integer or 'ALL'"}
            parts = route.split("/")
            list_id = parts[3] if len(parts) > 3 and parts[3] else None
            if list_id is None:
                try:
                    results = run_all_hot_lists(snapshot, universe_predicate=predicate, limit=limit)
                except ValueError as exc:
                    return 400, {"error": "invalid_hot_list_query", "message": str(exc)[:200]}
                return 200, {"status": "ok", "snapshot_id": snapshot.metadata.snapshot_id, "generated_at": snapshot.metadata.created_at,
                             "tradability_filter": tradability,
                             "lists": {result_id: self._with_group_rank(snapshot, result.to_dict()) for result_id, result in results.items()}}
            spec = HOT_LIST_REGISTRY.get(list_id)
            if spec is None:
                return 404, {"error": "hot_list_not_found"}
            try:
                result = run_hot_list(snapshot, spec, limit=limit, universe_predicate=predicate)
            except ValueError as exc:
                return 400, {"error": "invalid_hot_list_query", "message": str(exc)[:200]}
            body = self._with_group_rank(snapshot, result.to_dict())
            return 200, {**body, "rows": [self._with_trend_breakdown(row) for row in body["rows"]],
                         "tradability_filter": tradability, "session_progress": session_progress(snapshot.metadata.market_as_of or snapshot.metadata.created_at),
                         "trend_score_weights": dict(TREND_SCORE_WEIGHTS)}
        if route == "/api/saved-scans":
            return 200, self.app.storage.list_saved_scans()
        if route.startswith("/api/scans/"):
            parts = route.split("/")
            if len(parts) < 4:
                return 404, {"error": "scan_not_found"}
            scan_id = parts[3]
            state = self.app.manager.get(scan_id)
            if not state:
                return 404, {"error": "scan_not_found"}
            return 200, {
                "scan_id": state.scan_id,
                "status": state.status,
                "created_at": state.created_at,
                "result": state.result,
                "error": state.error,
                "progress": state.progress,
            }
        if route in {"/api/chart", "/api/signals"}:
            symbol = (query.get("symbol") or [""])[0].strip().upper()
            timeframe = (query.get("timeframe") or ["1d"])[0]
            provider = (query.get("provider") or ["auto"])[0]
            try:
                limit = int((query.get("limit") or ["400"])[0])
            except ValueError:
                limit = -1
            if not SYMBOL_PATTERN.match(symbol) or timeframe not in CHART_TIMEFRAMES or provider not in CHART_PROVIDERS or not 30 <= limit <= 1000:
                return 400, {"error": "invalid_chart_query"}
            try:
                setup_ids = parse_setup_ids((query.get("setups") or [""])[0], timeframe) if route == "/api/signals" else []
                chart = self.app.live.chart(symbol, timeframe, provider, limit)
            except ValueError as exc:
                return 400, {"error": "invalid_chart_query", "message": str(exc)[:200]}
            except (LiveDataError, ProviderError, TvremixSnapshotError) as exc:
                message = str(exc)
                return (422 if message.startswith("insufficient_history") else 503), {"error": "provider_error", "message": message[:200]}
            if route == "/api/chart":
                return 200, chart
            key = (symbol, timeframe, chart["provider"], chart["last_completed_ts"], tuple(setup_ids))
            cached = self._marker_memo.get(key)
            if cached is None:
                bars = [Bar(**row) for row in chart["bars"]]
                cached = signal_markers(bars, setup_ids)
                self._marker_memo[key] = cached
                while len(self._marker_memo) > 256:
                    self._marker_memo.pop(next(iter(self._marker_memo)))
            return 200, {
                "schema_version": "1.0.0",
                "symbol": symbol,
                "timeframe": timeframe,
                "provider": chart["provider"],
                "setups": setup_ids,
                "method": "each marker evaluates the setup on bars completed at that bar only",
                "markers": cached,
            }
        if route == "/api/watchlists":
            return 200, self.app.watch.watchlists()
        if route == "/api/alerts":
            after = int((query.get("after") or ["0"])[0] or 0)
            monitor = self.app.alert_monitor
            return 200, {"kinds": ALERT_KINDS, "rules": self.app.watch.rules(), "events": self.app.watch.events(after),
                         "monitor": {"running": monitor.is_alive(), "interval_seconds": monitor.interval, "last_run_at": monitor.last_run_at, "last_error": monitor.last_error}}
        if route == "/api/setup-evidence":
            return 200, latest_setup_evidence(self.app.app_root)
        if route == "/api/market":
            refresh = (query.get("refresh") or ["0"])[0] == "1"
            payload = dict(self.app.market.get(refresh=refresh))
            breadth = self._breadth_payload()
            payload["breadth_history"] = {k: v for k, v in breadth.items() if k != "series"} if breadth.get("status") == "ok" else breadth
            if breadth.get("status") == "ok" and not payload.get("demo"):
                from .market_context import BENCHMARK, regime_label
                spy = next((item for item in payload.get("indexes") or [] if item.get("symbol") == BENCHMARK), None)
                payload["regime"] = regime_label(spy, payload.get("volatility"), payload.get("market_breadth"), breadth["latest"])
            return 200, payload
        if route == "/api/breadth":
            return 200, self._breadth_payload()
        if route == "/api/quotes":
            symbols = [item for item in (query.get("symbols") or [""])[0].upper().split(",") if item]
            if not symbols or len(symbols) > 200 or not all(SYMBOL_PATTERN.match(item) for item in symbols):
                return 400, {"error": "invalid_quotes_query"}
            return 200, self.app.live.quotes(symbols)
        if route == "/api/bars":
            symbol = (query.get("symbol") or [""])[0].upper()
            timeframe = (query.get("timeframe") or ["1d"])[0]
            provider = (query.get("provider") or ["demo"])[0]
            if self.app.force_demo:
                provider = "demo"
            if not symbol or timeframe not in {"5m", "15m", "1h", "1d"} or provider not in {"demo", "yahoo", "local", "tvremix", "alpaca"}:
                return 400, {"error": "invalid_bars_query"}
            as_of = (query.get("as_of") or [iso_utc(utc_now())])[0]
            try:
                bars = self.app.providers[provider].fetch_bars(symbol, timeframe, as_of, 30)
            except (ProviderError, TvremixSnapshotError) as exc:
                message = str(exc)
                status = 429 if "429" in message or "rate_limited" in message else 422 if message.startswith("insufficient_history") else 503
                return status, {"error": "provider_error", "message": message[:200]}
            return 200, {
                "schema_version": "1.0.0",
                "symbol": symbol,
                "timeframe": timeframe,
                "provider": provider,
                "as_of": as_of,
                "bars": [bar.to_dict() for bar in bars],
            }
        return 404, {"error": "not_found"}

    def _breadth_payload(self) -> dict:
        """Whole-market breadth off the published snapshot, or why it is unavailable."""
        from .group_rank import MIN_UNIVERSE_SYMBOLS
        snapshot = self.app.feature_snapshots.current()
        history = self.app.close_history.status() if getattr(self.app, "close_history", None) else {"state": "disabled"}
        if snapshot is None:
            return {"status": "unavailable", "reason": "no_snapshot_published_yet", "close_history": history}
        if not snapshot.breadth:
            return {"status": "unavailable", "reason": "close_history_not_ready", "close_history": history}
        breadth = dict(snapshot.breadth)
        if breadth["universe"]["measured"] < MIN_UNIVERSE_SYMBOLS:
            return {"status": "unavailable", "reason": "universe_too_narrow", "universe": breadth["universe"],
                    "min_universe_symbols": MIN_UNIVERSE_SYMBOLS}
        return {"status": "ok", "snapshot_id": snapshot.metadata.snapshot_id, **breadth}

    def post(self, path, payload):
        route = urlparse(path).path
        if route == "/api/tvremix/import":
            if self.app.force_demo:
                return 409, {"error": "demo_mode", "message": "TVREMIX import is disabled in forced demo mode"}
            try:
                receipt = self.app.providers["tvremix"].ingest(payload)
            except TvremixSnapshotError as exc:
                raise ValueError(str(exc)) from exc
            return 201, {"status": "imported", "receipt": receipt}

        if route == "/api/scans":
            request = ScanRequest.from_dict(payload)
            if self.app.force_demo:
                request.provider = "demo"
                request.universe_id = "demo"
                request.scan_mode = "direct"
            # An ad-hoc multi-setup selection resolves to a pack that is not in the
            # catalog, so it is built the same way the engine will build it.
            setup = build_custom_pack(request.setup_ids) if request.setup_ids else get_setup(request.setup_id)
            # With several timeframes the legs are checked individually: a timeframe no
            # setup supports is rejected here, while a timeframe only some support is
            # handled per leg, and the unsupported members are dropped for that leg.
            for timeframe in (request.timeframes or [request.timeframe]):
                if timeframe not in setup.supported_timeframes:
                    raise ValueError(f"setup does not support timeframe {timeframe}")
            self.app.universes.get(request.universe_id)
            state = self.app.manager.start(request)
            return 202, {"scan_id": state.scan_id, "status": state.status, "created_at": state.created_at, "progress": state.progress}
        if route.startswith("/api/scans/") and route.endswith("/cancel"):
            scan_id = route.split("/")[3]
            return (202, {"scan_id": scan_id, "status": "cancelling"}) if self.app.manager.cancel(scan_id) else (404, {"error": "scan_not_found"})
        if route.startswith("/api/scans/") and route.endswith("/export"):
            scan_id = route.split("/")[3]
            state = self.app.manager.get(scan_id)
            if not state or not state.result:
                return 409, {"error": "scan_not_ready"}
            path = export_handoff(self.app.handoff_root, state.result, self.app.manager.get_bars(scan_id), self.app.version)
            return 201, {"scan_id": scan_id, "path": str(path), "status": "exported"}
        if route == "/api/saved-scans":
            name = payload.get("name")
            request_payload = payload.get("request")
            if not isinstance(request_payload, dict):
                raise ValueError("request must be an object")
            request = ScanRequest.from_dict(request_payload)
            if self.app.force_demo:
                request.provider = "demo"
                request.universe_id = "demo"
                request.scan_mode = "direct"
            saved = self.app.storage.save_scan_preset(name, request.__dict__, iso_utc(utc_now()))
            return 201, saved
        if route == "/api/watchlists":
            action = payload.get("action")
            name = str(payload.get("name") or "").strip()
            watch = self.app.watch
            if action == "create":
                watch.create_watchlist(name)
            elif action == "delete":
                watch.delete_watchlist(name)
            elif action == "add":
                symbols = payload.get("symbols") or []
                if not isinstance(symbols, list):
                    raise ValueError("symbols must be a list")
                watch.add_symbols(name, symbols, payload.get("note"))
            elif action == "remove":
                watch.remove_symbol(name, payload.get("symbol"))
            else:
                raise ValueError("action must be create, delete, add or remove")
            return 200, watch.watchlists()
        if route == "/api/alerts":
            action = payload.get("action")
            watch = self.app.watch
            if action == "create":
                created = watch.add_rule(payload.get("symbol"), payload.get("kind"), payload.get("level"), payload.get("cooldown_minutes", 15), payload.get("note"))
                return 201, created
            if action in ("enable", "disable"):
                watch.set_enabled(int(payload.get("id")), action == "enable")
            elif action == "delete":
                watch.delete_rule(int(payload.get("id")))
            else:
                raise ValueError("action must be create, enable, disable or delete")
            return 200, {"rules": watch.rules()}
        if route == "/api/universes/refresh":
            if self.app.force_demo:
                return 409, {"error": "demo_mode", "message": "Universe refresh is disabled in forced demo mode"}
            universe_id = str(payload.get("universe_id") or "us_all")
            if universe_id != "us_all":
                raise ValueError("only us_all supports refresh")
            result = self.app.universes.get("us_all", refresh=True)
            return 200, {
                "universe_id": "us_all",
                "catalog_count": result["catalog_count"],
                "source_status": result.get("source_status"),
                "catalog_quality": result.get("catalog_quality"),
                "refreshed_at": result.get("refreshed_at"),
                "warning": result.get("warning"),
            }
        return 404, {"error": "not_found"}
