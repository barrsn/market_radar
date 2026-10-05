from __future__ import annotations

import json
import math
import shutil
import subprocess
import unittest
from pathlib import Path

from backend.indicators import rsi_series, sma

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def sample_bars(count=260):
    bars = []
    price = 50.0
    for index in range(count):
        drift = math.sin(index / 7) * 0.8 + math.cos(index / 3) * 0.3
        close = max(1.0, price + drift)
        hour = 13 + (index % 7)
        bars.append({
            "timestamp": f"2026-0{1 + index // 60 % 9}-{1 + index % 27:02d}T{hour:02d}:30:00Z",
            "open": price, "high": max(price, close) + 0.4, "low": min(price, close) - 0.4,
            "close": close, "volume": 1_000_000 + (index % 11) * 50_000, "is_partial_bar": False,
        })
        price = close
    return bars


@unittest.skipUnless(NODE, "node is not installed; chart math parity is checked where available")
class ChartMathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = sample_bars()
        completed = subprocess.run([NODE, str(ROOT / "tests" / "js" / "chart_math_check.cjs")], input=json.dumps(cls.bars), capture_output=True, text=True, timeout=60, check=True)
        cls.result = json.loads(completed.stdout)

    def test_indicators_are_prefix_invariant(self):
        self.assertEqual(self.result["violations"], [])

    def test_rsi_matches_backend(self):
        closes = [bar["close"] for bar in self.bars]
        backend = rsi_series(closes, 14)
        for index, (js, py) in enumerate(zip(self.result["rsi"], backend)):
            with self.subTest(index=index):
                if py is None:
                    self.assertIsNone(js)
                else:
                    self.assertAlmostEqual(js, py, places=9)

    def test_sma_matches_backend(self):
        closes = [bar["close"] for bar in self.bars]
        for index in (19, 50, 120, len(closes) - 1):
            self.assertAlmostEqual(self.result["sma20"][index], sma(closes[: index + 1], 20), places=9)
        self.assertIsNone(self.result["sma20"][18])

    def test_donchian_excludes_the_current_bar(self):
        index = 100
        expected = max(bar["high"] for bar in self.bars[index - 20:index])
        self.assertAlmostEqual(self.result["dcUpper"][index], expected, places=9)


if __name__ == "__main__":
    unittest.main()
