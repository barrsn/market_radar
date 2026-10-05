# Market Radar Professional 2.7

אפליקציית סריקה מקומית למחקר בלבד, ללא התקנת חבילות וללא חיבור לברוקר או ביצוע פקודות.

## הפעלה

מתיקיית השורש של Algosoa:

```powershell
apps\market_radar\run.ps1 -Demo
```

מצב Auto/Local:

```powershell
apps\market_radar\run.ps1
```

עצירה ואימות:

```powershell
apps\market_radar\stop.ps1
apps\market_radar\verify.ps1
```

כתובת ברירת המחדל: `http://127.0.0.1:8765`.

## מבנה החבילה

חבילת המקור יובאה עם שכבת אריזה נוספת. כדי לא לבצע העברה הרסנית ללא היסטוריית Git, קוד המקור נשמר כרגע תחת:

```text
apps/market_radar/apps/market_radar/
```

סקריפטי השורש הם נקודת הכניסה הקנונית ומעבירים את הפרמטרים לחבילה הפנימית. תוכנית השיפור והחלטת השימור נמצאות ב־`apps/market_radar/apps/market_radar/docs/IMPROVEMENT_PLAN_2026-07-30_HE.md`.

## גבולות

- Python Standard Library ו־HTML/CSS/JavaScript סטטיים בלבד.
- אין pip, venv, Node, npm, Bun, Docker או build בזמן ריצה.
- אין broker, credentials, orders או trade endpoints.
- `setup_quality` הוא ציון heuristic בלבד.
- Demo הוא אופליין ודטרמיניסטי; Yahoo הוא ספק convenience ללא SLA.
- תוצאות הסורק הן קלט מחקרי בלבד ואינן alpha, הסתברות, המלצת מסחר או אישור לפרודקשן.

## TVREMIX MCP

Market Radar can consume validated `mcp__tvremix__get_ohlcv` snapshots from
its external runtime state. Choose `TVREMIX MCP` in the Provider control, or
use Auto to prefer TVREMIX where a symbol/timeframe snapshot exists. The
standalone server never receives MCP credentials and does not invoke MCP
directly. Operator flow and validation rules are documented in
`apps/market_radar/apps/market_radar/docs/TVREMIX_MCP.md`.
