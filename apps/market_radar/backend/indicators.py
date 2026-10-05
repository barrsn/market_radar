from __future__ import annotations

from math import sqrt
from statistics import fmean
from typing import Sequence


def sma(values: Sequence[float], period: int) -> float | None:
    if period <= 0 or len(values) < period:
        return None
    return fmean(float(v) for v in values[-period:])


def sma_series(values: Sequence[float], period: int) -> list[float | None]:
    if period <= 0:
        return [None] * len(values)
    out: list[float | None] = []
    rolling = 0.0
    for index, value in enumerate(values):
        rolling += float(value)
        if index >= period:
            rolling -= float(values[index - period])
        out.append(rolling / period if index >= period - 1 else None)
    return out


def ema_series(values: Sequence[float], period: int) -> list[float]:
    if not values or period <= 0:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def percent_return(values: Sequence[float], periods: int) -> float | None:
    if periods <= 0 or len(values) <= periods or values[-1 - periods] == 0:
        return None
    return float(values[-1]) / float(values[-1 - periods]) - 1.0


def true_ranges(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> list[float]:
    if not closes:
        return []
    out = [float(highs[0]) - float(lows[0])]
    for index in range(1, len(closes)):
        previous_close = float(closes[index - 1])
        out.append(max(float(highs[index]) - float(lows[index]), abs(float(highs[index]) - previous_close), abs(float(lows[index]) - previous_close)))
    return out


def average_true_range(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    return fmean(true_ranges(highs, lows, closes)[-period:])


def relative_volume(volumes: Sequence[float], period: int = 20) -> float | None:
    if len(volumes) < period + 1:
        return None
    baseline = fmean(float(v) for v in volumes[-period - 1:-1])
    return None if baseline <= 0 else float(volumes[-1]) / baseline


def standard_deviation(values: Sequence[float], period: int) -> float | None:
    if period <= 1 or len(values) < period:
        return None
    sample = [float(v) for v in values[-period:]]
    mean = fmean(sample)
    return sqrt(fmean((value - mean) ** 2 for value in sample))


def bollinger_width(values: Sequence[float], period: int = 20, deviations: float = 2.0) -> float | None:
    mean = sma(values, period)
    std = standard_deviation(values, period)
    if mean is None or std is None or mean == 0:
        return None
    return (2.0 * deviations * std) / abs(mean)


def linear_slope(values: Sequence[float], period: int) -> float | None:
    if period <= 1 or len(values) < period:
        return None
    ys = [float(v) for v in values[-period:]]
    x_mean = (period - 1) / 2.0
    y_mean = fmean(ys)
    denominator = sum((x - x_mean) ** 2 for x in range(period))
    if denominator == 0:
        return None
    slope = sum((x - x_mean) * (y - y_mean) for x, y in enumerate(ys)) / denominator
    return slope / abs(y_mean) if y_mean else 0.0


def percentile_rank(values: Sequence[float], current: float | None = None) -> float | None:
    if not values:
        return None
    sample = [float(v) for v in values]
    current_value = float(sample[-1] if current is None else current)
    below = sum(value < current_value for value in sample)
    equal = sum(value == current_value for value in sample)
    return (below + 0.5 * equal) / len(sample)


def close_location(open_: float, high: float, low: float, close: float) -> float:
    spread = float(high) - float(low)
    if spread <= 0:
        return 0.5
    return (float(close) - float(low)) / spread


def compact_number(value: float) -> float:
    return round(float(value), 6)


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def rsi_series(values: Sequence[float], period: int = 14) -> list[float | None]:
    """Wilder RSI; the first ``period`` entries are None."""
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) <= period:
        return out
    gains = losses = 0.0
    for index in range(1, period + 1):
        change = float(values[index]) - float(values[index - 1])
        gains += max(change, 0.0)
        losses += max(-change, 0.0)
    avg_gain, avg_loss = gains / period, losses / period

    def value(gain: float, loss: float) -> float:
        if loss == 0:
            return 100.0 if gain > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + gain / loss)

    out[period] = value(avg_gain, avg_loss)
    for index in range(period + 1, len(values)):
        change = float(values[index]) - float(values[index - 1])
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
        out[index] = value(avg_gain, avg_loss)
    return out


