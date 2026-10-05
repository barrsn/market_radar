"""Benchmark: old inline scanner loop vs backend.feature_store.rank_and_filter_quotes.

Run under the bare interpreter to see the stdlib path alone, and under algotds
(where Polars is installed) to also measure the accelerated path:

    python tools/bench_prefilter.py
    C:\\conda_envs\\algotds\\python.exe tools/bench_prefilter.py

This produced the numbers behind the `backend="auto"` decision documented in
`backend/feature_store.py::rank_and_filter_quotes` and in
`docs/RELEASE_2.7_SPEC_COVERAGE_HE.md`: for this call shape (build once, score
one column, filter, sort, unpack — once per scan), Polars was consistently
slower than the plain Python loop, not faster. Measure again here before
changing that default.
"""
from __future__ import annotations

import random
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import accel  # noqa: E402
from backend.feature_store import rank_and_filter_quotes  # noqa: E402


def synthetic_quotes(n: int, seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        price = rng.choice([0.0, 0.5, 1.0, round(rng.uniform(1, 800), 2)])
        avg_volume = rng.choice([0.0, round(rng.uniform(1, 4_000_000))])
        rows.append({
            "symbol": f"SYM{i:05d}", "price": price,
            "volume": round(rng.uniform(0, 5_000_000)),
            "avg_volume": avg_volume,
            "dollar_volume": round(price * avg_volume, 2),
            "change_percent": round(rng.uniform(-0.25, 0.25), 4),
            "quote_type": rng.choice(["EQUITY", "EQUITY", "EQUITY", "ETF", "MUTUALFUND", ""]),
            "fifty_two_week_high": round(price * rng.uniform(1.0, 1.6), 2) if price else None,
            "fifty_two_week_low": round(price * rng.uniform(0.4, 1.0), 2) if price else None,
            "fifty_day_average": round(price * rng.uniform(0.8, 1.2), 2) if price else None,
            "two_hundred_day_average": round(price * rng.uniform(0.7, 1.3), 2) if price else None,
        })
    return rows


def _old_prefilter_score(quote: dict, hint: str) -> float:
    """Frozen copy of the pre-2.8 inline scorer that used to live in scanner.py, kept
    only so this benchmark can compare against the exact code path it replaced."""
    price = max(float(quote.get("price") or 0.0), 0.0)
    volume = max(float(quote.get("volume") or 0.0), 0.0)
    average = max(float(quote.get("avg_volume") or 0.0), 0.0)
    dollar_volume = max(float(quote.get("dollar_volume") or 0.0), 0.0)
    change = float(quote.get("change_percent") or 0.0)
    rvol = volume / average if average > 0 else 0.0
    high52 = quote.get("fifty_two_week_high")
    fifty = quote.get("fifty_day_average")
    two_hundred = quote.get("two_hundred_day_average")
    liquidity = min(dollar_volume / 100_000_000.0, 20.0)
    if hint == "momentum":
        return max(change, 0.0) * 500 + min(rvol, 6.0) * 12 + liquidity
    if hint == "leadership":
        near_high = price / float(high52) if high52 and float(high52) > 0 else 0.0
        trend = (1 if fifty and price > float(fifty) else 0) + (1 if two_hundred and price > float(two_hundred) else 0)
        return near_high * 60 + trend * 15 + max(change, 0.0) * 250 + liquidity
    return min(rvol, 8.0) * 12 + abs(change) * 350 + liquidity


def _old_inline_loop(quotes, hint, min_price, max_price, min_avg_volume, min_dollar_volume, allowed_quote_types):
    filtered, rejection_counts, rejection_samples = [], Counter(), {}
    for row in quotes:
        price = float(row.get("price") or 0.0)
        avg_volume = float(row.get("avg_volume") or 0.0)
        dollar_volume = float(row.get("dollar_volume") or 0.0)
        quote_type = str(row.get("quote_type") or "").upper()
        reason = None
        if quote_type and allowed_quote_types and quote_type not in allowed_quote_types:
            reason = "unsupported_instrument_type"
        elif price < min_price or price > max_price:
            reason = "price_out_of_range"
        elif avg_volume < min_avg_volume:
            reason = "low_average_volume"
        elif dollar_volume < min_dollar_volume:
            reason = "low_dollar_volume"
        if reason:
            rejection_counts[reason] += 1
            sample = rejection_samples.setdefault(reason, [])
            if len(sample) < 20:
                sample.append(str(row.get("symbol") or ""))
            continue
        row = dict(row)
        row["prefilter_score"] = _old_prefilter_score(row, hint)
        filtered.append(row)
    filtered.sort(key=lambda row: (-float(row["prefilter_score"]), row["symbol"]))
    return filtered, rejection_counts, rejection_samples


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"polars available: {accel.has_polars()}")
    params = dict(min_price=1.0, max_price=100_000.0, min_avg_volume=100_000.0,
                  min_dollar_volume=5_000_000.0, allowed_quote_types={"EQUITY", "ETF"})
    reps = 7
    for n in (500, 3_000, 13_000):
        quotes = synthetic_quotes(n)
        _old_inline_loop(quotes, "momentum", **params)
        rank_and_filter_quotes(quotes, "momentum", **params, backend="stdlib")

        t0 = time.perf_counter()
        for _ in range(reps):
            _old_inline_loop(quotes, "momentum", **params)
        old_ms = (time.perf_counter() - t0) / reps * 1000

        t0 = time.perf_counter()
        for _ in range(reps):
            rank_and_filter_quotes(quotes, "momentum", **params, backend="stdlib")
        std_ms = (time.perf_counter() - t0) / reps * 1000

        line = f"n={n:6d}  old_inline={old_ms:8.2f}ms  feature_store(stdlib)={std_ms:8.2f}ms"
        if accel.has_polars():
            rank_and_filter_quotes(quotes, "momentum", **params, backend="polars")
            t0 = time.perf_counter()
            for _ in range(reps):
                rank_and_filter_quotes(quotes, "momentum", **params, backend="polars")
            pl_ms = (time.perf_counter() - t0) / reps * 1000
            line += f"  feature_store(polars)={pl_ms:8.2f}ms  polars_vs_stdlib={pl_ms / std_ms:5.2f}x"
        else:
            line += "  (polars not installed in this interpreter)"
        print(line)


if __name__ == "__main__":
    main()
