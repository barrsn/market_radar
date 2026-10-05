from __future__ import annotations
import hashlib, json, os, shutil, tempfile
from pathlib import Path
from typing import Any


def canonical_bytes(value: Any) -> bytes:
    return (json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+"\n").encode("utf-8")

def sha256_file(path: Path) -> str:
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""): h.update(chunk)
    return h.hexdigest()

def write_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=path.name,suffix=".tmp",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        try: os.unlink(tmp)
        except FileNotFoundError: pass

def export_handoff(root: Path, result: dict, bars_by_symbol: dict, app_version: str) -> Path:
    scan_id=result["scan_id"]
    if not scan_id.startswith("scan_") or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in scan_id):
        raise ValueError("unsafe scan_id")
    final=root/scan_id; staging=root/("."+scan_id+".tmp")
    if staging.exists(): shutil.rmtree(staging)
    staging.mkdir(parents=True); files=[]
    scan_path=staging/"scan.json"; write_atomic(scan_path,canonical_bytes(result)); files.append(scan_path)
    matched={r["symbol"] for r in result["rows"]}
    for symbol in sorted(matched):
        bars=bars_by_symbol.get(symbol)
        if not bars: raise ValueError(f"bars missing for {symbol}")
        payload={"schema_version":"1.0.0","scan_id":scan_id,"symbol":symbol,"timeframe":result["timeframe"],"as_of":result["as_of"],"partial_bar_policy":"excluded","bars":[b.to_dict() for b in bars]}
        path=staging/"bars"/f"{symbol.replace('.','_')}.json"; write_atomic(path,canonical_bytes(payload)); files.append(path)
    manifest={
      "schema_version":"1.1.0","scan_id":scan_id,"application":"market_radar","application_version":app_version,
      "scan_schema_version":result["schema_version"],"setup_id":result["setup_id"],"setup_version":result["setup_version"],
      "provider":result["provider"],"as_of":result["as_of"],"partial_bar_policy":result["partial_bar_policy"],
      "universe_id":result["universe_id"],"scan_scope":result["scan_scope"],
      "catalog_count":result["catalog_count"],"prefiltered_count":result["prefiltered_count"],"selected_count":result["selected_count"],
      "scanned_count":result["scanned_count"],"matched_count":result["matched_count"],"coverage_ratio":result["coverage_ratio"],"market_coverage_ratio":result["market_coverage_ratio"],
      "point_in_time_universe":result["point_in_time_universe"],"exclusions":result["exclusions"],"exclusion_details":result["exclusion_details"],"failures":result["failures"],
      "provenance":result["provenance"],"declarations":{"contains_outcomes":False,"contains_future_data":False,"triggers_backtest":False,"triggers_trading":False},
      "files":[{"path":str(p.relative_to(staging)).replace('\\','/'),"sha256":sha256_file(p),"bytes":p.stat().st_size} for p in sorted(files)],
    }
    manifest_path=staging/"manifest.json"; write_atomic(manifest_path,canonical_bytes(manifest))
    if final.exists(): shutil.rmtree(final)
    os.replace(staging,final); return final
