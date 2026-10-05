# תוכנית שיפור Market Radar

תאריך: 2026-07-30  
משימה: `SCANNER-102`  
מצב נוכחי: `RESEARCH_CANDIDATE_WINDOWS_AND_LIVE_ACCEPTANCE_PENDING`

## החלטה

Market Radar הוא יישום עצמאי תקין למחקר מקומי: Python Standard Library בלבד, Frontend סטטי, Demo דטרמיניסטי, ללא ברוקר וללא ביצוע. שכבת הקוד והחוזים נבדקה, אך אין לסמן Production Ready לפני קבלה מלאה של launcher, דפדפן וספקים חיים בסביבת Windows רגילה.

המבנה שיובא מכיל שכבת אריזה נוספת: קוד המקור נמצא תחת `apps/market_radar/apps/market_radar`. נקודות הכניסה הקנוניות נוספו בשורש `apps/market_radar`. לא בוצעה העברה או מחיקה של המקור ללא היסטוריית Git ו־retention manifest ייעודי.

## תזה חזותית ותפעולית

- תזה חזותית: טרמינל מחקר מוסדי צפוף ושקט, שכבות graphite, כחול יחיד לפעולות, ו־teal/coral רק למשמעות חיובית/שלילית.
- סדר תוכן: סטטוס וחוזה מחקר → הגדרות סריקה → כיסוי ואיכות → Radar Grid ו־OHLCV → Evidence ו־Diagnostics.
- אינטראקציות: התקדמות סריקה מדורגת, בחירת שורה שמעדכנת את אזור הניתוח, ו־crosshair/tooltip מדויק ללא אנימציה של סדרת מחיר.

## מה הושלם ב־SCANNER-102

1. נוספו `run.ps1`, `stop.ps1`, `verify.ps1`, `README.md` ו־`AGENTS.md` בשורש החבילה.
2. הפרויקט סווג כ־standalone zero-install במקום הסיווג הישן שהצביע על פרויקט שאינו קיים.
3. מאמת `SOURCE_SHA256SUMS.json` הוגדר לסדר POSIX יחסי ודטרמיניסטי שאינו תלוי מערכת הפעלה.
4. גרף OHLCV קיבל טוקנים פיננסיים קנוניים, צירי Price/Volume, תוויות זמן לפי timeframe, crosshair, וטולטיפ עם timestamp, OHLC, volume, range ו־bar return.
5. נוספו בדיקות חוזה ל־Frontend ולסדר ה־release manifest.
6. נשמרו במפורש גבולות completed-bars-only, UTC, `provider=local` ללא רשת, heuristic score, handoff fail-closed, וללא order/trade endpoints.

## ממצאים מדורגים

| עדיפות | ממצא | מצב | שער סגירה |
|---|---|---|---|
| P0 | קבלת `run/stop/verify` על Windows נקי לא הושלמה בסשן הנוכחי | פתוח | הרצה מתיקייה עם רווחים, ללא Administrator, פתיחה אחת, עצירה בטוחה ותהליך ללא state בריפו |
| P0 | Yahoo וקטלוג NASDAQ חיים לא אומתו מול רשת תקינה | פתוח | refresh חי, scan חי, 429/backoff, partial/failure disclosure ו־Demo fallback מפורש |
| P0 | Browser QA מול localhost לא הושלם בגלל גבול גישה סביבתי | פתוח | בדיקה חזותית ואינטראקטיבית ישירה ב־1920x1080, 1280x900 ו־760px |
| P1 | מבנה המקור כולל `apps/market_radar/apps/market_radar` | מוגן במעטפת | migration manifest, העתקה מאומתת, checksum חדש, rollback, ורק אז מחיקת השכבה הישנה |
| P1 | לוח המסחר rule-based ואינו מכסה exceptional closures | פתוח | calendar adapter גרסתי ובדיקות holiday/early-close ללא תלות רשת בזמן ריצה |
| P1 | ה־Canvas chart נבדק בחוזה קוד אך לא ב־pixel/data parity אוטומטי | פתוח | fixture שמאמת tick labels, tooltip values, decision line וצבעי bull/bear מול bars מקוריים |
| P1 | adapter מול `BarFrame`/`EventWindow` אמיתיים אינו bound | פתוח | בדיקות אינטגרציה מול חתימות המקור בלי imports מומצאים ובלי פעולה אוטומטית |
| P2 | אין benchmark מקומי על אלפי symbols אמיתיים | פתוח | corpus מקומי read-only, latency percentiles, memory peak ו־failure isolation |
| P2 | אין policy גרסתי ל־SQLite schema migration | פתוח | schema_version, forward migration, backup/rollback ובדיקת corrupted database |
| P2 | חסרה חבילת observability תפעולית | פתוח | log rotation, counters ל־provider/cache/timeout ו־diagnostic export ללא secrets |

## תוכנית ביצוע

### גל 1 — שערי קבלה P0

1. להריץ `apps\market_radar\verify.ps1` ב־Windows 10/11 נקי.
2. להריץ Demo, Auto ללא רשת, Auto עם רשת, Local Direct ו־Local Two-Stage.
3. לבדוק start/stop, port collision, stale PID ו־PID reuse.
4. לבצע QA דפדפן בכל שלושת רוחבי היעד, כולל keyboard-only, dialogs, sorting, filtering, pagination, Workstation ו־Ctrl+K.
5. לשמור screenshots ולתעד console/page/network errors.

קבלה: כל שערי P0 עוברים, או שהוורדיקט נשאר `RESEARCH_CANDIDATE_*_PENDING` עם פער מפורש.

### גל 2 — מבנה ואינטגרציה P1

1. לכתוב retention/migration manifest לשכבת האריזה הנוספת.
2. לבצע flatten רק לאחר copy verification ו־rollback plan.
3. לחבר adapter לטיפוסי Algosoa המאומתים דרך JSON boundary בלבד.
4. להוסיף calendar adapter ובדיקות exceptional closure.
5. להוסיף fixture-backed chart parity ו־responsive regression.

קבלה: אין שינוי checksum לא מוסבר, אין import של dependency חיצוני, ואין הרחבת סמכות למחקר או execution.

### גל 3 — ביצועים ותפעול P2

1. benchmark על universe מקומי גדול עם נתונים read-only.
2. schema migration ל־SQLite ותרחישי recovery.
3. log rotation ומדדי provider/cache/timeout.
4. בדיקת memory ו־cancellation תחת עומס.

קבלה: דוח performance ניתן לשחזור, failure isolation נשמר, ואין SLA או claim שאינם מגובים במדידה.

## פקודות אימות

```powershell
apps\market_radar\verify.ps1
python tools\nested_project_audit.py --check
python tools\environment_ownership_audit.py --check
python tools\dependency_contract_audit.py --check --policy configs\root_dependency_contract.json
python tools\workspace_health_audit.py --check
```

## גבולות קבועים

- אין broker, credentials, order, trade או paper trade.
- אין auto-label, backtest, promotion או execution מתוצאת scan.
- `setup_quality` אינו probability, confidence, expected return או recommendation.
- Demo אינו research eligible; universe שאינו point-in-time אינו research eligible.
- partial bars מוחרגים; כל timestamp הוא UTC; handoff נכשל סגור.
