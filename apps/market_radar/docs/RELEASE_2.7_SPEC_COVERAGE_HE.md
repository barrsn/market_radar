# Market Radar 2.7 — התאמת תיעוד וכיסוי מפרט (P0)

תאריך: 2026-09-17. מסמך זה חי — הוא מתעדכן בכל שלב (phase) של עבודת ה-scanner-rebuild הנוכחית ולא נכתב פעם אחת בסוף. השלב הראשון (P0: תיעוד וחוזה) הושלם ומאומת; שאר השלבים (P1/P2) רשומים כאן כפערים מפורשים, לא כטענות.

## מה נמצא לא עקבי, ותוקן (P0)

| סתירה | לפני | אחרי | אימות |
|---|---|---|---|
| README טוען "אין broker connection" | `README.md:133` "אין broker connection" | הוחלף בתיאור מדויק: קריאה בלבד, Alpaca, ללא order/position/account endpoint | `tests/test_docs_generated.py::test_readme_does_not_claim_no_broker_connection` |
| מספר setups בתיעוד מול קוד | README אמר "18 הגדרות" עם רשימה ידנית; `docs/SCANNER_CATALOG.md` היה חסר 8 setups (VSA test/shakeout/climax/effort-vs-result, VCP family, patterns.py כולו) | קוד = 39 setups. `docs/SCANNER_CATALOG.md` נוצר עכשיו אוטומטית מ-`backend/setups.py` דרך `tools/generate_setup_catalog.py`; README מפנה למספר הזה בלבד | `tests/test_docs_generated.py::test_scanner_catalog_md_matches_the_registry`, `test_readme_setup_count_matches_the_registry` |
| LICENSES.md לא הזכיר Alpaca | ריק לגמרי מ-Alpaca/broker | נוסף סעיף: scope (נתוני שוק בלבד), `ws_client.py` הוא מימוש עצמאי (לא Alpaca SDK), ו-`secrets_store.py` הוא DPAPI דרך `ctypes` בלבד | `test_licenses_md_documents_alpaca` |
| הפרדה בין מגבלת ספק לבין מגבלה פנימית | `FEED_SYMBOL_LIMIT = {"iex": 30, "sip": 1000}` הוצג כרשימה אחת בלי הבחנה | `PROVIDER_CAPABILITIES` (ב-`backend/server.py`) מפריד עכשיו `provider_limits` (עובדה על הספק, למשל iex=30 סימבולים זו מגבלת Alpaca עצמה) מ-`internal_safety_caps` (החלטה שלנו, למשל sip=1000 — Alpaca לא מגבילה שם, זו מגבלה פנימית לביצועים). `FEED_SYMBOL_LIMIT_KIND` ב-`broker_alpaca.py` מתייג כל ערך | `/api/status` -> `data.capabilities.alpaca` |

## מה קיים היום ב-2.7.0 (מאומת, לא טענה)

- 39 setups גרסתיים, כולם בקטלוג המנוצר.
- ספקי נתונים: `demo`, `local`, `yahoo`, `nasdaq` (fallback ציטוטים), `tvremix`, `alpaca` (קריאה בלבד).
- זרם SSE (`/api/stream`) לציטוטים ולנר המתהווה, `broker_streaming`/`broker_rest`/`live`/`idle`/`degraded`/`quotes_fallback`/`demo` כמצבי `data.state`.
- אחסון מפתחות מוצפן (DPAPI) עם נפילה חזרה למשתני סביבה.
- רשימות מעקב והתראות (SQLite), הקשר שוק (regime, RRG, breadth, industries), 172 בדיקות יחידה (ראו "בדיקות" למטה לפירוט שני ה-interpreters).

## שלב 2 (2.8): backend מואץ אופציונלי + הוצאת ה-prefilter מלולאת Python (P0/P1)

מודול חדש `backend/accel/` (Polars, מזוהה רק כשכבר מותקן ב-interpreter הפעיל — algotds; לעולם לא `pip install`, ולעולם לא תלות ב-standalone mode). `backend/feature_store.py` הוא ה-dispatcher היחיד; `backend/scanner.py::_prepare_symbols` קורא לו במקום הלולאה שהייתה מוטבעת שם (הוסרה גם `ScanEngine._prefilter_score` — כפולה, לא בשימוש בשום מקום אחר).

**הוכחת parity דטרמיניסטי** (`tests/test_feature_store_parity.py`, 5 בדיקות, כולל edge cases: ערכים חסרים, avg_volume=0, quote_type ריק, שוויון ניקוד/סימבול לצורך tie-break): נבדק בפועל תחת algotds (Polars 1.32.3 מותקן שם) — לא רק תחת bare interpreter שבו הבדיקות המשתמשות ב-Polars מדלגות. תחת algotds כל 5 הבדיקות **רצות בפועל ועוברות** (לא skip). בחירה/סדר/סיבות דחייה תואמים בדיוק בין stdlib ל-Polars בכל `prefilter_hint`.

