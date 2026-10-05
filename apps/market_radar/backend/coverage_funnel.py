"""Scan coverage funnel (Phase 1, 2.9): a richer, additive view over the scan's existing
stage counts, never a replacement for them.

`backend/schemas.py::validate_scan_result` already requires and cross-checks
`catalog_count`, `prefiltered_count`, `selected_count`, `scanned_count`, `matched_count`.
This module does not replace those -- every funnel stage that corresponds to one of them
carries `bound_to` naming that field, and callers (see the FUNNEL_BINDINGS-driven
assertions in schemas.py) can verify the funnel never drifts from the legacy counts.
The funnel adds stages that legacy counts do not distinguish (quote availability,
liquidity-tier narrowing, history availability, pre-filter match count) and a terminal
disposition partition, from backend/disposition.py, that legacy counts cannot express
at all (NO_DATA vs EXCLUDED vs ERROR vs eligible-but-unreached).

A stage's `count` is `None`, never `0`, when this scan path did not measure it -- the
same "missing is None, not a fabricated zero" convention `classification_coverage`
already uses. `direct_detail` and `market_sweep_fallback` scans do not have a quote
sweep or a real prefilter, and must not pretend otherwise.
"""
from __future__ import annotations

from typing import Any

FUNNEL_VERSION = "1.0.0"

# stage name -> the legacy ScanResult field it must equal whenever both are present.
# Shared with schemas.py::validate_scan_result so the binding is enforced, not just documented.
FUNNEL_BINDINGS: dict[str, str] = {
    "catalog": "catalog_count",
    "prefiltered": "prefiltered_count",
    "selected": "selected_count",
    "evaluated": "scanned_count",
    "matched": "matched_count",
}


def build_funnel(
    result_counts: dict[str, int],
    disposition_counts: dict[str, dict[str, int]],
    scan_scope: str,
    quotes_received: int | None,
    liquidity_tier: dict[str, Any] | None,
    history_available_count: int | None,
    raw_match_count: int | None,
    notes: list[str],
) -> dict[str, Any]:
    """`result_counts` carries the five legacy fields this funnel binds to (see
    FUNNEL_BINDINGS) plus any others the caller wants echoed. Everything else is derived
    from scan-scope-specific inputs the caller already has on hand in ScanEngine.run()."""
    has_sweep = scan_scope == "full_market_two_stage"
    stages = [
        {"stage": "catalog", "count": result_counts.get("catalog_count"), "bound_to": "catalog_count"},
        {"stage": "quote_available", "count": quotes_received if has_sweep else None, "bound_to": None},
        {"stage": "liquidity_ranked", "count": (liquidity_tier or {}).get("universe_after_tier") if liquidity_tier else None, "bound_to": None},
        {"stage": "prefiltered", "count": result_counts.get("prefiltered_count") if has_sweep else None, "bound_to": "prefiltered_count" if has_sweep else None},
        {"stage": "selected", "count": result_counts.get("selected_count"), "bound_to": "selected_count"},
        {"stage": "evaluated", "count": result_counts.get("scanned_count"), "bound_to": "scanned_count"},
        {"stage": "history_available", "count": history_available_count, "bound_to": None},
        {"stage": "matched_pre_filter", "count": raw_match_count, "bound_to": None},
        {"stage": "matched", "count": result_counts.get("matched_count"), "bound_to": "matched_count"},
    ]

    terminal: dict[str, int] = {}
    for disposition, reasons in disposition_counts.items():
        terminal[disposition] = terminal.get(disposition, 0) + sum(reasons.values())

    return {
        "version": FUNNEL_VERSION, "scan_scope": scan_scope,
        "stages": [{"stage": s["stage"], "count": s["count"], "bound_to": s["bound_to"]} for s in stages],
        "terminal": terminal, "notes": list(notes),
    }
