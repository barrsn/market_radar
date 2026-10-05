from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import hashlib
import json


@dataclass(frozen=True)
class BarFrameRecord:
    symbol: str
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class EventWindowRecord:
    symbol: str
    event_start_ts: str
    decision_ts: str
    side: str
    label_status: str
    scan_id: str
    provider: str
    setup_id: str
    setup_version: str
    evidence: dict


def _utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("UTC Z timestamp required")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError("UTC timestamp required")
    return parsed


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path.name}")
    return value


def load_handoff(bundle_path: str | Path, bar_factory=BarFrameRecord, event_factory=EventWindowRecord):
    root = Path(bundle_path).resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("manifest.json missing")
    manifest = _read_json(manifest_path)
    required = {
        "schema_version", "scan_id", "application", "application_version",
        "scan_schema_version", "setup_id", "setup_version", "provider", "as_of",
        "partial_bar_policy", "universe_id", "scan_scope", "catalog_count", "prefiltered_count",
        "selected_count", "scanned_count", "matched_count", "coverage_ratio", "market_coverage_ratio",
        "point_in_time_universe", "files", "declarations",
        "provenance", "exclusions", "exclusion_details", "failures",
    }
    missing = required - set(manifest)
    if missing:
        raise ValueError(f"manifest missing {sorted(missing)}")
    if manifest["application"] != "market_radar":
        raise ValueError("unexpected source application")
    if manifest["partial_bar_policy"] != "excluded":
        raise ValueError("partial bars must be excluded")
    as_of = _utc(manifest["as_of"])

    declarations = manifest["declarations"]
    if not isinstance(declarations, dict):
        raise ValueError("declarations must be an object")
    if any(declarations.get(key) is not False for key in (
        "contains_outcomes", "contains_future_data", "triggers_backtest", "triggers_trading"
    )):
        raise ValueError("unsafe or incomplete handoff declaration")

    file_entries = manifest["files"]
    if not isinstance(file_entries, list) or not file_entries:
        raise ValueError("manifest files must be a non-empty list")
    verified_paths: dict[str, Path] = {}
    for item in file_entries:
        if not isinstance(item, dict) or set(item) < {"path", "sha256", "bytes"}:
            raise ValueError("invalid manifest file entry")
        rel = str(item["path"]).replace("\\", "/")
        if rel in verified_paths:
            raise ValueError(f"duplicate manifest file: {rel}")
        path = (root / rel).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"file escapes bundle: {rel}") from exc
        if not path.is_file() or path.stat().st_size != int(item["bytes"]) or _sha(path) != item["sha256"]:
            raise ValueError(f"hash/size mismatch: {rel}")
        verified_paths[rel] = path

    if "scan.json" not in verified_paths:
        raise ValueError("scan.json is not verified by manifest")
    actual_payload_files = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.json")
        if path.name != "manifest.json"
    }
    if actual_payload_files != set(verified_paths):
        extras = sorted(actual_payload_files - set(verified_paths))
        missing_files = sorted(set(verified_paths) - actual_payload_files)
        raise ValueError(f"bundle file set mismatch extras={extras} missing={missing_files}")

    scan = _read_json(verified_paths["scan.json"])
    scan_required = {
        "schema_version", "scan_id", "as_of", "provider", "setup_id", "setup_version",
        "partial_bar_policy", "point_in_time_universe", "rows", "failures", "exclusions", "exclusion_details", "provenance",
    }
    scan_missing = scan_required - set(scan)
    if scan_missing:
        raise ValueError(f"scan missing {sorted(scan_missing)}")
    equality_fields = {
        "scan_id": "scan_id", "schema_version": "scan_schema_version", "provider": "provider",
        "setup_id": "setup_id", "setup_version": "setup_version", "as_of": "as_of",
        "partial_bar_policy": "partial_bar_policy", "point_in_time_universe": "point_in_time_universe",
        "universe_id": "universe_id", "scan_scope": "scan_scope",
    }
    for scan_key, manifest_key in equality_fields.items():
        if scan[scan_key] != manifest[manifest_key]:
            raise ValueError(f"manifest/scan mismatch: {scan_key}")
    if scan["provenance"] != manifest["provenance"] or scan["failures"] != manifest["failures"] or scan["exclusions"] != manifest["exclusions"] or scan["exclusion_details"] != manifest["exclusion_details"]:
        raise ValueError("manifest/scan provenance or diagnostics mismatch")
    for field in ("catalog_count", "prefiltered_count", "selected_count", "scanned_count", "matched_count", "coverage_ratio", "market_coverage_ratio"):
        if scan.get(field) != manifest.get(field):
            raise ValueError(f"manifest/scan mismatch: {field}")
    if scan["provenance"].get("outcome_data_included") is not False or scan["provenance"].get("future_data_included") is not False:
        raise ValueError("unsafe scan provenance")
    if _utc(scan["as_of"]) != as_of:
        raise ValueError("invalid scan as_of")

    bars = []
    by_symbol: dict[str, set[str]] = {}
    bar_files = sorted(rel for rel in verified_paths if rel.startswith("bars/") and rel.endswith(".json"))
    for rel in bar_files:
        payload = _read_json(verified_paths[rel])
        for field in ("schema_version", "scan_id", "symbol", "timeframe", "as_of", "partial_bar_policy", "bars"):
            if field not in payload:
                raise ValueError(f"bar payload missing {field}: {rel}")
        if payload["scan_id"] != scan["scan_id"] or payload["as_of"] != scan["as_of"]:
            raise ValueError(f"bar payload identity mismatch: {rel}")
        if payload["partial_bar_policy"] != "excluded" or not isinstance(payload["bars"], list):
            raise ValueError(f"invalid bar policy or bars: {rel}")
        symbol = str(payload["symbol"])
        if symbol in by_symbol:
            raise ValueError(f"duplicate symbol bar file: {symbol}")
        previous = None
        seen: set[str] = set()
        for bar in payload["bars"]:
            required_bar = {"timestamp", "open", "high", "low", "close", "volume", "is_partial_bar"}
            if not isinstance(bar, dict) or required_bar - set(bar):
                raise ValueError(f"invalid bar record: {rel}")
            timestamp = _utc(bar["timestamp"])
            if timestamp > as_of:
                raise ValueError("bar after as_of")
            if bar["is_partial_bar"] is not False:
                raise ValueError("partial bar present")
            if bar["timestamp"] in seen or (previous is not None and timestamp <= previous):
                raise ValueError("duplicate/non-monotonic bars")
            o, h, l, c, v = (float(bar[key]) for key in ("open", "high", "low", "close", "volume"))
            if v < 0 or l > h or not (l <= o <= h and l <= c <= h):
                raise ValueError("invalid OHLCV")
            seen.add(bar["timestamp"])
            previous = timestamp
            bars.append(bar_factory(symbol, bar["timestamp"], o, h, l, c, v))
        by_symbol[symbol] = seen

    events = []
    if not isinstance(scan["rows"], list):
        raise ValueError("scan rows must be a list")
    for row in scan["rows"]:
        required_row = {
            "symbol", "event_start_ts", "decision_ts", "setup_side", "setup_quality",
            "setup_quality_type", "research_eligible", "is_partial_bar", "evidence",
            "matched_setup_id", "matched_setup_version",
        }
        if not isinstance(row, dict) or required_row - set(row):
            raise ValueError("invalid scan row")
        if row["setup_quality_type"] != "heuristic_score":
            raise ValueError("unexpected quality score type")
        if row["is_partial_bar"] is not False:
            raise ValueError("partial event present")
        decision = _utc(row["decision_ts"])
        event_start = _utc(row["event_start_ts"])
        if event_start > decision or decision > as_of:
            raise ValueError("invalid event window timestamps")
        if row["decision_ts"] not in by_symbol.get(row["symbol"], set()):
            raise ValueError("decision timestamp not present in verified bars")
        if not isinstance(row["matched_setup_id"], str) or not row["matched_setup_id"] or not isinstance(row["matched_setup_version"], str) or not row["matched_setup_version"]:
            raise ValueError("matched setup identity is required")
        events.append(event_factory(
            row["symbol"], row["event_start_ts"], row["decision_ts"], row["setup_side"],
            "pending", scan["scan_id"], scan["provider"], row["matched_setup_id"],
            row["matched_setup_version"], row["evidence"],
        ))

    return {
        "manifest": manifest,
        "bar_frames": bars,
        "event_windows": events,
        "automatic_action": None,
    }
