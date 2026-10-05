# Market Radar package guide

- The package root is `apps/market_radar/`; the imported application source is retained under `apps/market_radar/apps/market_radar/` until a separately reviewed flattening migration.
- Use the package-root `run.ps1`, `stop.ps1`, and `verify.ps1` entry points. They safely delegate to the retained source package.
- Runtime code remains Python Standard Library plus static HTML/CSS/JavaScript. Do not add pip, venv, Node, npm, Bun, Docker, build steps, orders, or trading endpoints. Read-only broker market data (Alpaca) is allowed with credentials taken only from environment variables and never stored, logged or returned.
- Runtime state belongs under `%LOCALAPPDATA%\algotds\market_radar`; tests may use OS temporary directories. Do not write runtime state into the repository.
- Preserve UTC timestamps, completed-bar-only decisions, deterministic setup rules, explicit scan coverage, local-provider network isolation, and fail-closed handoff validation.
- `setup_quality` is a heuristic score, not probability, confidence, expected return, alpha, or a trade recommendation.
- Verify from this directory with `powershell -ExecutionPolicy Bypass -File .\verify.ps1`.
- TVREMIX integration is an MCP-to-runtime snapshot boundary: resolve symbols first, import only raw `get_ohlcv` structured output, reject credentials and partial/future/duplicate bars, and preserve per-snapshot SHA-256 provenance.
