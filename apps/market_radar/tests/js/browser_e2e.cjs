// Browser end-to-end smoke test over the Chrome DevTools Protocol (no npm packages).
// Usage: node tests/js/browser_e2e.cjs <base-url> <chrome-exe> <output-dir> [demo|live]
'use strict';
const { spawn } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const [baseUrl, chromeExe, outDir, mode = 'demo'] = process.argv.slice(2);
if (!baseUrl || !chromeExe || !outDir) { console.error('usage: browser_e2e.cjs <base-url> <chrome-exe> <output-dir> [demo|live]'); process.exit(2); }
fs.mkdirSync(outDir, { recursive: true });
const port = 9300 + Math.floor(Math.random() * 500);
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'mr-e2e-'));
const chrome = spawn(chromeExe, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--window-size=1600,950', 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const checks = [];
const errors = [];
let ws; let nextId = 1; const pending = new Map();

function send(method, params = {}) {
  const id = nextId++;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject, method }));
}
async function evaluate(expression) {
  const result = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (result.exceptionDetails) throw new Error(`${expression.slice(0, 80)} -> ${result.exceptionDetails.exception?.description || result.exceptionDetails.text}`);
  return result.result.value;
}
async function waitFor(expression, timeout, label) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try { if (await evaluate(expression)) return true; } catch { /* page still loading */ }
    await sleep(250);
  }
  throw new Error(`timeout waiting for ${label}`);
}
function check(name, ok, detail = '') { checks.push({ name, ok: Boolean(ok), detail }); }
async function screenshot(name) {
  const { data } = await send('Page.captureScreenshot', { format: 'png' });
  const file = path.join(outDir, `${name}.png`);
  fs.writeFileSync(file, Buffer.from(data, 'base64'));
  return file;
}
async function viewport(width, height) {
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  await sleep(400);
}
async function click(selector) {
  const ok = await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.click(); return true; })()`);
  if (!ok) throw new Error(`missing ${selector}`);
}
async function mouse(type, x, y) { await send('Input.dispatchMouseEvent', { type, x, y, button: 'none' }); }

async function main() {
  let target;
  for (let attempt = 0; attempt < 40 && !target; attempt += 1) {
    try { target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json(); } catch { await sleep(250); }
  }
  if (!target) throw new Error('chrome did not start');
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  ws.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const { resolve, reject, method } = pending.get(message.id); pending.delete(message.id);
      if (message.error) reject(new Error(`${method}: ${message.error.message}`)); else resolve(message.result);
      return;
    }
    if (message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
    if (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error') errors.push(message.params.args.map(a => a.value ?? a.description).join(' '));
    if (message.method === 'Log.entryAdded' && message.params.entry.level === 'error' && !/favicon/.test(message.params.entry.url || '')) errors.push(`${message.params.entry.text} ${message.params.entry.url || ''}`);
  };
  await Promise.all([send('Page.enable'), send('Runtime.enable'), send('Log.enable')]);
  await viewport(1600, 950);
  await send('Page.navigate', { url: baseUrl });
  await waitFor("document.querySelectorAll('#setup option').length > 20 && typeof state !== 'undefined' && state.chart", 20000, 'app init');
  check('setup catalog loaded', await evaluate("document.querySelectorAll('#setup option').length"), 'options');
  await evaluate("applyTheme('dark')");

  if (mode === 'live') {
    await evaluate(`(() => { applyRequest({ ...currentRequest(), setup_id: 'opportunity_radar', timeframe: '1d', universe_id: 'us_liquid', provider: 'auto', scan_mode: 'two_stage', max_candidates: 40, result_limit: 100, min_avg_volume: 0, min_dollar_volume: 0, filter_expression: null }); return true; })()`);
    await click('#run');
  }
  await waitFor("state.result && document.querySelectorAll('#rows tr[data-symbol]').length > 0", mode === 'live' ? 150000 : 30000, 'scan rows');
  const scan = await evaluate("({ status: state.result.status, matched: state.result.matched_count, provider: state.result.provider, regime: state.result.breadth?.regime, quoteSources: state.result.market_summary?.quote_sources, failures: state.result.failures.length })");
  check('scan produced rows', scan.matched > 0, JSON.stringify(scan));
  await waitFor('state.chart.lastData && state.chart.lastData.bars.length > 50 && !document.querySelector("#chartHost").classList.contains("loading")', 60000, 'chart data');
  const chartInfo = await evaluate("({ symbol: state.chart.lastData.symbol, bars: state.chart.lastData.bars.length, markers: state.chart.lastData.markers.length, levels: Object.keys(state.chart.lastData.levels), updated: document.querySelector('#chartUpdated').textContent })");
  check('chart rendered for selected row', chartInfo.bars > 50, JSON.stringify(chartInfo));
  const pixels = await evaluate(`(() => { const c = document.querySelector('#chartHost canvas'); const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; const seen = new Set(); for (let i = 0; i < d.length; i += 4 * 97) seen.add(d[i] + ',' + d[i+1] + ',' + d[i+2]); return seen.size; })()`);
  check('chart canvas has drawn content', pixels > 8, `${pixels} distinct sampled colors`);
  await screenshot('01_dark_scan_chart');

  // Hover shows the tooltip.
  const box = await evaluate("(() => { const r = document.querySelector('#chartHost').getBoundingClientRect(); return { x: r.left + r.width * 0.6, y: r.top + r.height * 0.3 }; })()");
  await mouse('mouseMoved', box.x, box.y);
  await sleep(200);
  check('hover tooltip visible', await evaluate("!document.querySelector('#chartTooltip').classList.contains('hidden') && document.querySelector('#chartTooltip').textContent.includes('Volume')"));
  await screenshot('02_crosshair_tooltip');
  await mouse('mouseMoved', 5, 5);

  // Indicator panel: enable MACD, ADX and Bollinger, apply the VSA preset afterwards.
  await click('#chartIndicatorsButton');
  check('indicator panel opens', await evaluate("!document.querySelector('#chartIndicatorsPanel').classList.contains('hidden')"));
  for (const value of ['macd', 'adx', 'bb']) {
    await evaluate(`(() => { const box = document.querySelector('#chartIndicatorsPanel input[value="${value}"]'); if (!box.checked) box.click(); return box.checked; })()`);
  }
  await sleep(300);
  check('indicator selection applied', await evaluate("state.chart.settings.panes.includes('macd') && state.chart.settings.panes.includes('adx') && state.chart.settings.overlays.includes('bb')"));
  await screenshot('03_indicator_panel');
  await click('#chartIndicatorsPanel [data-close-panel]');
  await sleep(300);
  await screenshot('04_chart_with_panes');
  await click('#chartIndicatorsButton');
  await click('#chartIndicatorsPanel [data-chart-preset="vsa"]');
  await click('#chartIndicatorsPanel [data-close-panel]');
  await waitFor("state.chart.settings.markers && state.chart.markerKey && !document.querySelector('#chartHost').classList.contains('loading')", 60000, 'vsa markers');
  check('VSA preset loads markers', true, `${await evaluate('state.chart.lastData.markers.length')} markers`);

  // Chart timeframe independent from scan, then zoom, log scale and chart type.
  await evaluate("document.querySelector('#chartTimeframes button[data-value=\"1h\"]').click(); true");
  await waitFor("state.chart.lastData.timeframe === '1h' && !document.querySelector('#chartHost').classList.contains('loading')", 60000, '1h chart');
  check('chart timeframe switch', true, await evaluate("document.querySelector('#chartMeta').textContent"));
  await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: box.x, y: box.y, deltaX: 0, deltaY: -300 });
  await sleep(200);
  await click('#chartScale');
  await evaluate("document.querySelector('#chartType').value = 'heikin'; document.querySelector('#chartType').dispatchEvent(new Event('change')); true");
  await sleep(300);
  check('log scale and heikin-ashi applied', await evaluate("state.chart.instance.options.scale === 'log' && state.chart.instance.options.type === 'heikin'"));
  await screenshot('05_1h_heikin_log');
  await click('#chartScale');
  await evaluate("document.querySelector('#chartType').value = 'candles'; document.querySelector('#chartType').dispatchEvent(new Event('change')); document.querySelector('#chartTimeframes button[data-value=\"1h\"]').click(); true");
  await waitFor("state.chart.lastData.timeframe === state.result.timeframe && !document.querySelector('#chartHost').classList.contains('loading')", 60000, 'back to scan timeframe');

  // Live refresh ticks.
  await evaluate("document.querySelector('#chartLiveInterval').value = '10'; document.querySelector('#chartLiveInterval').dispatchEvent(new Event('change')); true");
  const before = await evaluate("document.querySelector('#chartUpdated').textContent");
  await click('#chartLive');
  await sleep(11500);
  const after = await evaluate("document.querySelector('#chartUpdated').textContent");
  check('live chart refresh updates timestamp', before !== after, `${before} -> ${after}`);
  await click('#chartLive');
  await click('#liveQuotes');
  await waitFor("state.quotes.size > 0 || /unavailable|failed/.test(document.querySelector('#quotesStatus').textContent)", 30000, 'live quotes');
  check('live quotes column', await evaluate('state.quotes.size > 0'), await evaluate("document.querySelector('#quotesStatus').textContent"));
  await click('#liveQuotes');

  // Streaming: a 2 s stream must deliver several ticks.
  await evaluate("document.querySelector('#chartLiveInterval').value = '2'; document.querySelector('#chartLiveInterval').dispatchEvent(new Event('change')); true");
  if (!(await evaluate("state.chart.settings.live"))) await click('#chartLive');
  await waitFor("/Stream ·/.test(document.querySelector('#streamStatus').textContent)", 20000, 'first stream tick');
  const firstTick = await evaluate("document.querySelector('#streamStatus').textContent");
  await sleep(4500);
  const laterTick = await evaluate("document.querySelector('#streamStatus').textContent");
  check('event stream ticks every ~2s', firstTick !== laterTick && (await evaluate('state.stream && state.stream.readyState === 1')), `${firstTick} -> ${laterTick}`);
  await click('#chartLive');
  await sleep(300);
  check('stream closes when live is off', await evaluate('state.stream === null'));

  // Market context tab.
  await click('.analysis-tabs button[data-tab="market"]');
  await waitFor("document.querySelector('#marketContent .regime-card, #marketContent .empty-inline:not(:empty)') && !/Loading/.test(document.querySelector('#marketContent').textContent)", 60000, 'market context');
  if (mode === 'live') {
    const market = await evaluate("({ sectors: document.querySelectorAll('#marketContent .rrg-sector').length, rows: document.querySelectorAll('#marketContent tr[data-etf]').length, regime: document.querySelector('#marketContent .regime-card h3')?.textContent, industries: document.querySelectorAll('#marketContent .market-table.compact tbody tr').length })");
    check('market tab shows regime, RRG and sectors', market.sectors >= 10 && market.rows >= 10 && market.industries > 0, JSON.stringify(market));
    await screenshot('06b_market');
    // Group RS ranking (sector + industry) appears once a full-market Yahoo scan has
    // published a snapshot with the close-history tier; otherwise it must SAY why.
    await waitFor("state.groups && state.groups.sector && state.groups.industry", 30000, 'group RS payloads');
    const groups = await evaluate("({ sector: state.groups.sector.status, industry: state.groups.industry.status, reason: state.groups.industry.reason || null, tables: [...document.querySelectorAll('#marketContent .market-block h4')].filter(h => /RS ranking|industries [(]RS[)]|rising fastest/.test(h.textContent)).length, rows: [...document.querySelectorAll('#marketContent .market-block')].filter(b => /RS ranking|industries [(]RS[)]/.test(b.querySelector('h4')?.textContent || '')).reduce((n, b) => n + b.querySelectorAll('tbody tr').length, 0), leaders: document.querySelectorAll('#marketContent .market-block button[data-symbol-filter]').length })");
    check('group RS ranking renders or explains why not', groups.sector === 'ok' ? (groups.tables >= 3 && groups.rows >= 20) : groups.tables >= 1 && !!groups.reason, JSON.stringify(groups));
    await evaluate("[...document.querySelectorAll('#marketContent .market-block h4')].find(h => /Sector RS ranking/.test(h.textContent))?.scrollIntoView(); true");
    await screenshot('06d_group_rs');
    await evaluate("document.querySelector('#marketContent tr[data-etf=\"XLK\"]').click(); true");
    check('sector click filters the grid', await evaluate("document.querySelector('#rowSearch').value === 'Technology'"));
    await evaluate("document.querySelector('#rowSearch').value=''; document.querySelector('#rowSearch').dispatchEvent(new Event('input')); true");
  } else {
    check('market tab explains demo limitation', await evaluate("/needs live data/.test(document.querySelector('#marketContent').textContent)"));
  }

  // Watchlist star, alert form, column chooser and sparklines.
  await click('.analysis-tabs button[data-tab="chart"]');
  await waitFor("!document.querySelector('#watchToggle').disabled", 10000, 'watch button');
  const starred = await evaluate("state.selectedRow.symbol");
  await click('#watchToggle');
  await waitFor(`state.watchlists && state.watchlists.find(w => w.name === 'Default').items.some(i => i.symbol === '${starred}')`, 10000, 'symbol in watchlist');
  check('star adds the symbol to the Default watchlist', true, starred);
  await click('#quickAlert');
  await waitFor("document.querySelector('#newAlertForm') && document.querySelector('#newAlertForm').level.value !== ''", 10000, 'alert form');
  await evaluate("document.querySelector('#newAlertForm').requestSubmit(); true");
  await waitFor("state.alerts && state.alerts.rules.length > 0", 10000, 'alert saved');
  check('quick alert creates a rule', true, await evaluate("JSON.stringify(state.alerts.rules[state.alerts.rules.length - 1])"));
  await screenshot('06c_watch');
  check('universe list offers the watchlist', await evaluate("[...document.querySelectorAll('#universe option')].some(o => o.value === 'watchlist:Default')"));
  check('sparklines drawn in the grid', await evaluate("document.querySelectorAll('#rows svg.spark').length > 0"));
  await evaluate("document.querySelector('#columnChooser').open = true; const box = document.querySelector('#columnChooserBody input[value=\"avgvol\"]'); box.click(); true");
  check('column chooser hides a column', await evaluate("getComputedStyle(document.querySelector('#radarTable th[data-col=\"avgvol\"]')).display === 'none'"));
  await evaluate("document.querySelector('#columnChooserBody input[value=\"avgvol\"]').click(); document.querySelector('#columnChooser').open = false; true");
  // clean up the state this run created
  await evaluate(`Promise.all(state.alerts.rules.map(r => api('/api/alerts', { method: 'POST', body: JSON.stringify({ action: 'delete', id: r.id }) }))).then(() => watchAction({ action: 'remove', name: 'Default', symbol: '${starred}' }))`);

  // Evidence, near misses, diagnostics.
  await click('.analysis-tabs button[data-tab="evidence"]');
  check('evidence tab shows rules or metrics', await evaluate("document.querySelectorAll('#evidenceContent .metric-card').length > 3"));
  await screenshot('06_evidence');
  await click('.analysis-tabs button[data-tab="nearMiss"]');
  await screenshot('07_near_misses');
  await click('.analysis-tabs button[data-tab="chart"]');

  // Light theme and narrower desktop.
  await click('#themeToggle');
  await sleep(300);
  check('light theme applied', await evaluate("document.documentElement.dataset.theme === 'light' && getComputedStyle(document.body).backgroundColor !== 'rgb(7, 11, 17)'"));
  await screenshot('08_light_theme');
  await viewport(1280, 800);
  await sleep(300);
  const overflow = await evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth');
  const offenders = await evaluate(`[...document.querySelectorAll('body *')].filter(el => el.getBoundingClientRect().right > document.documentElement.clientWidth + 1 && el.getClientRects().length).map(el => (el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + [...el.classList].join('.')) + ':' + Math.round(el.getBoundingClientRect().right)).slice(0, 6).join(', ')`);
  check('1280px layout has no horizontal overflow', overflow <= 1, `${overflow}px ${offenders}`);
  await screenshot('09_light_1280');
  await viewport(1600, 950);
  await click('#themeToggle');

  // Workstation dialog uses the same chart engine.
  await click('#openWorkstation');
  await waitFor("state.chart.workstation && state.chart.workstation.layout", 10000, 'workstation chart');
  check('workstation chart renders', true);
  await screenshot('10_workstation');
  await evaluate("document.querySelector('#workstation').close(); true");
  check('workstation chart disposed on close', await evaluate('state.chart.workstation === null'));

  check('no console errors', errors.length === 0, errors.slice(0, 5).join(' | '));
}

main().catch(error => { checks.push({ name: 'script completed', ok: false, detail: error.message }); }).finally(async () => {
  try { await screenshot('zz_final'); } catch { /* ignore */ }
  try { ws?.close(); } catch { /* ignore */ }
  chrome.kill();
  await sleep(500);
  try { fs.rmSync(profile, { recursive: true, force: true }); } catch { /* profile cleanup is best effort */ }
  const failed = checks.filter(c => !c.ok);
  fs.writeFileSync(path.join(outDir, 'e2e_report.json'), JSON.stringify({ mode, baseUrl, checks, errors }, null, 2));
  checks.forEach(c => console.log(`${c.ok ? 'PASS' : 'FAIL'} ${c.name}${c.detail ? ` — ${c.detail}` : ''}`));
  process.exit(failed.length ? 1 : 0);
});
