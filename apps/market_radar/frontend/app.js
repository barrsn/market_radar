'use strict';

const state = {
  config: null,
  status: null,
  setupMap: new Map(),
  scanId: null,
  result: null,
  selectedRow: null,
  selectedSymbol: null,
  pollTimer: null,
  rowSort: { key: 'setup_quality', direction: 'desc' },
  rowFilter: '',
  page: 1,
  pageSize: 120,
  chart: null,
  quotes: new Map(),
  quotesMeta: null,
  stream: null,
  market: null,
  hotLists: null,
  hotListLimit: 20,
  rescanTimer: null,
  keepSymbol: null,
  commandItems: [],
};

const FRONTEND_VERSION = '2.8.0';
const $ = id => document.getElementById(id);
const numberFormatter = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });
const compactFormatter = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 });

function api(path, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), options.timeout || 20000);
  const headers = { ...(options.headers || {}) };
  if (options.body != null && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  return fetch(path, {
    ...options,
    headers,
    signal: controller.signal,
  }).then(async response => {
    clearTimeout(timeout);
    let payload;
    try { payload = await response.json(); } catch { payload = { error: `HTTP ${response.status}` }; }
    if (!response.ok) throw new Error(payload.message || payload.error || `HTTP ${response.status}`);
    return payload;
  }).catch(error => {
    clearTimeout(timeout);
    if (error.name === 'AbortError') throw new Error('Request timed out');
    throw error;
  });
}


function storageGet(key) {
  try { return window.localStorage.getItem(key); } catch { return null; }
}

function storageSet(key, value) {
  try { window.localStorage.setItem(key, value); } catch { /* storage is optional */ }
}

