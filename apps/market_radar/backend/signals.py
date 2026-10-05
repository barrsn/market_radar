"""Historical setup markers for the chart.

Each marker is computed by evaluating a setup on the bars that were complete at
that bar's close (a strictly causal prefix), so a marker never uses later data.
"""
from __future__ import annotations

from .schemas import Bar
from .setups import SETUPS

MAX_MARKER_SETUPS = 12
MAX_MARKER_BARS = 250
DEFAULT_MARKER_SETUPS = ("vsa_spring", "vsa_upthrust", "vsa_test", "vsa_shakeout", "vsa_climax", "vsa_stopping_volume", "vsa_no_supply", "vsa_no_demand")
SHORT_LABELS = {
    "vsa_spring": "SP", "vsa_upthrust": "UT", "vsa_test": "T", "vsa_shakeout": "SO", "vsa_climax": "CL",
    "vsa_effort_vs_result": "EvR", "vsa_stopping_volume": "SV", "vsa_no_supply": "NS", "vsa_no_demand": "ND",
    "breakout_20": "BO", "pocket_pivot": "PP", "nr7": "NR7", "nr4": "NR4", "inside_bar": "IB", "vcp": "VCP",
    "macd_bull_cross": "MACD", "opening_range_breakout": "ORB", "stage_two_breakout": "S2", "cup_with_handle": "CwH", "double_bottom": "W", "ichimoku_bull": "ICH", "aroon_cross": "AR", "psar_flip": "SAR", "volume_dry_up": "DRY", "vwap_reclaim": "VW", "ema_cross_20_50": "X", "rsi2_pullback": "R2", "volume_spike": "V",
}


def parse_setup_ids(raw: str | None, timeframe: str) -> list[str]:
    requested = [item.strip() for item in (raw or "").split(",") if item.strip()] or list(DEFAULT_MARKER_SETUPS)
    unknown = [item for item in requested if item not in SETUPS or SETUPS[item].pack_members]
    if unknown:
        raise ValueError(f"unknown marker setups: {unknown[:5]}")
    if len(requested) > MAX_MARKER_SETUPS:
        raise ValueError(f"at most {MAX_MARKER_SETUPS} marker setups")
    return [item for item in dict.fromkeys(requested) if timeframe in SETUPS[item].supported_timeframes]


def signal_markers(bars: list[Bar], setup_ids: list[str], max_bars: int = MAX_MARKER_BARS) -> list[dict]:
    completed = [bar for bar in bars if not bar.is_partial_bar]
    markers: list[dict] = []
    start = max(0, len(completed) - max_bars)
    for setup_id in setup_ids:
        setup = SETUPS[setup_id]
        window = setup.required_history_bars + 120  # long enough for EMA seeds to converge
        for index in range(max(start, setup.required_history_bars - 1), len(completed)):
            prefix = completed[max(0, index + 1 - window): index + 1]
            result = setup.evaluator(prefix, setup.thresholds)
            if not result.matched:
                continue
            markers.append({
                "timestamp": completed[index].timestamp,
                "setup_id": setup_id,
                "label": SHORT_LABELS.get(setup_id, setup_id[:3].upper()),
                "name": setup.display_name,
                "side": result.side,
                "quality": result.quality,
                "event_status": result.evidence.get("event_status"),
                "levels": result.evidence.get("levels") or {},
            })
    markers.sort(key=lambda item: (item["timestamp"], item["setup_id"]))
    return markers
