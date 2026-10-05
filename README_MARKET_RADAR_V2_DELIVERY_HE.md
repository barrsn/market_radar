# Market Radar Professional 2.0 - חבילת מסירה

## התקנה בתוך algotds

חלץ את תוכן ה-ZIP אל שורש הריפו כך שייווצר:

```text
apps/market_radar/
```

## הפעלה

```powershell
apps\market_radar\run.ps1
```

Demo אופליין:

```powershell
apps\market_radar\run.ps1 -Demo
```

עצירה:

```powershell
apps\market_radar\stop.ps1
```

אימות:

```powershell
apps\market_radar\verify.ps1
```

## דרישות

- Windows 10/11.
- Python 3.10-3.13 קיים.
- אין pip, venv, Node, npm, Bun, Docker או build.
- Runtime נשמר מחוץ לריפו תחת `%LOCALAPPDATA%\algotds\market_radar`.

## סריקת שוק

- `Auto/Yahoo`: quote sweep רחב ולאחריו OHLCV מלא ל-shortlist.
- `Local Direct`: detailed scan לכל bars המקומיים דרך `ALGOTDS_MARKET_DATA`.
- `Local Two-Stage`: local snapshot ל-prefilter ו-bars מקומיים ל-detailed evaluation.
- `Demo`: deterministic offline mode.

Online Two-Stage אינו טוען שכל סימבול עבר detailed OHLCV evaluation. Full detailed US-market scan מחייב data מקומי.

## מסמכים

- `apps/market_radar/README.md`
- `apps/market_radar/docs/VERIFICATION_REPORT_2026-07-30_HE.md`
- `apps/market_radar/docs/SCANNER_CATALOG.md`
- `apps/market_radar/docs/PERFORMANCE.md`
- `apps/market_radar/docs/ALGOTDS_INTEGRATION.md`
