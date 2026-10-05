from __future__ import annotations
from pathlib import Path
from urllib.parse import unquote

MAX_BODY_BYTES = 1_000_000
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}

def safe_static_path(frontend_root: Path, request_path: str) -> Path | None:
    relative = unquote(request_path.split("?",1)[0]).lstrip("/") or "index.html"
    # resolve() and is_file() raise ValueError on an embedded NUL ("%00"); that is a
    # malformed request (404), not a server error (500).
    try:
        candidate = (frontend_root / relative).resolve()
        candidate.relative_to(frontend_root.resolve())
        return candidate if candidate.is_file() else None
    except ValueError:
        return None
