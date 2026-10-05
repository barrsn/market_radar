"""Explicit per-symbol disposition (Phase 1, 2.9): a closed terminal-state vocabulary
layered over the scanner's existing OPEN rejection/exclusion/failure reason strings.

`backend/feature_store.py`'s rejection_counts (e.g. "unsupported_instrument_type",
"price_out_of_range"), `backend/scanner.py`'s exclusion_details (e.g. "low_liquidity",
"stale_data") and `SetupResult.exclusion` (an open, setup-defined vocabulary) are NOT
replaced or duplicated here -- every original string is preserved verbatim as
`reason_detail`. This module only classifies each one into a small, closed set of
Disposition/Reason values so a caller can answer "how many symbols were NO_DATA versus
EXCLUDED versus NO_MATCH" without re-deriving it from three separate ad-hoc string sets
every time, and without a second taxonomy silently drifting out of sync with the first.

NO_DATA != NO_MATCH: a symbol the provider never quoted is not the same as a symbol
that was evaluated and simply didn't match a setup. EXCLUDED != NO_DATA: a symbol the
universe/liquidity/classification filters removed before evaluation is not the same as
one with missing data. This module exists to keep those three states distinguishable
in aggregate reporting, matching the same principle `backend/data_contracts.py` already
states for individual quality flags.
"""
from __future__ import annotations

from collections import Counter
from typing import Any


class Disposition:
    """Closed set of terminal per-symbol outcomes for one scan."""
    MATCH = "MATCH"
    NO_MATCH = "NO_MATCH"
    EXCLUDED = "EXCLUDED"
    NO_DATA = "NO_DATA"
    ERROR = "ERROR"
    ELIGIBLE = "ELIGIBLE"  # passed every universe filter but was never evaluated in this run


ALL_DISPOSITIONS = (Disposition.MATCH, Disposition.NO_MATCH, Disposition.EXCLUDED,
                    Disposition.NO_DATA, Disposition.ERROR, Disposition.ELIGIBLE)


class Reason:
    """Closed set of reason codes. Open-vocabulary detail (the original scanner string)
    always travels alongside a Reason code as `reason_detail`, never discarded."""
    SETUP_MATCHED = "SETUP_MATCHED"
    SETUP_NOT_MATCHED = "SETUP_NOT_MATCHED"
    EXCLUDED_SECURITY_TYPE = "EXCLUDED_SECURITY_TYPE"
    EXCLUDED_SECTOR = "EXCLUDED_SECTOR"
    EXCLUDED_INDUSTRY = "EXCLUDED_INDUSTRY"
    EXCLUDED_EXCHANGE = "EXCLUDED_EXCHANGE"
    EXCLUDED_PRICE = "EXCLUDED_PRICE"
    EXCLUDED_LIQUIDITY = "EXCLUDED_LIQUIDITY"
    EXCLUDED_STALE = "EXCLUDED_STALE"
    EXCLUDED_UNCLASSIFIED = "EXCLUDED_UNCLASSIFIED"
    EXCLUDED_NOT_IN_UNIVERSE = "EXCLUDED_NOT_IN_UNIVERSE"
    EXCLUDED_FILTER = "EXCLUDED_FILTER"
    MISSING_QUOTE = "MISSING_QUOTE"
    MISSING_HISTORY = "MISSING_HISTORY"
    UNSUPPORTED_PROVIDER_CAPABILITY = "UNSUPPORTED_PROVIDER_CAPABILITY"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    PROVIDER_RATE_LIMITED = "PROVIDER_RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"
    ELIGIBLE_NOT_SELECTED = "ELIGIBLE_NOT_SELECTED"  # survived the prefilter, beyond max_candidates
    ELIGIBLE_NOT_REACHED = "ELIGIBLE_NOT_REACHED"  # selected, never evaluated (deadline/cancel)


