# Third-party licenses

Version 2.7.0 contains no third-party runtime Python or JavaScript code.

The chart renderer is implemented in `frontend/app.js` with the browser Canvas API. `frontend/vendor/` remains empty except for its README.

The projects reviewed during design were used as architectural and UX references only. Their source code was not copied into the zero-install runtime.

Version 2.2.0 setup and UX ideas were reviewed against, and reimplemented independently from:

- PKScreener (MIT) - weighted technical composite (`technical_rating`)
- stock-screener by xang1234 (Apache-2.0) - VCP, weeks-tight and high-tight-flag rule shapes
- OpenTerminalUI (MIT) - query-style post-match filter and why-matched presentation

Version 2.3.0 chart workstation ideas (indicator catalogue, range and scale controls, forming-bar display, marker overlays) were reviewed against OpenTerminalUI (MIT) and stock-screener (Apache-2.0), which use TradingView Lightweight Charts. Lightweight Charts is not vendored: `frontend/chart.js` is an independent Canvas implementation.

Live display data comes from public Yahoo Finance chart/quote endpoints and the public Nasdaq screener endpoint. They carry no SLA, may be delayed, and are for personal research only.

Version 2.6.0 added an optional Alpaca Markets data connection (`backend/broker_alpaca.py`, `backend/ws_client.py`) for account holders who configure their own credentials. It is market-data only: history, quotes and a WebSocket trade/quote stream, read-only, no order/account/position endpoint. `backend/ws_client.py` is an independent minimal RFC 6455 client (stdlib `socket`/`ssl`/`ctypes` only); no Alpaca SDK is vendored. Use of Alpaca's API is subject to Alpaca's own terms; this app does not redistribute Alpaca data or code.

Version 2.6.0 real-time streaming, watchlist and alert concepts (subscription ref-counting, provider health tracking, tick-to-bar aggregation, sparkline geometry) were reviewed against OpenTerminalUI (MIT) and reimplemented independently for a stdlib-only backend.

Version 2.7.0 credential storage (`backend/secrets_store.py`) uses Windows DPAPI via `ctypes` (stdlib), calling `crypt32.dll`/`kernel32.dll` that ship with Windows. No third-party cryptography library is used or required.

Any future vendored component must include:

- exact version
- approved license
- attribution
- local asset
- SHA-256
- verification that runtime does not require a CDN or package manager