**ממצא מדידה (לא הנחה)** — `tools/bench_prefilter.py`, מריץ 7 חזרות לכל גודל, תחת algotds:

| n symbols | לולאה ישנה (inline) | feature_store(stdlib) | feature_store(polars) | polars מול stdlib |
|---|---|---|---|---|
| 500 | 0.39ms | 0.41ms | 8.42ms | **20.7x איטי יותר** |
| 3,000 | 5.70ms | 6.71ms | 15.84ms | **2.36x איטי יותר** |
| 13,000 | 14.69ms | 11.03ms | 36.29ms | **3.29x איטי יותר** |

Polars **איטי יותר**, לא מהיר יותר, בכל סקאלה שנבדקה עד 13,000 סימבולים — בניית DataFrame מ-list-of-dicts פייתוני ופירוקו חזרה עולה יותר מהרווח הווקטורי בעמודת ניקוד יחידה. זו הסיבה ש-`rank_and_filter_quotes(..., backend="auto")` **נשאר על stdlib כברירת מחדל**, גם כש-Polars זמין — נקבע ע"פ מדידה, לא הנחה, בהתאם לדרישה המפורשת "reach for NumPy/Numba only where a benchmark proves the stdlib path is the bottleneck" (אותו עיקרון חל גם על Polars). `backend="polars"` נשאר נגיש במפורש (נבדק ע"י test parity), ורלוונטי לכשה-feature store יחזיק snapshot רב-עמודות (SMA/RSI/MACD/ATR%/RVOL/rank) שנבנה פעם אחת ומסונן פעמים רבות — שם עלות ההמרה מתפזרת על הרבה עמודות במקום אחת.

בדיקת הרגרסיה הקיימת (סריקה חמה קטנה) לא נבדקה כאן מחדש כי לא נגעו ב-scope שלה; `tools/bench_prefilter.py` הוא כלי נפרד, לא קשור ל-warm-scan budget הקיים.

## מטריצת כיסוי מפרט v4 (A00-A52) — מעודכן

| תחום | סטטוס | הערה |
|---|---|---|
| A05 ספקים | חלקי | יש provider_limits/internal_safety_caps מובחנים עכשיו (P0). אין עדיין Provider interface מאוחד/ProviderCapabilities טיפוסי בקוד (מתוכנן ב-P1 data contract). |
| A12 Non-time bars | לא בוצע | Renko/range/volume/dollar/imbalance bars לא קיימים. |
| A20 P&F | לא בוצע | הפניה עיצובית מ-`market_radar_professional_source` (React reference, לא לשכפל קוד) נקלטה: box-method controls, double-top/bottom, targets. עדיין לא ממומש. |
| A23 Watchlists | הושלם חלקית | קיימות רשימות פשוטות; אין smart list (dynamic query) עדיין. |
| A24 Alerts | הושלם חלקית | קיימים price/change alerts עם cooldown; אין Telegram/webhook, אין quiet-hours. |
| A25 API/WS | חלקי | SSE קיים; אין WebSocket דו-כיווני מלא לפי המפרט (partial candle כ"open" labelled, backpressure מפורש). ראו פערי P0 real-time pipeline למטה. |
| A27 Chart | הושלם ברובו | Canvas engine, מחווני מדדים, סמנים, forming bar. |
| A29 ביצועים | חלקי | מדידה ראשונה אמיתית בוצעה (`tools/bench_prefilter.py`, טבלה למעלה) על ה-prefilter בלבד — הראתה ש-Polars איטי יותר שם, לא מהיר יותר. אין עדיין benchmark harness מלא עם p50/p95/p99 על שאר השלבים (fetch/indicators/render) או על התרחישים הנדרשים (cold/warm/10% missing/rate-limit/disconnect). |
| A37-A40 RadarScreen/thinkorswim/SIP/Live Radar | לא בוצע | State machine (DISCOVERED..EXPIRED), SIP score components, time-of-day RVOL (הנוסחה הנכונה כבר קיימת ב-`backend/intraday.py::time_of_day_rvol`) — קיים החלק המתמטי, לא ה-state machine כולו. |
| A43 Microstructure | לא בוצע | תלוי בפיד SIP/NBBO; iex לא מספק depth/imbalance אמיתיים. |
| A48 AI Security/MCP | חלקי | `AGENTS.md` מגדיר גבולות; אין permission matrix פורמלי מתועד בנפרד. |

## פערים מפורשים (לא הבטחות) לפי סדר עדיפות המשתמש

