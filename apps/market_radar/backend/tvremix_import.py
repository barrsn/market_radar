from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .tvremix import TvremixSnapshotError, TvremixSnapshotProvider


def default_runtime_root() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "algotds" / "market_radar"
    return Path.home() / ".local" / "share" / "algotds" / "market_radar"


def _read_payload(path: str) -> dict:
    try:
        text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        value = json.loads(text)
    except (OSError, json.JSONDecodeError) as exc:
        raise TvremixSnapshotError(f"invalid_import_input:{exc}") from exc
    if not isinstance(value, dict):
        raise TvremixSnapshotError("tvremix_payload_must_be_object")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate and import one tvremix MCP get_ohlcv result into Market Radar runtime state."
    )
    parser.add_argument("--input", default="-", help="JSON file or - for stdin")
    parser.add_argument("--runtime-root", type=Path, default=default_runtime_root())
    parser.add_argument("--received-at", help="Optional deterministic UTC receipt time for controlled replay")
    args = parser.parse_args(argv)
    try:
        payload = _read_payload(args.input)
        provider = TvremixSnapshotProvider(args.runtime_root / "snapshots" / "tvremix")
        receipt = provider.ingest(payload, received_at=args.received_at)
    except TvremixSnapshotError as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, separators=(",", ":")))
        return 2
    print(json.dumps({"status": "imported", "receipt": receipt}, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