// The page CSP forbids inline style attributes, so dynamic styles travel as data-* and are applied via the CSSOM.
function applyDataStyles(root) {
  root.querySelectorAll('[data-width]').forEach(el => { el.style.width = `${Number(el.dataset.width)}%`; });
  root.querySelectorAll('[data-score]').forEach(el => { el.style.setProperty('--score', String(Number(el.dataset.score))); });
  root.querySelectorAll('[data-color]').forEach(el => { if (/^(#[0-9a-f]{3,8}|rgba?\([\d\s.,%]+\))$/i.test(el.dataset.color)) el.style.color = el.dataset.color; });
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[character]));
}

function fmt(value, digits = 2) {
  if (value == null || !Number.isFinite(Number(value))) return '-';
  return Number(value).toLocaleString('en-US', { maximumFractionDigits: digits });
}

function fmtCompact(value) {
  if (value == null || !Number.isFinite(Number(value))) return '-';
  return compactFormatter.format(Number(value));
}

function fmtPercent(value, digits = 2) {
  if (value == null || !Number.isFinite(Number(value))) return '-';
  const number = Number(value) * 100;
  return `${number > 0 ? '+' : ''}${number.toFixed(digits)}%`;
}

function fmtPrice(value) {
  if (value == null || !Number.isFinite(Number(value))) return '-';
  const number = Number(value);
  const absolute = Math.abs(number);
  const digits = absolute >= 100 ? 2 : absolute >= 1 ? 3 : 6;
  return number.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function titleCase(value) {
  return String(value || '').replace(/_/g, ' ').replace(/\b\w/g, letter => letter.toUpperCase());
}

function banner(text = '', type = '') {
  const element = $('banner');
  element.textContent = text;
  element.className = `banner ${type}`.trim();
  element.classList.toggle('hidden', !text);
}

function setStatusPill(id, text, type = 'neutral') {
  const element = $(id);
  const hasDot = element.querySelector('i');
  element.className = `status-pill ${type}`;
  element.innerHTML = hasDot ? `<i></i>${escapeHtml(text)}` : escapeHtml(text);
}

function currentTimeframe() {
  return currentTimeframes()[0] || '1d';
}

// Timeframe buttons are toggles: a scan may run several legs, and the backend merges
// their rankings. At least one stays selected so there is always something to scan.
function currentTimeframes() {
  const order = [...$('timeframeButtons').querySelectorAll('button')].map(button => button.dataset.value);
  const active = [...$('timeframeButtons').querySelectorAll('button.active')].map(button => button.dataset.value);
  return order.filter(value => active.includes(value));
}

function toggleTimeframe(value) {
  const button = $('timeframeButtons').querySelector(`button[data-value="${value}"]`);
  if (!button) return;
  if (button.classList.contains('active') && currentTimeframes().length === 1) return;  // never leave zero
  button.classList.toggle('active');
  updateTimeframeCompatibility();
}

// Checked setups become an ad-hoc pack (`setup_ids`); none checked keeps the single
// `#setup` selection, so the familiar one-setup flow is unchanged.
function selectedSetupIds() {
  return [...document.querySelectorAll('#setupMultiBody input:checked')].map(input => input.value);
}

function renderSetupMulti() {
  const setups = state.config?.setups || [];
  if (!backendAccepts('setup_ids')) {
    // Never present a control that the running backend would reject.
    $('setupMulti').hidden = true;
    $('setupMultiHint').textContent = 'Restart Market Radar to scan several setups at once';
    return;
  }
  $('setupMulti').hidden = false;
  $('setupMultiBody').innerHTML = setups
    .filter(setup => !(setup.pack_members || []).length)  // a pack cannot nest inside a pack
    .map(setup => `<label class="check-row"><input type="checkbox" value="${escapeHtml(setup.setup_id)}"><span title="${escapeHtml(setup.description)}">${escapeHtml(setup.display_name)}</span></label>`)
    .join('');
  syncSetupMultiSummary();
}

function syncSetupMultiSummary() {
  const chosen = selectedSetupIds();
  $('setupMultiSummary').textContent = chosen.length ? `Setups: ${chosen.length}` : 'Setups: 1';
  $('setup').disabled = chosen.length > 0;
}

function setTimeframe(value) {
  $('timeframeButtons').querySelectorAll('button').forEach(button => button.classList.toggle('active', button.dataset.value === value));
  updateTimeframeCompatibility();
}

// A page served from disk can be newer than the process serving it, so an optional field
// is only sent when the RUNNING backend says it accepts it. Otherwise the scan would fail
// with "unknown request fields" instead of simply not offering the feature.
function backendAccepts(field) {
  const capabilities = state.config?.request_capabilities;
  return Array.isArray(capabilities) ? capabilities.includes(field) : false;
}

function currentRequest() {
  const setupIds = backendAccepts('setup_ids') ? selectedSetupIds() : [];
  const timeframes = backendAccepts('timeframes') ? currentTimeframes() : [];
  return {
    ...(setupIds.length ? { setup_ids: setupIds } : { setup_id: $('setup').value }),
    ...(timeframes.length > 1 ? { timeframes } : {}),
    timeframe: currentTimeframe(),
    universe_id: $('universe').value,
    provider: $('provider').value,
    scan_mode: $('scanMode').value,
    result_limit: Math.max(1, Number($('limit').value) || 200),
    max_candidates: Math.max(1, Number($('candidates').value) || 80),
    min_avg_volume: Math.max(0, Number($('liquidity').value) || 0),
    min_dollar_volume: Math.max(0, Number($('dollarVolume').value) || 0),
    min_price: Math.max(0, Number($('minPrice').value) || 0),
    max_price: Math.max(0, Number($('maxPrice').value) || 1000000),
    sort_by: $('sort').value,
    filter_expression: $('filterExpression').value.trim() || null,
  };
}

function applyRequest(request) {
  const fields = ['setup_id', 'universe_id', 'provider', 'scan_mode', 'sort_by'];
  const ids = { setup_id: 'setup', universe_id: 'universe', scan_mode: 'scanMode', sort_by: 'sort' };
  fields.forEach(key => {
    const id = ids[key] || key;
    if (request[key] != null && $(id)) $(id).value = request[key];
  });
  if (request.timeframe) setTimeframe(request.timeframe);
  const numeric = {
    result_limit: 'limit', max_candidates: 'candidates', min_avg_volume: 'liquidity',
    min_dollar_volume: 'dollarVolume', min_price: 'minPrice', max_price: 'maxPrice',
  };
  Object.entries(numeric).forEach(([key, id]) => { if (request[key] != null) $(id).value = request[key]; });
  if (request.filter_expression !== undefined) $('filterExpression').value = request.filter_expression || '';
  selectSetup($('setup').value, false);
}

function updateTimeframeCompatibility() {
  // With several setups selected, a timeframe is offered when ANY of them supports it --
  // the backend drops the members a given timeframe cannot run, exactly as it does for
  // the built-in pack.
  const chosen = selectedSetupIds();
  const setups = chosen.length
    ? chosen.map(id => state.setupMap.get(id)).filter(Boolean)
    : [state.setupMap.get($('setup').value)].filter(Boolean);
  if (!setups.length) return;
  const supported = new Set(setups.flatMap(setup => setup.supported_timeframes));
  const label = setups.length === 1 ? setups[0].display_name : `the ${setups.length} selected setups`;
  $('timeframeButtons').querySelectorAll('button').forEach(button => {
    button.disabled = !supported.has(button.dataset.value);
    button.title = button.disabled ? `${label} do not support ${button.dataset.value}` : '';
  });
  if (!currentTimeframes().length) setTimeframe([...supported][0]);
}

function setupMatchesSearch(setup, query) {
  if (!query) return true;
  const haystack = [setup.display_name, setup.setup_id, setup.category, setup.description, ...(setup.tags || [])].join(' ').toLowerCase();
  return haystack.includes(query.toLowerCase());
}

function renderSetupLibrary() {
  const query = $('setupSearch').value.trim();
  const groups = new Map();
  state.config.setups.filter(setup => setupMatchesSearch(setup, query)).forEach(setup => {
    if (!groups.has(setup.category)) groups.set(setup.category, []);
    groups.get(setup.category).push(setup);
  });
  const library = $('setupLibrary');
  library.textContent = '';
  groups.forEach((setups, category) => {
    const section = document.createElement('section');
    section.className = 'setup-category';
    const title = document.createElement('div');
    title.className = 'setup-category-title';
    title.innerHTML = `<span>${escapeHtml(category)}</span><span>${setups.length}</span>`;
    section.appendChild(title);
    setups.forEach(setup => {
      const button = document.createElement('button');
      button.className = `setup-item${setup.setup_id === $('setup').value ? ' active' : ''}`;
      button.dataset.setupId = setup.setup_id;
      button.innerHTML = `<strong>${escapeHtml(setup.display_name)}</strong><span class="direction">${escapeHtml(setup.directional)}</span><small>${escapeHtml(setup.description)}</small>`;
      button.addEventListener('click', () => selectSetup(setup.setup_id));
      button.addEventListener('dblclick', () => showSetupDefinition(setup.setup_id));
      section.appendChild(button);
    });
    library.appendChild(section);
  });
}

function selectSetup(setupId, updateSelect = true) {
  if (!state.setupMap.has(setupId)) return;
  if (updateSelect) $('setup').value = setupId;
  renderSetupLibrary();
  updateTimeframeCompatibility();
  const setup = state.setupMap.get(setupId);
  $('setupDetailsButton').textContent = `${setup.display_name} definition`;
}

function applyPreset(name) {
  const presets = {
    opportunity: { setup_id: 'opportunity_radar', timeframe: '1d', universe_id: state.status?.mode === 'demo' ? 'demo' : 'us_all', scan_mode: 'auto', max_candidates: 100, min_avg_volume: 500000, min_dollar_volume: 20000000, result_limit: 250 },
    leaders: { setup_id: 'minervini_trend_template', timeframe: '1d', universe_id: state.status?.mode === 'demo' ? 'demo' : 'us_all', scan_mode: 'two_stage', max_candidates: 120, min_avg_volume: 500000, min_dollar_volume: 30000000, result_limit: 200 },
    contraction: { setup_id: 'volatility_squeeze', timeframe: '1d', universe_id: state.status?.mode === 'demo' ? 'demo' : 'us_all', scan_mode: 'two_stage', max_candidates: 120, min_avg_volume: 500000, min_dollar_volume: 15000000, result_limit: 200 },
    bases: { setup_id: 'vcp', timeframe: '1d', universe_id: state.status?.mode === 'demo' ? 'demo' : 'us_all', scan_mode: 'two_stage', max_candidates: 150, min_avg_volume: 300000, min_dollar_volume: 10000000, result_limit: 200, filter_expression: null },
    // Live: rank against the WHOLE market (rs_rating_market, close-history tier). Demo has no
    // such tier, so it keeps the scan-relative rating rather than returning nothing.
    rsLeaders: { setup_id: 'opportunity_radar', timeframe: '1d', universe_id: state.status?.mode === 'demo' ? 'demo' : 'us_all', scan_mode: 'two_stage', max_candidates: 150, min_avg_volume: 500000, min_dollar_volume: 20000000, result_limit: 200,
      ...(state.status?.mode === 'demo' ? { sort_by: 'rs_rating', filter_expression: 'rs_rating >= 80' } : { sort_by: 'rs_rating_market', filter_expression: 'rs_rating_market >= 80' }) },
    vsa: { setup_id: 'vsa_spring', timeframe: '1d', universe_id: state.status?.mode === 'demo' ? 'demo' : 'us_liquid', scan_mode: 'auto', max_candidates: 100, min_avg_volume: 500000, min_dollar_volume: 10000000, result_limit: 200 },
  };
  applyRequest({ ...currentRequest(), ...presets[name] });
  banner(`Preset loaded: ${titleCase(name)}`);
}

async function init() {
  try {
    const [status, config] = await Promise.all([api('/api/status'), api('/api/config')]);
    state.status = status;
    state.config = config;
    config.setups.forEach(setup => state.setupMap.set(setup.setup_id, setup));
    renderColumnPresets();
    renderSetupMulti();
    $('version').textContent = `v${config.version}`;
    state.backendOutdated = config.version !== FRONTEND_VERSION;
    if (state.backendOutdated) banner(`The running backend is v${config.version} but this page is v${FRONTEND_VERSION}. Restart Market Radar (stop.ps1, then run.ps1) to enable live charts, markers and live prices.`, 'bad');
    $('setupCount').textContent = config.setups.length;
    config.setups.forEach(setup => $('setup').add(new Option(`${setup.display_name} · ${setup.category}`, setup.setup_id)));
    config.universes.forEach(universe => $('universe').add(new Option(`${universe.display_name} (${fmtCompact(universe.catalog_count)})`, universe.universe_id)));
    $('setup').value = config.app.default_setup || 'opportunity_radar';
    $('universe').value = status.mode === 'demo' ? 'demo' : config.app.default_universe || 'us_all';
    if (status.mode === 'demo') {
      $('provider').value = 'demo';
      $('provider').disabled = true;
      $('scanMode').value = 'direct';
      $('refreshUniverse').disabled = true;
      $('liquidity').value = '0';
      $('dollarVolume').value = '0';
    }
    renderSetupLibrary();
    updateStatus(status);
    setInterval(() => { if (!document.hidden) refreshStatus(); }, 30000);
    setInterval(renderSessionPill, 15000);
    buildCommands();
    setupChart();
    scheduleLiveGrid();
    loadMarket();
    loadSetupEvidence();
    loadWatch();
    setInterval(() => { if (!document.hidden) loadMarket(); }, 60000);
    if (status.mode === 'demo') {
      banner('Demo mode: fixed sample data from July 2026, not current prices. For live data start Market Radar without -Demo (run.ps1).', 'warn');
      setTimeout(runScan, 120);
    }
  } catch (error) {
    setStatusPill('backendStatus', 'Backend disconnected', 'bad');
    banner(`Backend disconnected: ${error.message}`, 'bad');
  }
}

const ET_DAY_TIME = new Intl.DateTimeFormat('en-US', { weekday: 'short', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'America/New_York' });
const DATA_STATES = {
  live: ['Live data · Yahoo', 'good'], idle: ['Live data · idle', 'neutral'], demo: ['Demo data', 'warn'],
  degraded: ['Data degraded', 'bad'], quotes_fallback: ['Quotes via Nasdaq (delayed)', 'warn'],
  broker_streaming: ['Broker stream · Alpaca', 'good'], broker_rest: ['Broker data · Alpaca (stream connecting)', 'warn'],
};

function formatDuration(ms) {
  const minutes = Math.max(0, Math.round(ms / 60000));
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  return hours < 24 ? `${hours}h ${minutes % 60}m` : `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

function renderSessionPill() {
  const status = state.status;
  if (!status?.next_event_at) return;
  const until = formatDuration(new Date(status.next_event_at) - Date.now());
  const label = { regular: 'Market open', pre_market: 'Pre-market', after_hours: 'After hours', closed: 'Market closed' }[status.market_session] || titleCase(status.market_session);
  const holiday = status.holiday ? ` · ${status.holiday}` : status.early_close ? ' · early close' : '';
  const verb = status.next_event === 'close' ? 'closes' : 'opens';
  setStatusPill('session', `${label}${holiday} · ${verb} in ${until}`, status.market_session === 'regular' ? 'good' : status.market_session === 'closed' ? 'neutral' : 'warn');
  $('session').title = `Next ${status.next_event}: ${ET_DAY_TIME.format(new Date(status.next_event_at))} ET. NYSE holidays and early closes included.`;
}

function updateStatus(status) {
  state.status = status;
  setStatusPill('backendStatus', 'Backend connected', 'good');
  const dataState = status.mode === 'demo' ? 'demo' : status.data?.state || 'idle';
  const [dataText, dataTone] = DATA_STATES[dataState] || [titleCase(dataState), 'neutral'];
  const tvremix = status.tvremix?.available && dataState !== 'demo' ? ` + TVREMIX ${status.tvremix.snapshot_count}` : '';
  setStatusPill('dataMode', `${dataText}${tvremix}`, dataTone);
  const yahoo = status.data?.yahoo;
  const alpaca = status.data?.alpaca;
  const tooltipLines = [];
  if (yahoo) tooltipLines.push(`Yahoo bars: last OK ${yahoo.bars.last_success_at || '-'}${yahoo.bars.last_error ? ` (last error: ${yahoo.bars.last_error})` : ''}`, `Yahoo quotes: last OK ${yahoo.quotes.last_success_at || '-'}`);
  if (alpaca?.configured) tooltipLines.push(`Alpaca (${alpaca.feed}): ${alpaca.stream?.authenticated ? 'streaming' : 'REST only'}, ${alpaca.subscribed} symbols · credentials from ${alpaca.credentials_source || 'unknown'}`);
  else tooltipLines.push('Alpaca not configured: python -m backend.secrets_store set alpaca');
  if (status.data?.cache) tooltipLines.push(`Cache: ${fmtCompact(status.data.cache.entries)} entries, ${fmtCompact(status.data.cache.bytes)} bytes`);
  $('dataMode').title = tooltipLines.join('\n');
  renderSessionPill();
  if (status.last_completed_close) {
    setStatusPill('freshness', `Last close ${ET_DAY_TIME.format(new Date(status.last_completed_close))} ET`, 'neutral');
    $('freshness').title = `Server clock ${status.as_of}. Daily bars count as complete at the session close.`;
  }
}

async function refreshStatus() {
  try {
    updateStatus(await api('/api/status', { timeout: 8000 }));
  } catch {
    setStatusPill('backendStatus', 'Backend disconnected', 'bad');
  }
}

function setRunning(running) {
  $('run').disabled = running;
  $('cancel').disabled = !running;
  $('export').disabled = running || !state.result;
  $('progressPanel').classList.toggle('hidden', !running);
}

function updateProgress(progress = {}) {
  const percent = Math.max(0, Math.min(100, Number(progress.percent) || 0));
  $('progressStage').textContent = titleCase(progress.stage || 'running');
  $('progressMessage').textContent = progress.message || 'Scanning';
  $('progressBar').style.width = `${percent}%`;
  $('progressPercent').textContent = `${percent.toFixed(0)}%`;
}

async function runScan(options = {}) {
  if ($('run').disabled) return;
  const request = options?.request || currentRequest();
  state.keepSymbol = options?.keepSelection === true ? state.selectedSymbol : null;
  state.result = null;
  state.selectedRow = null;
  state.selectedSymbol = null;
  state.quotes.clear();
  state.page = 1;
  setRunning(true);
  updateProgress({ stage: 'starting', percent: 0, message: 'Validating scan request' });
  banner('');
  resetSummary();
  try {
    const started = await api('/api/scans', { method: 'POST', body: JSON.stringify(request) });
    state.scanId = started.scan_id;
    $('statusScanId').textContent = `Scan ${started.scan_id}`;
    pollScan();
  } catch (error) {
    setRunning(false);
    banner(`Scan failed: ${error.message}`, 'bad');
  }
}

async function pollScan() {
  clearTimeout(state.pollTimer);
  try {
    const scan = await api(`/api/scans/${encodeURIComponent(state.scanId)}`);
    updateProgress(scan.progress);
    if (scan.status === 'running' || scan.status === 'queued') {
      state.pollTimer = setTimeout(pollScan, 350);
      return;
    }
    if (scan.status === 'failed') throw new Error(scan.error || 'Scan failed');
    state.result = scan.result;
    renderResult(scan.result);
    // A completed full-market scan publishes a new feature snapshot, so any hot lists
    // already on screen are now a version behind.
    state.hotLists = null;
    if (state.activeTab === 'hotLists' || state.gridSource === 'hot') loadHotLists().then(() => { if (state.gridSource === 'hot') loadHotGrid(); });
    // The same new snapshot carries the group ranking and whole-market breadth (scan KPI too).
    loadGroups({ render: Boolean(state.market) });
    setRunning(false);
    $('export').disabled = false;
    setTimeout(() => $('progressPanel').classList.add('hidden'), 700);
  } catch (error) {
    setRunning(false);
    banner(`Scan failed: ${error.message}`, 'bad');
  }
}

async function cancelScan() {
  if (!state.scanId) return;
  try {
    await api(`/api/scans/${encodeURIComponent(state.scanId)}/cancel`, { method: 'POST', body: '{}' });
    banner('Cancellation requested. Completed symbol evaluations will be retained.', 'warn');
  } catch (error) { banner(`Cancel failed: ${error.message}`, 'bad'); }
}

function resultBanner(result) {
  const codes = new Set((result.failures || []).map(item => item.code));
  if (result.status === 'cancelled') return ['Scan cancelled. Partial completed results are shown.', 'warn'];
  if (codes.has('rate_limited')) return ['Provider rate limited. Partial results are shown.', 'warn'];
  if (codes.has('market_sweep_fallback')) return ['Full-market quote sweep was unavailable. Deterministic fallback candidates were evaluated.', 'warn'];
  if (codes.has('scan_deadline_exceeded')) return ['Scan deadline reached. Partial results are shown.', 'warn'];
  if (result.universe_catalog_quality === 'incomplete_fallback') return ['Official US catalog unavailable. Bundled large-cap fallback was used.', 'warn'];
  if (result.fallback?.mode === 'automatic_demo') return ['Live data unavailable. Automatic Demo fallback is shown and is not research eligible.', 'warn'];
  if (result.provider === 'demo') return ['Demo data: fixed July 2026 sample, not current prices. Start run.ps1 without -Demo for live data.', 'warn'];
  if (result.provider === 'tvremix') return ['Validated TVREMIX MCP snapshot data. Review snapshot time and coverage before research use.', ''];
  if (result.status === 'partial') return ['Partial result. Review coverage and diagnostics.', 'warn'];
  return ['', ''];
}

function resetSummary() {
  ['kpiMatches', 'kpiDetailCoverage', 'kpiMarketCoverage', 'kpiDuration', 'kpiBreadth', 'kpiQuality'].forEach(id => $(id).textContent = '-');
  $('counts').textContent = 'Scanning';
}

function renderResult(result) {
  // The per-row timeframe only carries information when a scan ran several legs.
  $('radarTable').classList.toggle('single-tf', !result.multi_timeframe);
  const [message, type] = resultBanner(result);
  banner(message, type);
  renderSummary(result);
  state.rowSort = { key: $('sort').value, direction: $('sort').value === 'symbol' ? 'asc' : 'desc' };
  renderRows();
  renderDiagnostics(result);
  renderNearMisses(result);
  $('statusProvider').textContent = `Provider ${result.provider}`;
  if (result.fallback?.mode === 'automatic_demo') setStatusPill('dataMode', 'Demo fallback', 'warn');
  else if (state.status) updateStatus(state.status);
  $('statusUniverse').textContent = `Universe ${result.universe_id} · ${fmtCompact(result.catalog_count)}`;
  $('statusPolicy').textContent = `${titleCase(result.scan_scope)} · partial bars excluded`;
  if (result.rows.length) selectRow(result.rows.find(row => row.symbol === state.keepSymbol) || result.rows[0]);
  else clearSelection('No matched symbols. Adjust setup thresholds, liquidity, timeframe, or candidate limit.');
  if ($('liveQuotes').getAttribute('aria-pressed') === 'true') refreshQuotes();
}

function renderSummary(result) {
  $('kpiMatches').textContent = fmt(result.matched_count, 0);
  const filtered = result.filter?.excluded_count || 0;
  $('kpiRawMatches').textContent = filtered ? `${fmt(result.raw_match_count, 0)} setup matches · ${fmt(filtered, 0)} filtered out` : `${fmt(result.raw_match_count ?? result.matched_count, 0)} before result limit`;
  $('kpiDetailCoverage').textContent = fmtPercent(result.coverage_ratio, 1);
  $('kpiEvaluated').textContent = `${fmt(result.scanned_count, 0)} / ${fmt(result.selected_count, 0)} evaluated`;
  $('kpiMarketCoverage').textContent = fmtPercent(result.market_coverage_ratio, 1);
  $('kpiCatalog').textContent = `${fmtCompact(result.catalog_count)} catalog → ${fmtCompact(result.prefiltered_count)} eligible`;
  $('kpiDuration').textContent = result.duration_ms < 1000 ? `${fmt(result.duration_ms, 0)} ms` : `${fmt(result.duration_ms / 1000, 2)} s`;
  $('kpiScope').textContent = titleCase(result.scan_scope);
  renderBreadthKpi(result);
  const failures = result.failures?.length || 0;
  const fresh = result.data_freshness;
  const exclusions = Object.values(result.exclusions || {}).reduce((a, b) => a + b, 0);
  const freshLabel = { fresh: 'CURRENT', partial: 'PARTLY STALE', stale: 'STALE', no_rows: failures ? 'PARTIAL' : 'CURRENT' };
  $('kpiQuality').textContent = result.provider === 'demo' ? 'DEMO' : fresh ? (freshLabel[fresh.state] || fresh.state.toUpperCase()) : (failures ? 'PARTIAL' : 'GOOD');
  const expected = fresh?.expected_bar_end && result.provider !== 'demo' ? `to ${ET_DAY_TIME.format(new Date(fresh.expected_bar_end))} ET · ` : '';
  const lagging = fresh?.rows_lagging ? `${fresh.rows_lagging} lagging · ` : '';
  $('kpiFailures').textContent = `${expected}${lagging}${failures} failures · ${exclusions} excl.`;
  $('kpiFailures').title = fresh ? `${fresh.rule}. Stale symbols excluded: ${fresh.stale_excluded}. Max bars behind: ${fresh.max_bars_behind}.` : '';
  $('counts').textContent = `${fmt(result.matched_count, 0)} matches · ${fmt(result.scanned_count, 0)}/${fmt(result.selected_count, 0)} detailed · ${fmtPercent(result.market_coverage_ratio, 1)} market`;
}

function getFilteredRows() {
  if (!state.result) return [];
  const query = state.rowFilter.toLowerCase();
  const rows = state.result.rows.filter(row => !query || [row.symbol, row.matched_setup_name, row.matched_setup_category, row.setup_side, row.sector, row.industry, row.sector_etf].join(' ').toLowerCase().includes(query));
  const { key, direction } = state.rowSort;
  const multiplier = direction === 'asc' ? 1 : -1;
  return rows.slice().sort((a, b) => {
    const av = a[key]; const bv = b[key];
    if (av == null && bv == null) return a.symbol.localeCompare(b.symbol);
    if (av == null) return 1;
    if (bv == null) return -1;
    const numericA = Number(av); const numericB = Number(bv);
    const comparison = Number.isFinite(numericA) && Number.isFinite(numericB) ? numericA - numericB : String(av).localeCompare(String(bv), undefined, { numeric: true });
    return comparison === 0 ? a.symbol.localeCompare(b.symbol) : comparison * multiplier;
  });
}

function evidenceEntries(row) {
  // Prefer the matched setup's declared features over generic context such as ATR or SMA.
  const evidence = row.evidence || {};
  const features = state.setupMap.get(row.matched_setup_id)?.features || [];
  const usable = key => evidence[key] != null && ['number', 'string'].includes(typeof evidence[key]);
  const picked = features.filter(usable);
  const skipped = new Set(['price', 'change_1', 'relative_volume', 'dollar_volume', 'atr_14', 'matched_setup_id', 'matched_setup_version', 'matched_setup_category', 'secondary_matches', ...picked]);
  const rest = Object.keys(evidence).filter(key => !skipped.has(key) && usable(key));
  return [...picked, ...rest].slice(0, 3).map(key => [key, evidence[key]]);
}

// The timeframe a row was actually evaluated on. A multi-timeframe scan returns rows
// from several legs and its result-level `timeframe` is a display label such as
// "1h+1d" -- not a timeframe any chart or stream endpoint accepts -- so every place
// that means "this row's timeframe" must ask the row first.
function rowTimeframe(row) {
  return row?.timeframe || state.result?.timeframe;
}

// The same symbol can appear once per leg of a multi-timeframe scan, so selection and
// highlighting key on symbol AND timeframe; symbol-level features (watchlist, alerts)
// still use the symbol alone.
function rowKey(row) {
  return row ? `${row.symbol}|${row.timeframe || ''}` : '';
}

function barCell(row) {
  const end = row.bar_end_ts || row.decision_ts;
  const label = ET_DAY_TIME.format(new Date(rowTimeframe(row) === '1d' ? end : row.decision_ts));
  const behind = row.bars_behind || 0;
  let badge = '';
  if (row.provider !== 'demo') {
    badge = behind
      ? `<span class="dq-badge warn" title="${behind} bar(s) behind the NYSE calendar">-${behind}</span>`
      : '<span class="dq-badge good" title="Latest bar the calendar expects">NOW</span>';
  }
  return `<td data-col="bar" class="bar-cell" title="Bar start ${escapeHtml(row.decision_ts)}, complete ${escapeHtml(end)}">${escapeHtml(label)} ${badge}</td>`;
}

function deltaClass(value) {
  return value > 0 ? 'number-positive' : value < 0 ? 'number-negative' : '';
}

function liveCell(row) {
  const quote = state.quotes.get(row.symbol);
  if (!quote) return '<td data-col="last" class="live-cell"><span class="muted-value">-</span></td>';
  const since = row.price ? quote.price / row.price - 1 : null;
  const title = `Live ${quote.quote_source}${quote.market_state ? ` · ${quote.market_state}` : ''}${quote.last_trade_at ? ` · ${quote.last_trade_at}` : ''} · change since scan ${fmtPercent(since)}`;
  return `<td data-col="last" class="live-cell" title="${escapeHtml(title)}"><strong>${fmt(quote.price, quote.price >= 100 ? 2 : 3)}</strong> <small class="${deltaClass(quote.change_percent)}">${fmtPercent(quote.change_percent)}</small></td>`;
}

function renderRows() {
  const body = $('rows');
  body.textContent = '';
  const rows = getFilteredRows();
  const pages = Math.max(1, Math.ceil(rows.length / state.pageSize));
  state.page = Math.min(state.page, pages);
  const start = (state.page - 1) * state.pageSize;
  const visible = rows.slice(start, start + state.pageSize);
  if (!visible.length) {
    body.innerHTML = `<tr><td colspan="18" class="empty-state"><div class="empty-visual">0</div><strong>No matching rows</strong><span>${state.result?.rows.length ? 'Clear the table filter or change the client sort.' : 'The setup thresholds were not met.'}</span></td></tr>`;
  } else {
    const fragment = document.createDocumentFragment();
    visible.forEach((row, localIndex) => {
      const rank = start + localIndex + 1;
      const tr = document.createElement('tr');
      tr.tabIndex = 0;
      tr.setAttribute('role', 'row');
      tr.dataset.symbol = row.symbol;
      tr.dataset.rowKey = rowKey(row);
      tr.setAttribute('aria-selected', state.selectedRowKey === rowKey(row) ? 'true' : 'false');
      tr.setAttribute('aria-label', `${row.symbol} ${row.matched_setup_name}. Press Enter to open workstation.`);
      const changeClass = Number(row.change_1) > 0 ? 'number-positive' : Number(row.change_1) < 0 ? 'number-negative' : '';
      const chips = evidenceEntries(row).map(([key, value]) => `<span class="evidence-chip">${escapeHtml(titleCase(key))} <b>${escapeHtml(formatEvidenceValue(value, key))}</b></span>`).join('');
      tr.innerHTML = `
        <td class="rank-column">${rank}</td>
        <td class="sticky-symbol"><div class="symbol-cell"><i class="symbol-badge ${row.setup_side}"></i><strong>${escapeHtml(row.symbol)}</strong>${row.sector_etf ? `<small class="symbol-sector" title="${escapeHtml(`${row.sector || ''} · ${row.industry || ''}`)}">${escapeHtml(row.sector_etf)}</small>` : ''}</div></td>
        <td><span class="setup-name">${escapeHtml(row.matched_setup_name)}</span></td>
        <td data-col="tf"><span class="tf-tag">${escapeHtml(rowTimeframe(row) || '')}</span></td>
        <td><span class="side-tag ${row.setup_side}">${escapeHtml(row.setup_side)}</span></td>
        <td><div class="quality-cell"><strong>${fmt(row.setup_quality, 1)}</strong><span class="quality-track"><i data-width="${Math.max(0, Math.min(100, Number(row.setup_quality) || 0))}"></i></span></div></td>
        <td data-col="rs" class="rs-cell">${row.rs_rating == null ? '<span class="muted-value" title="Not enough history or sample">-</span>' : `<strong>${fmt(row.rs_rating, 0)}</strong>`}</td>
        <td data-col="rsm" class="rs-cell">${row.rs_rating_market == null ? '<span class="muted-value" title="No whole-market rating: close history not ready, too little history, a price discontinuity, or not Yahoo data">-</span>' : `<strong class="${row.rs_rating_market >= 80 ? 'number-positive' : ''}">${fmt(row.rs_rating_market, 0)}</strong>`}</td>
        <td data-col="rsd" class="rs-cell ${deltaClass(row.rs_change_5)}" title="RS rating change over 5 bars; 20 bars: ${row.rs_change_20 ?? '-'}">${row.rs_change_5 == null ? '-' : `${row.rs_change_5 > 0 ? '▲' : row.rs_change_5 < 0 ? '▼' : '·'} ${fmt(Math.abs(row.rs_change_5), 0)}`}</td>
        ${sparkline(row.spark)}
        <td data-col="price">${fmt(row.price, row.price >= 100 ? 2 : 3)}</td>
        ${liveCell(row)}
        <td data-col="change" class="${changeClass}">${fmtPercent(row.change_1)}</td>
        ${rvolCell(row)}
        <td data-col="dvol">${fmtCompact(row.dollar_volume)}</td>
        <td data-col="avgvol">${fmtCompact(row.avg_volume_20)}</td>
        <td data-col="evidence"><div class="evidence-chips">${chips || '<span class="evidence-chip">Context matched</span>'}</div></td>
        <td data-col="data">${(row.dq_flags || []).map(flag => `<span class="dq-badge ${flag === 'DEMO' ? 'info' : 'warn'}" title="Data quality flag">${escapeHtml(flag)}</span>`).join(' ') || '<span class="dq-badge good">OK</span>'}</td>
        ${barCell(row)}`;
      tr.addEventListener('click', () => selectRow(row));
      tr.addEventListener('dblclick', () => openWorkstation(row));
      tr.addEventListener('keydown', event => handleRowKey(event, visible, localIndex));
      fragment.appendChild(tr);
    });
    body.appendChild(fragment);
    applyDataStyles(body);
  }
  if (state.gridSource === 'hot') return;  // the footer belongs to the visible grid
  $('tableRange').textContent = rows.length ? `${start + 1}-${Math.min(start + state.pageSize, rows.length)} of ${rows.length}` : '0 results';
  $('pageLabel').textContent = `Page ${state.page} / ${pages}`;
  $('prevPage').disabled = state.page <= 1;
  $('nextPage').disabled = state.page >= pages;
}

function handleRowKey(event, visible, index) {
  const row = visible[index];
  if ((event.key === 'Enter' || event.code === 'Enter' || event.key === ' ') && row) {
    event.preventDefault();
    event.stopPropagation();
    selectRow(row);
    queueMicrotask(() => openWorkstation(row));
    return;
  }
  if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
  event.preventDefault();
  const next = event.key === 'ArrowDown' ? Math.min(index + 1, visible.length - 1) : Math.max(index - 1, 0);
  $('rows').children[next]?.focus();
}

async function selectRow(row) {
  if (!row) return;
  state.selectedRow = row;
  state.selectedSymbol = row.symbol;
  state.selectedRowKey = rowKey(row);
  ['rows', 'hotRows'].forEach(id => $(id).querySelectorAll('tr[data-symbol]').forEach(tr => tr.setAttribute('aria-selected', tr.dataset.rowKey === state.selectedRowKey ? 'true' : 'false')));
  if (row.hot_list) {
    $('chartEyebrow').textContent = `Hot list · ${row.matched_setup_name}`;
    $('chartTitle').textContent = `${row.symbol}${row.hot_row.name ? ` · ${row.hot_row.name}` : ''}`;
    $('chartMeta').textContent = `Snapshot ${String(row.decision_ts).slice(0, 16).replace('T', ' ')} UTC`;
  } else {
    $('chartEyebrow').textContent = `${row.matched_setup_category} · ${row.setup_side.toUpperCase()}`;
    $('chartTitle').textContent = `${row.symbol} · ${row.matched_setup_name}`;
    $('chartMeta').textContent = `Decision ${String(row.decision_ts).slice(0, 16).replace('T', ' ')} UTC`;
  }
  $('openWorkstation').disabled = false;
  if (row.hot_list) renderHotEvidence(row); else renderEvidence(row);
  loadChart();
  restartStream();
  syncWatchButton();
}

function clearSelection(message) {
  state.selectedRow = null;
  state.selectedSymbol = null;
  $('chartEyebrow').textContent = 'Instrument';
  $('chartTitle').textContent = 'No result selected';
  $('chartMeta').textContent = 'OHLCV';
  $('openWorkstation').disabled = true;
  $('evidenceContent').innerHTML = `<div class="empty-inline">${escapeHtml(message)}</div>`;
  state.chart?.instance.setData(null);
  $('chartEmpty').textContent = message;
  $('chartEmpty').classList.remove('hidden');
  $('chartUpdated').textContent = '-';
}

function ruleList(evidence) {
  const rules = Object.entries(evidence || {}).filter(([, value]) => typeof value === 'boolean');
  if (!rules.length) return '';
  return `<ul class="rule-list" aria-label="Setup rules">${rules.map(([key, value]) => `<li class="${value ? 'rule-pass' : 'rule-fail'}"><span aria-hidden="true">${value ? '✓' : '✗'}</span>${escapeHtml(titleCase(key))}<span class="sr-only">${value ? 'passed' : 'failed'}</span></li>`).join('')}</ul>`;
}

function renderNearMisses(result) {
  const items = result.near_misses || [];
  const filter = result.filter?.clauses?.length ? `<p class="near-miss-note">Filter: <code>${escapeHtml(result.filter.clauses.join(' and '))}</code> removed ${fmt(result.filter.excluded_count, 0)} setup matches (see Diagnostics).</p>` : '';
  if (!items.length) {
    $('nearMissContent').innerHTML = `${filter}<div class="empty-inline">No near misses: every evaluated symbol matched, lacked history, or was excluded before setup evaluation.</div>`;
    return;
  }
  $('nearMissContent').innerHTML = `${filter}<p class="near-miss-note">Highest-quality symbols that did not match. Quality is a heuristic score, not a probability.</p>
    <table class="near-miss-table"><thead><tr><th>Symbol</th><th>Setup</th><th>Quality</th><th>RS</th><th>Failed rules</th></tr></thead><tbody>
    ${items.map(item => `<tr><td><strong>${escapeHtml(item.symbol)}</strong></td><td>${escapeHtml(item.setup_name)}</td><td>${fmt(item.setup_quality, 1)}</td><td>${item.rs_rating == null ? '-' : fmt(item.rs_rating, 0)}</td><td>${item.failed_rules.length ? item.failed_rules.map(rule => `<span class="evidence-chip rule-fail">✗ ${escapeHtml(titleCase(rule))}</span>`).join(' ') : escapeHtml(titleCase(item.code))}</td></tr>`).join('')}
    </tbody></table>`;
}

function renderEvidence(row) {
  const evidence = row.evidence || {};
  const cards = Object.entries(evidence).filter(([key, value]) => !['secondary_matches'].includes(key) && typeof value !== 'boolean').map(([key, value]) => `<div class="metric-card"><span>${escapeHtml(titleCase(key))}</span><strong>${escapeHtml(formatEvidenceValue(value, key))}</strong></div>`).join('');
  $('evidenceContent').innerHTML = `
    <div class="evidence-hero"><div><span class="eyebrow">${escapeHtml(row.matched_setup_category)} · v${escapeHtml(row.matched_setup_version)}</span><h3>${escapeHtml(row.symbol)} · ${escapeHtml(row.matched_setup_name)}</h3><p>${escapeHtml(row.explanation || 'Versioned deterministic setup match.')}</p></div><div class="score-ring" data-score="${Number(row.setup_quality) || 0}"><strong>${fmt(row.setup_quality, 0)}</strong></div></div>
    <div id="contextContent" class="context-block"></div>
    ${ruleList(evidence)}
    <div class="evidence-grid"><div class="metric-card"><span>RS rating (scan-relative)</span><strong>${row.rs_rating == null ? '-' : fmt(row.rs_rating, 0)}</strong></div>${cards}</div>
    <pre class="evidence-json">${escapeHtml(JSON.stringify({ provider: row.provider, rs_rating: row.rs_rating, rs_score: row.rs_score, data_quality: row.data_quality, research_eligible: row.research_eligible, decision_ts: row.decision_ts, required_history_bars: row.required_history_bars, evidence: row.evidence }, null, 2))}</pre>`;
  applyDataStyles($('evidenceContent'));
  renderContext(row);
}

// ------------------------------------------------------------------ chart
const CHART_STORAGE_KEY = 'market-radar-chart-v1';
const MARKER_CHOICES = [
  'vsa_spring', 'vsa_upthrust', 'vsa_test', 'vsa_shakeout', 'vsa_climax', 'vsa_effort_vs_result', 'vsa_stopping_volume', 'vsa_no_supply', 'vsa_no_demand',
  'breakout_20', 'pocket_pivot', 'nr7', 'inside_bar', 'vcp', 'macd_bull_cross', 'ema_cross_20_50', 'volume_spike', 'opening_range_breakout', 'vwap_reclaim',
];
const DEFAULT_MARKERS = ['vsa_spring', 'vsa_upthrust', 'vsa_test', 'vsa_shakeout', 'vsa_climax', 'vsa_stopping_volume'];
const LEVEL_KEYS = {
  range_support: 'support', range_resistance: 'resistance', support_20: 'support', resistance_20: 'resistance',
  prior_high_20: 'prior high 20', pivot_price: 'pivot', high_52w: '52w high', flag_high: 'flag high', mother_high: 'mother high', mother_low: 'mother low',
};

function loadChartSettings() {
  const defaults = { ...RadarChartCatalog.DEFAULT_OPTIONS, markerSetups: DEFAULT_MARKERS, live: false, interval: 30, timeframe: '' };
  try { return { ...defaults, ...JSON.parse(storageGet(CHART_STORAGE_KEY) || '{}') }; } catch { return defaults; }
}

function saveChartSettings() {
  const s = state.chart.settings;
  storageSet(CHART_STORAGE_KEY, JSON.stringify({ type: s.type, scale: s.scale, visible: s.visible, overlays: s.overlays, panes: s.panes, markers: s.markers, levels: s.levels, markerSetups: s.markerSetups, live: s.live, interval: s.interval, timeframe: s.timeframe }));
}

function chartOptions() {
  const { type, scale, visible, overlays, panes, markers, levels } = state.chart.settings;
  return { type, scale, visible, overlays, panes, markers, levels };
}

function setupChart() {
  state.chart = { settings: loadChartSettings(), instance: null, workstation: null, requestId: 0, timer: null, markerKey: null, markers: [], lastData: null };
  state.chart.instance = new RadarChart($('chartHost'), { onHover: (readout, position) => chartTooltip($('chartTooltip'), readout, position) });
  state.chart.instance.setOptions(chartOptions());
  state.chart.instance.onViewport = visible => { state.chart.settings.visible = visible; $('chartRange').value = [60, 120, 140, 250].includes(visible) ? String(visible) : ''; saveChartSettings(); };
  syncChartControls();
  renderIndicatorPanel();
  scheduleChartRefresh();
}

function syncChartControls() {
  const s = state.chart.settings;
  $('chartType').value = s.type;
  $('chartRange').value = ['60', '120', '140', '250', 'all'].includes(String(s.visible)) ? String(s.visible) : '';
  $('chartScale').setAttribute('aria-pressed', String(s.scale === 'log'));
  $('chartLive').setAttribute('aria-pressed', String(s.live));
  $('chartLiveInterval').value = String(s.interval);
  $('chartIndicatorCount').textContent = s.overlays.length + s.panes.length + (s.markers ? 1 : 0);
  $('chartTimeframes').querySelectorAll('button').forEach(button => {
    const active = button.dataset.value === s.timeframe;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', String(active));
  });
}

function updateChartSettings(patch, { reload = false } = {}) {
  Object.assign(state.chart.settings, patch);
  saveChartSettings();
  syncChartControls();
  state.chart.instance.setOptions(chartOptions());
  state.chart.workstation?.setOptions(chartOptions());
  if (reload) { state.chart.markerKey = null; loadChart(); }
}

function renderIndicatorPanel() {
  const s = state.chart.settings;
  const { OVERLAYS, PANES } = RadarChartCatalog;
  const groups = new Map();
  Object.entries(OVERLAYS).forEach(([id, def]) => { if (!groups.has(def.group)) groups.set(def.group, []); groups.get(def.group).push({ id, label: def.label + (def.intradayOnly ? ' · intraday' : ''), kind: 'overlays', checked: s.overlays.includes(id) }); });
  groups.set('Panes', Object.entries(PANES).map(([id, def]) => ({ id, label: def.label, kind: 'panes', checked: s.panes.includes(id) })));
  const markerItems = MARKER_CHOICES.filter(id => state.setupMap.has(id)).map(id => ({ id, label: state.setupMap.get(id).display_name, kind: 'markerSetups', checked: s.markerSetups.includes(id) }));
  const section = (title, items) => `<fieldset><legend>${escapeHtml(title)}</legend>${items.map(item => `<label class="check-row"><input type="checkbox" data-kind="${item.kind}" value="${escapeHtml(item.id)}" ${item.checked ? 'checked' : ''}><span>${escapeHtml(item.label)}</span></label>`).join('')}</fieldset>`;
  $('chartIndicatorsPanel').innerHTML = `
    <div class="indicator-panel-grid">
      ${[...groups.entries()].map(([title, items]) => section(title, items)).join('')}
      <fieldset><legend>Annotations</legend>
        <label class="check-row"><input type="checkbox" data-flag="markers" ${s.markers ? 'checked' : ''}><span>Pattern markers</span></label>
        <label class="check-row"><input type="checkbox" data-flag="levels" ${s.levels ? 'checked' : ''}><span>Setup levels (support, pivot…)</span></label>
      </fieldset>
      ${section('Markers (max 12)', markerItems)}
    </div>
    <div class="indicator-panel-footer"><button class="ghost-button" data-chart-preset="clean">Clean</button><button class="ghost-button" data-chart-preset="trend">Trend</button><button class="ghost-button" data-chart-preset="vsa">VSA / Wyckoff</button><button class="ghost-button" data-chart-preset="momentum">Momentum</button><span class="toolbar-spacer"></span><button class="secondary-button" data-close-panel>Done</button></div>`;
}

const CHART_PRESETS = {
  clean: { overlays: [], panes: ['volume'], markers: false, levels: true },
  trend: { overlays: ['ema20', 'ema50', 'sma200'], panes: ['volume', 'adx'], markers: false, levels: true },
  vsa: { overlays: ['ema20'], panes: ['volume', 'rvol'], markers: true, levels: true, markerSetups: DEFAULT_MARKERS.concat(['vsa_no_supply', 'vsa_no_demand']) },
  momentum: { overlays: ['ema9', 'ema20', 'vwap'], panes: ['volume', 'rsi', 'macd'], markers: true, levels: true, markerSetups: ['breakout_20', 'pocket_pivot', 'macd_bull_cross', 'volume_spike', 'opening_range_breakout', 'vwap_reclaim'] },
};

function onIndicatorPanelChange(event) {
  const input = event.target.closest('input[type=checkbox]');
  if (!input) return;
  const s = state.chart.settings;
  if (input.dataset.flag) { updateChartSettings({ [input.dataset.flag]: input.checked }, { reload: input.dataset.flag === 'markers' && input.checked }); return; }
  const kind = input.dataset.kind;
  let values = s[kind].filter(value => value !== input.value);
  if (input.checked) values.push(input.value);
  if (kind === 'markerSetups' && values.length > 12) { input.checked = false; banner('At most 12 marker setups at once.', 'warn'); return; }
  if (kind === 'overlays') values = Object.keys(RadarChartCatalog.OVERLAYS).filter(id => values.includes(id));
  if (kind === 'panes') values = Object.keys(RadarChartCatalog.PANES).filter(id => values.includes(id));
  updateChartSettings({ [kind]: values }, { reload: kind === 'markerSetups' || (kind === 'panes' && input.value === 'rs' && input.checked) });
}

function chartProvider(row) {
  if (state.status?.mode === 'demo') return 'demo';
  return ['demo', 'local', 'tvremix', 'yahoo', 'alpaca'].includes(row.provider) ? row.provider : 'auto';
}

function chartLevels(row, timeframe) {
  if (!row || !state.result || timeframe !== rowTimeframe(row)) return {};
  const evidence = row.evidence || {};
  const levels = { ...(evidence.levels || {}) };
  Object.entries(LEVEL_KEYS).forEach(([key, label]) => { if (Number.isFinite(evidence[key]) && levels[label] == null) levels[label] = evidence[key]; });
  return levels;
}

function markerSetupsFor(row) {
  const chosen = [...state.chart.settings.markerSetups];
  const matched = row?.matched_setup_id;
  if (matched && state.setupMap.has(matched) && !state.setupMap.get(matched).pack_members?.length && !chosen.includes(matched)) chosen.push(matched);
  return chosen.slice(0, 12);
}

async function fetchChart(symbol, timeframe, provider, query) {
  try {
    return await api(`/api/chart?${query}`);
  } catch (error) {
    if (!/not_found|404/.test(error.message)) throw error;
    // Older backend without /api/chart: completed bars only, no live data.
    const legacyProvider = provider === 'auto' ? (state.selectedRow?.provider || 'yahoo') : provider;
    const payload = await api(`/api/bars?symbol=${encodeURIComponent(symbol)}&timeframe=${encodeURIComponent(timeframe)}&provider=${encodeURIComponent(legacyProvider)}&as_of=${encodeURIComponent(state.result?.as_of || new Date().toISOString())}`);
    return { ...payload, fetched_at: new Date().toISOString(), freshness: 'legacy_backend_completed_bars', has_partial_bar: false, last_completed_ts: payload.bars.at(-1)?.timestamp, last_price: null };
  }
}

async function loadChart({ keepViewport = false } = {}) {
  const row = state.selectedRow;
  if (!row || !state.chart || (!state.result && !row.hot_list)) return;
  const s = state.chart.settings;
  const timeframe = s.timeframe || rowTimeframe(row);
  const provider = chartProvider(row);
  const requestId = ++state.chart.requestId;
  const query = `symbol=${encodeURIComponent(row.symbol)}&timeframe=${encodeURIComponent(timeframe)}&provider=${encodeURIComponent(provider)}&limit=600`;
  $('chartHost').classList.add('loading');
  try {
    const wantsBenchmark = s.panes.includes('rs') && row.symbol !== 'SPY';
    const [chart, benchmark] = await Promise.all([
      fetchChart(row.symbol, timeframe, provider, query),
      wantsBenchmark ? api(`/api/chart?symbol=SPY&timeframe=${encodeURIComponent(timeframe)}&provider=${encodeURIComponent(provider)}&limit=600`).catch(() => null) : Promise.resolve(null),
    ]);
    if (requestId !== state.chart.requestId) return;
    const setups = s.markers ? markerSetupsFor(row) : [];
    const markerKey = `${row.symbol}|${timeframe}|${provider}|${chart.last_completed_ts}|${setups.join(',')}`;
    if (s.markers && markerKey !== state.chart.markerKey) {
      try {
        const signals = await api(`/api/signals?${query}&setups=${encodeURIComponent(setups.join(','))}`, { timeout: 45000 });
        if (requestId !== state.chart.requestId) return;
        state.chart.markers = signals.markers;
        state.chart.markerKey = markerKey;
      } catch (error) {
        state.chart.markers = [];
        state.chart.markerKey = markerKey;
        if (!state.backendOutdated) banner(`Markers unavailable: ${error.message}`, 'warn');
      }
    }
    const data = {
      symbol: row.symbol,
      timeframe,
      bars: chart.bars,
      lastPrice: chart.last_price,
      markers: s.markers ? state.chart.markers : [],
      levels: chartLevels(row, timeframe),
      decisionTs: timeframe === rowTimeframe(row) ? row.decision_ts : null,
      benchmark: benchmark?.bars || null,
    };
    data.lastCompletedTs = chart.last_completed_ts;
    state.chart.lastData = data;
    $('chartEmpty').classList.add('hidden');
    state.chart.instance.setData(data, { keepViewport });
    state.chart.workstation?.setData(data, { keepViewport: true });
    const updated = new Date(chart.fetched_at);
    const trade = chart.last_trade_at ? ` · last trade ${new Date(chart.last_trade_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : '';
    $('chartUpdated').textContent = `${chart.provider} · ${titleCase(chart.freshness)} · updated ${updated.toLocaleTimeString()}${trade}`;
    // freshness_state is a COMPUTED state (backend/market_calendar.py::freshness_state),
    // not a hardcoded provider label -- this is what makes "1D correctly shows
    // yesterday's close during today's session" visibly distinct from real staleness,
    // instead of the two looking identical the way the old plain-text label did.
    const fs = chart.freshness_state || {};
    const freshnessTone = { CURRENT: 'good', CURRENT_WITH_PARTIAL: 'good', SESSION_CLOSED: 'good',
      PARTLY_STALE: 'warn', STALE: 'bad', PROVIDER_DELAYED: 'bad', NO_DATA: 'bad', ERROR: 'bad' }[fs.state] || 'neutral';
    setStatusPill('chartFreshness', (fs.state || 'UNKNOWN').replace(/_/g, ' '), freshnessTone);
    $('chartFreshness').title = fs.reason ? `${fs.reason}${fs.bars_behind != null ? ` (bars behind: ${fs.bars_behind})` : ''}` : '';
    $('chartMeta').textContent = `${timeframe} · ${chart.bars.length} bars${chart.has_partial_bar ? ' · forming bar shown' : ''}`;
    $('chartFallback').textContent = `${row.symbol} ${timeframe} chart loaded with ${chart.bars.length} bars and ${data.markers.length} markers.`;
    $('chartLive').classList.toggle('streaming', s.live && chart.has_partial_bar);
    if (benchmark === null && wantsBenchmark) banner('RS line: SPY benchmark unavailable for this provider.', 'warn');
  } catch (error) {
    if (requestId !== state.chart.requestId) return;
    $('chartEmpty').textContent = `Chart unavailable for ${row.symbol}: ${error.message}`;
    $('chartEmpty').classList.remove('hidden');
    state.chart.instance.setData(null);
  } finally {
    if (requestId === state.chart.requestId) $('chartHost').classList.remove('loading');
  }
}

function chartTooltip(element, readout, position) {
  if (!readout || !position) { element.classList.add('hidden'); return; }
  const { bar, change, items, pane } = readout;
  const when = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: state.chart.lastData?.timeframe === '1d' ? undefined : 'short', timeZone: 'America/New_York' }).format(new Date(bar.timestamp));
  const range = Number(bar.high) - Number(bar.low);
  const barReturn = Number(bar.open) === 0 ? null : Number(bar.close) / Number(bar.open) - 1;
  const marker = position.marker ? `<div class="tooltip-marker ${escapeHtml(position.marker.side)}"><strong>${escapeHtml(position.marker.name)}</strong> · ${escapeHtml(position.marker.side)}${position.marker.event_status ? ` · ${escapeHtml(position.marker.event_status)}` : ''} · score ${fmt(position.marker.quality, 0)}</div>` : '';
  element.innerHTML = `<strong>${escapeHtml(when)} ET</strong>${bar.is_partial_bar ? ' <span class="badge warn">FORMING</span>' : ''}
    <div>O ${fmtPrice(bar.open)} · H ${fmtPrice(bar.high)} · L ${fmtPrice(bar.low)} · C ${fmtPrice(bar.close)}</div>
    <div>Change ${fmtPercent(change)} · Return ${fmtPercent(barReturn)} · Range ${fmtPrice(range)}</div>
    <div>Volume ${fmtCompact(bar.volume)}</div>
    ${items.length ? `<div class="tooltip-grid">${items.map(item => `<span data-color="${escapeHtml(item.color)}">${escapeHtml(item.label)}</span><b>${fmtPrice(item.value)}</b>`).join('')}</div>` : ''}
    ${pane.length ? `<div class="tooltip-grid">${pane.map(([label, value]) => `<span>${escapeHtml(label)}</span><b>${fmt(value, 2)}</b>`).join('')}</div>` : ''}
    ${marker}`;
  applyDataStyles(element);
  element.classList.remove('hidden');
  const left = position.x + 16 + 240 > position.width ? position.x - 256 : position.x + 16;
  element.style.left = `${Math.max(8, left)}px`;
  element.style.top = `${Math.max(30, position.y - 40)}px`;
}

function exportChart(instance = state.chart.instance) {
  if (!instance?.data) return;
  const link = document.createElement('a');
  link.href = instance.exportPng();
  link.download = `${instance.data.symbol}_${instance.data.timeframe}_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '')}.png`;
  link.click();
}

function bindChartControls() {
  $('chartTimeframes').addEventListener('click', event => {
    const button = event.target.closest('button[data-value]'); if (!button) return;
    const value = state.chart.settings.timeframe === button.dataset.value ? '' : button.dataset.value;
    updateChartSettings({ timeframe: value }, { reload: true });
  });
  $('chartType').addEventListener('change', () => updateChartSettings({ type: $('chartType').value }));
  $('chartRange').addEventListener('change', () => { if ($('chartRange').value) updateChartSettings({ visible: $('chartRange').value === 'all' ? 'all' : Number($('chartRange').value) }); });
  $('chartScale').addEventListener('click', () => updateChartSettings({ scale: state.chart.settings.scale === 'log' ? 'linear' : 'log' }));
  $('chartLive').addEventListener('click', () => { updateChartSettings({ live: !state.chart.settings.live }); scheduleChartRefresh(); });
  $('chartLiveInterval').addEventListener('change', () => { updateChartSettings({ interval: Number($('chartLiveInterval').value) }); scheduleChartRefresh(); });
  $('chartExport').addEventListener('click', () => exportChart());
  $('chartIndicatorsButton').addEventListener('click', () => {
    const panel = $('chartIndicatorsPanel');
    const open = panel.classList.toggle('hidden') === false;
    $('chartIndicatorsButton').setAttribute('aria-expanded', String(open));
    if (open) { renderIndicatorPanel(); panel.querySelector('input')?.focus(); }
  });
  $('chartIndicatorsPanel').addEventListener('change', onIndicatorPanelChange);
  $('chartIndicatorsPanel').addEventListener('click', event => {
    const preset = event.target.closest('[data-chart-preset]');
    if (preset) { updateChartSettings(CHART_PRESETS[preset.dataset.chartPreset], { reload: true }); renderIndicatorPanel(); }
    if (event.target.closest('[data-close-panel]')) { $('chartIndicatorsPanel').classList.add('hidden'); $('chartIndicatorsButton').setAttribute('aria-expanded', 'false'); $('chartIndicatorsButton').focus(); }
  });
  $('chartIndicatorsPanel').addEventListener('keydown', event => { if (event.key === 'Escape') { event.stopPropagation(); $('chartIndicatorsPanel').classList.add('hidden'); $('chartIndicatorsButton').focus(); } });
  document.addEventListener('visibilitychange', () => { if (document.hidden) { state.stream?.close(); state.stream = null; } else { restartStream(); } });
  $('workstation').addEventListener('close', () => { state.chart.workstation?.destroy(); state.chart.workstation = null; });
}

// ---------------------------------------------------------- live quotes
// ---------------------------------------------------------- live stream
// One EventSource carries both the grid's quotes and the selected chart's forming bar.
function liveGridOn() { return $('liveQuotes').getAttribute('aria-pressed') === 'true'; }

function visibleSymbols() {
  return getFilteredRows().slice((state.page - 1) * state.pageSize, state.page * state.pageSize).map(row => row.symbol).slice(0, 200);
}

function restartStream() {
  state.stream?.close();
  state.stream = null;
  $('chartLive').classList.remove('streaming');
  const chartOn = state.chart?.settings.live && state.selectedRow && (state.result || state.selectedRow.hot_list);
  const symbols = liveGridOn() && state.result ? visibleSymbols() : [];
  if (!chartOn && !symbols.length) { $('streamStatus').textContent = ''; return; }
  const params = new URLSearchParams({ interval: String(state.chart.settings.interval || 5) });
  if (symbols.length) params.set('symbols', symbols.join(','));
  if (chartOn) {
    params.set('chart', state.selectedRow.symbol);
    params.set('timeframe', state.chart.settings.timeframe || rowTimeframe(state.selectedRow));
    params.set('provider', chartProvider(state.selectedRow));
  }
  const source = new EventSource(`/api/stream?${params}`);
  state.stream = source;
  source.addEventListener('tick', event => onStreamTick(JSON.parse(event.data)));
  source.addEventListener('end', () => { source.close(); if (state.stream === source) setTimeout(restartStream, 500); });
  source.onerror = () => { $('streamStatus').textContent = 'Stream reconnecting…'; };
}

function onStreamTick(tick) {
  const at = new Date(tick.at).toLocaleTimeString();
  if (tick.alert_events?.length) onAlertEvents(tick.alert_events);
  $('streamStatus').textContent = `Stream · ${at}`;
  if (tick.quotes) {
    tick.quotes.rows.forEach(row => state.quotes.set(row.symbol, row));
    $('quotesStatus').textContent = tick.quotes.rows.length ? `Quotes ${titleCase(tick.quotes.source)} · ${at}` : `Quotes unavailable${tick.quotes.errors?.length ? `: ${tick.quotes.errors[0]}` : ''}`;
    updateLiveCells();
  }
  const update = tick.chart;
  const data = state.chart.lastData;
  if (!update || !data || update.symbol !== data.symbol || update.timeframe !== data.timeframe) return;
  $('chartLive').classList.toggle('streaming', Boolean(update.has_partial_bar));
  if (data.lastCompletedTs && update.last_completed_ts !== data.lastCompletedTs) {
    loadChart({ keepViewport: true });  // a bar completed: reload history and markers
    return;
  }
  const bars = data.bars;
  update.bars.forEach(bar => {
    const index = bars.findIndex(existing => existing.timestamp === bar.timestamp);
    if (index >= 0) bars[index] = bar;
    else if (bar.timestamp > bars[bars.length - 1].timestamp) bars.push(bar);
  });
  data.lastPrice = update.last_price ?? data.lastPrice;
  state.chart.instance.setData(data, { keepViewport: true });
  state.chart.workstation?.setData(data, { keepViewport: true });
  const trade = update.last_trade_at ? ` · last trade ${new Date(update.last_trade_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}` : '';
  $('chartUpdated').textContent = `${update.provider} · ${titleCase(update.freshness)} · streamed ${at}${trade}`;
}

function updateLiveCells() {
  $('rows').querySelectorAll('tr[data-symbol]').forEach(tr => {
    const row = state.result?.rows.find(item => item.symbol === tr.dataset.symbol);
    const cell = tr.querySelector('.live-cell');
    if (!row || !cell) return;
    const previous = cell.dataset.price;
    const template = document.createElement('template');
    template.innerHTML = liveCell(row).trim();
    const fresh = template.content.firstElementChild;
    cell.replaceWith(fresh);
    const price = state.quotes.get(row.symbol)?.price;
    fresh.dataset.price = price ?? '';
    if (previous && price != null && Number(previous) !== price) {
      fresh.classList.add(price > Number(previous) ? 'tick-up' : 'tick-down');
    }
  });
}

async function refreshQuotes() {
  if (!state.result?.rows.length || !liveGridOn()) return;
  restartStream();
}

function scheduleChartRefresh() {
  restartStream();
  if (state.selectedRow && state.chart.settings.live) loadChart({ keepViewport: true });
}

function scheduleLiveGrid() {
  clearInterval(state.rescanTimer);
  storageSet('market-radar-live-quotes', String(liveGridOn()));
  restartStream();
  const minutes = Number($('autoRescan').value);
  storageSet('market-radar-auto-rescan', String(minutes));
  if (minutes > 0) state.rescanTimer = setInterval(() => { if (!document.hidden && !$('run').disabled) runScan({ keepSelection: true }); }, minutes * 60000);
}

// ------------------------------------------------------- market context
const QUADRANT_LABEL = { leading: 'Leading', weakening: 'Weakening', lagging: 'Lagging', improving: 'Improving' };
const REGIME_LABEL = { risk_on: 'Risk-on', risk_off: 'Risk-off', mixed: 'Mixed' };

// Group RS ranking is optional: it exists only once a full-market Yahoo scan has published a
// snapshot with the close-history tier. Its failure never hides the Market tab. While the
// history is still loading in the background, it re-checks every 20 s until it is ready.
async function loadGroups({ render = true } = {}) {
  clearTimeout(state.groupsTimer);
  const unavailable = error => ({ status: 'unavailable', reason: error.message });
  const [sector, industry, breadth] = await Promise.all([
    ...['sector', 'industry'].map(dimension => api(`/api/groups?dimension=${dimension}`, { timeout: 15000 }).catch(unavailable)),
    api('/api/breadth', { timeout: 15000 }).catch(unavailable)]);
  state.groups = { sector, industry };
  state.breadth = breadth;
  renderBreadthKpi();
  if (state.activeTab === 'breadth') renderBreadthTab();
  if ((industry.reason === 'close_history_not_ready' || breadth.reason === 'close_history_not_ready') && industry.close_history?.state !== 'failed') {
    state.groupsTimer = setTimeout(() => { if (!document.hidden) loadGroups(); }, 20000);
  }
  if (render && state.market) renderMarket();
}

async function loadMarket(refresh = false) {
  try {
    state.market = await api(`/api/market${refresh ? '?refresh=1' : ''}`, { timeout: 30000 });
    await loadGroups({ render: false });
    renderMarket();
    renderRegimePill();
    if (state.selectedRow) renderContext(state.selectedRow);
  } catch (error) {
    $('marketContent').innerHTML = `<div class="empty-inline">Market context unavailable: ${escapeHtml(error.message)}</div>`;
  }
}

function renderRegimePill() {
  const regime = state.market?.regime;
  if (!regime || state.market.demo) { $('regimePill').classList.add('hidden'); return; }
  $('regimePill').classList.remove('hidden');
  setStatusPill('regimePill', `Market ${REGIME_LABEL[regime.label] || regime.label}`, regime.label === 'risk_on' ? 'good' : regime.label === 'risk_off' ? 'bad' : 'warn');
  $('regimePill').title = `${regime.reasons.join(' · ')}. Heuristic label, not a forecast.`;
}

function pct(value, digits = 1) {
  return `<span class="${deltaClass(value)}">${fmtPercent(value, digits)}</span>`;
}

function trendMarks(item) {
  const mark = (flag, label) => (flag == null ? '' : `<span class="dq-badge ${flag ? 'good' : 'warn'}" title="Close ${flag ? 'above' : 'below'} ${label}">${flag ? '▲' : '▼'}${label}</span>`);
  return `${mark(item.above_sma50, '50')} ${mark(item.above_sma200, '200')}`;
}

function rrgSvg(sectors) {
  const points = sectors.flatMap(s => s.rrg);
  if (!points.length) return '<div class="empty-inline">Not enough weekly history for the rotation map.</div>';
  const span = Math.max(1.5, ...points.map(p => Math.max(Math.abs(p.rs_ratio - 100), Math.abs(p.rs_momentum - 100)))) * 1.15;
  const size = 320; const half = size / 2;
  const x = v => half + (v - 100) / span * (half - 14);
  const y = v => half - (v - 100) / span * (half - 14);
  const quadrants = `
    <rect class="rrg-q leading" x="${half}" y="0" width="${half}" height="${half}"></rect>
    <rect class="rrg-q weakening" x="${half}" y="${half}" width="${half}" height="${half}"></rect>
    <rect class="rrg-q lagging" x="0" y="${half}" width="${half}" height="${half}"></rect>
    <rect class="rrg-q improving" x="0" y="0" width="${half}" height="${half}"></rect>
    <line class="rrg-axis" x1="${half}" y1="0" x2="${half}" y2="${size}"></line>
    <line class="rrg-axis" x1="0" y1="${half}" x2="${size}" y2="${half}"></line>
    <text class="rrg-label" x="${size - 6}" y="14" text-anchor="end">Leading</text>
    <text class="rrg-label" x="${size - 6}" y="${size - 6}" text-anchor="end">Weakening</text>
    <text class="rrg-label" x="6" y="${size - 6}">Lagging</text>
    <text class="rrg-label" x="6" y="14">Improving</text>`;
  const trails = sectors.filter(s => s.rrg.length).map(s => {
    const last = s.rrg[s.rrg.length - 1];
    const path = s.rrg.map((p, i) => `${i ? 'L' : 'M'}${x(p.rs_ratio).toFixed(1)},${y(p.rs_momentum).toFixed(1)}`).join(' ');
    return `<g class="rrg-sector ${s.quadrant}" data-etf="${escapeHtml(s.symbol)}" tabindex="0" role="button" aria-label="${escapeHtml(s.name)} ${escapeHtml(QUADRANT_LABEL[s.quadrant] || '')}, filter results">
      <path d="${path}"></path>
      <circle cx="${x(last.rs_ratio).toFixed(1)}" cy="${y(last.rs_momentum).toFixed(1)}" r="4.5"></circle>
      <text x="${(x(last.rs_ratio) + 6).toFixed(1)}" y="${(y(last.rs_momentum) + 3).toFixed(1)}">${escapeHtml(s.symbol)}</text>
      <title>${escapeHtml(s.name)} · RS-ratio ${last.rs_ratio.toFixed(2)} · RS-momentum ${last.rs_momentum.toFixed(2)} · week of ${escapeHtml(last.week)}</title>
    </g>`;
  }).join('');
  return `<svg class="rrg" viewBox="0 0 ${size} ${size}" role="img" aria-label="Sector rotation map versus SPY">${quadrants}${trails}</svg>`;
}

const GROUP_UNAVAILABLE = {
  no_snapshot_published_yet: 'Run a full-market scan (universe "US all", two-stage) to build it.',
  universe_too_narrow: 'The latest snapshot came from a narrow universe; a sector/industry ranking needs the whole market. Run a scan on "US all" (two-stage).',
  close_history_not_ready: 'Whole-market daily history is still loading in the background (about 1-2 minutes after the first full-market scan of the session). Refresh shortly.',
};

function rankDelta(value, sessions) {
  if (value == null) return '<span class="muted-value" title="Not ranked then">-</span>';
  const arrow = value > 0 ? '▲' : value < 0 ? '▼' : '·';
  return `<span class="${deltaClass(value)}" title="Rank change over ${sessions} sessions (▲ = moved up the table)">${arrow}${value ? Math.abs(value) : ''}</span>`;
}

function groupRsTable(title, payload, rows, dimension) {
  const scope = payload?.universe_symbols ? ` · ${Number(payload.rated_symbols).toLocaleString()} rated of ${Number(payload.universe_symbols).toLocaleString()} stocks` : '';
  const header = `<h4>${title} <small title="${escapeHtml(payload?.method || '')}">median whole-market RS · session ${escapeHtml(payload?.session || '-')}${scope}</small></h4>`;
  if (!payload || payload.status !== 'ok') {
    return `<section class="market-block">${header}<div class="empty-inline">Group RS ranking unavailable. ${escapeHtml(GROUP_UNAVAILABLE[payload?.reason] || payload?.reason || '')}</div></section>`;
  }
  const body = rows.map(g => `<tr>
      <td><strong>${g.rank}</strong><small class="muted-value">/${g.group_count}</small></td>
      <td>${rankDelta(g.rank_change_5, 5)}</td><td>${rankDelta(g.rank_change_20, 20)}</td>
      <td class="group-name" title="${escapeHtml(g.name)}${dimension === 'industry' && g.sector ? ` · ${escapeHtml(g.sector)}` : ''}">${escapeHtml(g.name)}</td>
      <td><strong class="${g.median_rating >= 80 ? 'number-positive' : g.median_rating < 30 ? 'number-negative' : ''}">${fmt(g.median_rating, 0)}</strong></td>
      <td title="Share of rated members with RS >= 80">${fmt(g.strong_share * 100, 0)}%</td>
      <td title="Median 20-session return in excess of SPY">${g.median_rs_20 == null ? '-' : pct(g.median_rs_20)}</td>
      <td title="Members up today, among ${g.change_known} with a known change">${g.advancers_share == null ? '-' : `${fmt(g.advancers_share * 100, 0)}%`}</td>
      <td title="${g.rated} rated of ${g.members} members">${g.rated}</td>
      <td>${g.leaders.map(l => `<button class="link-button" data-symbol-filter="${escapeHtml(l.symbol)}" title="${escapeHtml(l.name || l.symbol)} · RS ${fmt(l.rating, 0)}">${escapeHtml(l.symbol)}</button>`).join(' ')}</td>
    </tr>`).join('');
  return `<section class="market-block">${header}<table class="market-table group-rs"><thead><tr><th>Rank</th><th>Δ5</th><th>Δ20</th><th>${dimension === 'sector' ? 'Sector' : 'Industry'}</th><th>RS</th><th>≥80</th><th>vs SPY 20D</th><th>Up today</th><th>#</th><th>Leaders</th></tr></thead><tbody>${body}</tbody></table></section>`;
}

// Breadth KPI: whole-market closing breadth (/api/breadth) when it exists. Otherwise the scan's
// own numbers, labelled as the SAMPLE they are -- the scan's candidates were selected for
// strength, so their breadth is not the market's.
function renderBreadthKpi(result = state.result) {
  const whole = state.breadth?.status === 'ok' ? state.breadth : null;
  const detail = $('kpiBreadthDetail');
  if (whole) {
    const l = whole.latest;
    $('kpiBreadth').textContent = l.pct_above_sma50 == null ? '-' : `${(l.pct_above_sma50 * 100).toFixed(0)}% >50d`;
    detail.textContent = `Market · ${(l.pct_above_sma200 * 100).toFixed(0)}% >200d · ${l.new_52w_highs}H/${l.new_52w_lows}L · n=${fmtCompact(l.eligible_sma50)}`;
    detail.title = `Whole market, session ${whole.session}: ${whole.method}`;
    const values = (whole.series || []).slice(-60).map(r => r.pct_above_sma50).filter(v => v != null);
    const spark = $('kpiBreadthSpark');
    if (values.length > 1) {
      const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1;
      const pts = values.map((v, i) => `${(i / (values.length - 1) * 100).toFixed(1)},${(16 - (v - lo) / span * 14).toFixed(1)}`).join(' ');
      spark.innerHTML = `<polyline points="${pts}"></polyline>`;
      spark.classList.remove('hidden');
    }
    return;
  }
  $('kpiBreadthSpark').classList.add('hidden');
  if (!result) return;
  const summary = result.market_summary || {};
  const breadth = result.breadth;
  if (breadth && breadth.pct_above_sma50 != null) {
    $('kpiBreadth').textContent = `${(breadth.pct_above_sma50 * 100).toFixed(0)}% >50d`;
    detail.textContent = `Scan sample · ${breadth.new_52w_highs}H/${breadth.new_52w_lows}L · n=${breadth.sample_size}`;
    detail.title = `Sample, not the market: ${breadth.scope}. Whole-market breadth needs a full-market live scan.`;
  } else {
    const breadthDenominator = (summary.advancers || 0) + (summary.decliners || 0);
    $('kpiBreadth').textContent = breadthDenominator ? `${summary.advancers}/${summary.decliners}` : '-';
    detail.textContent = summary.median_change == null ? 'Snapshot unavailable' : `Today · median ${fmtPercent(summary.median_change)} · ${fmtCompact(summary.quote_count)} quotes`;
    detail.title = 'One delayed snapshot of today\'s advancers/decliners, no history.';
  }
}

const BREADTH_UNAVAILABLE = {
  no_snapshot_published_yet: 'Whole-market breadth appears after the first full-market live scan.',
  close_history_not_ready: 'Loading 2 years of daily closes for the whole market (about 2 minutes on first start)…',
  universe_too_narrow: 'The last published snapshot covers too few stocks to call it market breadth.',
};

// One-axis line chart, 0..1 shares or any signed series; native <title> per session for hover.
function breadthLineChart(rows, series, { percent = true, height = 150, label }) {
  const w = 600, h = height, padL = 40, padR = 70, padT = 8, padB = 18;
  const values = rows.flatMap(r => series.map(s => r[s.key])).filter(v => v != null);
  if (!values.length) return '';
  let lo = percent ? 0 : Math.min(0, ...values), hi = percent ? 1 : Math.max(0, ...values);
  if (hi === lo) hi = lo + 1;
  const x = i => padL + (rows.length === 1 ? 0 : i / (rows.length - 1)) * (w - padL - padR);
  const y = v => padT + (1 - (v - lo) / (hi - lo)) * (h - padT - padB);
  const fmtV = v => v == null ? '–' : percent ? `${(v * 100).toFixed(0)}%` : (v < 0 ? '−' : '') + fmtCompact(Math.abs(v));
  const ticks = percent ? [0, 0.5, 1] : [lo, 0, hi].filter((v, i, a) => a.indexOf(v) === i);
  const grid = ticks.map(t => `<line class="bc-grid${t === 0 && !percent ? ' zero' : ''}" x1="${padL}" x2="${w - padR}" y1="${y(t)}" y2="${y(t)}"></line><text class="bc-axis" x="${padL - 4}" y="${y(t) + 3}" text-anchor="end">${fmtV(t)}</text>`).join('');
  // End labels name each line directly; nudge them apart when the lines finish close together.
  const ends = series.map(s => ({ s, v: rows[rows.length - 1][s.key] })).filter(e => e.v != null).map(e => ({ ...e, y: y(e.v) + 3 })).sort((a, b) => a.y - b.y);
  ends.forEach((e, i) => { if (i && e.y - ends[i - 1].y < 11) e.y = ends[i - 1].y + 11; });
  const lines = series.map(s => {
    const pts = rows.map((r, i) => r[s.key] == null ? null : `${x(i).toFixed(1)},${y(r[s.key]).toFixed(1)}`).filter(Boolean).join(' ');
    return `<polyline class="bc-line ${s.cls}" points="${pts}"></polyline>`;
  }).join('') + ends.map(e => `<text class="bc-end" x="${w - padR + 5}" y="${e.y.toFixed(1)}">${escapeHtml(e.s.short)} ${fmtV(e.v)}</text>`).join('');
  const step = (w - padL - padR) / Math.max(1, rows.length - 1);
  const hits = rows.map((r, i) => `<rect class="bc-hit" x="${(x(i) - step / 2).toFixed(1)}" y="${padT}" width="${step.toFixed(1)}" height="${h - padT - padB}"><title>${r.date}\n${series.map(s => `${s.name}: ${fmtV(r[s.key])}`).join('\n')}</title></rect>`).join('');
  const dates = `<text class="bc-axis" x="${padL}" y="${h - 4}">${rows[0].date}</text><text class="bc-axis" x="${w - padR}" y="${h - 4}" text-anchor="end">${rows[rows.length - 1].date}</text>`;
  const legend = series.length > 1 ? `<div class="bc-legend">${series.map(s => `<span><i class="${s.cls}"></i>${escapeHtml(s.name)}</span>`).join('')}</div>` : '';
  return `${legend}<svg class="breadth-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="${escapeHtml(label)}">${grid}${lines}${hits}${dates}</svg>`;
}

function renderBreadthPanel() {
  const b = state.breadth;
  if (!b) return '';
  if (b.status !== 'ok') {
    return `<section class="market-block"><h4>Market breadth · whole market</h4><div class="empty-inline">${escapeHtml(BREADTH_UNAVAILABLE[b.reason] || `Unavailable: ${b.reason}`)}</div></section>`;
  }
  const l = b.latest, u = b.universe;
  const share = v => v == null ? '–' : `${(v * 100).toFixed(0)}%`;
  const signed = v => v == null ? '–' : `${v > 0 ? '+' : ''}${fmt(v, 0)}`;
  const ratio = v => v == null ? '–' : fmt(v, 2);
  const tile = (name, value, sub, tip) => `<div class="metric-card" title="${escapeHtml(tip)}"><span>${name}</span><strong>${value}</strong><small>${sub}</small></div>`;
  const excluded = Object.entries(u).filter(([k]) => k.startsWith('excluded_')).map(([k, v]) => `${fmt(v, 0)} ${k.slice(9).replace(/_/g, ' ')}`);
  const tiles = [
    tile('Advancers', `${fmt(l.advancers, 0)} / ${fmt(l.decliners, 0)}`, `${share(l.advancers_share)} of ${fmtCompact(l.change_known)} known`, 'Advancers / decliners vs the previous close. Unknown is not counted as a decline.'),
    tile('> 50-day SMA', share(l.pct_above_sma50), `${signed(l.pct_above_sma50_change_5 == null ? null : l.pct_above_sma50_change_5 * 100)} pts in 5 sessions · n=${fmtCompact(l.eligible_sma50)}`, 'Share of closes above their own 50-session simple moving average.'),
    tile('> 200-day SMA', share(l.pct_above_sma200), `n=${fmtCompact(l.eligible_sma200)}`, 'Share of closes above their own 200-session SMA (stocks with 200+ sessions).'),
    tile('52-wk highs / lows', `${fmt(l.new_52w_highs, 0)} / ${fmt(l.new_52w_lows, 0)}`, `net ${signed(l.net_new_highs)} · closing basis`, 'Close above the highest / below the lowest of the prior 252 closes. Closing basis, not intraday exchange counts.'),
    tile('±4% day', `${fmt(l.up_4pct, 0)} / ${fmt(l.down_4pct, 0)}`, `5d ratio ${ratio(l.up_down_4pct_ratio_5d)} · 10d ${ratio(l.up_down_4pct_ratio_10d)}`, 'Stocks up / down at least 4% on the session; ratio = sum of ups / sum of downs over 5 and 10 sessions (Stockbee-style).'),
    tile('A/D line, 20 sessions', signed(l.ad_line_change_20), `cumulative advancers − decliners`, 'Change of the cumulative advance/decline line over the last 20 sessions.'),
  ].join('');
  const smaChart = breadthLineChart((b.series || []).slice(-60), [
    { key: 'pct_above_sma50', name: '% above 50-day SMA', short: '50d', cls: 's-a' },
    { key: 'pct_above_sma200', name: '% above 200-day SMA', short: '200d', cls: 's-b' }], { height: 120, label: 'Share of stocks above their 50- and 200-day averages, last 60 sessions' });
  return `<section class="market-block breadth-panel"><h4>Market breadth · whole market <small>session ${escapeHtml(b.session)} · ${fmtCompact(u.measured)} stocks</small><span class="toolbar-spacer"></span><button class="link-button" data-open-breadth>Full breadth dashboard ›</button></h4>
    <div class="evidence-grid breadth-tiles">${tiles}</div>${smaChart}</section>`;
}

// Bars around a zero line (net new highs, +4% vs -4% days). Positive / negative bars use the
// app's up/down colours and every bar has a hover title; ``pairs`` draws two mirrored series.
function breadthBarChart(rows, { up, down, net, label, height = 120 }) {
  const w = 600, h = height, padL = 40, padR = 70, padT = 8, padB = 18;
  const valueOf = r => net ? (r[up] == null ? null : r[up] - r[down]) : null;
  const ups = rows.map(r => net ? valueOf(r) : r[up]);
  const downs = rows.map(r => net ? null : (r[down] == null ? null : -r[down]));
  const known = [...ups, ...downs].filter(v => v != null);
  if (!known.length) return '';
  const hi = Math.max(1, ...known), lo = Math.min(0, ...known);
  const y = v => padT + (hi - v) / (hi - lo) * (h - padT - padB);
  const step = (w - padL - padR) / rows.length;
  const bw = Math.max(1, step - 2);
  const bar = (v, i, cls, tip) => v == null || v === 0 ? '' : `<rect class="bc-bar ${cls}" x="${(padL + i * step + 1).toFixed(1)}" y="${Math.min(y(v), y(0)).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, Math.abs(y(v) - y(0))).toFixed(1)}" rx="1"><title>${tip}</title></rect>`;
  const marks = rows.map((r, i) => net
    ? bar(ups[i], i, ups[i] >= 0 ? 'pos' : 'neg', `${r.date}: ${r[up]} highs − ${r[down]} lows = ${ups[i]}`)
    : bar(ups[i], i, 'pos', `${r.date}: ${r[up]} up ≥4%`) + bar(downs[i], i, 'neg', `${r.date}: ${r[down]} down ≥4%`)).join('');
  const last = rows[rows.length - 1];
  const endLabel = net ? `net ${ups[ups.length - 1] ?? '–'}` : `${last[up]} / ${last[down]}`;
  return `<svg class="breadth-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="${escapeHtml(label)}">
    <line class="bc-grid zero" x1="${padL}" x2="${w - padR}" y1="${y(0)}" y2="${y(0)}"></line>
    <text class="bc-axis" x="${padL - 4}" y="${y(hi) + 3}" text-anchor="end">${fmtCompact(hi)}</text><text class="bc-axis" x="${padL - 4}" y="${y(0) + 3}" text-anchor="end">0</text>${lo < 0 ? `<text class="bc-axis" x="${padL - 4}" y="${y(lo) + 3}" text-anchor="end">−${fmtCompact(-lo)}</text>` : ''}
    ${marks}<text class="bc-end" x="${w - padR + 5}" y="${padT + 10}">${escapeHtml(endLabel)}</text>
    <text class="bc-axis" x="${padL}" y="${h - 4}">${rows[0].date}</text><text class="bc-axis" x="${w - padR}" y="${h - 4}" text-anchor="end">${last.date}</text></svg>`;
}

function renderBreadthTab() {
  const b = state.breadth;
  const host = $('breadthContent');
  if (!b) { host.innerHTML = '<div class="empty-inline">Loading breadth…</div>'; return; }
  if (b.status !== 'ok') {
    host.innerHTML = `<div class="empty-inline">${escapeHtml(BREADTH_UNAVAILABLE[b.reason] || `Unavailable: ${b.reason}`)}</div>`;
    return;
  }
  const l = b.latest, u = b.universe, rows = b.series || [];
  const share = v => v == null ? '–' : `${(v * 100).toFixed(0)}%`;
  const signed = (v, d = 0) => v == null ? '–' : `${v > 0 ? '+' : ''}${fmt(v, d)}`;
  const tile = (name, value, sub, tip) => `<div class="metric-card" title="${escapeHtml(tip)}"><span>${name}</span><strong>${value}</strong><small>${sub}</small></div>`;
  const zweigTip = 'Zweig breadth thrust: the 10-session EMA of advancers / (advancers + decliners) rises from below 0.40 to above 0.615 within 10 sessions. Rare; historically discussed as a sign of broad buying.';
  const tiles = [
    tile('Advancers / decliners', `${fmt(l.advancers, 0)} / ${fmt(l.decliners, 0)}`, `${share(l.advancers_share)} of ${fmtCompact(l.change_known)} known`, 'Versus the previous close. Unknown is not counted as a decline.'),
    tile('> 20-day SMA', share(l.pct_above_sma20), `short-term · n=${fmtCompact(l.eligible_sma20)}`, 'Share of closes above their own 20-session SMA.'),
    tile('> 50-day SMA', share(l.pct_above_sma50), `${signed(l.pct_above_sma50_change_5 == null ? null : l.pct_above_sma50_change_5 * 100)} pts in 5 sessions`, 'Share of closes above their own 50-session SMA.'),
    tile('> 200-day SMA', share(l.pct_above_sma200), `long-term · n=${fmtCompact(l.eligible_sma200)}`, 'Share of closes above their own 200-session SMA.'),
    tile('52-wk highs / lows', l.new_52w_highs == null ? '–' : `${fmt(l.new_52w_highs, 0)} / ${fmt(l.new_52w_lows, 0)}`, `net ${signed(l.net_new_highs)} · closing basis`, 'Close above the highest / below the lowest of the prior 252 closes.'),
    tile('High-low index', l.high_low_index == null ? '–' : `${fmt(l.high_low_index, 0)}%`, '10-session avg of highs / (highs + lows)', 'Above 50: more new highs than lows on average over 10 sessions.'),
    tile('McClellan oscillator', signed(l.mcclellan, 1), l.mcclellan == null ? 'needs 39 sessions' : l.mcclellan >= 0 ? 'above zero: net advances improving' : 'below zero: net advances weakening', 'EMA19 − EMA39 of ratio-adjusted net advances, 1000 × (A − D) / (A + D).'),
    tile('Zweig breadth EMA', l.zweig_ema == null ? '–' : fmt(l.zweig_ema, 3), l.zweig_thrust_last ? `thrust on ${escapeHtml(l.zweig_thrust_last)}` : `no thrust in ${rows.length} sessions`, zweigTip),
    tile('±4% days', `${fmt(l.up_4pct, 0)} / ${fmt(l.down_4pct, 0)}`, `ratio 5d ${l.up_down_4pct_ratio_5d == null ? '–' : fmt(l.up_down_4pct_ratio_5d, 2)} · 10d ${l.up_down_4pct_ratio_10d == null ? '–' : fmt(l.up_down_4pct_ratio_10d, 2)}`, 'Stocks up / down at least 4% on the session; ratio = sum of ups / sum of downs (Stockbee-style momentum breadth).'),
    tile('A/D line, 20 sessions', signed(l.ad_line_change_20), 'change of cumulative advancers − decliners', 'A falling A/D line while indexes hold up means fewer stocks carry the move.'),
  ].join('');
  const groups = b.groups || [];
  const pctBar = v => v == null ? '–' : `<span class="pct-bar"><i data-width="${(v * 100).toFixed(1)}"></i></span>${(v * 100).toFixed(0)}%`;
  const groupTable = groups.length ? `<section class="market-block"><h4>Breadth by sector <small>latest session · strongest participation first</small></h4>
    <table class="market-table breadth-sectors"><thead><tr><th>Sector</th><th>Stocks</th><th>&gt; 50d</th><th>Δ 5d</th><th>&gt; 200d</th><th>Up today</th><th>52w H / L</th></tr></thead><tbody>
    ${groups.map(g => `<tr><td>${escapeHtml(g.name)}</td><td>${fmt(g.members, 0)}</td><td>${pctBar(g.pct_above_sma50)}</td><td class="${deltaClass(g.pct_above_sma50_change_5)}">${g.pct_above_sma50_change_5 == null ? '–' : signed(g.pct_above_sma50_change_5 * 100)}</td><td>${pctBar(g.pct_above_sma200)}</td><td>${share(g.advancers_share)}</td><td>${fmt(g.new_52w_highs, 0)} / ${fmt(g.new_52w_lows, 0)}</td></tr>`).join('')}
    </tbody></table></section>` : '';
  const excluded = Object.entries(u).filter(([k]) => k.startsWith('excluded_')).map(([k, v]) => `${fmt(v, 0)} ${k.slice(9).replace(/_/g, ' ')}`);
  const block = (title, body) => body ? `<section class="market-block"><h4>${title}</h4>${body}</section>` : '';
  host.innerHTML = `<div class="breadth-head"><h3>Whole-market breadth <small>session ${escapeHtml(b.session)} · ${fmtCompact(u.measured)} US common stocks · ${rows.length} sessions</small></h3></div>
    <div class="evidence-grid breadth-tiles">${tiles}</div>
    <div class="market-grid">
      ${block('% of stocks above their 20 / 50 / 200-day SMA', breadthLineChart(rows, [
        { key: 'pct_above_sma20', name: '% above 20-day', short: '20d', cls: 's-c' },
        { key: 'pct_above_sma50', name: '% above 50-day', short: '50d', cls: 's-a' },
        { key: 'pct_above_sma200', name: '% above 200-day', short: '200d', cls: 's-b' }], { label: 'Share of stocks above their 20, 50 and 200-day averages' }))}
      ${block('McClellan oscillator', breadthLineChart(rows.filter(r => r.mcclellan != null), [{ key: 'mcclellan', name: 'McClellan', short: 'McC', cls: 's-a' }], { percent: false, height: 150, label: 'McClellan oscillator' }))}
      ${block('Net new 52-week highs (closing basis)', breadthBarChart(rows.filter(r => r.new_52w_highs != null), { up: 'new_52w_highs', down: 'new_52w_lows', net: true, label: 'Net new 52-week highs per session' }))}
      ${block('Stocks up ≥ 4% vs down ≥ 4%', breadthBarChart(rows, { up: 'up_4pct', down: 'down_4pct', net: false, label: 'Daily count of stocks up and down at least 4 percent' }))}
      ${block('Advance/decline line (cumulative)', breadthLineChart(rows, [{ key: 'ad_line', name: 'A/D line', short: 'A/D', cls: 's-a' }], { percent: false, height: 150, label: 'Cumulative advance/decline line' }))}
      ${block('High-low index (10-session)', breadthLineChart(rows.filter(r => r.high_low_index != null).map(r => ({ ...r, hli: r.high_low_index / 100 })), [{ key: 'hli', name: 'High-low index', short: 'HLI', cls: 's-b' }], { height: 150, label: 'High-low index' }))}
    </div>
    ${groupTable}
    <p class="near-miss-note">${escapeHtml(b.method.replace(/\.$/, ''))}. Indicators: McClellan oscillator (EMA19 − EMA39 of 1000·(A−D)/(A+D)), Zweig breadth thrust (10-session EMA of A/(A+D) from &lt; 0.40 to &gt; 0.615 within 10 sessions), high-low index (10-session mean of H/(H+L)). Universe: ${fmtCompact(u.requested)} requested, ${fmtCompact(u.measured)} measured${u.stale_excluded ? `, ${fmt(u.stale_excluded, 0)} without the latest close` : ''}${u.no_history ? `, ${fmt(u.no_history, 0)} without history` : ''}${excluded.length ? `, excluded: ${escapeHtml(excluded.join(', '))}` : ''}. Survivorship: ${escapeHtml(u.survivorship)}. Descriptive context, not a forecast or a signal.</p>`;
  applyDataStyles(host);
}

function renderGroupRs() {
  const g = state.groups || {};
  const industries = g.industry?.status === 'ok' ? g.industry.groups : [];
  const risers = [...industries].filter(x => x.rank_change_5 != null).sort((a, b) => b.rank_change_5 - a.rank_change_5 || a.rank).slice(0, 10);
  return `<div class="market-grid">${groupRsTable('Sector RS ranking', g.sector, g.sector?.groups || [], 'sector')}${groupRsTable('Strongest industries (RS)', g.industry, industries.slice(0, 15), 'industry')}</div>
    ${industries.length ? `<div class="market-grid">${groupRsTable('Industries rising fastest (5 sessions)', g.industry, risers, 'industry')}${groupRsTable('Weakest industries (RS)', g.industry, industries.slice(-10).reverse(), 'industry')}</div>` : ''}
    ${g.industry?.status === 'ok' ? `<p class="near-miss-note">${escapeHtml(g.industry.method)}. ${escapeHtml(g.industry.leader_rule || '')}. Classification: ${escapeHtml(g.industry.classification)}. Descriptive, not a forecast.</p>` : ''}`;
}

function renderMarket() {
  const m = state.market;
  if (!m) return;
  if (m.demo) {
    $('marketContent').innerHTML = '<div class="empty-inline">Market context needs live data: the demo fixture has no index or sector ETFs. Start Market Radar without -Demo.</div>';
    return;
  }
  const regime = m.regime;
  const breadth = m.market_breadth;
  const breadthBar = breadth ? `<div class="breadth-bar" role="img" aria-label="${breadth.advancers} advancers, ${breadth.decliners} decliners"><i class="adv" data-width="${(breadth.advancers / Math.max(1, breadth.count) * 100).toFixed(1)}"></i><i class="dec" data-width="${(breadth.decliners / Math.max(1, breadth.count) * 100).toFixed(1)}"></i></div>` : '';
  const sectorToday = new Map((m.sector_breadth || []).map(s => [s.etf, s]));
  const indexes = [...m.indexes, ...(m.volatility ? [{ ...m.volatility, name: 'Volatility' }] : [])];
  const industriesTable = (title, rows) => `<section class="market-block"><h4>${title}</h4><table class="market-table compact"><thead><tr><th>Industry</th><th>Today</th><th>Up</th><th>#</th><th>Largest</th></tr></thead><tbody>${rows.map(r => `<tr><td title="${escapeHtml(r.sector)}">${escapeHtml(r.industry)}</td><td>${pct(r.cap_weighted_change)}</td><td>${fmt(r.advancers_pct * 100, 0)}%</td><td>${r.count}</td><td>${r.top_by_cap.map(sym => `<button class="link-button" data-symbol-filter="${escapeHtml(sym)}">${escapeHtml(sym)}</button>`).join(' ')}</td></tr>`).join('')}</tbody></table></section>`;
  $('marketContent').innerHTML = `
    <section class="regime-card ${escapeHtml(regime.label)}">
      <div><span class="eyebrow">Market regime · heuristic</span><h3>${escapeHtml(REGIME_LABEL[regime.label] || regime.label)} <small>score ${regime.score > 0 ? '+' : ''}${regime.score}</small></h3>
      <ul>${regime.reasons.map(reason => `<li>${escapeHtml(reason)}</li>`).join('')}</ul></div>
      ${breadth ? `<div class="breadth-summary"><strong>${breadth.advancers.toLocaleString()} ▲ / ${breadth.decliners.toLocaleString()} ▼</strong>${breadthBar}<small>${breadth.count.toLocaleString()} US stocks · median ${fmtPercent(breadth.median_change)} · ${breadth.up_5pct} up ≥5% · ${breadth.down_5pct} down ≥5% · Nasdaq delayed</small></div>` : ''}
    </section>
    ${renderBreadthPanel()}
    <section class="index-strip">${indexes.map(i => `<article><span>${escapeHtml(i.symbol)}</span><strong>${fmtPrice(i.last)}</strong><small>1D ${pct(i.return_1, 2)} · 20D ${pct(i.return_20)}</small><small>${trendMarks(i)}</small></article>`).join('')}</section>
    <div class="market-grid">
      <section class="market-block"><h4>Sector rotation vs SPY <small title="${escapeHtml(m.rrg_method)}">weekly · 8-week trails</small></h4>${rrgSvg(m.sectors)}<p class="near-miss-note">Click a sector to filter the results. ${escapeHtml(m.rrg_method)}. Independent construction, not the JdK RRG formula.</p></section>
      <section class="market-block"><h4>Sectors</h4><table class="market-table"><thead><tr><th>ETF</th><th>Sector</th><th>Today</th><th>5D</th><th>20D</th><th>vs SPY 20D</th><th>63D</th><th>Trend</th><th>Rotation</th><th>Stocks up</th></tr></thead><tbody>
        ${m.sectors.map(s => `<tr data-etf="${escapeHtml(s.symbol)}" class="clickable"><td><strong>${escapeHtml(s.symbol)}</strong></td><td>${escapeHtml(s.name)}</td><td>${pct(s.return_1, 2)}</td><td>${pct(s.return_5)}</td><td>${pct(s.return_20)}</td><td>${pct(s.excess_20)}</td><td>${pct(s.return_63)}</td><td>${trendMarks(s)}</td><td><span class="quadrant ${escapeHtml(s.quadrant || '')}">${escapeHtml(QUADRANT_LABEL[s.quadrant] || '-')}</span></td><td>${sectorToday.get(s.symbol) ? `${fmt(sectorToday.get(s.symbol).advancers_pct * 100, 0)}%` : '-'}</td></tr>`).join('')}
      </tbody></table></section>
    </div>
    ${renderGroupRs()}
    ${m.industries ? `<div class="market-grid">${industriesTable('Leading industries today', m.industries.leaders)}${industriesTable('Lagging industries today', m.industries.laggards)}</div>` : ''}
    <p class="near-miss-note">Updated ${new Date(m.as_of).toLocaleTimeString()} · built in ${fmt(m.build_ms, 0)} ms${m.missing.length ? ` · missing ${escapeHtml(m.missing.join(', '))}` : ''}${m.snapshot_error ? ` · breadth unavailable: ${escapeHtml(m.snapshot_error)}` : ''}</p>`;
  applyDataStyles($('marketContent'));
}

function filterBySector(etf) {
  const name = Object.entries(state.market?.sector_etf_map || {}).find(([, value]) => value === etf)?.[0];
  if (!name) return;
  state.rowFilter = name;
  $('rowSearch').value = name;
  state.page = 1;
  renderRows();
  banner(`Results filtered to ${name} (${etf}). Clear the table filter to see all rows.`);
}

function onMarketClick(event) {
  const sector = event.target.closest('[data-etf]');
  if (sector) { filterBySector(sector.dataset.etf); return; }
  const symbol = event.target.closest('[data-symbol-filter]');
  if (symbol) { state.rowFilter = symbol.dataset.symbolFilter; $('rowSearch').value = state.rowFilter; state.page = 1; renderRows(); }
}

function renderContext(row) {
  const target = $('contextContent');
  if (!target) return;
  const sector = state.market?.sectors?.find(s => s.symbol === row.sector_etf);
  const spy = state.market?.indexes?.find(i => i.symbol === 'SPY');
  const vsSector = row.return_20 != null && sector?.return_20 != null ? row.return_20 - sector.return_20 : null;
  const vsMarket = row.return_20 != null && spy?.return_20 != null ? row.return_20 - spy.return_20 : null;
  const regime = state.market?.regime;
  target.innerHTML = `<div class="context-grid">
    <div class="metric-card"><span>Sector · industry</span><strong>${escapeHtml(row.sector || '-')}</strong><small>${escapeHtml(row.industry || '')}</small></div>
    <div class="metric-card"><span>Stock 5D / 20D</span><strong>${pct(row.return_5)} / ${pct(row.return_20)}</strong></div>
    <div class="metric-card"><span>vs sector ${escapeHtml(row.sector_etf || '')} (20D)</span><strong>${pct(vsSector)}</strong><small>${sector ? `${escapeHtml(QUADRANT_LABEL[sector.quadrant] || '-')} sector` : 'sector data unavailable'}</small></div>
    <div class="metric-card"><span>vs SPY (20D)</span><strong>${pct(vsMarket)}</strong><small>RS rating ${row.rs_rating ?? '-'} in this scan</small></div>
    <div class="metric-card"><span>Market</span><strong>${escapeHtml(regime ? REGIME_LABEL[regime.label] : '-')}</strong><small>${escapeHtml(regime?.reasons?.slice(0, 2).join(' · ') || '')}</small></div>
  </div>`;
}


// ------------------------------------------------------- watch & alerts
const COLUMNS = [['tf', 'Timeframe'], ['rs', 'RS'], ['rsm', 'RS Mkt'], ['rsd', 'RS Δ5'], ['spark', '30-bar trend'], ['price', 'Price'], ['last', 'Last'], ['change', 'Change'], ['rvol', 'RVOL'], ['dvol', '$ Volume'], ['avgvol', 'Avg Vol 20'], ['evidence', 'Evidence'], ['data', 'Data'], ['bar', 'Bar (ET)']];
const HIDDEN_COLS_KEY = 'market-radar-hidden-columns';

function hiddenColumns() {
  try { return new Set(JSON.parse(storageGet(HIDDEN_COLS_KEY) || '[]')); } catch { return new Set(); }
}

function applyColumnVisibility() {
  const hidden = hiddenColumns();
  const table = $('radarTable');
  COLUMNS.forEach(([id]) => table.classList.toggle(`hide-${id}`, hidden.has(id)));
  $('columnChooserBody').innerHTML = COLUMNS.map(([id, label]) => `<label class="check-row"><input type="checkbox" value="${id}" ${hidden.has(id) ? '' : 'checked'}><span>${escapeHtml(label)}</span></label>`).join('');
  syncColumnPresetSelection(hidden);
}

// Named layouts come from configs/column_presets.json (served in /api/config) rather
// than being duplicated here, so adding a layout is a config edit, not a code change.
function renderColumnPresets() {
  const presets = state.config?.column_presets?.presets || [];
  const select = $('columnPreset');
  select.innerHTML = '<option value="">Custom</option>' + presets.map(preset =>
    `<option value="${escapeHtml(preset.id)}" title="${escapeHtml(preset.description)}">${escapeHtml(preset.display_name)}</option>`).join('');
  syncColumnPresetSelection(hiddenColumns());
}

function syncColumnPresetSelection(hidden) {
  const select = $('columnPreset');
  if (!select) return;
  const visible = COLUMNS.map(([id]) => id).filter(id => !hidden.has(id)).sort().join(',');
  const match = (state.config?.column_presets?.presets || []).find(preset => [...preset.columns].sort().join(',') === visible);
  select.value = match ? match.id : '';
}

function applyColumnPreset(presetId) {
  const preset = (state.config?.column_presets?.presets || []).find(item => item.id === presetId);
  if (!preset) return;
  const shown = new Set(preset.columns);
  storageSet(HIDDEN_COLS_KEY, JSON.stringify(COLUMNS.map(([id]) => id).filter(id => !shown.has(id))));
  applyColumnVisibility();
}

function sparkline(values) {
  if (!values || values.length < 2) return '<td data-col="spark"></td>';
  const lo = Math.min(...values); const hi = Math.max(...values); const span = hi - lo || 1;
  const points = values.map((v, i) => `${(i / (values.length - 1) * 70).toFixed(1)},${(18 - (v - lo) / span * 16).toFixed(1)}`).join(' ');
  const up = values[values.length - 1] >= values[0];
  return `<td data-col="spark"><svg class="spark ${up ? 'up' : 'down'}" viewBox="0 0 70 20" role="img" aria-label="30-bar ${up ? 'rise' : 'fall'} ${fmtPercent(values[values.length - 1] / values[0] - 1)}"><polyline points="${points}"></polyline></svg></td>`;
}

function rvolCell(row) {
  const tod = row.tod_rvol != null ? `<small title="Cumulative volume today vs the median at this time on prior sessions">ToD ${fmt(row.tod_rvol, 2)}</small>` : '';
  const hot = Math.max(row.relative_volume || 0, row.tod_rvol || 0) >= 2 ? ' hot' : '';
  return `<td data-col="rvol" class="rvol-cell${hot}">${fmt(row.relative_volume, 2)} ${tod}</td>`;
}

function toast(message, tone = 'info') {
  const item = document.createElement('div');
  item.className = `toast ${tone}`;
  item.textContent = message;
  $('toasts').appendChild(item);
  setTimeout(() => item.remove(), 9000);
  if (window.Notification?.permission === 'granted' && document.hidden) new Notification('Market Radar', { body: message });
}

function onAlertEvents(events) {
  events.slice().reverse().forEach(event => toast(`🔔 ${event.message}`, 'warn'));
  if (state.activeTab === 'watch') loadWatch();
}

async function loadWatch() {
  try {
    const [lists, alerts] = await Promise.all([api('/api/watchlists'), api('/api/alerts')]);
    state.watchlists = lists;
    state.alerts = alerts;
    renderWatch();
    syncWatchButton();
  } catch (error) {
    $('watchContent').innerHTML = `<div class="empty-inline">Watchlists unavailable: ${escapeHtml(error.message)}</div>`;
  }
}

function syncWatchButton() {
  const symbol = state.selectedRow?.symbol;
  const inDefault = Boolean(symbol && state.watchlists?.find(w => w.name === 'Default')?.items.some(i => i.symbol === symbol));
  $('watchToggle').disabled = !symbol;
  $('quickAlert').disabled = !symbol;
  $('watchToggle').textContent = inDefault ? '★' : '☆';
  $('watchToggle').setAttribute('aria-pressed', String(inDefault));
  $('watchToggle').title = inDefault ? `Remove ${symbol} from Default watchlist` : `Add ${symbol || ''} to Default watchlist`;
}

const HOT_LIST_DESCRIPTIONS = {
  unusual_volume: "today's volume at least 2× the average daily volume (average ≥ 100K)",
  unusual_volume_up: 'volume at least 2× average on an up day',
  rs_leaders_near_high: 'RS rating ≥ 80 and within 5% of the 52-week high',
  rs_rating_leaders: 'highest balanced 1-99 RS rating across the whole market',
  near_52w_high: 'within 2% of the 52-week high',
  new_hod: 'trading at the high of the day', new_lod: 'trading at the low of the day',
  volume_pace_leaders: "volume at least 2× what an average day has traded by this time of the session (estimated pace)",
  intraday_trend_up: 'trend-day score ≥ 60: up from the open, near the high of day, volume ahead of pace, RS leader, above the 50/200-day',
  intraday_trend_down: 'trend-day score ≥ 60 on the short side: down from the open, near the low of day, volume ahead of pace, RS laggard',
  gap_and_go: 'gapped up ≥ 2% and still holds ≥ 75% of the gap, above the open, upper half of the range',
  gap_fade: 'gapped up ≥ 2% and gave back more than 75% of the gap',
  gap_down_reclaim: 'gapped down ≥ 2% and now trades above the open, upper half of the range',
  closing_at_highs: 'up ≥ 2%, in the top 10% of the day range, volume pace ≥ 1.5×',
};
const TREND_COMPONENT_LABEL = { from_open: 'Move from the open (3% = full)', range_position: 'Position in the day range', volume_pace: 'Volume pace (3× = full)', change: 'Change vs previous close (5% = full)', rs_rating: 'RS rating (90 = full; 10 for the short side)', daily_trend: 'Daily trend vs 50/200-day' };
const HOT_LIST_CATEGORY_LABEL = { intraday_trend: 'Intraday trend', price: 'Price', gap: 'Gaps', activity: 'Activity', volatility: 'Volatility', levels: 'Levels', leadership: 'Relative strength' };
// The intraday trend-following setups the hot grid can scan its own list with.
const INTRADAY_TREND_SETUPS = ['vwap_trend_day', 'intraday_trend_pullback', 'hod_flag_break', 'opening_range_breakout', 'vwap_reclaim'];

function scoreChip(value) {
  if (value == null || !Number.isFinite(Number(value))) return '<span class="muted-value">-</span>';
  const v = Number(value);
  return `<span class="score-chip ${v >= 75 ? 'hi' : v >= 60 ? 'mid' : 'lo'}">${v.toFixed(0)}</span>`;
}
function rangePosition(value) {
  if (value == null) return '<span class="muted-value">-</span>';
  return `<span class="pct-bar range-pos" title="0% = low of day, 100% = high of day"><i data-width="${(Number(value) * 100).toFixed(1)}"></i></span>${(Number(value) * 100).toFixed(0)}%`;
}
function paceCell(value) {
  return value == null ? '<span class="muted-value">-</span>' : `<span class="${value >= 2 ? 'number-positive' : ''}">${fmt(value, 2)}×</span>`;
}

// FeatureSnapshot reports its *_pct fields in percent POINTS (change_pct 374.13 = +374.13%),
// whereas scan rows carry fractions and fmtPercent/pct multiply by 100. Formatting a
// snapshot field with pct() therefore renders +37412.59% -- so snapshot percentages get
// their own formatter rather than reusing the scan-row one.
function pctPoints(value, digits = 2) {
  if (value == null || !Number.isFinite(Number(value))) return '-';
  const number = Number(value);
  return `<span class="${deltaClass(value)}">${number > 0 ? '+' : ''}${number.toFixed(digits)}%</span>`;
}

const HOT_LIST_FIELD_LABEL = {
  change_pct: 'Change', change_dollar: 'Change $', from_open_pct: 'From open', gap_pct: 'Gap',
  volume: 'Volume', dollar_volume: '$ Volume', session_range_pct: 'Range', atr_pct: 'ATR %',
  distance_hod_pct: 'From HOD', distance_lod_pct: 'From LOD', dist_52w_high_pct: 'From 52w high',
  dist_52w_low_pct: 'From 52w low', rs_market: 'RS mkt', rs_sector: 'RS sector',
  rs_industry: 'RS industry', tod_rvol: 'TOD RVOL', rs_52w_rank: 'RS 52W', rs_52w_sector_rank: 'Sector RS 52W',
  rs_52w_industry_rank: 'Industry RS 52W', return_52w_pct: '52W return', rel_volume: 'Rel vol', rs_rating_market: 'RS rating',
  trend_up_score: 'Trend ↑', trend_down_score: 'Trend ↓', rvol_pace: 'Vol pace', gap_held_pct: 'Gap held', range_position: 'Range pos',
};

// How to format each list's ranking column, keyed by the field it ranks on.
const HOT_LIST_VALUE_FORMAT = {
  change_pct: pctPoints, from_open_pct: pctPoints, gap_pct: pctPoints,
  session_range_pct: pctPoints, atr_pct: pctPoints, distance_hod_pct: pctPoints,
  distance_lod_pct: pctPoints, dist_52w_high_pct: pctPoints, dist_52w_low_pct: pctPoints,
  change_dollar: v => fmtPrice(v), volume: v => fmtCompact(v), dollar_volume: v => `$${fmtCompact(v)}`,
  rs_market: v => fmt(v, 1), rs_sector: v => fmt(v, 1), rs_industry: v => fmt(v, 1), tod_rvol: v => fmt(v, 2),
  rs_52w_rank: v => fmt(v, 0), rs_52w_sector_rank: v => fmt(v, 0), rs_52w_industry_rank: v => fmt(v, 0), return_52w_pct: pctPoints,
  trend_up_score: scoreChip, trend_down_score: scoreChip, rvol_pace: paceCell, range_position: rangePosition,
  gap_held_pct: v => `${fmt(v, 0)}%`, rel_volume: v => `${fmt(v, 2)}×`,
};

// --------------------------------------------------- hot lists (grid + overview)
// Hot lists are a second SOURCE for the Radar Grid: the same table area, the same chart
// on the right. Clicking (or arrowing onto) a row charts it; before, a hot-list symbol
// only filtered the scan results -- which usually did not contain it, so nothing showed.
const HOT_GRID_COLUMNS = [
  { key: 'symbol', label: 'Symbol' },
  { key: 'last', label: 'Last', format: v => fmtPrice(v) },
  { key: 'change_pct', label: 'Change', format: v => pctPoints(v) },
  { key: 'from_open_pct', label: 'From open', title: 'Last price vs today\'s open', format: v => pctPoints(v) },
  { key: 'gap_pct', label: 'Gap', format: v => pctPoints(v) },
  { key: 'trend_up_score', label: 'Trend', title: 'Trend-day score 0-100 (up side; the down lists show the down score). A priori weights, descriptive -- not a forecast', format: scoreChip },
  { key: 'range_position', label: 'Range pos', title: 'Where the last price sits in today\'s range: 0% = low of day, 100% = high of day', format: rangePosition },
  { key: 'rvol_pace', label: 'Vol pace', title: "Today's volume / what an average day has traded by this time of the session (generic U-shaped intraday profile, an estimate)", format: paceCell },
  { key: 'rel_volume', label: 'Rel vol', title: "Today's volume / average daily volume (partial day while open, so it understates)", format: v => `<span class="${v >= 2 ? 'number-positive' : ''}">${fmt(v, 2)}×</span>` },
  { key: 'dollar_volume', label: '$ Volume', format: v => `$${fmtCompact(v)}` },
  { key: 'market_cap', label: 'Mkt cap', format: v => fmtCompact(v) },
  { key: 'rs_rating_market', label: 'RS Mkt', title: 'Balanced 1-99 RS rating vs the whole market (1-12 months)', format: v => `<strong class="${v >= 80 ? 'number-positive' : ''}">${fmt(v, 0)}</strong>` },
  { key: 'rs_market', label: 'RS 20D', title: '20-session return minus SPY, percent points', format: v => pctPoints(v, 1) },
  { key: 'dist_52w_high_pct', label: 'vs 52W high', format: v => pctPoints(v, 1) },
  { key: 'industry_rank', label: 'Ind. rank', title: "Industry's RS rank (1 = strongest)", format: (v, row) => `${v}<small class="muted-value">/${row.industry_count}</small>` },
  { key: 'industry', label: 'Industry', format: (v, row) => `<span class="hot-industry" title="${escapeHtml(`${row.sector || ''} · ${v || ''}`)}">${escapeHtml(v || '')}</span>` },
];

function hotFilterQuery() {
  const params = new URLSearchParams({
    min_price: String(Number($('hotGridMinPrice').value || 0)),
    min_dollar_volume: $('hotGridMinDollar').value || '0',
    instruments: $('hotGridDerivatives').checked ? 'all' : 'shares',
  });
  return params.toString();
}

async function loadHotLists() {
  const limit = Number($('hotListLimit').value || 10);
  try {
    state.hotLists = await api(`/api/hotlists?limit=${limit}&${hotFilterQuery()}`, { timeout: 30000 });
    state.hotListLimit = limit;
    renderHotListOptions();
    renderHotLists();
  } catch (error) {
    $('hotListsContent').innerHTML = `<div class="empty-inline">Hot lists unavailable: ${escapeHtml(error.message)}</div>`;
  }
}

function renderHotListOptions() {
  const lists = Object.entries(state.hotLists?.lists || {});
  const select = $('hotGridList');
  if (!lists.length) { select.innerHTML = '<option value="">No snapshot yet</option>'; return; }
  const chosen = state.hotGrid?.listId || select.value || 'top_pct_gainers';
  const groups = new Map();
  lists.forEach(([id, r]) => {
    const category = HOT_LIST_CATEGORY_LABEL[r.category] || 'Other';
    if (!groups.has(category)) groups.set(category, []);
    groups.get(category).push(`<option value="${escapeHtml(id)}"${r.status !== 'ok' ? ' disabled' : ''}>${escapeHtml(r.display_name || id)}${r.status === 'ok' ? ` (${fmtCompact(r.eligible_count)})` : ' · unavailable'}</option>`);
  });
  select.innerHTML = [...groups.entries()].map(([label, options]) => `<optgroup label="${escapeHtml(label)}">${options.join('')}</optgroup>`).join('');
  select.value = lists.some(([id, r]) => id === chosen && r.status === 'ok') ? chosen : (lists.find(([, r]) => r.status === 'ok')?.[0] || '');
}

function setGridSource(source) {
  state.gridSource = source;
  document.querySelectorAll('#gridSource button').forEach(b => { const on = b.dataset.source === source; b.classList.toggle('active', on); b.setAttribute('aria-selected', String(on)); });
  const hot = source === 'hot';
  $('hotGridBar').classList.toggle('hidden', !hot);
  $('hotGridDesc').classList.toggle('hidden', !hot);
  $('hotTable').classList.toggle('hidden', !hot);
  $('radarTable').classList.toggle('hidden', hot);
  ['liveQuotes', 'columnChooser'].forEach(id => $(id).classList.toggle('hidden', hot));
  $('rowSearch').placeholder = hot ? 'Filter symbol, name or industry' : 'Filter symbol or setup';
  if (hot) {
    if (!state.hotLists) loadHotLists().then(() => loadHotGrid());
    else if (!state.hotGrid?.data) loadHotGrid();
    else renderHotGrid();
  } else {
    renderRows();
  }
}

async function loadHotGrid() {
  const listId = $('hotGridList').value;
  if (!listId) {
    $('hotRows').innerHTML = `<tr><td colspan="${HOT_GRID_COLUMNS.length + 2}" class="empty-state"><div class="empty-visual">HL</div><strong>No feature snapshot yet</strong><span>Run a full-market scan (US Listed Market, Auto or Two-stage). Hot lists rank the whole market from that snapshot without extra provider calls.</span></td></tr>`;
    $('hotGridMeta').textContent = '';
    return;
  }
  const limit = $('hotGridLimit').value || '100';
  const requestId = (state.hotGridRequest = (state.hotGridRequest || 0) + 1);
  $('hotGridMeta').textContent = 'Loading…';
  try {
    const data = await api(`/api/hotlists/${encodeURIComponent(listId)}?limit=${limit}&${hotFilterQuery()}`, { timeout: 30000 });
    if (requestId !== state.hotGridRequest) return;
    state.hotGrid = { listId, data, sort: state.hotGrid?.listId === listId ? state.hotGrid.sort : null };
    renderHotGrid();
  } catch (error) {
    $('hotGridMeta').textContent = '';
    $('hotRows').innerHTML = `<tr><td colspan="${HOT_GRID_COLUMNS.length + 2}" class="empty-inline">Hot list unavailable: ${escapeHtml(error.message)}</td></tr>`;
  }
}

function hotGridRows() {
  const data = state.hotGrid?.data;
  if (!data) return [];
  const needle = (state.gridSource === 'hot' ? $('rowSearch').value : '').trim().toLowerCase();
  let rows = data.rows.map((row, index) => ({ ...row, _rank: index + 1 }));
  if (needle) rows = rows.filter(r => [r.symbol, r.name, r.industry, r.sector].some(v => String(v || '').toLowerCase().includes(needle)));
  const sort = state.hotGrid.sort;
  if (sort) {
    const dir = sort.dir === 'asc' ? 1 : -1;
    rows.sort((a, b) => {
      const x = a[sort.key], y = b[sort.key];
      if (x == null && y == null) return a._rank - b._rank;
      if (x == null) return 1;
      if (y == null) return -1;
      return (typeof x === 'string' ? x.localeCompare(y) : x - y) * dir || a._rank - b._rank;
    });
  }
  return rows;
}

function hotRowAsResult(row, data) {
  return {
    symbol: row.symbol, timeframe: '1d', provider: state.status?.mode === 'demo' ? 'demo' : 'auto',
    matched_setup_name: data.display_name || data.id, matched_setup_category: 'Hot list', matched_setup_version: 'snapshot',
    setup_side: 'neutral', setup_quality: null, decision_ts: data.generated_at, evidence: {},
    sector: row.sector, industry: row.industry, price: row.last, hot_list: data.id, hot_row: row,
    explanation: `Ranked by ${HOT_LIST_FIELD_LABEL[data.ranking_field] || data.ranking_field} in the ${data.display_name} list of snapshot ${data.snapshot_id}.`,
  };
}

function renderHotGrid() {
  const data = state.hotGrid?.data;
  if (!data) return;
  const field = data.ranking_field;
  const valueFormat = HOT_LIST_VALUE_FORMAT[field] || (v => fmt(v, 2));
  const baseColumns = field === 'trend_down_score'
    ? HOT_GRID_COLUMNS.map(c => c.key === 'trend_up_score' ? { ...c, key: 'trend_down_score', label: 'Trend ↓' } : c)
    : HOT_GRID_COLUMNS;
  const inColumns = baseColumns.some(c => c.key === field);
  const columns = [{ key: '_rank', label: '#' }, ...baseColumns.slice(0, 1),
    ...(inColumns ? [] : [{ key: field, label: HOT_LIST_FIELD_LABEL[field] || titleCase(field), format: v => valueFormat(v), ranking: true }]),
    ...baseColumns.slice(1).map(c => c.key === field ? { ...c, ranking: true } : c)];
  const sort = state.hotGrid.sort;
  $('hotHead').innerHTML = `<tr>${columns.map(c => `<th data-hot-sort="${escapeHtml(c.key)}" class="${c.ranking ? 'ranking-col' : ''}${c.key === '_rank' ? ' rank-column' : ''}${c.key === 'symbol' ? ' sticky-symbol' : ''}" title="${escapeHtml(c.title || (c.ranking ? 'The field this list ranks on' : 'Sort'))}">${escapeHtml(c.label)}${sort?.key === c.key ? (sort.dir === 'asc' ? ' ▲' : ' ▼') : ''}</th>`).join('')}</tr>`;
  const rows = hotGridRows();
  const desc = HOT_LIST_DESCRIPTIONS[data.id];
  $('hotGridDesc').textContent = `${data.display_name}: ${desc || `ranked by ${HOT_LIST_FIELD_LABEL[field] || field}`}. Descriptive ranking of the latest snapshot, not a signal.`;
  const filter = data.tradability_filter || {};
  const progress = data.session_progress || {};
  const sessionText = progress.session === 'regular' ? ` · session ${fmt(progress.elapsed_pct, 0)}% elapsed` : progress.session ? ' · completed session' : '';
  $('hotGridMeta').textContent = `${fmt(rows.length, 0)} shown · ${fmtCompact(data.eligible_count)} eligible · snapshot ${String(data.generated_at).slice(11, 16)} UTC${sessionText} · ≥ $${fmt(filter.min_price, 2)}${filter.min_dollar_volume ? ` · ≥ $${fmtCompact(filter.min_dollar_volume)} vol` : ''}${filter.include_derivatives ? ' · incl. warrants/units' : ''}`;
  $('tableRange').textContent = `${fmt(rows.length, 0)} rows`;
  $('pageLabel').textContent = 'Page 1 / 1';
  $('prevPage').disabled = true;
  $('nextPage').disabled = true;
  if (!rows.length) {
    $('hotRows').innerHTML = `<tr><td colspan="${columns.length}" class="empty-state"><div class="empty-visual">0</div><strong>No rows cleared the filters</strong><span>Lower the minimum price or dollar volume, or clear the text filter.</span></td></tr>`;
    return;
  }
  $('hotRows').innerHTML = rows.map(row => {
    const key = `${row.symbol}|1d`;
    const cells = columns.map(c => {
      if (c.key === '_rank') return `<td class="rank-column">${row._rank}</td>`;
      if (c.key === 'symbol') return `<td class="sticky-symbol"><div class="symbol-cell"><strong>${escapeHtml(row.symbol)}</strong>${row.name ? `<small class="hot-name" title="${escapeHtml(row.name)}">${escapeHtml(row.name)}</small>` : ''}</div></td>`;
      const value = row[c.key];
      return `<td class="${c.ranking ? 'ranking-col' : ''}">${value == null ? '<span class="muted-value">-</span>' : c.format ? c.format(value, row) : escapeHtml(String(value))}</td>`;
    }).join('');
    return `<tr tabindex="0" data-symbol="${escapeHtml(row.symbol)}" data-row-key="${escapeHtml(key)}" aria-selected="${state.selectedRowKey === key ? 'true' : 'false'}">${cells}</tr>`;
  }).join('');
  applyDataStyles($('hotRows'));
}

function selectHotRow(tr) {
  const rows = hotGridRows();
  const row = rows.find(r => r.symbol === tr.dataset.symbol);
  if (!row) return;
  selectRow(hotRowAsResult(row, state.hotGrid.data));
  if (state.activeTab !== 'chart') switchAnalysisTab('chart');
}

function bindHotGrid() {
  document.querySelectorAll('#gridSource button').forEach(b => b.addEventListener('click', () => setGridSource(b.dataset.source)));
  $('hotGridList').addEventListener('change', () => { state.hotGrid = { ...(state.hotGrid || {}), listId: $('hotGridList').value, data: null, sort: null }; loadHotGrid(); });
  ['hotGridMinPrice', 'hotGridMinDollar', 'hotGridLimit', 'hotGridDerivatives'].forEach(id => $(id).addEventListener('change', () => { loadHotGrid(); loadHotLists(); }));
  $('hotGridRefresh').addEventListener('click', () => { loadHotLists().then(loadHotGrid); });
  $('hotGridScan').addEventListener('click', scanHotListIntraday);
  $('hotHead').addEventListener('click', event => {
    const th = event.target.closest('[data-hot-sort]');
    if (!th || !state.hotGrid) return;
    const key = th.dataset.hotSort;
    const current = state.hotGrid.sort;
    state.hotGrid.sort = key === '_rank' ? null : { key, dir: current?.key === key && current.dir === 'desc' ? 'asc' : 'desc' };
    renderHotGrid();
  });
  $('hotRows').addEventListener('click', event => { const tr = event.target.closest('tr[data-symbol]'); if (tr) selectHotRow(tr); });
  $('hotRows').addEventListener('keydown', event => {
    const tr = event.target.closest('tr[data-symbol]');
    if (!tr) return;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectHotRow(tr); return; }
    if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'ArrowDown' ? tr.nextElementSibling : tr.previousElementSibling;
    if (next?.dataset.symbol) { next.focus(); selectHotRow(next); }  // the chart follows the cursor
  });
  $('rowSearch').addEventListener('input', () => { if (state.gridSource === 'hot') renderHotGrid(); });
}

// Runs the intraday trend-following setups on 5m/15m candles over exactly the symbols the
// hot grid is showing (after its filters), then switches the grid to those scan results.
function scanHotListIntraday() {
  const rows = hotGridRows();
  if (!rows.length) { toast('No rows in this list to scan'); return; }
  const symbols = rows.slice(0, 250).map(r => r.symbol);
  const timeframe = $('hotGridScanTf').value || '5m';
  const request = {
    setup_ids: INTRADAY_TREND_SETUPS.filter(id => state.setupMap.has(id)),
    timeframe, universe_id: 'us_all', provider: $('provider').value || 'auto', scan_mode: 'direct',
    result_limit: Math.min(1000, symbols.length), max_candidates: Math.min(1000, symbols.length), sort_by: 'setup_quality',
    universe: { universe_id: 'us_all', symbols },
  };
  if (!request.setup_ids.length) { toast('Intraday setups are not available on this backend'); return; }
  setGridSource('scan');
  banner(`Scanning the ${symbols.length} symbols of "${state.hotGrid?.data?.display_name || 'hot list'}" with intraday trend setups on ${timeframe} candles.`, 'neutral');
  runScan({ request });
}

function openHotListInGrid(listId, symbol) {
  if ($('hotGridList').querySelector(`option[value="${CSS.escape(listId)}"]`)) $('hotGridList').value = listId;
  state.hotGrid = { listId, data: null, sort: null };
  setGridSource('hot');
  loadHotGrid().then(() => {
    if (!symbol) return;
    const tr = $('hotRows').querySelector(`tr[data-symbol="${CSS.escape(symbol)}"]`);
    if (tr) { tr.scrollIntoView({ block: 'nearest' }); selectHotRow(tr); }
  });
}

function renderHotEvidence(row) {
  const r = row.hot_row;
  const card = (label, value) => `<div class="metric-card"><span>${escapeHtml(label)}</span><strong>${value}</strong></div>`;
  const cards = [
    card('Last', fmtPrice(r.last)), card('Change', pctPoints(r.change_pct)), card('Gap', pctPoints(r.gap_pct)),
    card('Rel volume', r.rel_volume == null ? '-' : `${fmt(r.rel_volume, 2)}×`), card('$ Volume', r.dollar_volume == null ? '-' : `$${fmtCompact(r.dollar_volume)}`),
    card('Avg volume', fmtCompact(r.avg_volume)), card('Market cap', fmtCompact(r.market_cap)),
    card('RS rating (market)', r.rs_rating_market == null ? '-' : fmt(r.rs_rating_market, 0)), card('RS 20D vs SPY', pctPoints(r.rs_market, 1)),
    card('vs 52W high', pctPoints(r.dist_52w_high_pct, 1)), card('Industry rank', r.industry_rank == null ? '-' : `${r.industry_rank} / ${r.industry_count}`),
    card('From open', pctPoints(r.from_open_pct)), card('Range position', rangePosition(r.range_position)),
    card('Volume pace', paceCell(r.rvol_pace)), card('Gap held', r.gap_held_pct == null ? '-' : `${fmt(r.gap_held_pct, 0)}%`),
    card('Trend score ↑', scoreChip(r.trend_up_score)), card('Trend score ↓', scoreChip(r.trend_down_score)),
    card('Daily trend', escapeHtml(r.trend_state || '-')), card('Session elapsed', r.session_elapsed_pct == null ? '-' : `${fmt(r.session_elapsed_pct, 0)}%`),
    card('Data tier', escapeHtml(r.feature_tier || '-')),
  ].join('');
  const weights = state.hotGrid?.data?.trend_score_weights || {};
  const side = (r.trend_down_score ?? -1) > (r.trend_up_score ?? -1) ? 'down' : 'up';
  const parts = r.trend_components?.[side];
  const breakdown = parts ? `<section class="market-block"><h4>Trend-day score ${side === 'up' ? '↑' : '↓'} breakdown <small>a priori weights; unknown parts carry no weight; descriptive, not a forecast</small></h4>
    <table class="market-table compact"><thead><tr><th>Component</th><th>Weight</th><th>Credit</th><th>Points</th></tr></thead><tbody>
    ${Object.entries(parts).map(([key, credit]) => `<tr><td>${escapeHtml(TREND_COMPONENT_LABEL[key] || key)}</td><td>${weights[key] ?? '-'}</td><td>${credit == null ? '<span class="muted-value">unknown</span>' : `<span class="pct-bar"><i data-width="${(credit * 100).toFixed(1)}"></i></span>${(credit * 100).toFixed(0)}%`}</td><td>${credit == null || weights[key] == null ? '-' : fmt(credit * weights[key], 1)}</td></tr>`).join('')}
    </tbody></table></section>` : '';
  $('evidenceContent').innerHTML = `<div class="evidence-hero"><div><span class="eyebrow">Hot list · ${escapeHtml(row.matched_setup_name)}</span><h3>${escapeHtml(row.symbol)}${r.name ? ` · ${escapeHtml(r.name)}` : ''}</h3><p>${escapeHtml(row.explanation)} ${escapeHtml(r.sector || '')}${r.industry ? ` · ${escapeHtml(r.industry)}` : ''}</p></div></div>
    <div id="contextContent" class="context-block"></div><div class="evidence-grid">${cards}</div>${breakdown}`;
  applyDataStyles($('evidenceContent'));
  renderContext(row);
}

function renderHotLists() {
  const data = state.hotLists;
  const host = $('hotListsContent');
  if (!data || data.status === 'no_snapshot_published_yet') {
    host.innerHTML = '<div class="empty-inline">No feature snapshot published yet. Run a full-market (two-stage) scan and the ranked lists appear here.</div>';
    return;
  }
  const limit = state.hotListLimit || 10;
  const entries = Object.entries(data.lists || {});
  const available = entries.filter(([, r]) => r.status === 'ok');
  const unavailable = entries.filter(([, r]) => r.status !== 'ok');
  const byCategory = new Map();
  available.forEach(([id, result]) => {
    const category = HOT_LIST_CATEGORY_LABEL[result.category] || 'Other';
    if (!byCategory.has(category)) byCategory.set(category, []);
    byCategory.get(category).push([id, result]);
  });
  const blocks = [...byCategory.entries()].map(([category, lists]) => `<h3 class="hot-list-category">${escapeHtml(category)}</h3>
    <div class="hot-list-grid">${lists.map(([id, result]) => {
      const field = result.ranking_field;
      const format = HOT_LIST_VALUE_FORMAT[field] || (v => fmt(v, 2));
      const rows = result.rows.slice(0, limit);
      return `<section class="market-block hot-list-block"><h4><button class="link-button" data-open-list="${escapeHtml(id)}" title="Open the full list in the grid">${escapeHtml(result.display_name || id)} ›</button> <small>${result.eligible_count.toLocaleString()} eligible</small></h4>
        <table class="market-table compact"><thead><tr><th>#</th><th>Symbol</th><th>Last</th><th>${escapeHtml(HOT_LIST_FIELD_LABEL[field] || field || 'Value')}</th><th>Rel vol</th></tr></thead><tbody>
        ${rows.map((row, index) => `<tr><td class="muted-value">${index + 1}</td><td><button class="link-button" data-open-list="${escapeHtml(id)}" data-open-symbol="${escapeHtml(row.symbol)}">${escapeHtml(row.symbol)}</button></td><td>${fmtPrice(row.last)}</td><td>${row[field] == null ? '-' : format(row[field])}</td><td>${row.rel_volume == null ? '-' : `${fmt(row.rel_volume, 1)}×`}</td></tr>`).join('')
          || '<tr><td colspan="5" class="muted-value">No rows cleared the filters.</td></tr>'}
        </tbody></table></section>`;
    }).join('')}</div>`).join('');
  // Unavailable lists stay visible with the reason: a capability-gated list is NO DATA,
  // which must never look like a computed result of zero rows.
  const unavailableHtml = unavailable.length ? `<h3 class="hot-list-category">Unavailable on this snapshot</h3>
    <div class="hot-list-unavailable">${unavailable.map(([id, result]) => `<span class="dq-badge warn" title="Needs ${escapeHtml((result.missing_capabilities || []).join(', '))}">${escapeHtml(result.display_name || id)} · needs ${escapeHtml((result.missing_capabilities || []).join(', ') || 'unavailable data')}</span>`).join(' ')}</div>` : '';
  const filter = data.tradability_filter || {};
  host.innerHTML = `<div class="hot-list-meta">Snapshot ${escapeHtml(String(data.snapshot_id))} · ${escapeHtml(String(data.generated_at).slice(0, 16).replace('T', ' '))} UTC · min price $${fmt(filter.min_price, 2)}${filter.min_dollar_volume ? ` · min $vol ${fmtCompact(filter.min_dollar_volume)}` : ''}${filter.include_derivatives ? ' · warrants/units included' : ' · warrants/units hidden'} · ${available.length} of ${entries.length} lists available</div>${blocks}${unavailableHtml}`;
}

function renderWatch() {
  const lists = state.watchlists || [];
  const alerts = state.alerts || { rules: [], events: [], kinds: {} };
  const kindOptions = Object.entries(alerts.kinds).map(([id, label]) => `<option value="${escapeHtml(id)}">${escapeHtml(label)}</option>`).join('');
  const listHtml = lists.map(list => `<section class="market-block"><h4>${escapeHtml(list.name)} <small>${list.items.length} symbols</small>
      <span class="toolbar-spacer"></span>
      ${list.items.length ? `<button class="link-button" data-scan-list="${escapeHtml(list.name)}">Scan this list</button>` : ''}
      ${list.name !== 'Default' ? `<button class="link-button" data-delete-list="${escapeHtml(list.name)}">Delete</button>` : ''}</h4>
      <table class="market-table"><thead><tr><th>Symbol</th><th>Last</th><th>Change</th><th>Added</th><th></th></tr></thead><tbody>
      ${list.items.map(item => { const q = state.quotes.get(item.symbol); return `<tr><td><button class="link-button" data-symbol-filter="${escapeHtml(item.symbol)}">${escapeHtml(item.symbol)}</button></td><td>${q ? fmtPrice(q.price) : '-'}</td><td>${q ? pct(q.change_percent, 2) : '-'}</td><td>${escapeHtml(String(item.added_at).slice(0, 10))}</td><td><button class="link-button" data-remove-item="${escapeHtml(list.name)}|${escapeHtml(item.symbol)}" aria-label="Remove ${escapeHtml(item.symbol)}">✕</button></td></tr>`; }).join('') || '<tr><td colspan="5" class="muted-value">Empty. Use ☆ on a chart or the form below.</td></tr>'}
      </tbody></table>
      <form class="inline-form" data-add-to="${escapeHtml(list.name)}"><input name="symbols" placeholder="Add symbols: AAPL, MSFT" aria-label="Add symbols to ${escapeHtml(list.name)}"><button class="ghost-button">Add</button></form>
    </section>`).join('');
  const monitor = alerts.monitor || {};
  $('watchContent').innerHTML = `
    <div class="market-grid">${listHtml}
      <section class="market-block"><h4>New watchlist</h4><form class="inline-form" id="newListForm"><input name="name" maxlength="40" placeholder="Name" aria-label="Watchlist name"><button class="ghost-button">Create</button></form></section>
    </div>
    <section class="market-block"><h4>Alerts <small>checked every ${monitor.interval_seconds || '-'}s ${monitor.last_run_at ? `· last ${new Date(monitor.last_run_at).toLocaleTimeString()}` : ''}${monitor.last_error ? ` · ${escapeHtml(monitor.last_error)}` : ''}</small>
      <span class="toolbar-spacer"></span><button class="link-button" id="enableNotifications">Desktop notifications</button></h4>
      <form class="inline-form" id="newAlertForm">
        <input name="symbol" placeholder="Symbol" value="${escapeHtml(state.selectedRow?.symbol || '')}" aria-label="Alert symbol" required>
        <select name="kind" aria-label="Alert condition">${kindOptions}</select>
        <input name="level" type="number" step="any" placeholder="Level" aria-label="Alert level" required>
        <input name="cooldown" type="number" min="0" value="15" aria-label="Cooldown minutes" title="Cooldown minutes">
        <button class="ghost-button">Add alert</button>
      </form>
      <p class="near-miss-note">An alert fires when its condition turns from false to true (not when it is already true on creation), then waits for the cooldown. Notifications only; nothing is traded.</p>
      <table class="market-table"><thead><tr><th>Symbol</th><th>Condition</th><th>Level</th><th>Cooldown</th><th>Last fired</th><th></th></tr></thead><tbody>
      ${alerts.rules.map(rule => `<tr class="${rule.enabled ? '' : 'muted-row'}"><td>${escapeHtml(rule.symbol)}</td><td>${escapeHtml(rule.kind.replace('_', ' '))}</td><td>${fmt(rule.level, 4)}</td><td>${Math.round(rule.cooldown_seconds / 60)}m</td><td>${rule.last_fired_at ? escapeHtml(new Date(rule.last_fired_at).toLocaleString()) : '-'}</td>
        <td><button class="link-button" data-alert-toggle="${rule.id}" data-enabled="${rule.enabled}">${rule.enabled ? 'Pause' : 'Resume'}</button> <button class="link-button" data-alert-delete="${rule.id}">Delete</button></td></tr>`).join('') || '<tr><td colspan="6" class="muted-value">No alerts yet.</td></tr>'}
      </tbody></table>
      <h4>Recent alert events</h4>
      <ul class="event-list">${alerts.events.map(event => `<li><time>${escapeHtml(new Date(event.fired_at).toLocaleString())}</time> ${escapeHtml(event.message)}</li>`).join('') || '<li class="muted-value">None yet.</li>'}</ul>
    </section>`;
}

async function watchAction(payload) {
  state.watchlists = await api('/api/watchlists', { method: 'POST', body: JSON.stringify(payload) });
  const universes = await api('/api/universes');
  const current = $('universe').value;
  $('universe').innerHTML = '';
  universes.forEach(u => $('universe').add(new Option(`${u.display_name} (${fmtCompact(u.catalog_count)})`, u.universe_id)));
  $('universe').value = [...$('universe').options].some(o => o.value === current) ? current : universes[0]?.universe_id;
  renderWatch();
  syncWatchButton();
}

async function onWatchClick(event) {
  const target = event.target;
  try {
    if (target.closest('[data-remove-item]')) {
      const [name, symbol] = target.closest('[data-remove-item]').dataset.removeItem.split('|');
      await watchAction({ action: 'remove', name, symbol });
    } else if (target.closest('[data-delete-list]')) {
      await watchAction({ action: 'delete', name: target.closest('[data-delete-list]').dataset.deleteList });
    } else if (target.closest('[data-scan-list]')) {
      applyRequest({ ...currentRequest(), universe_id: `watchlist:${target.closest('[data-scan-list]').dataset.scanList}`, scan_mode: 'direct' });
      runScan();
    } else if (target.closest('[data-alert-toggle]')) {
      const button = target.closest('[data-alert-toggle]');
      await api('/api/alerts', { method: 'POST', body: JSON.stringify({ action: button.dataset.enabled === '1' ? 'disable' : 'enable', id: Number(button.dataset.alertToggle) }) });
      loadWatch();
    } else if (target.closest('[data-alert-delete]')) {
      await api('/api/alerts', { method: 'POST', body: JSON.stringify({ action: 'delete', id: Number(target.closest('[data-alert-delete]').dataset.alertDelete) }) });
      loadWatch();
    } else if (target.id === 'enableNotifications' && window.Notification) {
      const permission = await Notification.requestPermission();
      toast(`Desktop notifications: ${permission}`);
    } else if (target.closest('[data-symbol-filter]')) {
      state.rowFilter = target.closest('[data-symbol-filter]').dataset.symbolFilter;
      $('rowSearch').value = state.rowFilter; state.page = 1; renderRows();
    }
  } catch (error) {
    banner(`Watch action failed: ${error.message}`, 'bad');
  }
}

async function onWatchSubmit(event) {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  try {
    if (form.id === 'newListForm') await watchAction({ action: 'create', name: data.get('name') });
    else if (form.dataset.addTo) await watchAction({ action: 'add', name: form.dataset.addTo, symbols: String(data.get('symbols') || '').split(/[\s,]+/).filter(Boolean) });
    else if (form.id === 'newAlertForm') {
      await api('/api/alerts', { method: 'POST', body: JSON.stringify({ action: 'create', symbol: data.get('symbol'), kind: data.get('kind'), level: Number(data.get('level')), cooldown_minutes: Number(data.get('cooldown') || 0) }) });
      toast(`Alert added for ${String(data.get('symbol')).toUpperCase()}`);
      loadWatch();
    }
  } catch (error) {
    banner(`Could not save: ${error.message}`, 'bad');
  }
}

async function toggleWatchSelected() {
  const symbol = state.selectedRow?.symbol;
  if (!symbol) return;
  if (!state.watchlists) await loadWatch();
  const inDefault = state.watchlists.find(w => w.name === 'Default')?.items.some(i => i.symbol === symbol);
  await watchAction({ action: inDefault ? 'remove' : 'add', name: 'Default', symbol, symbols: [symbol] });
  toast(inDefault ? `${symbol} removed from Default` : `${symbol} added to Default`);
}

async function quickAlertSelected() {
  const row = state.selectedRow;
  if (!row) return;
  state.activeTab = 'watch';
  switchAnalysisTab('watch');
  await loadWatch();
  const price = state.chart?.lastData?.lastPrice ?? row.price;
  const fill = () => {
    const form = $('newAlertForm');
    if (!form) return;
    form.symbol.value = row.symbol;
    form.kind.value = 'price_above';
    form.level.value = (Number(price) * 1.02).toFixed(2);
    form.level.focus();
  };
  fill();
}

// ---------------------------------------------------------------- theme
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="color-scheme"]')?.setAttribute('content', theme);
  $('themeToggle').setAttribute('aria-pressed', String(theme === 'light'));
  $('themeToggle').textContent = theme === 'light' ? '☾' : '☀';
  $('themeToggle').title = theme === 'light' ? 'Switch to dark theme' : 'Switch to light theme';
  storageSet('market-radar-theme', theme);
  state.chart?.instance?.render();
  state.chart?.workstation?.render();
}

