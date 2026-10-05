# דוח אימות Market Radar Professional 2.0

## עדכון SCANNER-102 — 2026-07-30

- נקודת הכניסה הקנונית `apps\market_radar\verify.ps1` עברה ב־Windows.
- `35/35` בדיקות project עברו.
- חוזה zero-install ו־`67` רשומות SHA-256 עברו.
- Python compileall ו־JavaScript syntax check עברו.
- nested-project, environment ownership ו־root dependency audits עברו.
- QA ישיר של הדפדפן מול localhost וספקי Yahoo/NASDAQ חיים נשאר pending; אין Production Ready claim.
תאריך: 2026-07-30  
גרסה: 2.0.0  
מצב: `RESEARCH_CANDIDATE_WINDOWS_ACCEPTANCE_PENDING`

## החלטה

המערכת נבנתה מחדש כאפליקציית Zero-Install מבודדת תחת `apps/market_radar`:

- Python Standard Library בלבד בזמן ריצה.
- HTML/CSS/JavaScript סטטיים ללא build.
- ללא pip, venv, Node, npm, Bun, Docker או Administrator.
- Runtime מחוץ לריפו בלבד.
- Demo Mode דטרמיניסטי ואופליין.
- אין broker, credentials, order API או פעולה אוטומטית בצד `algotds`.
- אינטגרציה עם `algotds` דרך JSON artifacts ו-adapter מבודד בלבד.

## שיפורים מרכזיים בגרסה 2.0

### מנוע סריקה

- 18 setups גרסתיים, כולל Opportunity Radar pack, Breakouts, Leadership, Contractions ו-VSA/Wyckoff.
- שלושה מסלולי סריקה:
  - Online Full-Market Two-Stage.
  - Local Direct Full-Detail.
  - Local Two-Stage עם snapshot מקומי.
- Quote sweep רוחבי לפני הורדת OHLCV מפורט.
- Prefilter דטרמיניסטי ותלוי setup.
- Bounded concurrency, rate limiting, retries, backoff, cache TTL ו-circuit breaker.
- Timeout לספק, timeout לסימבול ו-deadline לסריקה.
- Isolation של failure ברמת סימבול.
- Stable sorting ותוצאות דטרמיניסטיות לאותו input/config.
- exclusions ו-failures גלויים ומפורטים.
- fallback אוטומטי ושקוף ל-Demo רק עבור `provider=auto` כאשר Live אינו זמין.

### Universe אמריקאי

- תמיכה בטעינת `nasdaqlisted.txt` ו-`otherlisted.txt` אל cache חיצוני.
- exclusion של test issues.
- fallback מצורף של 519 symbols כאשר המקור החיצוני אינו זמין.
- הבחנה מפורשת בין catalog מלא, fallback חלקי ו-point-in-time universe.

### UI/UX

- Terminal-style professional workspace.
- Setup Library מחולקת לקטגוריות עם חיפוש ו-presets.
- Radar Grid צפוף עם filtering, sorting, pagination ו-evidence chips.
- Canvas OHLCV עם volume, EMA20, EMA50 ו-decision marker.
- Evidence, Diagnostics ו-Symbol Workstation.
- Command Palette באמצעות `Ctrl+K`.
- Saved Scans, History ו-explicit Handoff export.
- Keyboard navigation, focus גלוי, ARIA ו-Escape dialogs.
- סטטוסים מפורשים ל-Demo, partial, stale, provider unavailable, rate limited, cancelled ו-backend disconnected.

## שערי אימות שעברו

### Unit ו-contract tests

- `31/31` בדיקות `unittest` עברו.
- כיסוי כולל:
  - API ו-static frontend.
  - 18 setups executable.
  - setup pack child identity.
  - full-market two-stage על catalog סינתטי של 1,200 symbols.
  - bounded detailed work.
  - local direct ו-local two-stage.
  - automatic Demo fallback.
  - deterministic results.
  - no-lookahead.
  - UTC, duplicates ו-partial bars.
  - symbol timeout isolation.
  - Handoff hashes, byte sizes ו-file-set integrity.
  - forbidden order endpoints.
  - path traversal ו-security headers.

### Syntax ו-structure

- Python compilation עבר.
- JavaScript syntax check עבר באמצעות Node בסביבת האימות. Node אינו נדרש להפעלת האפליקציה.
- כל קובצי JSON עברו parsing.
- Contract verifier עבר לאחר יצירת SHA-256 manifest סופי.
- לא נמצאו package manifests, `.venv`, `node_modules`, database, logs או runtime cache בתוך החבילה.

### Process smoke

בוצעה הפעלה אמיתית של Backend כתהליך נפרד על loopback:

- `/api/status` החזיר 200.
- Frontend היה זמין.
- `--demo` כפה Demo Mode.
- סריקה הושלמה.
- Bars endpoint החזיר נתונים.
- Handoff יוצא.
- Adapter אימת את ה-bundle והחזיר `label_status=pending` ו-`automatic_action=None`.
- Saved Scan נשמר.
- `/api/orders` החזיר 404.
- SIGTERM סגר את השרת ו-`instance.json` הוסר.

