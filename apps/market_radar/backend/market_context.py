"""Top-down market context: regime, sector rotation (RRG-style) and industry leadership.

Everything is descriptive and computed from completed daily bars plus the
delayed whole-market Nasdaq snapshot. Labels are heuristics, not forecasts.
The RRG coordinates are an independent z-score construction, not the
proprietary JdK RS-Ratio formula.
"""
from __future__ import annotations

import threading
import time
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from statistics import fmean, median, pstdev

from .indicators import percent_return, sma
from .live_data import BROWSER_HEADERS, LiveDataError
from .market_calendar import bar_is_partial, market_session
from .schemas import Bar, iso_utc, parse_utc, utc_now

BENCHMARK = "SPY"
INDEXES = {"SPY": "S&P 500", "QQQ": "Nasdaq 100", "IWM": "Russell 2000", "DIA": "Dow 30"}
SECTOR_ETFS = {
    "XLK": "Technology", "XLF": "Financials", "XLV": "Health Care", "XLE": "Energy",
    "XLI": "Industrials", "XLY": "Consumer Discretionary", "XLP": "Consumer Staples",
    "XLU": "Utilities", "XLB": "Materials", "XLRE": "Real Estate", "XLC": "Communication Services",
}
# Nasdaq screener sector names -> sector ETF.
NASDAQ_SECTOR_ETF = {
    "Technology": "XLK", "Finance": "XLF", "Health Care": "XLV", "Energy": "XLE",
    "Industrials": "XLI", "Consumer Discretionary": "XLY", "Consumer Staples": "XLP",
    "Utilities": "XLU", "Basic Materials": "XLB", "Real Estate": "XLRE", "Telecommunications": "XLC",
}
VOLATILITY = "^VIX"
RRG_WINDOW = 14  # weeks
RRG_TRAIL = 8    # weeks


def weekly_closes(bars: list[Bar]) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    last_week = None
    for bar in bars:
        week = parse_utc(bar.timestamp).isocalendar()[:2]
        if week == last_week:
            out[-1] = (bar.timestamp, bar.close)
        else:
            out.append((bar.timestamp, bar.close))
            last_week = week
    return out


def _zscores(values: list[float], window: int) -> list[float | None]:
    out: list[float | None] = []
    for index in range(len(values)):
        if index < window - 1:
            out.append(None)
            continue
        sample = values[index - window + 1: index + 1]
        spread = pstdev(sample)
        out.append(100.0 if spread == 0 else 100.0 + (values[index] - fmean(sample)) / spread)
    return out


def rrg_trail(asset: list[Bar], benchmark: list[Bar]) -> list[dict]:
    """Weekly (rs_ratio, rs_momentum) points; both centre on 100."""
    bench = {stamp[:10]: close for stamp, close in weekly_closes(benchmark)}
    pairs = [(stamp, close / bench[stamp[:10]]) for stamp, close in weekly_closes(asset) if bench.get(stamp[:10])]
    if len(pairs) < 2 * RRG_WINDOW + RRG_TRAIL:
        return []
    ratio = _zscores([value for _, value in pairs], RRG_WINDOW)
    valid = [(stamp, value) for (stamp, _), value in zip(pairs, ratio) if value is not None]
    momentum = _zscores([value for _, value in valid], RRG_WINDOW)
    points = [
        {"week": stamp[:10], "rs_ratio": round(r, 3), "rs_momentum": round(m, 3)}
        for (stamp, r), m in zip(valid, momentum) if m is not None
    ]
    return points[-RRG_TRAIL:]


def quadrant(point: dict | None) -> str | None:
    if not point:
        return None
    strong, rising = point["rs_ratio"] >= 100, point["rs_momentum"] >= 100
    return "leading" if strong and rising else "weakening" if strong else "improving" if rising else "lagging"


def _performance(bars: list[Bar]) -> dict:
    closes = [bar.close for bar in bars]

    def ret(n):
        value = percent_return(closes, n)
        return None if value is None else round(value, 6)

    s50, s200 = sma(closes, 50), sma(closes, 200)
    high = max(max(bar.high, bar.close) for bar in bars[-252:])
    return {
        "last": round(closes[-1], 4),
        "last_bar": bars[-1].timestamp,
        "return_1": ret(1), "return_5": ret(5), "return_20": ret(20), "return_63": ret(63), "return_252": ret(252),
        "above_sma50": None if s50 is None else closes[-1] > s50,
        "above_sma200": None if s200 is None else closes[-1] > s200,
        "from_52w_high": round(closes[-1] / high - 1.0, 6) if high else None,
    }