**P0 שנותר:**
- Data contract מאוחד (SymbolMaster/QuoteSnapshot/TradeEvent/Bar/FeatureSnapshot/MarketContextSnapshot/ProviderHealth/ClassificationSnapshot) — טרם נבנה כמודול נפרד; כרגע כל רכיב מגדיר צורה משלו (`Bar` dataclass קיים ב-`backend/schemas.py`, אבל לא שאר הטיפוסים).
- Real-time pipeline hardening: backpressure מפורש/coalescing ל-100-250ms, dedup/out-of-order, heartbeat/stall detection, bar revisions/corrections, LULD/halt events, reconnect gap reconciliation — כרגע יש reconnect עם exponential backoff (`AlpacaStream._run`), אבל לא jitter, לא coalescing, לא heartbeat detection.
- Secret isolation ברמת שירות Windows נפרד (`MarketRadarFeedSvc` תחת חשבון ייעודי) — לא בוצע. זה דורש הרשאות admin להקמת חשבון/שירות Windows, שאינן בידי סוכן קוד. התיעוד ההוגן: DPAPI תחת אותו חשבון Windows לא מבודד מקוד שרץ תחת אותו חשבון (כולל סוכן קוד עם גישת shell). זה כבר מתועד ב-`backend/secrets_store.py` ו-`docs/ARCHITECTURE.md`.

**P1 שנותר:**
- Feature store: רק ה-prefilter (ניקוד/סינון/מיון חוצה-חתך) הוצא מהלולאה עד כה (P0/2.8, ראו סעיף "שלב 2" למעלה) — ומדד הראה ש-Polars לא משתלם שם. **עדיין לא ממומש**: SMA/EMA state, RSI/ADX/MACD, ATR%, RVOL, gap, performance, market/sector/industry RS, rank, pattern flags, freshness/quality כ-snapshot אחיד ב-Polars Lazy, ולא compile של ה-Scan DSL הקיים (`backend/filters.py`) לביטויי Polars. זה בדיוק המקום שבו expected ש-Polars ינצח (many columns, once-per-cycle build) — טרם נמדד כי טרם נבנה.
- אחסון Parquet מחיצתי עם partition pruning, ל-history מואץ.
- Model registry + ביקורת verdict קיימים (כל המודלים במאגר הם RESEARCH_ONLY נכון להיום — ראו [[market-radar-setup-event-study-fail]] בזיכרון).
- Stocks-in-Play (A39) כקומפוננטות שקופות.
- Live Radar state machine (A40).

**P2 שנותר:**
- וירטואליזציה של הטבלה, column pinning/grouping, layouts שמורים.
- Market heatmap, P&F view, sector→industry drill-down UI.
- Data Status panel ייעודי (provider/feed/freshness/queue-depth/rate-limit במקום אחד).

## ארכיונים שנבדקו

| ארכיון | נמצא? | שימוש |
|---|---|---|
| market_radar_complete_prompt_system_v4_skills_spec | כן (מסבב קודם) | מפרט A00-A52, נסקר בעבר |
| OpenTerminalUI | כן (מסבב קודם) | Alpaca adapter, streaming, watchlist/alert UX — כבר מומש חלקית |
| PKScreener | כן (מסבב קודם) | אינדיקטורים עצמאיים, כבר מומשו (Aroon/Ichimoku/PSAR/Stage) |
| stock-screener | כן (מסבב קודם) | Cup-with-handle, stage analysis, VCP — כבר מומשו |
| scanner_workspace_improved | **לא נמצא** בשום מקום נגיש (לא ב-Downloads, לא בדיסק) | לא ניתן היה לסקור — מדווח כפער, לא מומצא |
| market_radar_professional_source | כן (`market_radar_professional_source_2026-07-29.zip`) | React reference — **קונספט עיצוב בלבד, לא קוד**: P&F view, breadth dashboard, heatmap, RRG, technical-rank breakdown, watchlists, top-down workstation, symbol workstation (8 טאבים). נסקר, טרם ממומש ב-UI הנוכחי. |

## בדיקות

נבדק תחת שני interpreters, בכוונה — כדי שבדיקות ה-parity שדורשות Polars ירוצו בפועל ולא רק ידלגו:

- `python -m unittest discover -s tests` (bare interpreter, ללא Polars) — 172 עברו, 5 דילוגים (4 מבדיקות ה-parity + בדיקת דפדפן opt-in).
- `C:\conda_envs\algotds\python.exe -m unittest discover -s tests` (algotds, עם Polars 1.32.3) — 172 עברו, דילוג יחיד (רק בדיקת דפדפן opt-in; בדיקות ה-parity רצות ועוברות בפועל, לא מדלגות).
- `python tools/verify_contract.py` — לפני regeneration המניפסט הכשל היחיד שדווח היה checksum mismatch (צפוי; **אין** כשל מסוג forbidden-import/pattern, כלומר הגבול `backend/accel/` נאכף נכון). לאחר `python tools/verify_contract.py --write-manifest`: `PASS zero-install contract and source checksums; 114 files verified`.
- `powershell -ExecutionPolicy Bypass -File verify.ps1` — `OK (skipped=1)` על 172 בדיקות (algotds) ואז `PASS zero-install contract and source checksums; 114 files verified`.