function renderDiagnostics(result) {
  const payload = {
    scan_id: result.scan_id, status: result.status, scan_scope: result.scan_scope, coverage_disclosure: result.coverage_disclosure,
    provider: result.provider, provider_counts: result.provider_counts, as_of: result.as_of, duration_ms: result.duration_ms,
    catalog_count: result.catalog_count, prefiltered_count: result.prefiltered_count, selected_count: result.selected_count,
    scanned_count: result.scanned_count, matched_count: result.matched_count, market_coverage_ratio: result.market_coverage_ratio,
    universe_source_status: result.universe_source_status, universe_catalog_quality: result.universe_catalog_quality,
    partial_bar_policy: result.partial_bar_policy, point_in_time_universe: result.point_in_time_universe,
    market_summary: result.market_summary, breadth: result.breadth, relative_strength: result.relative_strength, filter: result.filter, prefilter: result.prefilter, failures: result.failures, exclusions: result.exclusions,
    provenance: result.provenance,
    provider_capabilities: state.status?.data?.capabilities,
  };
  $('diagnostics').textContent = JSON.stringify(payload, null, 2);
}

async function exportBundle() {
  if (!state.scanId) return;
  try {
    const result = await api(`/api/scans/${encodeURIComponent(state.scanId)}/export`, { method: 'POST', body: '{}' });
    banner(`Handoff bundle exported: ${result.path}`);
  } catch (error) { banner(`Export failed: ${error.message}`, 'bad'); }
}

