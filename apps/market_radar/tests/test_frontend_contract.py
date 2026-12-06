from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        cls.chart = (ROOT / "frontend" / "chart.js").read_text(encoding="utf-8")
        cls.css = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
        cls.html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    def test_chart_exposes_professional_ohlcv_readout(self):
        for marker in ("drawCrosshair", "drawLegend", "FORMING BAR", "is_partial_bar", "exportPng"):
            self.assertIn(marker, self.chart)
        for marker in ("Volume ${fmtCompact(bar.volume)}", "Range ${fmtPrice(range)}", "Return ${fmtPercent(barReturn)}"):
            self.assertIn(marker, self.app)
        self.assertIn("price in US dollars and volume in shares", self.html)
        self.assertLess(self.html.index('src="/chart.js"'), self.html.index('src="/app.js"'))

    def test_chart_controls_are_wired(self):
        for element_id in ("chartTimeframes", "chartRange", "chartType", "chartScale", "chartIndicatorsButton", "chartIndicatorsPanel", "chartLive", "chartLiveInterval", "chartExport", "chartHost", "themeToggle", "liveQuotes", "autoRescan", "marketContent", "marketRefresh", "regimePill", "streamStatus", "chartFreshness"):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)
                self.assertIn(f"$('{element_id}')", self.app)
        for endpoint in ("/api/chart?", "/api/signals?", "/api/stream?", "/api/market", "/api/setup-evidence", "new EventSource("):
            self.assertIn(endpoint, self.app)

    def test_breadth_tab_and_kpi_card_are_wired(self):
        for element_id in ("breadthContent", "breadthRefresh", "kpiBreadthCard", "kpiBreadthSpark"):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)
                self.assertIn(f"$('{element_id}')", self.app)
        self.assertIn('data-tab="breadth"', self.html)
        self.assertIn("/api/breadth", self.app)

    def test_hot_lists_tab_is_wired_to_the_snapshot_endpoint(self):
        # The price/liquidity filters moved to the grid's Hot lists bar and apply to both views.
        for element_id in ("hotListsContent", "hotListRefresh", "hotListLimit", "hotGridMinPrice", "hotGridMinDollar",
                           "hotGridList", "hotGridLimit", "hotGridDerivatives", "hotRows", "hotHead",
                           "hotGridScan", "hotGridScanTf"):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)
                self.assertIn(f"$('{element_id}')", self.app)
        self.assertIn('id="hotListsTab"', self.html)  # resolved dynamically as `${name}Tab`
        self.assertIn("'hotLists'", self.app)
        self.assertIn('data-tab="hotLists"', self.html)
        self.assertIn("/api/hotlists?", self.app)
        self.assertIn("/api/hotlists/${", self.app)  # one list, full rows, for the grid
        self.assertIn('id="gridSource"', self.html)
        self.assertIn("#gridSource button", self.app)
        # A capability-gated list is NO DATA, not an empty result: the panel must show
        # unavailable lists with their reason rather than hiding them.
        self.assertIn("missing_capabilities", self.app)
        self.assertIn("Unavailable on this snapshot", self.app)
        # "Intraday setups" scans the grid's own symbols, which only a `universe` object can carry,
        # with setup ids that must exist in the catalog.
        self.assertIn("universe: { universe_id: 'us_all', symbols }", self.app)
        from backend.setups import SETUPS
        import re
        listed = re.search(r"INTRADAY_TREND_SETUPS = \[([^\]]+)\]", self.app).group(1)
        for setup_id in re.findall(r"'([a-z_]+)'", listed):
            self.assertIn(setup_id, SETUPS)

    def test_charts_and_streams_use_the_rows_own_timeframe_not_the_scan_label(self):
        # A multi-timeframe result's `timeframe` is a display label ("1h+1d") that no
        # chart or stream endpoint accepts; reading it made the chart fail to load for
        # every row of a multi-timeframe scan. Only the helper may read it, as a fallback.
        import re

        self.assertIn("function rowTimeframe(", self.app)
        reads = re.findall(r"state\.result\??\.timeframe", self.app)
        self.assertEqual(len(reads), 1, "only rowTimeframe() may read the result-level timeframe")
        # Rows are selected by symbol AND timeframe: one symbol can appear once per leg.
        self.assertIn("function rowKey(", self.app)
        self.assertIn("state.selectedRowKey", self.app)
        # The timeframe column only carries information when a scan ran several legs.
        self.assertIn("classList.toggle('single-tf', !result.multi_timeframe)", self.app)
        self.assertIn('data-col="tf"', self.html)

    def test_optional_request_fields_are_gated_on_what_the_running_backend_accepts(self):
        # A page is served from disk, but the backend only reloads Python on restart, so a
        # newer page can meet an older process. Sending new fields blindly failed the scan
        # with "unknown request fields: ['setup_ids', 'timeframes']"; version numbers do
        # not catch it, because a stale process reports the same version.
        self.assertIn("function backendAccepts(", self.app)
        self.assertIn("request_capabilities", self.app)
        self.assertIn("backendAccepts('setup_ids')", self.app)
        self.assertIn("backendAccepts('timeframes')", self.app)

    def test_multi_setup_and_multi_timeframe_selection_is_wired(self):
        for element_id in ("setupMulti", "setupMultiBody", "setupMultiSummary", "setupMultiAll", "setupMultiNone"):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn("$('setupMultiBody')", self.app)
        # The request must carry the multi-selection, not silently scan one setup.
        self.assertIn("setup_ids: setupIds", self.app)
        self.assertIn("timeframes", self.app)
        # Timeframe buttons toggle rather than single-select, and never reach zero.
        self.assertIn("function toggleTimeframe(", self.app)
        self.assertIn("toggleTimeframe(button.dataset.value)", self.app)
        # A pack cannot nest inside a pack, so packs are excluded from the chooser.
        self.assertIn("pack_members", self.app)

    def test_column_layouts_come_from_config_not_a_second_hardcoded_list(self):
        # configs/column_presets.json was dead config for months. The UI must read the
        # served presets, so adding a layout stays a config edit.
        self.assertIn('id="columnPreset"', self.html)
        self.assertIn("$('columnPreset')", self.app)
        self.assertIn("state.config?.column_presets", self.app)
        self.assertNotIn("const COLUMN_PRESETS", self.app)

    def test_snapshot_percentages_are_not_formatted_with_the_scan_row_helper(self):
        # FeatureSnapshot reports *_pct in percent POINTS; fmtPercent/pct multiply by 100
        # for scan rows, which rendered a real +374.13% gainer as "+37412.59%".
        self.assertIn("function pctPoints(", self.app)
        hot_list_formats = self.app[self.app.index("const HOT_LIST_VALUE_FORMAT"):self.app.index("async function loadHotLists")]
        for field in ("change_pct", "gap_pct", "from_open_pct"):
            with self.subTest(field=field):
                self.assertIn(f"{field}: pctPoints", hot_list_formats)
        self.assertNotIn("pct(v, 2)", hot_list_formats)

    def test_chart_freshness_state_is_rendered_not_just_the_provider_label(self):
        # P0 regression: the chart header must show the COMPUTED freshness state
        # (backend/market_calendar.py::freshness_state), not only the old hardcoded
        # per-provider label string -- that distinction is what makes "1D correctly
        # shows yesterday's close during today's session" visibly different from real
        # staleness instead of looking like the same thing.
        self.assertIn("chart.freshness_state", self.app)
        self.assertIn("setStatusPill('chartFreshness'", self.app)

    def test_every_catalog_indicator_is_rendered(self):
        start = self.chart.index("const PANES = {")
        panes = self.chart[start:self.chart.index("};", start)]
        for pane_id in ("volume", "rsi", "macd", "stoch", "adx", "atr", "mfi", "obv", "rvol", "rs"):
            self.assertIn(f"{pane_id}: {{", panes)
            self.assertIn(f"if (id === '{pane_id}')", self.chart)

    def test_financial_semantics_use_canonical_tokens(self):
        for marker in ("--positive:#26a69a", "--negative:#ef5350", "--warning:#d29922", "--info:#58a6ff", "--font-mono", 'html[data-theme="light"]', "--chart-bg"):
            self.assertIn(marker, self.css)
        self.assertNotIn("#00ff00", self.css.lower())
        self.assertNotIn("#ff0000", self.css.lower())
        self.assertIn("prefers-reduced-motion", self.css)

    def test_analytical_chart_has_no_animation(self):
        render = self.chart[self.chart.index("    render() {"):self.chart.index("    levelList() {")]
        self.assertNotIn("requestAnimationFrame", render)
        self.assertNotIn("transition", render)

    def test_no_remote_assets_or_dynamic_code(self):
        for text in (self.app, self.chart, self.html):
            self.assertNotIn("http://", text.replace("http://127.0.0.1", ""))
            self.assertNotIn("https://", text)
            self.assertNotIn("eval(", text)
            self.assertNotIn("new Function", text)

    def test_frontend_version_matches_release(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertIn(f"const FRONTEND_VERSION = '{version}';", self.app)

    def test_no_inline_style_attributes_under_csp(self):
        # style-src 'self' blocks style="" attributes, including ones injected through innerHTML.
        for name, text in (("app.js", self.app), ("chart.js", self.chart), ("index.html", self.html)):
            with self.subTest(file=name):
                self.assertNotIn('style="', text)
                self.assertNotIn("<style", text)


if __name__ == "__main__":
    unittest.main()
