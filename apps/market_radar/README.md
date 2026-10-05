# Market Radar Professional 2.7 - Zero Install

אפליקציית סריקה עצמאית תחת `apps/market_radar`, המיועדת להשתלב עם `algotds` דרך JSON artifacts בלבד.

## הפעלה ב-Windows

```powershell
apps\market_radar\run.ps1
```

מצב אופליין כפוי:

```powershell
apps\market_radar\run.ps1 -Demo
```

עצירה בטוחה:

```powershell
apps\market_radar\stop.ps1
```

אימות מלא:

```powershell
apps\market_radar\verify.ps1
```

כתובת ברירת מחדל: `http://127.0.0.1:8765`.

## Zero Install

בזמן ריצה אין צורך ב:

- pip או חבילות Python חיצוניות
- venv
- Node, npm או Bun
- Docker
- build או compilation
- הרשאות Administrator
- שינוי סביבת `algotds`

ה-Backend משתמש ב-Python Standard Library בלבד. ה-Frontend הוא HTML/CSS/JavaScript סטטי עם Canvas OHLCV מקומי.

## סריקת השוק האמריקאי

### Auto / Yahoo - Full-Market Two-Stage

1. טעינת קטלוג US Listed הרשמי אל cache חיצוני.
2. quote sweep רוחבי לכל הקטלוג בבקשות batch.
3. סינון price, average volume, dollar volume ו-instrument type.
4. דירוג deterministic לפי סוג ה-setup.
5. הורדת OHLCV מלא רק ל-shortlist מוגבל.
6. חישוב setup מדויק ללא lookahead.

המערכת מציגה בנפרד:

- `catalog_count`
- `prefiltered_count`
- `selected_count`
- `scanned_count`
- `market_coverage_ratio`
- `coverage_ratio`

Two-stage אינו טוען שכל סימבול עבר חישוב OHLCV מלא. ההבחנה גלויה ב-UI וב-export.

### Local Direct - Full Detailed Scan

כאשר `ALGOTDS_MARKET_DATA` מצביע על תיקיית bars מקומית, ניתן לבצע סריקת OHLCV מלאה לכל הסימבולים הזמינים, עד 10,000 סימבולים. אין import של `algotds` ואין שינוי בסביבה שלו.

### Local Two-Stage

כאשר קיימים bars מקומיים וגם `quotes.json`, `market_snapshot.json` או `snapshot.json`, הסורק מבצע prefilter מקומי ללא רשת ולאחר מכן setup evaluation מפורט.

### Automatic Demo Fallback

אם בקשת `Auto` אינה מצליחה לקבל אף תוצאת Live, הסורק מריץ Demo deterministic תחת אותו `scan_id`. ה-fallback מסומן ב-result, ב-banner, ב-provider וב-provenance. Demo לעולם אינו מסומן research eligible.

## Setup Catalog

הגרסה כוללת 39 setup גרסתיים (מספר זה נוצר מ-`backend/setups.py`, לא נשמר ידנית — `tools/generate_setup_catalog.py` מעדכן את `docs/SCANNER_CATALOG.md` ובדיקה שומרת שהם לא יסטו). הרשימה המלאה עם קטגוריה, כיוון, טיימפריים והגדרה מדויקת: `docs/SCANNER_CATALOG.md`.

`setup_quality` הוא תמיד `heuristic_score`. הוא אינו probability, confidence, expected return או הוראת מסחר.

## נתוני ברוקר (Alpaca, לקריאה בלבד)

Market Radar יכול להתחבר ל-Alpaca לנתוני שוק בזמן אמת: היסטוריית נרות, ציטוטים וזרם WebSocket. זו גישה **לקריאה בלבד** — אין endpoint של הזמנה, פוזיציה או חשבון בקוד, ו-`tools/verify_contract.py` חוסם אותם במפורש. המפתחות נשמרים מוצפנים עם Windows DPAPI (`python -m backend.secrets_store set alpaca`, מריצים בעצמכם) או כמשתני סביבה כגיבוי — לעולם לא בריפו, ביומן או בתשובת API. פרטים: `docs/ARCHITECTURE.md`.

## ממשק

- Setup Library מחולקת לקטגוריות
- presets ל-Opportunity, Leaders, Contraction ו-VSA
- Radar Grid עם stable sorting, filtering ו-pagination
- Canvas OHLCV עם volume, EMA20, EMA50 ו-decision marker
- Evidence ו-Diagnostics
- Symbol Workstation
- Command Palette עם `Ctrl+K`
- Saved Scans ו-History
- keyboard navigation ו-focus גלוי
- מצבי Demo, partial, stale, provider unavailable, rate limited ו-cancelled

## Runtime

כל state נשמר רק תחת:

```text
%LOCALAPPDATA%\algotds\market_radar\
  cache\
  logs\
  snapshots\
  database\
```

לא נוצרים `.venv`, `node_modules`, database או cache בתוך הריפו.

## גבולות מחקר

- ברוקר (Alpaca) מחובר לנתוני שוק בלבד, לקריאה בלבד — לא לביצוע. ראו "נתוני ברוקר" למטה.
- אין credentials בדפדפן, בלוגים או בתשובת API כלשהי
- אין order, position, account או trade endpoints
- אין auto-backtest, auto-label, promotion או execution
- partial bars מוחרגים
- timestamps ב-UTC בלבד
- universes המצורפים אינם point-in-time
- export ל-`algotds` הוא פעולה מפורשת עם manifest ו-SHA-256

מסמכים משלימים:

- `docs/ARCHITECTURE.md`
- `docs/SCANNER_CATALOG.md`
- `docs/PERFORMANCE.md`
- `docs/DATA_CONTRACT.md`
- `docs/ALGOTDS_INTEGRATION.md`
- `docs/OPERATIONS.md`
- `docs/OPEN_SOURCE_REVIEW.md`
- `docs/SCANNER102_AUDIT_2026-07-30_HE.md`
- `docs/IMPROVEMENT_PLAN_2026-07-30_HE.md`

## TVREMIX MCP provider

Market Radar can load validated OHLCV snapshots produced by the hosted
`tvremix` MCP. Select `TVREMIX MCP` explicitly, or use `Auto`; Auto prefers a
validated TVREMIX snapshot when one covers the requested symbol/timeframe.
The standalone server does not receive MCP credentials or invoke MCP directly.

See `docs/TVREMIX_MCP.md` for symbol resolution, import API/CLI, validation,
runtime storage, partial-bar policy, and provenance.