function openListDialog(title, html) {
  $('listDialogTitle').textContent = title;
  $('listDialogBody').innerHTML = html;
  $('listDialog').showModal();
}

function saveScan() {
  openListDialog('Save scanner configuration', `<form id="saveScanForm" class="definition-grid"><label class="definition-card definition-wide"><span>Name</span><input id="savedScanName" maxlength="80" required placeholder="Example: Daily leaders"></label><div class="definition-card definition-wide"><span>Configuration</span><strong>${escapeHtml(state.setupMap.get($('setup').value)?.display_name)} · ${escapeHtml(currentTimeframe())} · ${escapeHtml($('universe').selectedOptions[0]?.textContent)}</strong></div><button class="run-button definition-wide" type="submit">Save configuration</button></form>`);
  $('saveScanForm').addEventListener('submit', async event => {
    event.preventDefault();
    try {
      const name = $('savedScanName').value.trim();
      await api('/api/saved-scans', { method: 'POST', body: JSON.stringify({ name, request: currentRequest() }) });
      $('listDialog').close(); banner(`Saved scan: ${name}`);
    } catch (error) { banner(`Save failed: ${error.message}`, 'bad'); }
  });
  setTimeout(() => $('savedScanName').focus(), 0);
}

async function showSavedScans() {
  try {
    const items = await api('/api/saved-scans');
    const html = items.length ? items.map((item, index) => `<div class="list-item"><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.request.setup_id)} · ${escapeHtml(item.request.timeframe)} · ${escapeHtml(item.request.universe_id)} · updated ${escapeHtml(item.updated_at)}</small><button class="secondary-button" data-load-saved="${index}">Load</button></div>`).join('') : '<div class="empty-inline">No saved scanner configurations.</div>';
    openListDialog('Saved scanner configurations', html);
    $('listDialogBody').querySelectorAll('[data-load-saved]').forEach(button => button.addEventListener('click', () => {
      applyRequest(items[Number(button.dataset.loadSaved)].request); $('listDialog').close(); banner(`Loaded saved scan: ${items[Number(button.dataset.loadSaved)].name}`);
    }));
  } catch (error) { banner(`Saved scans unavailable: ${error.message}`, 'bad'); }
}

