from __future__ import annotations
import hashlib, json, logging, os, tempfile, time
from pathlib import Path
from typing import Any

class FileCache:
    def __init__(self, root: Path, ttl_seconds: int):
        self.root = root
        self.ttl_seconds = ttl_seconds
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # 32 hex chars keep paths well under the Windows 260-character limit.
        return self.root / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".json")

    def get(self, key: str, max_age: float | None = None) -> Any | None:
        path = self._path(key)
        try:
            stat = path.stat()
            if time.time() - stat.st_mtime > (self.ttl_seconds if max_age is None else max_age):
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None

    def set(self, key: str, value: Any) -> None:
        path = self._path(key)
        try:
            fd, tmp_name = tempfile.mkstemp(prefix="c", suffix=".tmp", dir=self.root)
        except OSError:
            logging.getLogger(__name__).warning("cache write skipped for %s", path.name)
            return  # the cache is an optimisation; a failed write must not fail the fetch
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush(); os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except OSError:
            logging.getLogger(__name__).warning("cache write failed for %s", path.name)
        finally:
            try: os.unlink(tmp_name)
            except FileNotFoundError: pass

    def prune(self, max_age_seconds: float, max_files: int = 20000) -> int:
        """Evict this cache's own entries that are too old, then the oldest beyond ``max_files``."""
        removed = 0
        try:
            entries = sorted(((p.stat().st_mtime, p) for p in self.root.glob("*.json")), reverse=True)
        except OSError:
            return 0
        cutoff = time.time() - max_age_seconds
        for index, (mtime, path) in enumerate(entries):
            if mtime < cutoff or index >= max_files:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed

    def stats(self) -> dict:
        try:
            files = [p.stat() for p in self.root.glob("*.json")]
        except OSError:
            files = []
        return {
            "entries": len(files),
            "bytes": sum(f.st_size for f in files),
            "newest_age_seconds": round(time.time() - max(f.st_mtime for f in files), 1) if files else None,
        }
