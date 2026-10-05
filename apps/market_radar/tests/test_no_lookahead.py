import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.market_data import DemoProvider
from backend.schemas import Bar, iso_utc
from backend.setups import get_setup

UTC=timezone.utc

class NoLookaheadTests(unittest.TestCase):
    def test_provider_excludes_future_bar_before_setup_evaluation(self):
        start=datetime(2026,1,1,tzinfo=UTC)
        bars=[]
        for i in range(50):
            close=100+i*.05
            bars.append(Bar(iso_utc(start+timedelta(hours=i)),close-.1,close+.3,close-.4,close,1000,False))
        future=Bar(iso_utc(start+timedelta(hours=50)),102,110,101,109,1_000_000,False)
        cutoff=future.timestamp  # prior bar is complete; the future bar is still partial at this instant
        setup=get_setup('volume_spike')
        baseline=setup.evaluator(bars,setup.thresholds)
        sensitive=setup.evaluator(bars+[future],setup.thresholds)
        self.assertNotEqual(baseline,sensitive,'test data must make the future bar material')
        with tempfile.TemporaryDirectory() as td:
            fixture=Path(td)/'bars.json'
            fixture.write_text(json.dumps({'bars':{'TEST:1h':[bar.to_dict() for bar in bars+[future]]}}),encoding='utf-8')
            fetched=DemoProvider(fixture).fetch_bars('TEST','1h',cutoff,30)
        self.assertEqual(fetched[-1].timestamp,bars[-1].timestamp)
        self.assertEqual(baseline,setup.evaluator(fetched,setup.thresholds))

    def test_setup_contract_declares_partial_bar_exclusion(self):
        for setup_id in ('momentum_acceleration','nr4','volume_spike','pullback_ema20'):
            self.assertIn('partial_bar',get_setup(setup_id).exclusion_rules)