# code -> (disposition, reason). Codes not listed here fall through to classify()'s
# per-origin default rather than raising -- the setup layer's exclusion vocabulary is
# open by design (see backend/setups.py) and must never require an edit here to add a
# new setup.
CODE_MAP: dict[str, tuple[str, str]] = {
    # backend/feature_store.py rejection_counts
    "unsupported_instrument_type": (Disposition.EXCLUDED, Reason.EXCLUDED_SECURITY_TYPE),
    "sector_not_allowed": (Disposition.EXCLUDED, Reason.EXCLUDED_SECTOR),
    "industry_not_allowed": (Disposition.EXCLUDED, Reason.EXCLUDED_INDUSTRY),
    "exchange_not_allowed": (Disposition.EXCLUDED, Reason.EXCLUDED_EXCHANGE),
    "price_out_of_range": (Disposition.EXCLUDED, Reason.EXCLUDED_PRICE),
    "low_average_volume": (Disposition.EXCLUDED, Reason.EXCLUDED_LIQUIDITY),
    "missing_avg_volume": (Disposition.NO_DATA, Reason.MISSING_QUOTE),
    # NO_DATA, not EXCLUDED: the symbol was never measured against the floor, so it did
    # not fail it -- the provider simply did not supply the figure.
    "missing_dollar_volume": (Disposition.NO_DATA, Reason.MISSING_QUOTE),
    "low_dollar_volume": (Disposition.EXCLUDED, Reason.EXCLUDED_LIQUIDITY),
    "liquidity_tier_excluded": (Disposition.EXCLUDED, Reason.EXCLUDED_LIQUIDITY),
    "unclassified": (Disposition.EXCLUDED, Reason.EXCLUDED_UNCLASSIFIED),
    # backend/scanner.py exclusion_details / exclusions
    "low_liquidity": (Disposition.EXCLUDED, Reason.EXCLUDED_LIQUIDITY),
    "stale_data": (Disposition.EXCLUDED, Reason.EXCLUDED_STALE),
    "filter_not_met": (Disposition.EXCLUDED, Reason.EXCLUDED_FILTER),
    "not_matched": (Disposition.NO_MATCH, Reason.SETUP_NOT_MATCHED),
    "no_pack_member_matched": (Disposition.NO_MATCH, Reason.SETUP_NOT_MATCHED),
    "insufficient_history": (Disposition.NO_DATA, Reason.MISSING_HISTORY),
    # backend failures
    "symbol_timeout": (Disposition.ERROR, Reason.TIMEOUT),
    "rate_limited": (Disposition.ERROR, Reason.PROVIDER_RATE_LIMITED),
    "provider_unavailable": (Disposition.ERROR, Reason.PROVIDER_ERROR),
    "symbol_failed": (Disposition.ERROR, Reason.PROVIDER_ERROR),
    "batch_quote_failed": (Disposition.ERROR, Reason.PROVIDER_ERROR),
    "cancelled": (Disposition.ERROR, Reason.CANCELLED),
    "local_symbol_missing": (Disposition.NO_DATA, Reason.MISSING_HISTORY),
    "tvremix_snapshot_missing": (Disposition.NO_DATA, Reason.MISSING_HISTORY),
    "quote_missing": (Disposition.NO_DATA, Reason.MISSING_QUOTE),
    "local_quote_snapshot_missing": (Disposition.NO_DATA, Reason.UNSUPPORTED_PROVIDER_CAPABILITY),
    "batch_quote_unavailable": (Disposition.NO_DATA, Reason.UNSUPPORTED_PROVIDER_CAPABILITY),
}

_ORIGIN_DEFAULT = {
    "setup": (Disposition.NO_MATCH, Reason.SETUP_NOT_MATCHED),
    "failure": (Disposition.ERROR, Reason.PROVIDER_ERROR),
    "exclusion": (Disposition.EXCLUDED, Reason.EXCLUDED_FILTER),
    "prefilter": (Disposition.EXCLUDED, Reason.EXCLUDED_FILTER),
}


