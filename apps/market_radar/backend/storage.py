from __future__ import annotations
import json, sqlite3, threading
from pathlib import Path

# Scan history is bounded. Every scan -- including each auto-rescan (as often as every 5
# minutes, ~288 a trading day) and each leg of a multi-timeframe scan -- stores its full
# result (~85 KB measured), so an unbounded table grows by tens of MB a day. The oldest
# runs beyond the cap are pruned on save. Saved scans (named presets) live in their own
# table and are never touched.
DEFAULT_MAX_STORED_SCANS = 2000


class Storage:
    def __init__(self, database_path: Path, max_stored_scans: int = DEFAULT_MAX_STORED_SCANS):
        database_path.parent.mkdir(parents=True, exist_ok=True)
        self.path=database_path; self.lock=threading.Lock(); self._init()
        self.max_stored_scans = max(1, int(max_stored_scans))
    def _connect(self):
        conn=sqlite3.connect(self.path, timeout=5); conn.row_factory=sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL"); conn.execute("PRAGMA busy_timeout=5000")
        return conn
    def _init(self):
        conn=self._connect()
        try:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS scan_runs(
              scan_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL,
              setup_id TEXT NOT NULL, timeframe TEXT NOT NULL, provider TEXT NOT NULL,
              matched_count INTEGER NOT NULL DEFAULT 0, result_json TEXT
            );
            CREATE TABLE IF NOT EXISTS saved_scans(
              name TEXT PRIMARY KEY, request_json TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            """)
            conn.commit()
        finally:
            conn.close()
    def save_result(self,result):
        with self.lock:
            conn=self._connect()
            try:
                conn.execute("INSERT OR REPLACE INTO scan_runs(scan_id,created_at,status,setup_id,timeframe,provider,matched_count,result_json) VALUES(?,?,?,?,?,?,?,?)",
                 (result["scan_id"],result["created_at"],result.get("status","completed"),result["setup_id"],result["timeframe"],result["provider"],result["matched_count"],json.dumps(result,separators=(",",":"))))
                # Keep the newest `max_stored_scans` runs; scan_id breaks created_at ties so
                # the pruned set is deterministic.
                conn.execute(
                    "DELETE FROM scan_runs WHERE scan_id NOT IN ("
                    "SELECT scan_id FROM scan_runs ORDER BY created_at DESC, scan_id DESC LIMIT ?)",
                    (self.max_stored_scans,))
                conn.commit()
            finally:
                conn.close()
    def list_snapshots(self,limit=50):
        conn=self._connect()
        try:
            rows=conn.execute("SELECT scan_id,created_at,status,setup_id,timeframe,provider,matched_count FROM scan_runs ORDER BY created_at DESC LIMIT ?",(limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    def save_scan_preset(self, name, request, updated_at):
        clean_name=str(name).strip()
        if not clean_name or len(clean_name)>80:
            raise ValueError("saved scan name must contain 1-80 characters")
        with self.lock:
            conn=self._connect()
            try:
                conn.execute("INSERT OR REPLACE INTO saved_scans(name,request_json,updated_at) VALUES(?,?,?)",
                             (clean_name,json.dumps(request,separators=(",",":")),updated_at))
                conn.commit()
            finally:
                conn.close()
        return {"name":clean_name,"request":request,"updated_at":updated_at}

    def list_saved_scans(self):
        conn=self._connect()
        try:
            rows=conn.execute("SELECT name,request_json,updated_at FROM saved_scans ORDER BY name COLLATE NOCASE").fetchall()
            return [{"name":r["name"],"request":json.loads(r["request_json"]),"updated_at":r["updated_at"]} for r in rows]
        finally:
            conn.close()

