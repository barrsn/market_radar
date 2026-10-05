// Invoked by tests/test_chart_frontend.py with node; reads JSON bars on stdin.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'frontend', 'chart.js'), 'utf8');
const sandbox = { console, Intl, Math, Date, JSON };
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(source, sandbox);
const TA = sandbox.RadarTA;

const bars = JSON.parse(fs.readFileSync(0, 'utf8'));
const closes = bars.map(b => b.close);

function all(input) {
  const c = input.map(b => b.close);
  const macd = TA.macd(c);
  const bb = TA.bollinger(c);
  const kc = TA.keltner(input);
  const dc = TA.donchian(input);
  const st = TA.supertrend(input);
  const adx = TA.adx(input);
  const stoch = TA.stochastic(input);
  return {
    sma20: TA.sma(c, 20), ema20: TA.ema(c, 20), rsi: TA.rsi(c), atr: TA.atr(input),
    macd: macd.line, macdSignal: macd.signal, bbUpper: bb.upper, kcUpper: kc.upper,
    dcUpper: dc.upper, supertrend: st.line, adx: adx.adx, obv: TA.obv(input), mfi: TA.mfi(input),
    stochK: stoch.k, stochD: stoch.d, rvol: TA.rvol(input), vwap: TA.vwap(input),
  };
}

// Prefix invariance: values at bar i must not change when later bars are appended.
const full = all(bars);
const cut = Math.floor(bars.length * 0.6);
const prefix = all(bars.slice(0, cut));
const violations = [];
for (const key of Object.keys(full)) {
  for (let i = 0; i < cut; i += 1) {
    const a = full[key][i]; const b = prefix[key][i];
    if (a == null && b == null) continue;
    if (a == null || b == null || Math.abs(a - b) > 1e-9 * Math.max(1, Math.abs(a))) { violations.push(`${key}@${i}`); break; }
  }
}
process.stdout.write(JSON.stringify({ rsi: full.rsi, sma20: full.sma20, bbUpper: full.bbUpper, dcUpper: full.dcUpper, violations, closesLength: closes.length }));
