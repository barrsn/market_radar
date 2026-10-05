"""Helpers shared by the setup evaluator modules."""
from __future__ import annotations

from .indicators import average_true_range, clamp, percent_return, relative_volume
from .schemas import Bar, SetupResult


def vectors(bars: list[Bar]):
    return (
        [b.open for b in bars],
        [b.high for b in bars],
        [b.low for b in bars],
        [b.close for b in bars],
        [b.volume for b in bars],
    )


def common_evidence(bars: list[Bar]) -> dict:
    _, highs, lows, closes, volumes = vectors(bars)
    atr = average_true_range(highs, lows, closes, 14)
    rvol = relative_volume(volumes, 20)
    return {
        "price": round(closes[-1], 4),
        "change_1": None if percent_return(closes, 1) is None else round(percent_return(closes, 1), 6),
        "relative_volume": None if rvol is None else round(rvol, 4),
        "atr_14": None if atr is None else round(atr, 6),
        "dollar_volume": round(closes[-1] * volumes[-1], 2),
    }


def insufficient(side: str, explanation: str) -> SetupResult:
    return SetupResult(False, side, 0.0, {}, "insufficient_history", explanation)


def rules_quality(rules: dict[str, bool], bonus: float = 0.0) -> float:
    return clamp(sum(1 for value in rules.values() if value) / len(rules) * 80 + bonus)


def rules_result(side: str, rules: dict[str, bool], quality: float, evidence: dict, exclusion: str, explanation: str) -> SetupResult:
    """Every rule is published as a boolean so near misses can show what failed."""
    matched = all(rules.values())
    return SetupResult(matched, side, round(quality, 2), {**evidence, **rules}, None if matched else exclusion, explanation)


def threshold_quality(components: list[tuple[float, float]], cap: float = 3.0) -> float:
    """0-100 score from (value / threshold, weight) pairs.

    50 means every threshold is exactly met, 100 means every component is at
    ``cap`` times its threshold, and anything below 50 has a missed threshold.
    It avoids the saturation where every match scored 100.
    """
    total = sum(weight for _, weight in components) or 1.0
    base = sum(min(max(ratio, 0.0), 1.0) * weight for ratio, weight in components) / total
    excess = sum(min(max((ratio - 1.0) / (cap - 1.0), 0.0), 1.0) * weight for ratio, weight in components) / total
    return clamp(50.0 * base + 50.0 * excess)
