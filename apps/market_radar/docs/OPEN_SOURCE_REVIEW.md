# Open-source review

The following supplied projects were reviewed as references:

- prior Market Radar / scanner workspace
- OpenTerminalUI
- stock-screener
- PKScreener

## Patterns retained

- terminal-style information density
- setup library and presets
- radar grid with sortable evidence columns
- chart workstation
- command palette
- scan diagnostics and history
- broad setup taxonomy
- two-stage discovery and detailed analysis separation

## Patterns rejected for this runtime

- React or Next.js runtime dependency
- npm, Bun or build pipeline
- FastAPI or external Python packages
- Docker, Redis, PostgreSQL or Celery
- TA-Lib and ML dependencies in the application path
- broker connections and order workflows
- hidden telemetry
- CDN assets
- browser credential storage

No source code from the reviewed systems is required at runtime. The current chart is a local Canvas implementation and no third-party JavaScript is bundled.