async function showSnapshots() {
  try {
    const items = await api('/api/snapshots');
    const html = items.length ? items.map(item => `<div class="list-item"><strong>${escapeHtml(item.setup_id)} · ${escapeHtml(item.timeframe)}</strong><small>${escapeHtml(item.created_at)} · ${escapeHtml(item.provider)} · ${item.matched_count} matches · ${escapeHtml(item.status)}</small><button class="secondary-button" disabled>${escapeHtml(item.scan_id.slice(-10))}</button></div>`).join('') : '<div class="empty-inline">No scan history.</div>';
    openListDialog('Scan history', html);
  } catch (error) { banner(`History unavailable: ${error.message}`, 'bad'); }
}

function evidenceSummary(setupId) {
  const study = state.setupEvidence;
  if (!study?.available) return '<strong>No event study report found. Run apps/market_radar/research/setup_event_study.py.</strong>';
  const rows = study.setups[setupId];
  if (!rows) return `<strong>Not covered by run ${escapeHtml(study.run_id)} (daily setups only).</strong>`;
  const cells = Object.entries(rows).map(([h, r]) => `<tr><td>${escapeHtml(h)} bars</td><td><span class="dq-badge ${r.verdict === 'PASS' ? 'good' : 'warn'}">${escapeHtml(r.verdict)}</span></td><td>${r.holdout_event_dates ?? '-'}</td><td>${fmtPercent(r.holdout_mean_return)}</td><td>${fmtPercent(r.holdout_excess)}</td><td>${r.p_holm == null ? '-' : fmt(r.p_holm, 3)}</td></tr>`).join('');
  return `<table class="market-table"><thead><tr><th>Hold</th><th>Verdict</th><th>Holdout dates</th><th>Mean</th><th>vs baseline</th><th>Holm p</th></tr></thead><tbody>${cells}</tbody></table>
    <small class="near-miss-note">Run ${escapeHtml(study.run_id)} · ${study.universe_size} liquid US stocks · holdout from ${escapeHtml(study.holdout_start)} · ${(study.cost_per_side * 1e4).toFixed(0)} bps per side · overall ${escapeHtml(study.overall)}. ${escapeHtml(study.caveats.join(' '))}</small>`;
}

