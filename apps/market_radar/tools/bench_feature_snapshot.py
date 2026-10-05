"""FeatureSnapshot benchmark: persistent stdlib vs. persistent Polars (2.9 Phase 2).

The 2.8 prefilter benchmark (tools/bench_prefilter.py) measured:
    list[dict] -> Polars DataFrame -> ONE operation -> list[dict]
and found Polars 2-20x slower there. This is NOT that benchmark. Here, each backend
builds its persistent representation ONCE per snapshot, then a realistic mixed query
workload runs repeatedly against that SAME built representation -- no reconstruction
between queries. If Polars only pays its conversion cost once and its expressions are
genuinely faster per query, THIS is the shape where it should show it. If it still
doesn't, that is a real, separate finding, not an assumption carried over from the
prefilter result.

Run under both interpreters:
    python tools/bench_feature_snapshot.py            (stdlib only)
    C:\\conda_envs\\algotds\\python.exe tools/bench_feature_snapshot.py   (stdlib + Polars)
"""
from __future__ import annotations

import random
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import accel  # noqa: E402
from backend.feature_snapshot import (  # noqa: E402
    build_snapshot, query_groupby, query_multi_sort, query_project, query_sort,
)
from backend.schemas import Bar, iso_utc  # noqa: E402

UTC = timezone.utc
START = datetime(2025, 1, 6, 21, tzinfo=UTC)
SECTORS = ["Technology", "Health Care", "Finance", "Energy", "Industrials"]
INDUSTRIES = ["Semiconductors", "Biotech", "Banks", "Oil & Gas", "Machinery"]


def make_bars(n: int, seed: int, start_price: float) -> list[Bar]:
    rng = random.Random(seed)
    bars = []
    price = start_price
    for i in range(n):
        price = max(0.5, price + rng.uniform(-1.5, 1.6))
        high = price + rng.uniform(0, 1.5)
        low = max(0.01, price - rng.uniform(0, 1.5))
        bars.append(Bar(iso_utc(START + timedelta(days=i)), price, high, low, price, 1_000_000 + rng.uniform(-200_000, 500_000), False))
    return bars


def make_universe(n: int, seed: int = 42) -> tuple[list[dict], dict[str, list[Bar]]]:
    rng = random.Random(seed)
    quotes, bars_by_symbol = [], {"SPY": make_bars(300, seed=999, start_price=400.0)}
    for i in range(n):
        symbol = f"S{i:05d}"
        bars = make_bars(300, seed=seed * 100_000 + i, start_price=rng.uniform(5, 500))
        bars_by_symbol[symbol] = bars
        quotes.append({
            "symbol": symbol, "price": bars[-1].close,
            "volume": rng.uniform(0, 5_000_000), "avg_volume": rng.uniform(0, 4_000_000),
            "sector": rng.choice(SECTORS), "industry": rng.choice(INDUSTRIES),
            "exchange": rng.choice(["NASDAQ", "NYSE"]), "quote_type": "EQUITY",
            "quote_source": "yahoo_quote", "quote_fetched_at": iso_utc(START + timedelta(days=299)),
        })
    return quotes, bars_by_symbol


