"""Read-only summary of the latest offline setup event study.

The study itself (apps/market_radar/research/setup_event_study.py) runs in the
algotds research environment and writes to the workspace output folder. The
runtime only reads its report.json; a missing report is not an error.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def study_root(app_root: Path) -> Path:
    override = os.environ.get("MARKET_RADAR_EVENT_STUDY_DIR")
    if override:
        return Path(override)
    # app_root = <workspace>/apps/market_radar/apps/market_radar
    return Path(app_root).resolve().parents[3] / "output" / "market_radar" / "event_study"


def latest_setup_evidence(app_root: Path) -> dict:
    root = study_root(app_root)
    try:
        runs = sorted(path for path in root.iterdir() if (path / "report.json").is_file())
    except OSError:
        runs = []
    if not runs:
        return {"available": False, "setups": {}}
    report = json.loads((runs[-1] / "report.json").read_text(encoding="utf-8"))
    setups: dict[str, dict] = {}
    for item in report.get("results", []):
        holdout = item.get("holdout") or {}
        setups.setdefault(item["setup_id"], {})[str(item["horizon"])] = {
            "verdict": item["verdict"],
            "holdout_event_dates": holdout.get("event_dates"),
            "holdout_mean_return": holdout.get("mean_ret"),
            "holdout_excess": holdout.get("mean_excess"),
            "p_holm": item.get("p_holm"),
        }
    return {
        "available": True,
        "run_id": report.get("run_id"),
        "overall": report.get("overall"),
        "universe_size": report.get("universe_size"),
        "holdout_start": report.get("holdout_start"),
        "cost_per_side": report.get("cost_per_side"),
        "buy_and_hold_median_sharpe_holdout": report.get("buy_and_hold_median_sharpe_holdout"),
        "caveats": report.get("caveats", []),
        "setups": setups,
    }