def macd_histogram(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> list[float]:
    fast_ema = ema_series(values, fast)
    slow_ema = ema_series(values, slow)
    line = [a - b for a, b in zip(fast_ema, slow_ema)]
    signal_line = ema_series(line, signal)
    return [a - b for a, b in zip(line, signal_line)]


def average_directional_index(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14) -> float | None:
    """Wilder ADX (trend strength, 0-100, direction-agnostic). Needs at least
    2*period+1 bars for a stable reading. Uses Wilder-smoothed +DM/-DM/TR for
    +DI/-DI, then a simple mean of the trailing `period` DX values for the final
    ADX -- a standard, widely-used approximation of Wilder's own recursive DX
    smoothing, not a claim of bit-exact parity with any specific vendor's ADX."""
    n = len(closes)
    if period <= 0 or n < 2 * period + 1:
        return None
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up = float(highs[i]) - float(highs[i - 1])
        down = float(lows[i - 1]) - float(lows[i])
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0
    tr = true_ranges(highs, lows, closes)

    def wilder_smooth(series: list[float]) -> list[float | None]:
        out: list[float | None] = [None] * len(series)
        total = sum(series[1:period + 1])
        out[period] = total
        for i in range(period + 1, len(series)):
            total = total - total / period + series[i]
            out[i] = total
        return out

    smoothed_tr = wilder_smooth(tr)
    smoothed_plus = wilder_smooth(plus_dm)
    smoothed_minus = wilder_smooth(minus_dm)
    dx_values: list[float] = []
    for i in range(period, n):
        total_tr = smoothed_tr[i]
        if not total_tr:
            continue
        plus_di = 100.0 * smoothed_plus[i] / total_tr
        minus_di = 100.0 * smoothed_minus[i] / total_tr
        denominator = plus_di + minus_di
        dx_values.append(0.0 if denominator == 0 else 100.0 * abs(plus_di - minus_di) / denominator)
    if len(dx_values) < period:
        return None
    return fmean(dx_values[-period:])


def commodity_channel_index(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 20) -> float | None:
    if period <= 1 or len(closes) < period:
        return None
    typical = [(float(h) + float(l) + float(c)) / 3.0 for h, l, c in zip(highs[-period:], lows[-period:], closes[-period:])]
    mean = fmean(typical)
    deviation = fmean(abs(value - mean) for value in typical)
    return 0.0 if deviation == 0 else (typical[-1] - mean) / (0.015 * deviation)


def swing_high_indices(highs: Sequence[float], window: int) -> list[int]:
    """Bars whose high is the maximum of ``window`` bars on each side (confirmed pivots only)."""
    out = []
    for index in range(window, len(highs) - window):
        segment = highs[index - window:index + window + 1]
        if float(highs[index]) >= max(float(v) for v in segment) and (not out or index - out[-1] > window):
            out.append(index)
    return out


def rolling_bollinger_width(values: Sequence[float], period: int = 20, deviations: float = 2.0) -> list[float]:
    """Bollinger width for every complete window, O(n) with running sums (population std)."""
    out: list[float] = []
    total = total_sq = 0.0
    for index, raw in enumerate(values):
        value = float(raw)
        total += value
        total_sq += value * value
        if index >= period:
            old = float(values[index - period])
            total -= old
            total_sq -= old * old
        if index >= period - 1:
            mean = total / period
            variance = max(total_sq / period - mean * mean, 0.0)
            out.append(0.0 if mean == 0 else (2.0 * deviations * sqrt(variance)) / abs(mean))
    return out