async function loadSetupEvidence() {
  try { state.setupEvidence = await api('/api/setup-evidence'); } catch { state.setupEvidence = null; }
}

function showSetupDefinition(setupId = $('setup').value) {
  const setup = state.setupMap.get(setupId);
  if (!setup) return;
  $('setupDialogTitle').textContent = setup.display_name;
  const members = setup.pack_members?.length ? setup.pack_members.map(id => state.setupMap.get(id)?.display_name || id).join(', ') : 'Single setup';
  $('setupDialogBody').innerHTML = `<div class="definition-grid">
    <div class="definition-card"><span>Setup ID</span><strong>${escapeHtml(setup.setup_id)}</strong></div><div class="definition-card"><span>Version</span><strong>${escapeHtml(setup.setup_version)}</strong></div>
    <div class="definition-card"><span>Category</span><strong>${escapeHtml(setup.category)}</strong></div><div class="definition-card"><span>Direction</span><strong>${escapeHtml(setup.directional)}</strong></div>
    <div class="definition-card"><span>Timeframes</span><strong>${escapeHtml(setup.supported_timeframes.join(', '))}</strong></div><div class="definition-card"><span>Required history</span><strong>${setup.required_history_bars} bars</strong></div>
    <div class="definition-card definition-wide"><span>Description</span><strong>${escapeHtml(setup.description)}</strong></div>
    <div class="definition-card definition-wide"><span>Quality score</span><strong>${escapeHtml(setup.quality_score_definition)}</strong></div>
    <div class="definition-card definition-wide"><span>Features</span><strong>${escapeHtml(setup.features.join(', '))}</strong></div>
    <div class="definition-card definition-wide"><span>Thresholds</span><pre class="evidence-json">${escapeHtml(JSON.stringify(setup.thresholds, null, 2))}</pre></div>
    <div class="definition-card definition-wide"><span>Pack members</span><strong>${escapeHtml(members)}</strong></div>
    <div class="definition-card definition-wide"><span>Out-of-sample event study</span>${evidenceSummary(setupId)}</div>
  </div>`;
  $('setupDialog').showModal();
}

