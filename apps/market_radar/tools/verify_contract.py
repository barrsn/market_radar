from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "SOURCE_SHA256SUMS.json"


def source_records() -> list[dict]:
    records = []
    for path in sorted(ROOT.rglob("*"), key=lambda item: item.relative_to(ROOT).as_posix()):
        if not path.is_file() or "__pycache__" in path.parts or path == MANIFEST:
            continue
        records.append({
            "path": path.relative_to(ROOT).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
        })
    return records


def contract_errors() -> list[str]:
    errors: list[str] = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if any(part in {".venv", "node_modules"} for part in rel.parts):
            errors.append(f"forbidden artifact: {rel.as_posix()}")
        if path.is_file() and path.name in {"requirements.txt", "pyproject.toml", "package.json", "package-lock.json", "bun.lockb"}:
            errors.append(f"forbidden artifact: {rel.as_posix()}")
        if path.is_file() and path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".log", ".env"}:
            errors.append(f"runtime/secrets file inside repository: {rel.as_posix()}")

    # `backend/accel/` is the one deliberate carve-out (2.8): it may import the
    # already-installed algotds acceleration libraries. Nothing else may, and
    # accel modules may not import anything beyond stdlib + these four + the
    # rest of `backend` (so they can reuse schemas/indicators, but standalone
    # code can never come to depend on them — callers must degrade to a
    # stdlib fallback when `backend.accel` fails to import).
    stdlib_roots = set(getattr(sys, "stdlib_module_names", ())) | {"__future__", "backend", "integration"}
    accel_roots = stdlib_roots | {"polars", "numpy", "numba", "vectorbt"}
    accel_dir = (ROOT / "backend" / "accel").resolve()
    for base, recursive in ((ROOT / "backend", True), (ROOT / "integration", False), (ROOT / "tools", False)):
        paths = base.rglob("*.py") if recursive else base.glob("*.py")
        for path in paths:
            allowed_stdlib_roots = accel_roots if path.resolve().is_relative_to(accel_dir) else stdlib_roots
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec", "compile"}:
                    errors.append(f"forbidden dynamic execution {node.func.id} in {path.relative_to(ROOT).as_posix()}")
                if isinstance(node, ast.Import):
                    roots = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        continue
                    roots = [str(node.module or "").split(".")[0]]
                else:
                    continue
                for name in roots:
                    if name and name not in allowed_stdlib_roots:
                        errors.append(f"non-stdlib import {name} in {path.relative_to(ROOT).as_posix()}")

    runtime_files = [
        *sorted((ROOT / "backend").glob("*.py")),
        *sorted((ROOT / "integration").glob("*.py")),
        ROOT / "frontend" / "app.js",
        ROOT / "frontend" / "chart.js",
        ROOT / "frontend" / "index.html",
        ROOT / "run.ps1",
        ROOT / "stop.ps1",
    ]
    runtime_text = "\n".join(path.read_text(encoding="utf-8", errors="ignore") for path in runtime_files if path.exists())
    # Broker access is read-only market data: trading hosts and order/account paths are forbidden.
    for pattern in ("new Function(", "broker.connect", "child_process", "Invoke-Expression", "paper-api.alpaca", "api.alpaca.markets", "/v2/orders", "/v2/positions", "/v2/account"):
        if pattern in runtime_text:
            errors.append(f"forbidden runtime pattern: {pattern}")
    # `iex` is PowerShell's Invoke-Expression alias; in Python it is the IEX market data feed.
    powershell_text = chr(10).join(path.read_text(encoding="utf-8", errors="ignore").lower() for path in runtime_files if path.suffix == ".ps1" and path.exists())
    if "iex " in powershell_text or "iex(" in powershell_text:
        errors.append("forbidden runtime pattern: iex ")
    for forbidden_route in ("/api/orders", "/api/order", "/api/trade", "/api/broker"):
        if forbidden_route in runtime_text:
            errors.append(f"forbidden order/broker route: {forbidden_route}")

    for path in sorted((ROOT / "schemas").glob("*.json")) + sorted((ROOT / "configs").glob("*.json")):
        json.loads(path.read_text(encoding="utf-8"))
    return sorted(set(errors))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-manifest", action="store_true", help="regenerate SOURCE_SHA256SUMS.json for a controlled release")
    args = parser.parse_args()

    errors = contract_errors()
    if errors:
        print("\n".join("FAIL " + error for error in errors))
        raise SystemExit(1)

    records = source_records()
    payload = {"schema_version": "1.0.0", "files": records}
    if args.write_manifest:
        MANIFEST.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"PASS zero-install contract; release manifest written for {len(records)} files")
        return
    if not MANIFEST.is_file():
        print("FAIL SOURCE_SHA256SUMS.json missing; release maintainer must run --write-manifest")
        raise SystemExit(1)
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if expected != payload:
        expected_map = {item["path"]: item for item in expected.get("files", [])}
        actual_map = {item["path"]: item for item in records}
        changed = sorted(path for path in set(expected_map) | set(actual_map) if expected_map.get(path) != actual_map.get(path))
        print("FAIL source checksum mismatch: " + ", ".join(changed[:20]))
        raise SystemExit(1)
    print(f"PASS zero-install contract and source checksums; {len(records)} files verified")


if __name__ == "__main__":
    main()
