'use strict';

/*
 * Market Radar chart engine (dependency-free Canvas).
 * - Indicator math is causal: every value at bar i uses bars <= i only.
 * - The forming (partial) bar is drawn hollow and labelled; it is never used by setups.
 * - Two stacked canvases: the base layer redraws on data/option/viewport changes,
 *   the overlay layer redraws on pointer moves (crosshair) only.
 */
(function (global) {
  // ---------------------------------------------------------------- math
  const TA = {
    sma(values, period) {
      const out = new Array(values.length).fill(null);
      let sum = 0;
      for (let i = 0; i < values.length; i += 1) {
        sum += values[i];
        if (i >= period) sum -= values[i - period];
        if (i >= period - 1) out[i] = sum / period;
      }
      return out;
    },
    ema(values, period) {
      const out = new Array(values.length).fill(null);
      if (values.length < period) return out;
      const alpha = 2 / (period + 1);
      let prev = values.slice(0, period).reduce((a, b) => a + b, 0) / period;
      out[period - 1] = prev;
      for (let i = period; i < values.length; i += 1) {
        prev = alpha * values[i] + (1 - alpha) * prev;
        out[i] = prev;
      }
      return out;
    },
    wilder(values, period) {
      const out = new Array(values.length).fill(null);
      let prev = null;
      let seed = 0;
      let count = 0;
      for (let i = 0; i < values.length; i += 1) {
        const value = values[i];
        if (value == null) continue;
        if (prev == null) {
          seed += value; count += 1;
          if (count === period) { prev = seed / period; out[i] = prev; }
        } else {
          prev = (prev * (period - 1) + value) / period;
          out[i] = prev;
        }
      }
      return out;
    },
    stdev(values, period) {
      const out = new Array(values.length).fill(null);
      for (let i = period - 1; i < values.length; i += 1) {
        let mean = 0;
        for (let j = i - period + 1; j <= i; j += 1) mean += values[j];
        mean /= period;
        let acc = 0;
        for (let j = i - period + 1; j <= i; j += 1) acc += (values[j] - mean) ** 2;
        out[i] = Math.sqrt(acc / period);
      }
      return out;
    },
    trueRange(bars) {
      return bars.map((bar, i) => (i === 0 ? bar.high - bar.low : Math.max(bar.high - bar.low, Math.abs(bar.high - bars[i - 1].close), Math.abs(bar.low - bars[i - 1].close))));
    },
    atr(bars, period = 14) { return TA.wilder(TA.trueRange(bars), period); },
    rsi(closes, period = 14) {
      const gains = [null]; const losses = [null];
      for (let i = 1; i < closes.length; i += 1) {
        const change = closes[i] - closes[i - 1];
        gains.push(Math.max(change, 0)); losses.push(Math.max(-change, 0));
      }
      const g = TA.wilder(gains, period); const l = TA.wilder(losses, period);
      return g.map((gain, i) => (gain == null || l[i] == null ? null : l[i] === 0 ? (gain > 0 ? 100 : 50) : 100 - 100 / (1 + gain / l[i])));
    },
    macd(closes, fast = 12, slow = 26, signal = 9) {
      const f = TA.ema(closes, fast); const s = TA.ema(closes, slow);
      const line = f.map((v, i) => (v == null || s[i] == null ? null : v - s[i]));
      const firstIndex = line.findIndex(v => v != null);
      const sig = new Array(closes.length).fill(null);
      if (firstIndex >= 0) {
        const tail = TA.ema(line.slice(firstIndex), signal);
        tail.forEach((v, k) => { sig[firstIndex + k] = v; });
      }
      return { line, signal: sig, hist: line.map((v, i) => (v == null || sig[i] == null ? null : v - sig[i])) };
    },
    bollinger(closes, period = 20, mult = 2) {
      const mid = TA.sma(closes, period); const sd = TA.stdev(closes, period);
      return { mid, upper: mid.map((m, i) => (m == null ? null : m + mult * sd[i])), lower: mid.map((m, i) => (m == null ? null : m - mult * sd[i])) };
    },
    keltner(bars, period = 20, mult = 2, atrPeriod = 10) {
      const mid = TA.ema(bars.map(b => b.close), period); const atr = TA.atr(bars, atrPeriod);
      return { mid, upper: mid.map((m, i) => (m == null || atr[i] == null ? null : m + mult * atr[i])), lower: mid.map((m, i) => (m == null || atr[i] == null ? null : m - mult * atr[i])) };
    },
    donchian(bars, period = 20) {
      const upper = []; const lower = [];
      bars.forEach((_, i) => {
        if (i < period) { upper.push(null); lower.push(null); return; }
        let hi = -Infinity; let lo = Infinity;
        for (let j = i - period; j < i; j += 1) { hi = Math.max(hi, bars[j].high); lo = Math.min(lo, bars[j].low); }
        upper.push(hi); lower.push(lo);
      });
      return { upper, lower };
    },
    vwap(bars, timeZone = 'America/New_York') {
      const day = new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' });
      let key = null; let pv = 0; let vol = 0;
      return bars.map(bar => {
        const current = day.format(new Date(bar.timestamp));
        if (current !== key) { key = current; pv = 0; vol = 0; }
        const typical = (bar.high + bar.low + bar.close) / 3;
        pv += typical * bar.volume; vol += bar.volume;
        return vol > 0 ? pv / vol : typical;
      });
    },
    supertrend(bars, period = 10, mult = 3) {
      const atr = TA.atr(bars, period);
      const out = new Array(bars.length).fill(null);
      const dir = new Array(bars.length).fill(null);
      let upper = null; let lower = null; let trend = 1;
      bars.forEach((bar, i) => {
        if (atr[i] == null) return;
        const hl2 = (bar.high + bar.low) / 2;
        const basicUpper = hl2 + mult * atr[i];
        const basicLower = hl2 - mult * atr[i];
        const prevClose = i > 0 ? bars[i - 1].close : bar.close;
        upper = upper == null || basicUpper < upper || prevClose > upper ? basicUpper : upper;
        lower = lower == null || basicLower > lower || prevClose < lower ? basicLower : lower;
        if (trend === 1 && bar.close < lower) trend = -1;
        else if (trend === -1 && bar.close > upper) trend = 1;
        out[i] = trend === 1 ? lower : upper;
        dir[i] = trend;
      });
      return { line: out, dir };
    },
    adx(bars, period = 14) {
      const plusDM = [null]; const minusDM = [null];
      for (let i = 1; i < bars.length; i += 1) {
        const up = bars[i].high - bars[i - 1].high;
        const down = bars[i - 1].low - bars[i].low;
        plusDM.push(up > down && up > 0 ? up : 0);
        minusDM.push(down > up && down > 0 ? down : 0);
      }
      const tr = TA.trueRange(bars); tr[0] = null;
      const atr = TA.wilder(tr, period); const p = TA.wilder(plusDM, period); const m = TA.wilder(minusDM, period);
      const plus = p.map((v, i) => (v == null || !atr[i] ? null : 100 * v / atr[i]));
      const minus = m.map((v, i) => (v == null || !atr[i] ? null : 100 * v / atr[i]));
      const dx = plus.map((v, i) => (v == null || minus[i] == null || v + minus[i] === 0 ? null : 100 * Math.abs(v - minus[i]) / (v + minus[i])));
      return { adx: TA.wilder(dx, period), plus, minus };
    },
    obv(bars) {
      let total = 0;
      return bars.map((bar, i) => {
        if (i > 0) total += bar.close > bars[i - 1].close ? bar.volume : bar.close < bars[i - 1].close ? -bar.volume : 0;
        return total;
      });
    },
    mfi(bars, period = 14) {
      const typical = bars.map(b => (b.high + b.low + b.close) / 3);
      return bars.map((_, i) => {
        if (i < period) return null;
        let pos = 0; let neg = 0;
        for (let j = i - period + 1; j <= i; j += 1) {
          const flow = typical[j] * bars[j].volume;
          if (typical[j] > typical[j - 1]) pos += flow; else if (typical[j] < typical[j - 1]) neg += flow;
        }
        return neg === 0 ? 100 : 100 - 100 / (1 + pos / neg);
      });
    },
    stochastic(bars, period = 14, smooth = 3) {
      const k = bars.map((_, i) => {
        if (i < period - 1) return null;
        let hi = -Infinity; let lo = Infinity;
        for (let j = i - period + 1; j <= i; j += 1) { hi = Math.max(hi, bars[j].high); lo = Math.min(lo, bars[j].low); }
        return hi === lo ? 50 : 100 * (bars[i].close - lo) / (hi - lo);
      });
      const first = k.findIndex(v => v != null);
      const d = new Array(k.length).fill(null);
      if (first >= 0) TA.sma(k.slice(first), smooth).forEach((v, n) => { d[first + n] = v; });
      return { k, d };
    },
    rvol(bars, period = 20) {
      return bars.map((bar, i) => {
        if (i < period) return null;
        let sum = 0;
        for (let j = i - period; j < i; j += 1) sum += bars[j].volume;
        return sum > 0 ? bar.volume / (sum / period) : null;
      });
    },
    heikinAshi(bars) {
      const out = [];
      bars.forEach((bar, i) => {
        const close = (bar.open + bar.high + bar.low + bar.close) / 4;
        const open = i === 0 ? (bar.open + bar.close) / 2 : (out[i - 1].open + out[i - 1].close) / 2;
        out.push({ ...bar, open, close, high: Math.max(bar.high, open, close), low: Math.min(bar.low, open, close) });
      });
      return out;
    },
  };

  // ------------------------------------------------------- catalogue
  const OVERLAYS = {
    ema9: { label: 'EMA 9', group: 'Moving averages', color: '--series-1', calc: d => [{ values: TA.ema(d.closes, 9) }] },
    ema20: { label: 'EMA 20', group: 'Moving averages', color: '--series-2', calc: d => [{ values: TA.ema(d.closes, 20) }] },
    ema50: { label: 'EMA 50', group: 'Moving averages', color: '--series-3', calc: d => [{ values: TA.ema(d.closes, 50) }] },
    ema200: { label: 'EMA 200', group: 'Moving averages', color: '--series-4', calc: d => [{ values: TA.ema(d.closes, 200) }] },
    sma50: { label: 'SMA 50', group: 'Moving averages', color: '--series-5', calc: d => [{ values: TA.sma(d.closes, 50) }] },
    sma150: { label: 'SMA 150', group: 'Moving averages', color: '--series-6', calc: d => [{ values: TA.sma(d.closes, 150) }] },
    sma200: { label: 'SMA 200', group: 'Moving averages', color: '--series-4', calc: d => [{ values: TA.sma(d.closes, 200) }], dash: [5, 3] },
    vwap: { label: 'VWAP (session)', group: 'Bands & levels', color: '--series-6', intradayOnly: true, calc: d => [{ values: TA.vwap(d.bars) }] },
    bb: { label: 'Bollinger 20, 2', group: 'Bands & levels', color: '--series-5', calc: d => { const b = TA.bollinger(d.closes); return [{ values: b.upper }, { values: b.mid, dash: [3, 3] }, { values: b.lower }]; }, band: true },
    kc: { label: 'Keltner 20, 2×ATR10', group: 'Bands & levels', color: '--series-1', calc: d => { const k = TA.keltner(d.bars); return [{ values: k.upper }, { values: k.mid, dash: [3, 3] }, { values: k.lower }]; }, band: true },
    donchian: { label: 'Donchian 20 (prior bars)', group: 'Bands & levels', color: '--series-3', calc: d => { const k = TA.donchian(d.bars); return [{ values: k.upper, step: true }, { values: k.lower, step: true }]; } },
    supertrend: { label: 'Supertrend 10, 3', group: 'Bands & levels', color: '--positive', calc: d => { const s = TA.supertrend(d.bars); return [{ values: s.line, colorBy: s.dir }]; } },
  };
  const PANES = {
    volume: { label: 'Volume + MA20', group: 'Panes', height: 0.16 },
    rsi: { label: 'RSI 14', group: 'Panes', height: 0.14, range: [0, 100], guides: [30, 50, 70] },
    macd: { label: 'MACD 12, 26, 9', group: 'Panes', height: 0.15, guides: [0] },
    stoch: { label: 'Stochastic 14, 3', group: 'Panes', height: 0.13, range: [0, 100], guides: [20, 80] },
    adx: { label: 'ADX / DMI 14', group: 'Panes', height: 0.14, range: [0, 60], guides: [20, 25] },
    atr: { label: 'ATR 14', group: 'Panes', height: 0.12 },
    mfi: { label: 'MFI 14', group: 'Panes', height: 0.13, range: [0, 100], guides: [20, 80] },
    obv: { label: 'OBV', group: 'Panes', height: 0.12 },
    rvol: { label: 'Relative volume 20', group: 'Panes', height: 0.12, guides: [1, 2] },
    rs: { label: 'RS line vs SPY', group: 'Panes', height: 0.13, needsBenchmark: true },
  };
  const DEFAULT_OPTIONS = {
    type: 'candles', scale: 'linear', visible: 140,
    overlays: ['ema20', 'ema50', 'sma200'],
    panes: ['volume', 'rsi'],
    markers: true, levels: true,
  };

  function css(name, fallback) {
    const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }
  function fmtNum(value, digits) {
    if (value == null || !Number.isFinite(value)) return '-';
    const abs = Math.abs(value);
    if (abs >= 1e9) return `${(value / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
    if (abs >= 1e4) return `${(value / 1e3).toFixed(1)}K`;
    return value.toFixed(digits ?? (abs >= 100 ? 2 : abs >= 1 ? 3 : 4));
  }
  function tick(timestamp, timeframe) {
    const d = new Date(timestamp);
    const opts = timeframe === '1d'
      ? { month: 'short', day: 'numeric', timeZone: 'America/New_York' }
      : { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'America/New_York' };
    return new Intl.DateTimeFormat('en-US', opts).format(d);
  }

  // ------------------------------------------------------------ chart
  class RadarChart {
    constructor(container, { onHover, compact = false } = {}) {
      this.container = container;
      this.onHover = onHover;
      this.compact = compact;
      this.base = document.createElement('canvas');
      this.overlay = document.createElement('canvas');
      this.base.className = 'chart-layer';
      this.overlay.className = 'chart-layer chart-overlay';
      this.base.setAttribute('aria-hidden', 'true');
      this.overlay.tabIndex = 0;
      this.overlay.setAttribute('role', 'img');
      container.append(this.base, this.overlay);
      this.data = null;
      this.options = { ...DEFAULT_OPTIONS };
      this.offset = 0; // bars hidden to the right (pan)
      this.hoverIndex = null;
      this.layout = null;
      this.cache = null;
      this.bind();
      this.resizeObserver = new ResizeObserver(() => this.render());
      this.resizeObserver.observe(container);
    }

    destroy() {
      this.resizeObserver.disconnect();
      this.base.remove();
      this.overlay.remove();
    }

    setOptions(options) {
      const previous = JSON.stringify([this.options.overlays, this.options.panes, this.options.type]);
      this.options = { ...this.options, ...options };
      if (previous !== JSON.stringify([this.options.overlays, this.options.panes, this.options.type])) this.cache = null;
      this.render();
    }

    setData(data, { keepViewport = false } = {}) {
      this.data = data;
      this.cache = null;
      if (!keepViewport) this.offset = 0;
      this.render();
    }

    computed() {
      if (this.cache) return this.cache;
      const raw = this.data.bars;
      const bars = this.options.type === 'heikin' ? TA.heikinAshi(raw) : raw;
      const closes = raw.map(b => b.close);
      const input = { bars: raw, closes };
      const intraday = this.data.timeframe !== '1d';
      const overlays = this.options.overlays
        .filter(id => OVERLAYS[id] && (!OVERLAYS[id].intradayOnly || intraday))
        .map(id => ({ id, def: OVERLAYS[id], series: OVERLAYS[id].calc(input) }));
      const panes = {};
      for (const id of this.options.panes) {
        if (!PANES[id]) continue;
        if (id === 'volume') panes.volume = { ma: TA.sma(raw.map(b => b.volume), 20) };
        if (id === 'rsi') panes.rsi = { rsi: TA.rsi(closes) };
        if (id === 'macd') panes.macd = TA.macd(closes);
        if (id === 'stoch') panes.stoch = TA.stochastic(raw);
        if (id === 'adx') panes.adx = TA.adx(raw);
        if (id === 'atr') panes.atr = { atr: TA.atr(raw) };
        if (id === 'mfi') panes.mfi = { mfi: TA.mfi(raw) };
        if (id === 'obv') panes.obv = { obv: TA.obv(raw) };
        if (id === 'rvol') panes.rvol = { rvol: TA.rvol(raw) };
        if (id === 'rs' && this.data.benchmark?.length) {
          const bench = new Map(this.data.benchmark.map(b => [b.timestamp.slice(0, this.data.timeframe === '1d' ? 10 : 16), b.close]));
          const ratio = raw.map(b => { const c = bench.get(b.timestamp.slice(0, this.data.timeframe === '1d' ? 10 : 16)); return c ? b.close / c : null; });
          const base = ratio.find(v => v != null);
          const line = ratio.map(v => (v == null || !base ? null : 100 * v / base));
          let carry = line.find(v => v != null);
          const filled = line.map(v => { if (v != null) carry = v; return carry; });
          panes.rs = { rs: line, ma: TA.sma(filled, 50).map((v, i) => (line[i] == null ? null : v)) };
        }
      }
      this.cache = { bars, overlays, panes };
      return this.cache;
    }

    viewport() {
      const total = this.data.bars.length;
      const count = Math.max(20, Math.min(total, this.options.visible === 'all' ? total : Number(this.options.visible) || 140));
      this.offset = Math.max(0, Math.min(this.offset, total - count));
      const end = total - this.offset;
      return { start: Math.max(0, end - count), end };
    }

    colors() {
      return {
        bg: css('--chart-bg', '#0a111b'), grid: css('--chart-grid', '#1b2b3e'), text: css('--chart-text', '#70839a'),
        strong: css('--text', '#e8eef7'), up: css('--candle-bull', '#26a69a'), down: css('--candle-bear', '#ef5350'),
        warn: css('--warning', '#d29922'), info: css('--info', '#58a6ff'), muted: css('--muted', '#8fa0b6'),
        crosshair: css('--chart-crosshair', 'rgba(143,160,182,.72)'), tag: css('--chart-tag', '#26384f'),
      };
    }

    render() {
      if (!this.data || !this.data.bars?.length) { this.clear(); return; }
      const rect = this.container.getBoundingClientRect();
      if (rect.width < 10 || rect.height < 10) return;
      const dpr = window.devicePixelRatio || 1;
      for (const canvas of [this.base, this.overlay]) {
        canvas.width = Math.floor(rect.width * dpr);
        canvas.height = Math.floor(rect.height * dpr);
        canvas.style.width = `${rect.width}px`;
        canvas.style.height = `${rect.height}px`;
        canvas.getContext('2d').setTransform(dpr, 0, 0, dpr, 0, 0);
      }
      const c = this.colors();
      const ctx = this.base.getContext('2d');
      const { bars, overlays, panes } = this.computed();
      const { start, end } = this.viewport();
      const visible = bars.slice(start, end);
      const width = rect.width; const height = rect.height;
      const pad = { left: 8, right: 66, top: this.compact ? 22 : 26, bottom: 24 };
      const paneIds = this.options.panes.filter(id => panes[id]);
      // Panes share at most 55% of the height so the price area stays readable.
      const wanted = paneIds.map(id => height * PANES[id].height);
      const budget = height * 0.55;
      const shrink = Math.min(1, budget / (wanted.reduce((a, b) => a + b, 0) || 1));
      const paneHeights = wanted.map(h => Math.max(36, h * shrink));
      const paneTotal = paneHeights.reduce((a, b) => a + b, 0);
      const priceTop = pad.top;
      const priceBottom = Math.max(priceTop + 120, height - pad.bottom - paneTotal);
      const plotWidth = width - pad.left - pad.right;
      const step = plotWidth / visible.length;
      const xAt = i => pad.left + (i - start + 0.5) * step;
      const bodyWidth = Math.max(1, Math.min(14, step * 0.7));

      // price range from visible bars + visible overlay values + levels
      let hi = -Infinity; let lo = Infinity;
      visible.forEach(b => { hi = Math.max(hi, b.high); lo = Math.min(lo, b.low); });
      overlays.forEach(o => o.series.forEach(s => { for (let i = start; i < end; i += 1) { const v = s.values[i]; if (v != null) { hi = Math.max(hi, v); lo = Math.min(lo, v); } } }));
      const levels = this.options.levels ? this.levelList() : [];
      levels.forEach(l => { if (l.price <= hi * 1.08 && l.price >= lo * 0.92) { hi = Math.max(hi, l.price); lo = Math.min(lo, l.price); } });
      const margin = (hi - lo) * 0.04 || hi * 0.01 || 1;
      hi += margin; lo = Math.max(this.options.scale === 'log' ? 1e-6 : -Infinity, lo - margin);
      const log = this.options.scale === 'log' && lo > 0;
      const tf = v => (log ? Math.log(v) : v);
      const priceY = v => priceTop + (tf(hi) - tf(v)) / (tf(hi) - tf(lo)) * (priceBottom - priceTop);
      const yToPrice = y => { const t = tf(hi) - (y - priceTop) / (priceBottom - priceTop) * (tf(hi) - tf(lo)); return log ? Math.exp(t) : t; };

      ctx.fillStyle = c.bg; ctx.fillRect(0, 0, width, height);
      ctx.font = '10px ui-monospace, SFMono-Regular, Consolas, monospace';
      ctx.textBaseline = 'middle';

      // grid + price axis
      ctx.strokeStyle = c.grid; ctx.lineWidth = 1;
      const rows = Math.max(3, Math.round((priceBottom - priceTop) / 60));
      const tagPrice = this.data.lastPrice ?? bars[bars.length - 1].close;
      const tagY = tagPrice >= lo && tagPrice <= hi ? priceY(tagPrice) : -100;
      for (let r = 0; r <= rows; r += 1) {
        const y = priceTop + r * (priceBottom - priceTop) / rows;
        ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(width - pad.right, y); ctx.stroke();
        if (Math.abs(y - tagY) > 14) { ctx.fillStyle = c.text; ctx.textAlign = 'left'; ctx.fillText(fmtNum(yToPrice(y)), width - pad.right + 6, y); }
      }
      // time axis
      const labels = Math.max(2, Math.floor(plotWidth / 110));
      ctx.textAlign = 'center';
      let lastDay = null;
      for (let k = 0; k <= labels; k += 1) {
        const i = start + Math.round(k * (visible.length - 1) / labels);
        const x = xAt(i);
        ctx.strokeStyle = c.grid; ctx.beginPath(); ctx.moveTo(x, priceTop); ctx.lineTo(x, height - pad.bottom); ctx.stroke();
        const label = tick(bars[i].timestamp, this.data.timeframe);
        ctx.fillStyle = c.text; ctx.fillText(label === lastDay ? '' : label, x, height - pad.bottom / 2);
        lastDay = label;
      }

      // decision line
      if (this.data.decisionTs) {
        const di = bars.findIndex(b => b.timestamp === this.data.decisionTs);
        if (di >= start && di < end) {
          const x = xAt(di);
          ctx.save(); ctx.strokeStyle = c.warn; ctx.setLineDash([4, 4]);
          ctx.beginPath(); ctx.moveTo(x, priceTop); ctx.lineTo(x, height - pad.bottom); ctx.stroke(); ctx.restore();
          const text = 'SCAN DECISION';
          const w = ctx.measureText(text).width + 8;
          const left = x + w + 4 > width - pad.right ? x - w - 2 : x + 2;
          ctx.fillStyle = c.bg; ctx.fillRect(left, priceTop + 1, w, 14);
          ctx.fillStyle = c.warn; ctx.textAlign = 'left'; ctx.fillText(text, left + 4, priceTop + 8);
        }
      }

      // bands fill
      overlays.filter(o => o.def.band).forEach(o => {
        const [upper, , lower] = o.series;
        ctx.save(); ctx.fillStyle = css(o.def.color, c.info); ctx.globalAlpha = 0.06; ctx.beginPath();
        let started = false;
        for (let i = start; i < end; i += 1) { if (upper.values[i] == null) continue; const x = xAt(i); const y = priceY(upper.values[i]); if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y); }
        for (let i = end - 1; i >= start; i -= 1) { if (lower.values[i] == null) continue; ctx.lineTo(xAt(i), priceY(lower.values[i])); }
        ctx.closePath(); if (started) ctx.fill(); ctx.restore();
      });

      // price series
      const type = this.options.type;
      if (type === 'line' || type === 'area') {
        ctx.save(); ctx.strokeStyle = c.info; ctx.lineWidth = 1.6; ctx.beginPath();
        visible.forEach((b, k) => { const x = xAt(start + k); const y = priceY(b.close); if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
        ctx.stroke();
        if (type === 'area') {
          ctx.lineTo(xAt(end - 1), priceBottom); ctx.lineTo(xAt(start), priceBottom); ctx.closePath();
          const gradient = ctx.createLinearGradient(0, priceTop, 0, priceBottom);
          gradient.addColorStop(0, css('--chart-area', 'rgba(88,166,255,.28)')); gradient.addColorStop(1, 'rgba(0,0,0,0)');
          ctx.fillStyle = gradient; ctx.fill();
        }
        ctx.restore();
      } else {
        visible.forEach((b, k) => {
          const i = start + k;
          const x = xAt(i);
          const up = b.close >= b.open;
          const color = up ? c.up : c.down;
          ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 1;
          if (type === 'ohlc') {
            ctx.beginPath(); ctx.moveTo(x, priceY(b.high)); ctx.lineTo(x, priceY(b.low));
            ctx.moveTo(x - bodyWidth / 2, priceY(b.open)); ctx.lineTo(x, priceY(b.open));
            ctx.moveTo(x, priceY(b.close)); ctx.lineTo(x + bodyWidth / 2, priceY(b.close)); ctx.stroke();
            return;
          }
          ctx.beginPath(); ctx.moveTo(x, priceY(b.high)); ctx.lineTo(x, priceY(b.low)); ctx.stroke();
          const top = Math.min(priceY(b.open), priceY(b.close));
          const h = Math.max(1, Math.abs(priceY(b.open) - priceY(b.close)));
          if (b.is_partial_bar) {
            ctx.save(); ctx.setLineDash([2, 2]); ctx.strokeRect(x - bodyWidth / 2, top, bodyWidth, h); ctx.restore();
          } else {
            ctx.fillRect(x - bodyWidth / 2, top, bodyWidth, h);
          }
        });
      }

      // overlays
      overlays.forEach(o => {
        const baseColor = css(o.def.color, c.info);
        o.series.forEach(s => {
          ctx.save(); ctx.lineWidth = 1.3; ctx.setLineDash(s.dash || o.def.dash || []);
          let previous = null;
          for (let i = start; i < end; i += 1) {
            const v = s.values[i];
            if (v == null) { previous = null; continue; }
            const x = xAt(i); const y = priceY(v);
            if (previous) {
              ctx.strokeStyle = s.colorBy ? (s.colorBy[i] === 1 ? c.up : c.down) : baseColor;
              ctx.beginPath();
              ctx.moveTo(previous[0], previous[1]);
              if (s.step) ctx.lineTo(x, previous[1]);
              ctx.lineTo(x, y); ctx.stroke();
            }
            previous = [x, y];
          }
          ctx.restore();
        });
      });

      // analytical levels
      levels.forEach(level => {
        if (level.price > hi || level.price < lo) return;
        const y = priceY(level.price);
        ctx.save(); ctx.strokeStyle = level.color; ctx.setLineDash([6, 4]); ctx.globalAlpha = 0.85;
        ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(width - pad.right, y); ctx.stroke(); ctx.restore();
        ctx.fillStyle = level.color; ctx.textAlign = 'left';
        ctx.fillText(`${level.label} ${fmtNum(level.price)}`, pad.left + 4, y - 7);
      });

      // markers
      const markerHits = [];
      if (this.options.markers && this.data.markers?.length) {
        const index = new Map(bars.map((b, i) => [b.timestamp, i]));
        const stack = new Map();
        this.data.markers.forEach(marker => {
          const i = index.get(marker.timestamp);
          if (i == null || i < start || i >= end) return;
          const bullish = marker.side === 'long';
          const n = stack.get(`${i}:${bullish}`) || 0; stack.set(`${i}:${bullish}`, n + 1);
          const x = xAt(i);
          const y = bullish ? priceY(bars[i].low) + 10 + n * 14 : priceY(bars[i].high) - 10 - n * 14;
          const color = bullish ? c.up : marker.side === 'short' ? c.down : c.warn;
          ctx.fillStyle = color; ctx.beginPath();
          if (bullish) { ctx.moveTo(x, y - 5); ctx.lineTo(x - 4, y + 1); ctx.lineTo(x + 4, y + 1); } else { ctx.moveTo(x, y + 5); ctx.lineTo(x - 4, y - 1); ctx.lineTo(x + 4, y - 1); }
          ctx.fill();
          if (step > 7 || this.data.markers.length < 60) {
            ctx.font = '9px ui-monospace, SFMono-Regular, Consolas, monospace'; ctx.textAlign = 'center';
            ctx.fillText(marker.label, x, bullish ? y + 8 : y - 8);
          }
          markerHits.push({ x, y, marker });
        });
      }

      // last price tag + forming bar label
      const last = bars[bars.length - 1];
      const lastPrice = this.data.lastPrice ?? last.close;
      if (lastPrice >= lo && lastPrice <= hi) {
        const y = priceY(lastPrice);
        const color = last.close >= last.open ? c.up : c.down;
        ctx.save(); ctx.strokeStyle = color; ctx.globalAlpha = 0.6; ctx.setLineDash([1, 3]);
        ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(width - pad.right, y); ctx.stroke(); ctx.restore();
        ctx.fillStyle = color; ctx.fillRect(width - pad.right + 1, y - 9, pad.right - 2, 18);
        ctx.fillStyle = css('--chart-tag-text', '#ffffff'); ctx.textAlign = 'center'; ctx.fillText(fmtNum(lastPrice), width - pad.right / 2, y);
      }
      if (last.is_partial_bar && this.offset === 0) {
        ctx.fillStyle = c.warn; ctx.textAlign = 'right';
        ctx.fillText('FORMING BAR · not used by setups', width - pad.right - 4, priceBottom - 8);
      }

      // panes
      let top = priceBottom;
      const paneLayout = [];
      paneIds.forEach((id, k) => {
        const h = paneHeights[k];
        const box = { id, top: top + 4, bottom: top + h - 2 };
        this.drawPane(ctx, id, panes[id], box, { start, end, xAt, bars, width, pad, c, bodyWidth });
        paneLayout.push(box);
        top += h;
      });

      this.layout = { start, end, step, xAt, pad, width, height, priceTop, priceBottom, yToPrice, paneLayout, markerHits, bars };
      this.overlay.setAttribute('aria-label', this.describe());
      this.drawLegend(ctx, this.hoverIndex ?? end - 1);
      this.drawCrosshair();
    }

    levelList() {
      const out = [];
      const palette = { support: '--positive', resistance: '--negative' };
      Object.entries(this.data.levels || {}).forEach(([label, price]) => {
        if (Number.isFinite(price)) out.push({ label: label.replace(/_/g, ' '), price, color: css(palette[label] || '--warning', '#d29922') });
      });
      return out;
    }

    drawPane(ctx, id, data, box, v) {
      const { start, end, xAt, bars, width, pad, c, bodyWidth } = v;
      const def = PANES[id];
      ctx.strokeStyle = c.grid; ctx.beginPath(); ctx.moveTo(pad.left, box.top - 2); ctx.lineTo(width - pad.right, box.top - 2); ctx.stroke();
      let series = [];
      if (id === 'volume') series = [{ values: bars.map(b => b.volume), bars: true }, { values: data.ma, color: c.warn }];
      if (id === 'rsi') series = [{ values: data.rsi, color: css('--series-2', c.info) }];
      if (id === 'macd') series = [{ values: data.hist, bars: true, signed: true }, { values: data.line, color: css('--series-2', c.info) }, { values: data.signal, color: c.warn }];
      if (id === 'stoch') series = [{ values: data.k, color: css('--series-2', c.info) }, { values: data.d, color: c.warn }];
      if (id === 'adx') series = [{ values: data.adx, color: c.strong }, { values: data.plus, color: c.up }, { values: data.minus, color: c.down }];
      if (id === 'atr') series = [{ values: data.atr, color: css('--series-3', c.info) }];
      if (id === 'mfi') series = [{ values: data.mfi, color: css('--series-5', c.info) }];
      if (id === 'obv') series = [{ values: data.obv, color: css('--series-1', c.info) }];
      if (id === 'rvol') series = [{ values: data.rvol, bars: true, color: css('--series-2', c.info) }];
      if (id === 'rs') series = [{ values: data.rs, color: css('--series-2', c.info) }, { values: data.ma, color: c.muted }];
      let lo = Infinity; let hi = -Infinity;
      if (def.range) [lo, hi] = def.range;
      else {
        series.forEach(s => { for (let i = start; i < end; i += 1) { const x = s.values[i]; if (x != null) { lo = Math.min(lo, x); hi = Math.max(hi, x); } } });
        (def.guides || []).forEach(g => { lo = Math.min(lo, g); hi = Math.max(hi, g); });
        if (series[0]?.bars && !series[0]?.signed) lo = Math.min(lo, 0);
        if (!Number.isFinite(lo)) { lo = 0; hi = 1; }
        if (hi === lo) hi = lo + 1;
      }
      const y = value => box.top + (hi - value) / (hi - lo) * (box.bottom - box.top);
      (def.guides || []).forEach(g => {
        if (g < lo || g > hi) return;
        ctx.save(); ctx.strokeStyle = c.grid; ctx.setLineDash([2, 3]); ctx.beginPath(); ctx.moveTo(pad.left, y(g)); ctx.lineTo(width - pad.right, y(g)); ctx.stroke(); ctx.restore();
        ctx.fillStyle = c.text; ctx.textAlign = 'left'; ctx.fillText(fmtNum(g, 0), width - pad.right + 6, y(g));
      });
      ctx.fillStyle = c.text; ctx.textAlign = 'left';
      ctx.fillText(fmtNum(hi), width - pad.right + 6, box.top + 5);
      series.forEach(s => {
        if (s.bars) {
          for (let i = start; i < end; i += 1) {
            const value = s.values[i]; if (value == null) continue;
            const up = s.signed ? value >= 0 : bars[i].close >= bars[i].open;
            ctx.fillStyle = s.color || (up ? c.up : c.down); ctx.globalAlpha = bars[i].is_partial_bar ? 0.25 : 0.55;
            const zero = y(s.signed ? 0 : Math.max(lo, 0));
            ctx.fillRect(xAt(i) - bodyWidth / 2, Math.min(zero, y(value)), bodyWidth, Math.max(1, Math.abs(zero - y(value))));
          }
          ctx.globalAlpha = 1;
          return;
        }
        ctx.strokeStyle = s.color; ctx.lineWidth = 1.2; ctx.beginPath();
        let open = false;
        for (let i = start; i < end; i += 1) {
          const value = s.values[i];
          if (value == null) { open = false; continue; }
          if (!open) { ctx.moveTo(xAt(i), y(value)); open = true; } else ctx.lineTo(xAt(i), y(value));
        }
        ctx.stroke();
      });
      ctx.fillStyle = c.muted; ctx.textAlign = 'left';
      ctx.fillText(def.label, pad.left + 4, box.top + 7);
      box.series = series; box.label = def.label;
    }

    readout(index) {
      const { bars, overlays, panes } = this.computed();
      const bar = this.data.bars[index];
      if (!bar) return null;
      const items = overlays.map(o => ({ label: o.def.label, value: o.series[o.series.length > 1 ? 1 : 0].values[index], color: css(o.def.color, '#58a6ff') }));
      const pane = [];
      if (panes.rsi) pane.push(['RSI', panes.rsi.rsi[index]]);
      if (panes.macd) pane.push(['MACD', panes.macd.line[index]], ['Signal', panes.macd.signal[index]]);
      if (panes.stoch) pane.push(['%K', panes.stoch.k[index]]);
      if (panes.adx) pane.push(['ADX', panes.adx.adx[index]], ['+DI', panes.adx.plus[index]], ['-DI', panes.adx.minus[index]]);
      if (panes.atr) pane.push(['ATR', panes.atr.atr[index]]);
      if (panes.mfi) pane.push(['MFI', panes.mfi.mfi[index]]);
      if (panes.rvol) pane.push(['RVOL', panes.rvol.rvol[index]]);
      if (panes.rs) pane.push(['RS', panes.rs.rs[index]]);
      const previous = this.data.bars[index - 1];
      return { bar, shown: bars[index], change: previous ? bar.close / previous.close - 1 : null, items, pane };
    }

    drawLegend(ctx, index) {
      const r = this.readout(index);
      if (!r || this.compact) return;
      const { bar, change } = r;
      const c = this.colors();
      ctx.save();
      ctx.font = '10px ui-monospace, SFMono-Regular, Consolas, monospace';
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      let x = this.layout.pad.left + 4;
      const y = 10;
      const put = (text, color) => { ctx.fillStyle = color; ctx.fillText(text, x, y); x += ctx.measureText(text).width + 8; };
      put(`${this.data.symbol} · ${this.data.timeframe}`, c.strong);
      put(`O ${fmtNum(bar.open)} H ${fmtNum(bar.high)} L ${fmtNum(bar.low)} C ${fmtNum(bar.close)}`, c.muted);
      put(change == null ? '' : `${change >= 0 ? '+' : ''}${(change * 100).toFixed(2)}%`, change >= 0 ? c.up : c.down);
      put(`V ${fmtNum(bar.volume)}`, c.muted);
      if (bar.is_partial_bar) put('FORMING', c.warn);
      r.items.forEach(item => { if (x < this.layout.width - 160) put(`${item.label} ${fmtNum(item.value)}`, item.color); });
      ctx.restore();
    }

    drawCrosshair() {
      const ctx = this.overlay.getContext('2d');
      const L = this.layout;
      ctx.clearRect(0, 0, L.width, L.height);
      if (this.hoverIndex == null || this.pointerY == null) return;
      const c = this.colors();
      const x = L.xAt(this.hoverIndex);
      ctx.save(); ctx.strokeStyle = c.crosshair; ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(x, L.priceTop); ctx.lineTo(x, L.height - L.pad.bottom); ctx.stroke();
      const y = this.pointerY;
      ctx.beginPath(); ctx.moveTo(L.pad.left, y); ctx.lineTo(L.width - L.pad.right, y); ctx.stroke();
      ctx.restore();
      ctx.font = '10px ui-monospace, SFMono-Regular, Consolas, monospace'; ctx.textBaseline = 'middle'; ctx.textAlign = 'center';
      if (y >= L.priceTop && y <= L.priceBottom) {
        ctx.fillStyle = c.tag; ctx.fillRect(L.width - L.pad.right + 1, y - 9, L.pad.right - 2, 18);
        ctx.fillStyle = c.strong; ctx.fillText(fmtNum(L.yToPrice(y)), L.width - L.pad.right / 2, y);
      }
      const label = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: this.data.timeframe === '1d' ? undefined : 'short', timeZone: 'America/New_York' }).format(new Date(L.bars[this.hoverIndex].timestamp));
      const w = ctx.measureText(label).width + 14;
      ctx.fillStyle = c.tag; ctx.fillRect(x - w / 2, L.height - L.pad.bottom + 2, w, 18);
      ctx.fillStyle = c.strong; ctx.fillText(label, x, L.height - L.pad.bottom + 11);
    }

    describe() {
      const L = this.layout; const bars = this.data.bars;
      const last = bars[bars.length - 1];
      const markers = (this.data.markers || []).length;
      return `${this.data.symbol} ${this.data.timeframe} chart, ${L.end - L.start} bars shown, last ${last.is_partial_bar ? 'forming' : 'completed'} bar close ${fmtNum(last.close)}, ${markers} pattern markers. Arrow keys pan, plus and minus zoom.`;
    }

    indexAt(clientX) {
      const L = this.layout; if (!L) return null;
      const rect = this.overlay.getBoundingClientRect();
      const x = clientX - rect.left;
      if (x < L.pad.left || x > L.width - L.pad.right) return null;
      return Math.max(L.start, Math.min(L.end - 1, L.start + Math.floor((x - L.pad.left) / L.step)));
    }

    zoom(factor) {
      const total = this.data?.bars.length || 0;
      const current = this.options.visible === 'all' ? total : Number(this.options.visible) || 140;
      this.options.visible = Math.max(20, Math.min(total, Math.round(current * factor)));
      this.onViewport?.(this.options.visible);
      this.render();
    }

    pan(bars) { this.offset += bars; this.render(); }

    bind() {
      const el = this.overlay;
      let drag = null;
      el.addEventListener('pointermove', event => {
        if (!this.layout) return;
        if (drag) {
          const delta = Math.round((event.clientX - drag.x) / this.layout.step);
          if (delta !== 0) { this.offset = Math.max(0, drag.offset + delta); this.render(); }
          return;
        }
        const rect = el.getBoundingClientRect();
        this.hoverIndex = this.indexAt(event.clientX);
        this.pointerY = event.clientY - rect.top;
        this.drawCrosshair();
        if (this.hoverIndex != null) {
          const hit = this.layout.markerHits.find(h => Math.abs(h.x - (event.clientX - rect.left)) < 7 && Math.abs(h.y - this.pointerY) < 9);
          this.onHover?.(this.readout(this.hoverIndex), { x: event.clientX - rect.left, y: this.pointerY, marker: hit?.marker, width: rect.width });
          this.redrawLegend();
        }
      });
      el.addEventListener('pointerleave', () => { this.hoverIndex = null; this.pointerY = null; if (this.layout) { this.drawCrosshair(); this.redrawLegend(); } this.onHover?.(null); });
      el.addEventListener('pointerdown', event => { if (event.button === 0) { drag = { x: event.clientX, offset: this.offset }; el.setPointerCapture(event.pointerId); el.classList.add('dragging'); } });
      el.addEventListener('pointerup', event => { drag = null; el.releasePointerCapture?.(event.pointerId); el.classList.remove('dragging'); });
      el.addEventListener('wheel', event => { if (!this.data) return; event.preventDefault(); this.zoom(event.deltaY > 0 ? 1.15 : 1 / 1.15); }, { passive: false });
      el.addEventListener('dblclick', () => { this.offset = 0; this.render(); });
      el.addEventListener('keydown', event => {
        if (!this.data) return;
        const handled = { ArrowLeft: () => this.pan(Math.max(1, Math.round((this.layout.end - this.layout.start) / 10))), ArrowRight: () => this.pan(-Math.max(1, Math.round((this.layout.end - this.layout.start) / 10))), '+': () => this.zoom(1 / 1.25), '=': () => this.zoom(1 / 1.25), '-': () => this.zoom(1.25), Home: () => { this.offset = 0; this.render(); } }[event.key];
        if (handled) { event.preventDefault(); handled(); }
      });
    }

    redrawLegend() {
      // Legend lives on the base layer; repaint just its strip.
      const ctx = this.base.getContext('2d');
      const L = this.layout;
      ctx.fillStyle = this.colors().bg;
      ctx.fillRect(0, 0, L.width, L.priceTop - 4);
      this.drawLegend(ctx, this.hoverIndex ?? L.end - 1);
    }

    clear() {
      for (const canvas of [this.base, this.overlay]) canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
      this.layout = null;
    }

    exportPng() { return this.base.toDataURL('image/png'); }
  }

  global.RadarChart = RadarChart;
  global.RadarChartCatalog = { OVERLAYS, PANES, DEFAULT_OPTIONS };
  global.RadarTA = TA;
})(typeof window !== 'undefined' ? window : globalThis);