### UI browser validation

Chromium נבדק ברוחבים 1920x1080 ו-1280x900:

- 18 setups נטענו.
- 24 שורות Demo הוצגו.
- אין JavaScript console errors.
- אין page errors.
- אין failed requests.
- אין page-level horizontal overflow.
- Enter על שורת Radar פותח Workstation.
- Escape סוגר dialogs.
- `Ctrl+K` פותח Command Palette.
- Evidence tab עובד.
- screenshots נוצרו לשני הרוחבים.

## Performance validation

Benchmark סינתטי שבודד את חישובי ה-setup מרשת ומדיסק:

| Detailed symbols | Setup | זמן |
|---:|---|---:|
| 250 | Opportunity Radar | 2.00 שניות |
| 1,000 | Opportunity Radar | 7.61 שניות |

המספרים אינם SLA ואינם hardware-independent. סריקת שוק מקומית מלאה תלויה בפורמט הקבצים, latency של האחסון, אורך ההיסטוריה, חומרה ו-match density.

## בדיקות בטיחות נתונים

- כל timestamp חייב UTC עם timezone מפורש.
- bars חייבים להיות מונוטוניים וייחודיים.
- bars מאוחרים מ-`as_of` נדחים.
- partial bars מוחרגים.
- warm-up נפרד מ-decision window.
- no-lookahead test כולל future bar מהותי שה-provider חייב להחריג.
- `setup_quality_type=heuristic_score`; score אינו probability.
- failure בסימבול מבודד ואינו מפיל את הסריקה.
- Demo לעולם אינו `research_eligible`.
- Online two-stage מציג בנפרד market coverage ו-detailed coverage.

## Handoff

ה-Adapter הוא fail-closed ומאמת:

- manifest fields.
- SHA-256 ו-byte size.
- שאין קבצים לא רשומים או חסרים.
- התאמה בין manifest, scan ו-bars.
- UTC, monotonicity, duplicates, OHLCV ו-partial bars.
- absence of outcomes/future data/backtest/trading declarations.
- decision timestamp קיים ב-bars המאומתים.
- actual child setup identity עבור setup packs.

ה-Adapter מספק factories עבור טיפוסי `BarFrame` ו-`EventWindow`, משום שהחתימות המדויקות של טיפוסי `algotds` לא אומתו בחבילה שסופקה. אין imports או constructors מומצאים.

## מגבלות ולא מאומת

- `WINDOWS_RUNTIME_NOT_EXECUTED`: סביבת האימות אינה Windows ואין בה PowerShell. `run.ps1`, `stop.ps1` ו-`verify.ps1` עברו review סטטי, אך נדרשת הרצה אמיתית על Windows 10/11 לפני Production Ready.
- `LIVE_US_CATALOG_NOT_RUNTIME_VERIFIED`: סביבת הבנייה חסמה DNS בעת בדיקת refresh ולכן הופעל fallback של 519 symbols. parser, cache ו-fallback נבדקו, אך refresh חי לא אומת כאן.
- `LIVE_YAHOO_NOT_VERIFIED`: ספק Yahoo הוא convenience read-only ללא SLA ואינו feed מוסדי. ה-flow, governance וה-fallback נבדקו עם doubles ו-Demo.
- `ALGOTDS_NATIVE_TYPES_NOT_BOUND`: לא בוצע binding אוטומטי ל-`BarFrame`/`EventWindow` אמיתיים ללא חתימות מקור מאומתות.
- Online full-market scan מבצע quote sweep לכל הקטלוג וחישוב OHLCV מלא רק ל-shortlist. הוא אינו טוען שכל symbol עבר detailed evaluation.
- Full detailed scan של אלפי symbols מחייב bars מקומיים דרך `ALGOTDS_MARKET_DATA`.
- לוח המסחר הוא rule-based ואינו כולל exceptional exchange closures.
- universes שאינם point-in-time מקבלים `research_eligible=false`.
- cancellation אינו יכול להפסיק syscall פעיל באופן מיידי ב-Standard Library, אך I/O ו-symbol evaluation מוגבלים ב-timeouts.
- Browser navigation ישיר ל-localhost נחסם במדיניות Administrator של סביבת Chromium. HTTP נבדק כתהליך אמיתי בנפרד, וה-UI נבדק ב-Chromium עם interception אל אותו Backend וחוזה API.

## מצב Definition of Done

שערי הקוד, Demo Mode, contracts, no-lookahead, Handoff, checksums, process lifecycle, performance model ו-responsive UI עברו. לפני סימון Production Ready נשארים:

1. acceptance מלא של `run.ps1`, `stop.ps1` ו-`verify.ps1` על Windows נקי.
2. refresh חי של קטלוג השוק וסריקת Yahoo בסביבת רשת תקינה.
3. binding ובדיקות adapter מול טיפוסי `algotds` האמיתיים.
4. benchmark על תיקיית bars אמיתית של כל השוק האמריקאי.
