# Market Radar agent contract

- Runtime code must remain Python Standard Library and static browser code only, **except** the optional accelerated path below.
- Do not add pip, venv, Node, npm, Bun, Docker, build steps or order execution.
- **Optional accelerated backend (2.8, per the owner's 2026-09-17 request):** modules under `backend/accel/` may import Polars, NumPy, Numba and vectorbt, but only when those are already importable in the running interpreter (the algotds environment) — never `pip install` them, and never make standalone mode depend on them. Every accelerated code path must have a stdlib fallback that a deterministic parity test proves produces identical output for identical input (see `tests/test_feature_store_parity.py`). `vectorbt` is for the offline research tool only (`research/setup_event_study.py`); it must never sit in the real-time hot loop. Prefer Polars Lazy expressions for cross-sectional feature snapshots and filtering; reach for NumPy/Numba only where a benchmark proves the stdlib path is the bottleneck; do not introduce Rust or any compiled extension unless a benchmark still shows a compute bottleneck after Polars/NumPy/Numba.
- Broker access is market data only (read-only), per the owner's 2026-09-17 request: credentials come from the encrypted local store (`backend/secrets_store.py`, Windows DPAPI, stdlib `ctypes` only) or environment variables as a fallback, are never stored in the repo, logged or returned, and no order, account or position endpoint may be called or exposed.
- Only the user runs `python -m backend.secrets_store set <name>` — a coding agent must never run it on the user's behalf, since doing so would route the secret through that agent's own tool calls.
- Do not write runtime files inside the repository.
- Preserve UTC timestamps, explicit partial-bar exclusion, deterministic setup rules and fail-closed handoff validation.
- `setup_quality` is a heuristic score, never a probability, expected return or trade recommendation.
- A two-stage scan must disclose catalog, prefilter, shortlist and detailed-evaluation coverage separately.
- Provider `local` must never call a network provider implicitly.
- Automatic Demo fallback must be explicit in provider, result status, failures and provenance.
- Scanner output is research input only. Never auto-label, backtest, promote or trade it.
- Any vendored asset requires a pinned version, license and SHA-256 entry in `LICENSES.md`.
- New setups require version, supported timeframes, warm-up, decision window, features, thresholds, exclusions, score definition and no-lookahead tests.
- Provider `tvremix` consumes validated external runtime snapshots only. The standalone process must not receive MCP credentials, invoke MCP directly, or promote a partial snapshot bar after time passes.