async function refreshUniverse() {
  $('refreshUniverse').disabled = true;
  banner('Refreshing official Nasdaq Trader US symbol directory...');
  try {
    const result = await api('/api/universes/refresh', { method: 'POST', body: JSON.stringify({ universe_id: 'us_all' }), timeout: 25000 });
    banner(`US catalog refreshed: ${fmt(result.catalog_count, 0)} symbols · ${titleCase(result.source_status)}` + (result.warning ? ` · ${result.warning}` : ''), result.warning ? 'warn' : '');
    const option = [...$('universe').options].find(item => item.value === 'us_all');
    if (option) option.textContent = `US Listed Market (${fmtCompact(result.catalog_count)})`;
  } catch (error) { banner(`Catalog refresh failed: ${error.message}`, 'warn'); }
  finally { $('refreshUniverse').disabled = false; }
}

const PERCENT_KEY = /(^|_)(change|return|pct|distance|depth|breakout|advance|move)(_|$)/;

function formatEvidenceValue(value, key = '') {
  if (value == null) return '-';
  if (typeof value === 'number' && key === 'dollar_volume') return `$${fmtCompact(value)}`;
  if (typeof value === 'number' && PERCENT_KEY.test(key) && Math.abs(value) < 10) return fmtPercent(value);
  if (typeof value === 'number') return fmt(value, 4);
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (Array.isArray(value)) return value.map(item => (typeof item === 'number' ? fmt(item, 4) : String(item))).join(', ') || '-';
  if (typeof value === 'object') return Object.entries(value).map(([key, item]) => `${titleCase(key)} ${typeof item === 'number' ? fmt(item, 3) : item}`).join(' · ') || '-';
  return String(value);
}