def timed(fn, reps: int) -> dict[str, float]:
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    samples.sort()
    return {
        "p50": samples[len(samples) // 2], "p95": samples[min(len(samples) - 1, int(len(samples) * 0.95))],
        "mean": statistics.fmean(samples),
    }


def stdlib_workload(snapshot, n_queries: int) -> None:
    for i in range(n_queries):
        mode = i % 6
        if mode == 0:
            query_sort(snapshot.rows, "change_pct", descending=True)
        elif mode == 1:
            query_sort(snapshot.rows, "dollar_volume", descending=True)
        elif mode == 2:
            query_multi_sort(snapshot.rows, [("sector", False), ("rs_market", True)])
        elif mode == 3:
            query_groupby(snapshot.rows, "sector", "change_pct")
        elif mode == 4:
            query_groupby(snapshot.rows, "industry", "change_pct")
        else:
            filtered = tuple(r for r in snapshot.rows if (r.get("dollar_volume") or 0) > 1_000_000)
            query_sort(filtered, "tod_rvol", descending=True)


def polars_workload(polars_snapshot, n_queries: int) -> None:
    # Never `import polars` here -- tools/ is outside the backend/accel/ carve-out the
    # zero-install contract checker enforces; every Polars expression lives inside
    # backend/accel/feature_snapshot_polars.py, and this script only calls its methods.
    for i in range(n_queries):
        mode = i % 6
        if mode == 0:
            polars_snapshot.sort("change_pct")
        elif mode == 1:
            polars_snapshot.sort("dollar_volume")
        elif mode == 2:
            polars_snapshot.sort(["sector", "rs_market"], [False, True])
        elif mode == 3:
            polars_snapshot.groupby("sector", "change_pct")
        elif mode == 4:
            polars_snapshot.groupby("industry", "change_pct")
        else:
            polars_snapshot.filter_gt_then_sort("dollar_volume", 1_000_000, "tod_rvol")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"polars available: {accel.has_polars()}")
    market_as_of = iso_utc(START + timedelta(days=299))
    for n in (500, 3_000, 13_000):
        print(f"\n=== n={n} symbols ===")
        quotes, bars_by_symbol = make_universe(n)

        build_times = timed(lambda: build_snapshot(quotes, bars_by_symbol, ("yahoo",), market_as_of), reps=3)
        print(f"  stdlib snapshot build:      p50={build_times['p50']:8.1f}ms  p95={build_times['p95']:8.1f}ms  mean={build_times['mean']:8.1f}ms")
        snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), market_as_of)

        one_query = timed(lambda: stdlib_workload(snapshot, 1), reps=10)
        batch20 = timed(lambda: stdlib_workload(snapshot, 20), reps=5)
        batch100 = timed(lambda: stdlib_workload(snapshot, 100), reps=3)
        sector_gb = timed(lambda: query_groupby(snapshot.rows, "sector", "change_pct"), reps=10)
        industry_gb = timed(lambda: query_groupby(snapshot.rows, "industry", "change_pct"), reps=10)
        multisort = timed(lambda: query_multi_sort(snapshot.rows, [("sector", False), ("rs_market", True), ("dollar_volume", True), ("symbol", False)]), reps=10)
        ordered = query_sort(snapshot.rows, "dollar_volume", descending=True)
        proj20 = timed(lambda: query_project(ordered[:20], ["symbol", "last", "change_pct"], limit=20), reps=20)
        proj_all = timed(lambda: query_project(ordered, None), reps=5)

        print(f"  stdlib 1 query:             p50={one_query['p50']:8.3f}ms  p95={one_query['p95']:8.3f}ms  mean={one_query['mean']:8.3f}ms")
        print(f"  stdlib 20-query batch:      p50={batch20['p50']:8.2f}ms  p95={batch20['p95']:8.2f}ms  mean={batch20['mean']:8.2f}ms")
        print(f"  stdlib 100-query batch:     p50={batch100['p50']:8.2f}ms  p95={batch100['p95']:8.2f}ms  mean={batch100['mean']:8.2f}ms")
        print(f"  stdlib sector groupby:      p50={sector_gb['p50']:8.3f}ms")
        print(f"  stdlib industry groupby:    p50={industry_gb['p50']:8.3f}ms")
        print(f"  stdlib 4-key multi-sort:    p50={multisort['p50']:8.3f}ms")
        print(f"  stdlib 20-row projection:   p50={proj20['p50']:8.4f}ms")
        print(f"  stdlib ALL-row projection:  p50={proj_all['p50']:8.3f}ms")

        if not accel.has_polars():
            print("  (polars not installed in this interpreter -- skipping accelerated comparison)")
            continue

        from backend.accel.feature_snapshot_polars import PolarsSnapshot

        pl_build_times = timed(lambda: PolarsSnapshot(snapshot), reps=3)
        print(f"  polars frame build (from already-built Snapshot): p50={pl_build_times['p50']:8.1f}ms  mean={pl_build_times['mean']:8.1f}ms")
        polars_snapshot = PolarsSnapshot(snapshot)

        pl_one = timed(lambda: polars_workload(polars_snapshot, 1), reps=10)
        pl_batch20 = timed(lambda: polars_workload(polars_snapshot, 20), reps=5)
        pl_batch100 = timed(lambda: polars_workload(polars_snapshot, 100), reps=3)
        pl_sector_gb = timed(lambda: polars_snapshot.groupby("sector", "change_pct"), reps=10)
        pl_industry_gb = timed(lambda: polars_snapshot.groupby("industry", "change_pct"), reps=10)
        pl_multisort = timed(lambda: polars_snapshot.sort(["sector", "rs_market", "dollar_volume"], [False, True, True]), reps=10)
        pl_ordered = polars_snapshot.sort("dollar_volume")
        pl_proj20 = timed(lambda: polars_snapshot.project(pl_ordered, ["symbol", "last", "change_pct"], limit=20), reps=20)
        pl_proj_all = timed(lambda: polars_snapshot.project(pl_ordered, None), reps=5)

        print(f"  polars 1 query:             p50={pl_one['p50']:8.3f}ms  ({one_query['p50'] / pl_one['p50']:5.2f}x vs stdlib)" if pl_one['p50'] else "")
        print(f"  polars 20-query batch:      p50={pl_batch20['p50']:8.2f}ms  ({batch20['p50'] / pl_batch20['p50']:5.2f}x vs stdlib)")
        print(f"  polars 100-query batch:     p50={pl_batch100['p50']:8.2f}ms  ({batch100['p50'] / pl_batch100['p50']:5.2f}x vs stdlib)")
        print(f"  polars sector groupby:      p50={pl_sector_gb['p50']:8.3f}ms  ({sector_gb['p50'] / pl_sector_gb['p50']:5.2f}x vs stdlib)")
        print(f"  polars industry groupby:    p50={pl_industry_gb['p50']:8.3f}ms  ({industry_gb['p50'] / pl_industry_gb['p50']:5.2f}x vs stdlib)")
        print(f"  polars 3-key multi-sort:    p50={pl_multisort['p50']:8.3f}ms  ({multisort['p50'] / pl_multisort['p50']:5.2f}x vs stdlib)")
        print(f"  polars 20-row projection:   p50={pl_proj20['p50']:8.4f}ms  ({proj20['p50'] / pl_proj20['p50']:5.2f}x vs stdlib)")
        print(f"  polars ALL-row projection:  p50={pl_proj_all['p50']:8.3f}ms  ({proj_all['p50'] / pl_proj_all['p50']:5.2f}x vs stdlib)")


if __name__ == "__main__":
    main()