def regime_label(spy: dict | None, vix: dict | None, breadth: dict | None, participation: dict | None = None) -> dict:
    """Heuristic risk label from trend, volatility and participation.

    ``participation`` is the whole-market breadth from the close-history tier
    (market_breadth ``latest``): share of US common stocks above their own 50- and
    200-session SMA. When present it is the participation input, because it measures the
    trend of the whole market rather than one day's advancers."""
    score = 0
    reasons = []
    if participation and participation.get("pct_above_sma50") is not None:
        p50, p200 = participation["pct_above_sma50"], participation.get("pct_above_sma200")
        if p50 >= 0.6:
            score += 1; reasons.append(f"{p50:.0%} of stocks above their 50-day")
        elif p50 <= 0.4:
            score -= 1; reasons.append(f"only {p50:.0%} of stocks above their 50-day")
        else:
            reasons.append(f"{p50:.0%} of stocks above their 50-day")
        if p200 is not None:
            reasons.append(f"{p200:.0%} above their 200-day")
    if spy:
        if spy.get("above_sma200"):
            score += 1; reasons.append("SPY above SMA200")
        else:
            score -= 1; reasons.append("SPY below SMA200")
        if spy.get("above_sma50"):
            score += 1; reasons.append("SPY above SMA50")
        else:
            score -= 1; reasons.append("SPY below SMA50")
    if vix and vix.get("last") is not None:
        if vix["last"] < 18:
            score += 1; reasons.append(f"VIX {vix['last']:.1f} calm (<18)")
        elif vix["last"] > 25:
            score -= 1; reasons.append(f"VIX {vix['last']:.1f} stressed (>25)")
        else:
            reasons.append(f"VIX {vix['last']:.1f} neutral")
    if not (participation and participation.get("pct_above_sma50") is not None) and breadth and breadth.get("advancers_pct") is not None:
        if breadth["advancers_pct"] >= 0.6:
            score += 1; reasons.append(f"{breadth['advancers_pct']:.0%} of stocks up today")
        elif breadth["advancers_pct"] <= 0.4:
            score -= 1; reasons.append(f"only {breadth['advancers_pct']:.0%} of stocks up today")
    label = "risk_on" if score >= 2 else "risk_off" if score <= -2 else "mixed"
    return {"label": label, "score": score, "reasons": reasons, "type": "heuristic_label",
            "participation_source": "whole_market_close_history" if participation and participation.get("pct_above_sma50") is not None
            else "nasdaq_today_advancers" if breadth else None}


def snapshot_breadth(rows: dict[str, dict]) -> tuple[dict, list[dict], list[dict]]:
    changes = [row["change_percent"] for row in rows.values() if row.get("change_percent") is not None]
    breadth = {
        "count": len(changes),
        "advancers": sum(v > 0 for v in changes),
        "decliners": sum(v < 0 for v in changes),
        "advancers_pct": round(sum(v > 0 for v in changes) / len(changes), 4) if changes else None,
        "median_change": round(median(changes), 6) if changes else None,
        "up_5pct": sum(v >= 0.05 for v in changes),
        "down_5pct": sum(v <= -0.05 for v in changes),
        "source": "nasdaq_screener_delayed",
    }
    groups: dict[tuple[str, str], list[dict]] = {}
    sectors: dict[str, list[dict]] = {}
    for row in rows.values():
        if row.get("change_percent") is None:
            continue
        if row.get("industry"):
            groups.setdefault((row.get("sector") or "", row["industry"]), []).append(row)
        if row.get("sector"):
            sectors.setdefault(row["sector"], []).append(row)

    def summarise(members: list[dict]) -> dict:
        values = [m["change_percent"] for m in members]
        weight = sum(m.get("market_cap") or 0 for m in members)
        cap_weighted = sum((m.get("market_cap") or 0) * m["change_percent"] for m in members) / weight if weight else None
        leaders = sorted(members, key=lambda m: -(m.get("market_cap") or 0))[:3]
        return {
            "count": len(members),
            "median_change": round(median(values), 6),
            "cap_weighted_change": None if cap_weighted is None else round(cap_weighted, 6),
            "advancers_pct": round(sum(v > 0 for v in values) / len(values), 4),
            "dollar_volume": round(sum(m.get("dollar_volume") or 0 for m in members), 0),
            "top_by_cap": [m["symbol"] for m in leaders],
        }

    def ranking_change(item: dict) -> float:
        # When no member carries a market cap the cap-weighted change is unknown; rank on
        # the median change then, rather than treating the group as flat (0.0) -- which
        # put a -8% sector between a +1% and a -1% one.
        return item["cap_weighted_change"] if item["cap_weighted_change"] is not None else item["median_change"]

    industries = [{"sector": s, "industry": i, **summarise(m)} for (s, i), m in groups.items() if len(m) >= 10]
    industries.sort(key=lambda item: (-ranking_change(item), item["industry"]))
    sector_rows = [{"sector": s, "etf": NASDAQ_SECTOR_ETF.get(s), **summarise(m)} for s, m in sectors.items() if len(m) >= 5]
    sector_rows.sort(key=lambda item: (-ranking_change(item), item["sector"]))
    return breadth, sector_rows, industries