function openWorkstation(row = state.selectedRow) {
  if (!row || (!state.result && !row.hot_list)) return;
  $('workstationTitle').textContent = `${row.symbol} · ${row.matched_setup_name}`;
  const cards = Object.entries(row.evidence || {}).filter(([, value]) => typeof value !== 'boolean').map(([keyName, value]) => `<div class="metric-card"><span>${escapeHtml(titleCase(keyName))}</span><strong>${escapeHtml(formatEvidenceValue(value, keyName))}</strong></div>`).join('');
  $('workstationBody').innerHTML = `<section class="workstation-chart"><div class="chart-wrap" id="workstationChart"><div id="workstationTooltip" class="chart-tooltip hidden"></div></div></section><aside class="workstation-detail"><span class="eyebrow">${escapeHtml(row.matched_setup_category)} · ${escapeHtml(row.setup_side)}</span><h3>${escapeHtml(row.symbol)} · Score ${fmt(row.setup_quality, 1)}</h3><p>${escapeHtml(row.explanation)}</p>${ruleList(row.evidence)}<div class="evidence-grid">${cards}</div><div class="deck-actions"><button class="ghost-button" id="workstationExport">Save chart PNG</button></div></aside>`;
  $('workstation').showModal();
  state.chart.workstation?.destroy();
  state.chart.workstation = new RadarChart($('workstationChart'), { onHover: (readout, position) => chartTooltip($('workstationTooltip'), readout, position) });
  state.chart.workstation.setOptions({ ...chartOptions(), visible: Math.max(Number(state.chart.settings.visible) || 140, 200) });
  if (state.chart.lastData) state.chart.workstation.setData(state.chart.lastData);
  $('workstationExport').addEventListener('click', () => exportChart(state.chart.workstation));
}

function switchAnalysisTab(tab) {
  document.querySelectorAll('.analysis-tabs button').forEach(button => {
    const active = button.dataset.tab === tab;
    button.classList.toggle('active', active); button.setAttribute('aria-selected', String(active));
  });
  state.activeTab = tab;
  ['chart', 'market', 'breadth', 'hotLists', 'watch', 'evidence', 'nearMiss', 'diagnostics'].forEach(name => $(`${name}Tab`).classList.toggle('active', name === tab));
  if (tab === 'breadth') { if (state.breadth) renderBreadthTab(); else loadGroups(); }
  if (tab === 'chart') requestAnimationFrame(() => state.chart?.instance.render());
  if (tab === 'market' && !state.market) loadMarket();
  if (tab === 'hotLists' && !state.hotLists) loadHotLists();
  if (tab === 'watch' && !state.watchLoading) { state.watchLoading = true; loadWatch().finally(() => { state.watchLoading = false; }); }
}

function buildCommands() {
  state.commandItems = [
    { label: 'Run current scan', detail: 'R', action: runScan },
    { label: 'Open Opportunity Radar', detail: 'Setup pack', action: () => applyPreset('opportunity') },
    { label: 'Open Daily Leaders preset', detail: 'Trend template', action: () => applyPreset('leaders') },
    { label: 'Open Contraction preset', detail: 'Squeeze', action: () => applyPreset('contraction') },
    { label: 'Open VSA preset', detail: 'Spring', action: () => applyPreset('vsa') },
    { label: 'Open Base Patterns preset', detail: 'VCP', action: () => applyPreset('bases') },
    { label: 'Open RS Leaders preset', detail: 'whole-market RS rating >= 80', action: () => applyPreset('rsLeaders') },
    { label: 'Show near misses', detail: 'Failed rules', action: () => switchAnalysisTab('nearMiss') },
    { label: 'Show market, sectors and industries', detail: 'Regime · RRG', action: () => switchAnalysisTab('market') },
    { label: 'Show watchlists and alerts', detail: 'Watch', action: () => switchAnalysisTab('watch') },
    { label: 'Add selected symbol to watchlist', detail: '☆', action: () => toggleWatchSelected() },
    { label: 'Show setup definition', detail: $('setup').value, action: () => showSetupDefinition() },
    { label: 'Show saved scans', detail: 'Presets', action: showSavedScans },
    { label: 'Show scan history', detail: 'Snapshots', action: showSnapshots },
    { label: 'Export algotds handoff', detail: 'SHA-256 bundle', action: exportBundle },
    { label: 'Refresh US market catalog', detail: 'Nasdaq Trader', action: refreshUniverse },
    { label: 'Toggle compact density', detail: 'Layout', action: toggleDensity },
  ];
}

function renderCommands(query = '') {
  const normalized = query.trim().toLowerCase();
  const items = state.commandItems.filter(item => !normalized || `${item.label} ${item.detail}`.toLowerCase().includes(normalized));
  $('commandList').innerHTML = items.map((item, index) => `<button class="command-item${index === 0 ? ' active' : ''}" data-command-index="${state.commandItems.indexOf(item)}"><span>${escapeHtml(item.label)}</span><small>${escapeHtml(item.detail)}</small></button>`).join('') || '<div class="empty-inline">No command found.</div>';
  $('commandList').querySelectorAll('[data-command-index]').forEach(button => button.addEventListener('click', () => executeCommand(Number(button.dataset.commandIndex))));
}

function openCommandPalette() {
  renderCommands('');
  $('commandSearch').value = '';
  $('commandDialog').showModal();
  setTimeout(() => $('commandSearch').focus(), 0);
}

function executeCommand(index) {
  const item = state.commandItems[index];
  if (!item) return;
  $('commandDialog').close(); item.action();
}

function toggleDensity() {
  const html = document.documentElement;
  html.dataset.density = html.dataset.density === 'compact' ? 'comfortable' : 'compact';
  storageSet('market-radar-density', html.dataset.density);
}

function bindEvents() {
  $('setup').addEventListener('change', () => selectSetup($('setup').value));
  $('setupSearch').addEventListener('input', renderSetupLibrary);
  $('timeframeButtons').addEventListener('click', event => { const button = event.target.closest('button[data-value]'); if (button && !button.disabled) toggleTimeframe(button.dataset.value); });
  $('setupMultiBody').addEventListener('change', () => { syncSetupMultiSummary(); updateTimeframeCompatibility(); });
  $('setupMultiAll').addEventListener('click', () => { document.querySelectorAll('#setupMultiBody input').forEach(input => { input.checked = true; }); syncSetupMultiSummary(); updateTimeframeCompatibility(); });
  $('setupMultiNone').addEventListener('click', () => { document.querySelectorAll('#setupMultiBody input').forEach(input => { input.checked = false; }); syncSetupMultiSummary(); updateTimeframeCompatibility(); });
  $('quickPresets').addEventListener('click', event => { const button = event.target.closest('[data-preset]'); if (button) applyPreset(button.dataset.preset); });
  $('run').addEventListener('click', runScan); $('cancel').addEventListener('click', cancelScan); $('export').addEventListener('click', exportBundle);
  $('saveScan').addEventListener('click', saveScan); $('savedScans').addEventListener('click', showSavedScans); $('snapshots').addEventListener('click', showSnapshots);
  $('refreshUniverse').addEventListener('click', refreshUniverse); $('setupDetailsButton').addEventListener('click', () => showSetupDefinition());
  $('openWorkstation').addEventListener('click', () => openWorkstation()); $('commandPaletteButton').addEventListener('click', openCommandPalette);
  $('densityToggle').addEventListener('click', toggleDensity);
  $('themeToggle').addEventListener('click', () => applyTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'));
  $('liveQuotes').addEventListener('click', () => { $('liveQuotes').setAttribute('aria-pressed', String(!liveGridOn())); scheduleLiveGrid(); });
  $('autoRescan').addEventListener('change', scheduleLiveGrid);
  bindChartControls();
  $('marketContent').addEventListener('click', onMarketClick);
  $('marketContent').addEventListener('click', event => { if (event.target.closest('[data-open-breadth]')) switchAnalysisTab('breadth'); });
  $('marketContent').addEventListener('keydown', event => { if (event.key === 'Enter' && event.target.closest('[data-etf]')) onMarketClick(event); });
  $('marketRefresh').addEventListener('click', () => loadMarket(true));
  $('hotListRefresh').addEventListener('click', () => loadHotLists());
  $('hotListLimit').addEventListener('change', () => loadHotLists());
  $('hotListsContent').addEventListener('click', event => {
    const target = event.target.closest('[data-open-list]');
    if (target) openHotListInGrid(target.dataset.openList, target.dataset.openSymbol);
  });
  bindHotGrid();
  $('breadthRefresh').addEventListener('click', () => loadGroups());
  $('kpiBreadthCard').addEventListener('click', () => switchAnalysisTab('breadth'));
  $('kpiBreadthCard').addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); switchAnalysisTab('breadth'); } });
  $('watchContent').addEventListener('click', onWatchClick);
  $('watchContent').addEventListener('submit', onWatchSubmit);
  $('watchToggle').addEventListener('click', () => toggleWatchSelected().catch(error => banner(error.message, 'bad')));
  $('quickAlert').addEventListener('click', quickAlertSelected);
  $('columnChooserBody').addEventListener('change', event => {
    const hidden = hiddenColumns();
    if (event.target.checked) hidden.delete(event.target.value); else hidden.add(event.target.value);
    storageSet(HIDDEN_COLS_KEY, JSON.stringify([...hidden]));
    applyColumnVisibility();
  });
  $('columnPreset').addEventListener('change', event => { if (event.target.value) applyColumnPreset(event.target.value); });
  applyColumnVisibility(); $('sidebarToggle').addEventListener('click', () => $('setupSidebar').classList.toggle('open'));
  $('rowSearch').addEventListener('input', () => { state.rowFilter = $('rowSearch').value.trim(); state.page = 1; renderRows(); if (liveGridOn()) restartStream(); });
  $('prevPage').addEventListener('click', () => { state.page = Math.max(1, state.page - 1); renderRows(); if ($('liveQuotes').getAttribute('aria-pressed') === 'true') refreshQuotes(); });
  $('nextPage').addEventListener('click', () => { state.page += 1; renderRows(); if ($('liveQuotes').getAttribute('aria-pressed') === 'true') refreshQuotes(); });
  $('radarTable').querySelector('thead').addEventListener('click', event => {
    const header = event.target.closest('th[data-sort]'); if (!header || header.dataset.sort === 'rank') return;
    const key = header.dataset.sort; state.rowSort = { key, direction: state.rowSort.key === key && state.rowSort.direction === 'desc' ? 'asc' : 'desc' }; state.page = 1; renderRows();
  });
  document.querySelectorAll('.analysis-tabs button').forEach(button => button.addEventListener('click', () => switchAnalysisTab(button.dataset.tab)));
  document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => $(button.dataset.close).close()));
  $('commandSearch').addEventListener('input', () => renderCommands($('commandSearch').value));
  $('commandSearch').addEventListener('keydown', event => {
    const buttons = [...$('commandList').querySelectorAll('.command-item')]; if (!buttons.length) return;
    let index = buttons.findIndex(button => button.classList.contains('active')); if (index < 0) index = 0;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); buttons[index].classList.remove('active'); index = event.key === 'ArrowDown' ? Math.min(index + 1, buttons.length - 1) : Math.max(index - 1, 0); buttons[index].classList.add('active'); buttons[index].scrollIntoView({ block: 'nearest' }); }
    if (event.key === 'Enter') { event.preventDefault(); buttons[index].click(); }
  });
  document.addEventListener('keydown', event => {
    const typing = ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName);
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); openCommandPalette(); return; }
    if (!typing && event.key.toLowerCase() === 'r') { event.preventDefault(); runScan(); }
    if (!typing && event.key === 'Enter' && state.selectedRow && !document.querySelector('dialog[open]')) openWorkstation();
    if (event.key === 'Escape') $('setupSidebar').classList.remove('open');
  });
}

const savedDensity = storageGet('market-radar-density');
if (savedDensity) document.documentElement.dataset.density = savedDensity;
applyTheme(storageGet('market-radar-theme') || (window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark'));
$('liveQuotes').setAttribute('aria-pressed', storageGet('market-radar-live-quotes') === 'true' ? 'true' : 'false');
$('autoRescan').value = storageGet('market-radar-auto-rescan') || '0';
bindEvents();
init();
