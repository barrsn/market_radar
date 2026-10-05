"""Setup event study for Market Radar (research service, not part of the zero-install runtime).

Question: after a Market Radar daily setup fires, do forward returns beat an
unconditional baseline of the same stocks over the same period, out of sample?

Design (fixed before looking at results):
- Universe: the bundled `us_liquid` list (68 current large liquid US names).
  This is a survivor universe, which biases long results upward.
- Data: Yahoo daily bars via yfinance, split/dividend adjusted.
- Signals: the runtime evaluators with their catalog thresholds (no tuning),
  evaluated on each completed-bar prefix only.
- Trade: enter at the next bar's open, exit at the close H bars later,
  5 bps per side. Short-side setups are scored on the inverted return.
- Baseline: the same trade entered on every bar of the same symbols in the
  same period. Excess = event mean minus baseline mean.
- Inference: returns averaged per entry date, t-test across dates
  (a date-clustered test), Holm correction across all setup x horizon tests.
- Split: discovery before 2022-01-01, holdout from 2022-01-01.
  PASS requires holdout excess > 0 with Holm p < 0.05, the same sign in
  discovery and at least 30 holdout event dates. Fewer events: INSUFFICIENT.
- vectorbt simulates each setup's trades on the holdout (one position per
  symbol, fixed holding period) to report a portfolio view next to the
  event statistics. Polars does the aggregation.

Run with the algotds interpreter:
    python apps/market_radar/research/setup_event_study.py --years 10
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "apps" / "market_radar"
WORKSPACE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(APP_ROOT))

HOLDOUT_START = "2022-01-01"
HORIZONS = (5, 20)
COST_PER_SIDE = 0.0005
MIN_EVENT_DATES = 30
ALPHA = 0.05
SKIP_SETUPS = {"opportunity_radar"}


def load_universe() -> list[str]:
    config = json.loads((APP_ROOT / "configs" / "universes.json").read_text(encoding="utf-8"))
    return next(u["symbols"] for u in config["universes"] if u["universe_id"] == "us_liquid")


def download(symbols: list[str], years: int):
    import yfinance as yf

    frame = yf.download(symbols, period=f"{years}y", interval="1d", auto_adjust=True, group_by="ticker", progress=False, threads=True)
    out = {}
    for symbol in symbols:
        try:
            data = frame[symbol].dropna()
        except KeyError:
            continue
        if len(data) >= 400:
            out[symbol] = data
    return out


def signals_for_symbol(args):
    """Evaluate every daily setup on each completed-bar prefix of one symbol."""
    symbol, rows, setup_ids = args
    from backend.schemas import Bar
    from backend.setups import SETUPS

    bars = [Bar(ts, o, h, l, c, v, False) for ts, o, h, l, c, v in rows]
    out = []
    for setup_id in setup_ids:
        setup = SETUPS[setup_id]
        window = setup.required_history_bars + 120
        for index in range(setup.required_history_bars - 1, len(bars)):
            result = setup.evaluator(bars[max(0, index + 1 - window): index + 1], setup.thresholds)
            if result.matched:
                out.append((symbol, index, setup_id, result.side))
    return out


def t_test(values):
    n = len(values)
    if n < 2:
        return None, None
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    if var == 0:
        return None, None
    t = mean / math.sqrt(var / n)
    # Normal approximation is adequate for n >= 30, which the PASS rule requires anyway.
    p = math.erfc(abs(t) / math.sqrt(2))
    return t, p


def holm(pvalues: dict) -> dict:
    ordered = sorted((p, key) for key, p in pvalues.items() if p is not None)
    m = len(ordered)
    adjusted, running = {}, 0.0
    for rank, (p, key) in enumerate(ordered):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[key] = running
    return adjusted


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", type=int, default=10)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    parser.add_argument("--out", default=str(WORKSPACE / "output" / "market_radar" / "event_study"))
    args = parser.parse_args()

    import numpy as np
    import pandas as pd
    import polars as pl
    import vectorbt as vbt
    from backend.setups import SETUPS

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    setup_ids = [s for s, d in SETUPS.items() if "1d" in d.supported_timeframes and s not in SKIP_SETUPS and not d.pack_members]

    symbols = load_universe()
    data = download(symbols, args.years)
    print(f"downloaded {len(data)}/{len(symbols)} symbols in {time.monotonic() - started:.0f}s", flush=True)

    tasks = []
    for symbol, frame in data.items():
        rows = [(ts.strftime("%Y-%m-%dT%H:%M:%SZ") if ts.tzinfo else ts.strftime("%Y-%m-%dT00:00:00Z"), float(r.Open), float(max(r.High, r.Open, r.Close)), float(min(r.Low, r.Open, r.Close)), float(r.Close), float(r.Volume))
                for ts, r in frame.iterrows()]
        tasks.append((symbol, rows, setup_ids))
    t0 = time.monotonic()
    events = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for chunk in pool.map(signals_for_symbol, tasks):
            events.extend(chunk)
    signal_seconds = time.monotonic() - t0
    print(f"{len(events)} events from {len(setup_ids)} setups in {signal_seconds:.0f}s", flush=True)

    # Forward returns for every bar (entry next open, exit close H bars later).
    base_rows = []
    returns = {}
    for symbol, frame in data.items():
        opens, closes = frame["Open"].to_numpy(), frame["Close"].to_numpy()
        dates = frame.index.strftime("%Y-%m-%d").to_numpy()
        for h in HORIZONS:
            fwd = np.full(len(frame), np.nan)
            # Signal on bar t, buy the open of t+1, hold h bars, sell the close of t+h.
            valid = np.arange(len(frame) - h)
            fwd[valid] = closes[valid + h] / opens[valid + 1] - 1.0 - 2 * COST_PER_SIDE
            returns[(symbol, h)] = fwd
            base_rows.append(pl.DataFrame({"symbol": symbol, "h": h, "date": dates, "ret": fwd}))
    base = pl.concat(base_rows).drop_nulls().filter(pl.col("ret").is_not_nan())
    base = base.with_columns((pl.col("date") >= HOLDOUT_START).alias("holdout"))
    baseline = base.group_by(["h", "holdout"]).agg(pl.col("ret").mean().alias("base_mean"))

    event_rows = []
    for symbol, index, setup_id, side in events:
        frame = data[symbol]
        date = frame.index[index].strftime("%Y-%m-%d")
        for h in HORIZONS:
            ret = returns[(symbol, h)][index]
            if not np.isnan(ret):
                sign = -1.0 if side == "short" else 1.0
                event_rows.append((setup_id, symbol, date, h, side, float(sign * (ret + 2 * COST_PER_SIDE) - 2 * COST_PER_SIDE)))
    ev = pl.DataFrame(event_rows, schema=["setup_id", "symbol", "date", "h", "side", "ret"], orient="row")
    ev = ev.with_columns((pl.col("date") >= HOLDOUT_START).alias("holdout"))
    ev.write_parquet(out_dir / "events.parquet")

    # Date-clustered excess returns.
    # A short event is compared with shorting every bar: -(gross baseline) minus costs.
    short_base = -(pl.col("base_mean") + 2 * COST_PER_SIDE) - 2 * COST_PER_SIDE
    ev = ev.join(baseline, on=["h", "holdout"]).with_columns(
        (pl.col("ret") - pl.when(pl.col("side") == "short").then(short_base).otherwise(pl.col("base_mean"))).alias("excess")
    )
    per_date = ev.group_by(["setup_id", "h", "holdout", "date"]).agg(pl.col("excess").mean(), pl.col("ret").mean().alias("ret"), pl.len().alias("n"))
    stats = {}
    for (setup_id, h, holdout), group in per_date.group_by(["setup_id", "h", "holdout"]):
        values = group["excess"].to_list()
        t, p = t_test(values)
        stats[(setup_id, h, holdout)] = {
            "event_dates": len(values), "events": int(group["n"].sum()),
            "mean_ret": float(group["ret"].mean()), "mean_excess": float(np.mean(values)), "t": t, "p": p,
        }
    adjusted = holm({(s, h): v["p"] if v["mean_excess"] > 0 else 1.0 for (s, h, ho), v in stats.items() if ho})

    # vectorbt portfolio view on the holdout, one position per symbol.
    closes = pd.DataFrame({s: f["Close"] for s, f in data.items()}).loc[HOLDOUT_START:]
    opens = pd.DataFrame({s: f["Open"] for s, f in data.items()}).loc[HOLDOUT_START:]
    bh = vbt.Portfolio.from_holding(closes, fees=COST_PER_SIDE, freq="1D")
    bh_sharpe = float(np.nanmedian(bh.sharpe_ratio().to_numpy()))
    results = []
    for setup_id in setup_ids:
        for h in HORIZONS:
            dis = stats.get((setup_id, h, False), {})
            hold = stats.get((setup_id, h, True), {})
            portfolio = {}
            sub = ev.filter((pl.col("setup_id") == setup_id) & (pl.col("h") == h) & pl.col("holdout"))
            if sub.height:
                frames = {}
                for wanted in ("long", "short"):
                    marks = pd.DataFrame(False, index=opens.index, columns=opens.columns)
                    part = sub.filter(pl.col("side") == wanted) if wanted == "short" else sub.filter(pl.col("side") != "short")
                    for sym, date in zip(part["symbol"].to_list(), part["date"].to_list()):
                        loc = opens.index.searchsorted(pd.Timestamp(date)) + 1
                        if loc < len(opens.index):
                            marks.iloc[loc, marks.columns.get_loc(sym)] = True
                    frames[wanted] = marks
                # Enter at the next open, exit at the open h bars later (about the close of bar t+h).
                pf = vbt.Portfolio.from_signals(
                    opens,
                    entries=frames["long"], exits=frames["long"].shift(h, fill_value=False),
                    short_entries=frames["short"], short_exits=frames["short"].shift(h, fill_value=False),
                    fees=COST_PER_SIDE, freq="1D",
                )
                counts = pf.trades.count()
                traded = counts > 0
                portfolio = {
                    "median_sharpe_traded_symbols": float(np.nanmedian(pf.sharpe_ratio()[traded].to_numpy())) if traded.any() else None,
                    "win_rate": float(np.nanmean(pf.trades.win_rate()[traded].to_numpy())) if traded.any() else None,
                    "trades": int(counts.sum()),
                }
            p_holm = adjusted.get((setup_id, h))
            if hold.get("event_dates", 0) < MIN_EVENT_DATES:
                verdict = "INSUFFICIENT"
            elif hold["mean_excess"] > 0 and p_holm is not None and p_holm < ALPHA and dis.get("mean_excess", -1) > 0:
                verdict = "PASS"
            else:
                verdict = "FAIL"
            results.append({"setup_id": setup_id, "horizon": h, "verdict": verdict, "p_holm": p_holm, "discovery": dis, "holdout": hold, "holdout_portfolio": portfolio})

    passed = [r for r in results if r["verdict"] == "PASS"]
    report = {
        "run_id": run_id,
        "overall": "PASS" if passed else "FAIL",
        "design": __doc__.split("Run with")[0].strip(),
        "universe_size": len(data),
        "setups": setup_ids,
        "horizons": HORIZONS,
        "holdout_start": HOLDOUT_START,
        "cost_per_side": COST_PER_SIDE,
        "buy_and_hold_median_sharpe_holdout": bh_sharpe,
        "timing_seconds": {"total": round(time.monotonic() - started, 1), "signals": round(signal_seconds, 1)},
        "passed": [(r["setup_id"], r["horizon"]) for r in passed],
        "results": results,
        "caveats": [
            "Survivor universe of current liquid names biases long setups upward.",
            "Yahoo adjusted daily data; no point-in-time universe or delisting returns.",
            "Heuristic setups with catalog thresholds; this is an evaluation, not a strategy.",
        ],
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, default=float), encoding="utf-8")
    lines = [f"# Setup event study {run_id}", "", f"Overall: **{report['overall']}** ({len(passed)} of {len(results)} tests passed)", "",
             f"Universe {len(data)} symbols, holdout from {HOLDOUT_START}, {COST_PER_SIDE * 1e4:.0f} bps per side, buy-and-hold median Sharpe {bh_sharpe:.2f}.", "",
             "| Setup | H | Verdict | Holdout dates | Holdout mean | Excess | Holm p | Discovery excess | vbt median Sharpe |", "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for r in sorted(results, key=lambda r: (r["verdict"] != "PASS", -(r["holdout"].get("mean_excess") or -9))):
        ho, di, pf = r["holdout"], r["discovery"], r["holdout_portfolio"]
        fmt = lambda v, pct=True: "-" if v is None else (f"{v * 100:.2f}%" if pct else f"{v:.3f}")
        lines.append(f"| {r['setup_id']} | {r['horizon']} | {r['verdict']} | {ho.get('event_dates', 0)} | {fmt(ho.get('mean_ret'))} | {fmt(ho.get('mean_excess'))} | {fmt(r['p_holm'], False)} | {fmt(di.get('mean_excess'))} | {fmt(pf.get('median_sharpe_traded_symbols'), False)} |")
    lines += ["", "Caveats:", *[f"- {c}" for c in report["caveats"]]]
    (out_dir / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:4]))
    print(f"artifacts: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