class MarketContextService:
    def __init__(self, providers: dict, live, force_demo: bool):
        self.providers = providers
        self.live = live
        self.force_demo = force_demo
        self._lock = threading.Lock()
        self._cached: tuple[float, dict] | None = None

    def _bars(self, symbol: str, as_of: str) -> list[Bar] | None:
        order = ["demo"] if self.force_demo else ["tvremix", "local", "yahoo"]
        for provider_id in order:
            provider = self.providers.get(provider_id)
            if provider is None or (provider_id != "yahoo" and provider_id != "demo" and not getattr(provider, "available", False)):
                continue
            try:
                return provider.fetch_bars(symbol, "1d", as_of, 120)
            except Exception:
                continue
        return None

    def _spark(self, symbols: list[str], now) -> dict[str, list[Bar]]:
        """Daily closes for many symbols in one Yahoo request (close-only bars)."""
        url = "https://query1.finance.yahoo.com/v7/finance/spark?range=2y&interval=1d&symbols=" + ",".join(quote(s) for s in symbols)
        try:
            with urlopen(Request(url, headers=BROWSER_HEADERS), timeout=10) as response:
                payload = json.load(response)
        except (HTTPError, URLError, TimeoutError, ValueError):
            return {}
        out = {}
        for item in (payload.get("spark") or {}).get("result") or []:
            try:
                data = item["response"][0]
                closes = data["indicators"]["quote"][0]["close"]
            except (KeyError, IndexError, TypeError):
                continue
            bars = []
            for epoch, close in zip(data.get("timestamp") or [], closes):
                if close is None:
                    continue
                dt = datetime.fromtimestamp(epoch, timezone.utc)
                if bar_is_partial(dt, "1d", now):
                    continue
                if bars and bars[-1].timestamp[:10] == iso_utc(dt)[:10]:
                    continue
                bars.append(Bar(iso_utc(dt), close, close, close, close, 0.0, False))
            if len(bars) >= 60:
                out[item["symbol"]] = bars
        return out

    def get(self, refresh: bool = False) -> dict:
        ttl = 60.0 if market_session(utc_now()) == "regular" else 900.0
        with self._lock:
            if self._cached and not refresh and time.monotonic() - self._cached[0] < ttl:
                return self._cached[1]
        payload = self._build()
        with self._lock:
            self._cached = (time.monotonic(), payload)
        return payload

    def _build(self) -> dict:
        started = time.monotonic()
        as_of = iso_utc(utc_now())
        symbols = [*INDEXES, *SECTOR_ETFS, VOLATILITY]
        bars: dict[str, list[Bar] | None] = {} if self.force_demo else self._spark(symbols, utc_now())
        remaining = [s for s in symbols if not bars.get(s)]
        if remaining:
            with ThreadPoolExecutor(max_workers=8, thread_name_prefix="market-context") as pool:
                bars.update(zip(remaining, pool.map(lambda s: self._bars(s, as_of), remaining)))
        missing = sorted(s for s, b in bars.items() if not b)
        benchmark = bars.get(BENCHMARK)
        indexes = [{"symbol": s, "name": n, **_performance(bars[s])} for s, n in INDEXES.items() if bars.get(s)]
        sectors = []
        for symbol, name in SECTOR_ETFS.items():
            if not bars.get(symbol):
                continue
            trail = rrg_trail(bars[symbol], benchmark) if benchmark else []
            perf = _performance(bars[symbol])
            spy_20 = percent_return([b.close for b in benchmark], 20) if benchmark else None
            sectors.append({
                "symbol": symbol, "name": name, **perf,
                "excess_20": None if perf["return_20"] is None or spy_20 is None else round(perf["return_20"] - spy_20, 6),
                "rrg": trail, "quadrant": quadrant(trail[-1] if trail else None),
            })
        sectors.sort(key=lambda item: -(item["return_20"] if item["return_20"] is not None else -9))
        vix = _performance(bars[VOLATILITY]) if bars.get(VOLATILITY) else None
        breadth = sector_breadth = industries = None
        snapshot_error = None
        if not self.force_demo:
            try:
                breadth, sector_breadth, industries = snapshot_breadth(self.live.nasdaq.rows())
            except LiveDataError as exc:
                snapshot_error = str(exc)
        spy = next((item for item in indexes if item["symbol"] == BENCHMARK), None)
        return {
            "schema_version": "1.0.0",
            "as_of": as_of,
            "market_session": market_session(utc_now()),
            "regime": regime_label(spy, vix, breadth),
            "indexes": indexes,
            "volatility": None if vix is None else {"symbol": VOLATILITY, **vix},
            "sectors": sectors,
            "rrg_method": f"weekly price ratio to {BENCHMARK}; rs_ratio = 100 + z-score of the ratio over {RRG_WINDOW} weeks; rs_momentum = 100 + z-score of rs_ratio over {RRG_WINDOW} weeks",
            "market_breadth": breadth,
            "sector_breadth": sector_breadth,
            "industries": {"leaders": industries[:12], "laggards": list(reversed(industries[-12:])), "count": len(industries)} if industries else None,
            "sector_etf_map": NASDAQ_SECTOR_ETF,
            "missing": missing,
            "snapshot_error": snapshot_error,
            "demo": self.force_demo,
            "build_ms": round((time.monotonic() - started) * 1000, 1),
        }