def classify(code: str, origin: str) -> tuple[str, str]:
    """`origin` in {"prefilter", "exclusion", "setup", "failure"}. An unrecognized code
    falls back to a per-origin default rather than raising, because `setup` codes in
    particular are an intentionally open, per-setup vocabulary (see backend/setups.py) --
    the whole point of this module is a stable closed enum plus an always-preserved
    open-vocabulary detail string, not an exhaustive enumeration that goes stale."""
    mapped = CODE_MAP.get(code)
    if mapped:
        return mapped
    return _ORIGIN_DEFAULT.get(origin, (Disposition.ERROR, Reason.PROVIDER_ERROR))


def build_dispositions(
    catalog_symbols: list[str],
    selected_symbols: list[str],
    scanned_symbols: set[str],
    matched_symbols: set[str],
    rejection_counts: dict[str, int],
    rejection_samples: dict[str, list[str]],
    exclusion_details: list[dict[str, Any]],
    failures: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, int]], dict[str, list[str]], list[dict[str, str]]]:
    """Derives (disposition_counts, disposition_samples, disposition_records) from the
    scan's existing bookkeeping. Pure and read-only -- called once at the end of
    ScanEngine.run(), never inside the hot per-symbol loop.

    `disposition_records` is bounded to `selected_symbols` (already capped by
    max_candidates <= 1000 upstream) -- there is no catalog-scale (~13K) per-symbol
    array here, matching the same sampling discipline `rejection_samples` already uses.
    """
    counts: Counter[tuple[str, str]] = Counter()
    samples: dict[str, list[str]] = {}

    # Prefilter rejections (universe/classification/liquidity exclusions before selection).
    # rejection_counts carries the true total per reason; rejection_samples is already
    # capped at 20 examples per reason (see feature_store.py) -- counts and samples are
    # taken from their respective authoritative sources directly, never derived from each
    # other (samples are a subset of the count, not an independent tally).
    for code, count in rejection_counts.items():
        disposition, reason = classify(code, "prefilter")
        counts[(disposition, reason)] += count
        bucket = samples.setdefault(f"{disposition}:{reason}", [])
        for symbol in rejection_samples.get(code, []):
            if len(bucket) >= 20:
                break
            bucket.append(symbol)

    # Detail-loop exclusions (post-selection, pre-evaluation or evaluation-time exclusions,
    # including "filter_not_met" for rows that matched the setup but failed the Scan DSL
    # filter). Every symbol here already completed evaluation -- track it so the
    # match/non-match tally below never double-counts it.
    excluded_symbols: set[str] = set()
    for item in exclusion_details:
        code = str(item.get("code") or item.get("exclusion") or "")
        disposition, reason = classify(code, "exclusion")
        counts[(disposition, reason)] += 1
        symbol = item.get("symbol")
        if symbol:
            excluded_symbols.add(str(symbol))
            bucket = samples.setdefault(f"{disposition}:{reason}", [])
            if len(bucket) < 20:
                bucket.append(str(symbol))

    # Failures (provider/timeout/cancellation errors), excluding scan-level "*" markers.
    failed_symbols: set[str] = set()
    for item in failures:
        symbol = item.get("symbol")
        if not symbol or symbol == "*":
            continue
        failed_symbols.add(str(symbol))
        code = str(item.get("code") or "")
        disposition, reason = classify(code, "failure")
        counts[(disposition, reason)] += 1
        bucket = samples.setdefault(f"{disposition}:{reason}", [])
        if len(bucket) < 20:
            bucket.append(str(symbol))

    # Matches and non-matches among evaluated symbols. A scanned symbol already accounted
    # for via exclusion_details (low_liquidity/stale/not_matched/filter_not_met/...) or via
    # failures (timeout/provider error) must not also land in NO_MATCH -- each symbol gets
    # exactly one disposition, which is what makes the partition exhaustive.
    non_matched = scanned_symbols - matched_symbols - excluded_symbols - failed_symbols
    if matched_symbols:
        counts[(Disposition.MATCH, Reason.SETUP_MATCHED)] += len(matched_symbols)
        bucket = samples.setdefault(f"{Disposition.MATCH}:{Reason.SETUP_MATCHED}", [])
        for symbol in sorted(matched_symbols)[:20]:
            bucket.append(symbol)
    if non_matched:
        counts[(Disposition.NO_MATCH, Reason.SETUP_NOT_MATCHED)] += len(non_matched)
        bucket = samples.setdefault(f"{Disposition.NO_MATCH}:{Reason.SETUP_NOT_MATCHED}", [])
        for symbol in sorted(non_matched)[:20]:
            bucket.append(symbol)

    # Selected but never reached evaluation (deadline/cancellation) -- selected minus
    # scanned minus anything already counted as a failure for that symbol.
    not_reached = [s for s in selected_symbols if s not in scanned_symbols and s not in failed_symbols]
    if not_reached:
        counts[(Disposition.ELIGIBLE, Reason.ELIGIBLE_NOT_REACHED)] += len(not_reached)
        samples[f"{Disposition.ELIGIBLE}:{Reason.ELIGIBLE_NOT_REACHED}"] = not_reached[:20]

    # Exhaustiveness safety net: some pre-existing scanner behavior can leave a catalog
    # symbol genuinely untracked by any bucket above -- e.g. `failures` truncates past 100
    # individual quote-missing entries into one "*"-symbol summary (see scanner.py's
    # quote_failures_truncated handling), so those symbols have no individual record. Rather
    # than silently under-reporting (partition sums to less than catalog_count) or crashing,
    # the remainder becomes one explicit, visible bucket -- never absorbed silently.
    accounted = sum(counts.values())
    residual = len(catalog_symbols) - accounted
    if residual > 0:
        counts[(Disposition.NO_DATA, Reason.UNSUPPORTED_PROVIDER_CAPABILITY)] += residual

    disposition_counts: dict[str, dict[str, int]] = {}
    for (disposition, reason), count in counts.items():
        if count <= 0:
            continue
        disposition_counts.setdefault(disposition, {})[reason] = count

    records: list[dict[str, str]] = []
    row_by_symbol = {row["symbol"]: row for row in rows if "symbol" in row}
    exclusion_by_symbol = {str(item["symbol"]): str(item.get("code") or item.get("exclusion") or "") for item in exclusion_details if item.get("symbol")}
    failure_by_symbol = {str(item.get("symbol")): str(item.get("code") or "") for item in failures if item.get("symbol") and item.get("symbol") != "*"}
    for symbol in sorted(selected_symbols):
        if symbol in row_by_symbol:
            records.append({"symbol": symbol, "disposition": Disposition.MATCH, "reason": Reason.SETUP_MATCHED, "reason_detail": "", "stage": "evaluated"})
        elif symbol in exclusion_by_symbol:
            detail = exclusion_by_symbol[symbol]
            disposition, reason = classify(detail, "exclusion")
            records.append({"symbol": symbol, "disposition": disposition, "reason": reason, "reason_detail": detail, "stage": "evaluated"})
        elif symbol in failure_by_symbol:
            detail = failure_by_symbol[symbol]
            disposition, reason = classify(detail, "failure")
            records.append({"symbol": symbol, "disposition": disposition, "reason": reason, "reason_detail": detail, "stage": "selected"})
        elif symbol in scanned_symbols:
            records.append({"symbol": symbol, "disposition": Disposition.NO_MATCH, "reason": Reason.SETUP_NOT_MATCHED, "reason_detail": "", "stage": "evaluated"})
        else:
            records.append({"symbol": symbol, "disposition": Disposition.ELIGIBLE, "reason": Reason.ELIGIBLE_NOT_REACHED, "reason_detail": "", "stage": "selected"})
    records.sort(key=lambda r: (r["symbol"], r["reason"]))

    return disposition_counts, samples, records
