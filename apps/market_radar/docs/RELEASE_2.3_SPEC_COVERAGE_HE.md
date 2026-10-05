# Market Radar 2.3 — שחרור ומיפוי כיסוי מול מפרט v4

תאריך: 2026-09-16. זהו כלי מחקר בלבד: אין בו חיבור לברוקר ואין ביצוע פקודות. `setup_quality` הוא ציון heuristic, לא הסתברות.

## מה נוסף ב-2.3

| תחום | מה נעשה |
|---|---|
| נתונים חיים | `/api/chart` מחזיר גם את הנר המתהווה ומסמן אותו `is_partial_bar`, ומיזוג טיק off-grid של Yahoo לתוכו. `/api/quotes` משתמש ב-Yahoo v7 עם session של cookie ו-crumb (בלעדיו מתקבל 401), ונופל ל-Nasdaq screener. `/api/signals` מחזיר סמנים היסטוריים סיבתיים. |
| תיקון קריטי | ה-sweep של כל השוק נכשל בשקט מול Yahoo v7 (401) וחזר ל-Demo. עכשיו הוא עובד: 12,820 סימבולים ב-58 שניות. |
| תיקון קריטי | כתיבת cache שנכשלה (נתיב ארוך ב-Windows) הפילה נתונים שכבר נטענו בהצלחה. עכשיו הכתיבה best-effort. |
| תיקון קריטי | ה-CSP חסם `style=""` שהוזרק דרך innerHTML, ולכן פסי האיכות וטבעת הציון לא הוצגו. עכשיו הסגנונות מוחלים דרך CSSOM. |
| גרף | מנוע Canvas חדש (`frontend/chart.js`) ובו: נרות, Heikin-Ashi, OHLC, קו, שטח וסקאלה לוגריתמית. 12 שכבות על הגרף ו-10 פאנלים, סמני תבניות, רמות מה-evidence, zoom/pan ומקלדת, crosshair ו-tooltip, ייצוא PNG, Live refresh (10/30/60 שניות) ו-timeframe נפרד מהסריקה. |
| VSA / Wyckoff | מנוע הקשר חדש (`backend/vsa.py`) הכולל טווח מסחר, נגיעות בתמיכה, מגמה קודמת ונורמות spread ונפח. Spring ו-Upthrust נכתבו מחדש (candidate ו-confirmed, volume character, invalidation). No Supply ו-No Demand דורשים עכשיו נפח נמוך משני הנרות הקודמים והקשר מגמה. נוספו Test, Shakeout, Climax ו-Effort vs Result. |
| Intraday | Opening Range Breakout ו-VWAP Reclaim/Reject לפי סשן ניו יורק. |
| ציון איכות | חמישה setups שכמעט תמיד הגיעו ל-100 עברו לסקאלה אחידה: 50 = הספים בדיוק מתקיימים, 100 = פי שלושה מהסף. |
| Radar Grid | עמודות Last חי, RS Δ5 ודגלי איכות נתונים (GAP/OUTLIER/ZERO_VOLUME/CORRUPT/DEMO). נוספו גם Auto re-scan ו-Live prices. |
| עיצוב | ערכת בהירה/כהה מבוססת tokens (101 צבעים הומרו למשתנים), תמיכה ב-reduced motion, layout שעוטף שורות ב-1280px ופאנל אינדיקטורים. |
| Breadth / RS | שיעור המניות מעל SMA20, סיכום סקטורים ושינוי דירוג RS על פני 5 ו-20 נרות. |

## מיפוי מול מפרט v4

| סוכן / דרישה | סטטוס | הערה |
|---|---|---|
| A06 זמן ונרות חלקיים | הושלם | נר חלקי מוצג ומסומן ואינו נכנס להחלטה. אין לוח חגים (קיים עוד מ-2.1). |
| A07 איכות נתונים | חלקי | דגלים ברמת שורה. אין קובצי parquet ו-reconciliation בין ספקים. |
| A09 two-stage | הושלם | תוקן מול Yahoo 401 ונוספה נפילה ל-Nasdaq. |
| A10 DSL | חלקי | רק `and` והשוואות (2.2). אין `or`, `ORDER BY` או planner. |
| A11 אינדיקטורים | הושלם בגרף | ADX, Keltner, VWAP, OBV, MFI, Stochastic ו-Supertrend קיימים ב-JS. ב-Python יש רק מה שה-setups צריכים. |
| A13-A15 setups | הושלם ברובו | VCP, Weeks-tight ו-HTF (2.2). Cup-with-handle, IPO base ו-Power Play לא נכתבו. |
| A16 VSA/Wyckoff | חלקי-רחב | 9 מתוך 14 תבניות. חסרות Failed Spring/Upthrust, Bag Holding, Supply-In ו-Demand-In כתבניות נפרדות. |
| A17 Intraday | חלקי | ORB ו-VWAP. חסרים Gap & Go/Fade, Red-to-Green ו-time-of-day RVOL. |
| A18 RS | חלקי | אחוזון בתוך הסריקה, שינוי דירוג וקו RS מול SPY בגרף. אין דירוג תעשייה. |
| A19 Breadth / Regime | חלקי | SMA20/50/200, שיאים ושפלים וסקטורים. אין RRG ואין קו A/D היסטורי. |
| A20 P&F, A21 Fundamentals, A22 Options | לא בוצע | דורשים נתונים שאינם זמינים חינם בצורה point-in-time. |
| A23 Watchlists | לא בוצע | Saved scans קיימים מ-2.1. |
| A24 Alerts | לא בוצע | יש Auto re-scan בלבד, ללא התראות או dedup. |
| A25 WebSocket | לא בוצע | polling קצר עם memo של 10 שניות. |
| A26 Grid UX | חלקי-רחב | near misses, חוקים ✓/✗, דגלים, מקלדת ותמות. אין עמודות הניתנות לשינוי גודל ואין virtualization. |
| A27 Chart | הושלם | Canvas fallback מלא. אין כלי ציור, Renko או P&F. |
| A29 ביצועים | נמדד חלקית | ראו טבלה. אין harness ל-13,000 היסטוריות. |
| A30 בדיקות ו-E2E | הושלם | ראו טבלה. |

## תוצאות שנמדדו בריצה הזו

| בדיקה | תוצאה |
|---|---|
| `python -m unittest discover -s tests` | 99 בדיקות עברו. בדיקת הדפדפן opt-in. |
| `MARKET_RADAR_BROWSER_E2E=1 … tests.test_browser_e2e` (Demo) | עבר, 21 שניות |
| E2E חי (`browser_e2e.cjs … live`, שוק פתוח) | 18 מתוך 18 בדיקות עברו |
| סריקה חיה US Liquid (68), two-stage | 33 התאמות, 16 שניות, 0 כשלים |
| סריקה חיה US All (12,820), Wyckoff Spring | 2 התאמות (confirmed), 58 שניות, סטטוס partial בגלל ציטוטים חסרים לסימבולים לא סחירים |
| Parity של אינדיקטורי JS מול Python | RSI ו-SMA זהים עד 1e-9. כל האינדיקטורים prefix-invariant. |

## מגבלות ידועות

- הנתונים מ-Yahoo ומ-Nasdaq מגיעים מנקודות קצה ציבוריות, בלי SLA ולעיתים בעיכוב של עד 15 דקות.
- שום setup לא עבר event study או ולידציה OOS. אין כאן טענה ל-alpha.
- הסמנים בגרף מחושבים מחדש לכל נר (עד 250 נרות ועד 12 setups). בטיימפריים יומי זה לוקח כשנייה.
