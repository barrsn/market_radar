"""Watchlists and price alerts (SQLite, local user state).

Alerts fire on a false -> true transition of their condition and then respect
a cooldown, so a price sitting above a level does not spam. They are
notifications only; nothing here places orders.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .schemas import iso_utc, parse_utc, utc_now

SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
NAME = re.compile(r"^[\w .\-]{1,40}$")
ALERT_KINDS = {
    "price_above": "last price rises above the level",
    "price_below": "last price falls below the level",
    "change_above": "day change rises above the level (percent)",
    "change_below": "day change falls below the level (percent)",
}
MAX_WATCHLIST_SYMBOLS = 500
MAX_ALERTS = 200
log = logging.getLogger(__name__)


def clean_symbol(value) -> str:
    symbol = str(value or "").strip().upper()
    if not SYMBOL.match(symbol):
        raise ValueError(f"invalid symbol: {symbol[:16]!r}")
    return symbol


def condition_met(kind: str, level: float, quote: dict) -> bool | None:
    if kind in ("price_above", "price_below"):
        price = quote.get("price")
        if price is None:
            return None
        return price > level if kind == "price_above" else price < level
    change = quote.get("change_percent")
    if change is None:
        return None
    return change * 100 > level if kind == "change_above" else change * 100 < level


class WatchStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.last_state: dict[int, bool] = {}
        with self._connect() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS watchlists(name TEXT PRIMARY KEY, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS watchlist_items(
              watchlist TEXT NOT NULL REFERENCES watchlists(name) ON DELETE CASCADE,
              symbol TEXT NOT NULL, added_at TEXT NOT NULL, note TEXT,
              PRIMARY KEY(watchlist, symbol));
            CREATE TABLE IF NOT EXISTS alert_rules(
              id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, kind TEXT NOT NULL,
              level REAL NOT NULL, cooldown_seconds INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
              note TEXT, created_at TEXT NOT NULL, last_fired_at TEXT);
            CREATE TABLE IF NOT EXISTS alert_events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER NOT NULL, symbol TEXT NOT NULL,
              fired_at TEXT NOT NULL, price REAL, change_percent REAL, message TEXT NOT NULL, source TEXT);
            """)
            if not conn.execute("SELECT 1 FROM watchlists").fetchone():
                conn.execute("INSERT INTO watchlists VALUES('Default', ?)", (iso_utc(utc_now()),))

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _run(self, sql: str, params=()) -> int | None:
        with self.lock, self._connect() as conn:
            return conn.execute(sql, params).lastrowid

    # -- watchlists ------------------------------------------------------
    def watchlists(self) -> list[dict]:
        with self._connect() as conn:
            lists = conn.execute("SELECT name, created_at FROM watchlists ORDER BY name COLLATE NOCASE").fetchall()
            items = conn.execute("SELECT watchlist, symbol, added_at, note FROM watchlist_items ORDER BY added_at").fetchall()
        out = {row["name"]: {"name": row["name"], "created_at": row["created_at"], "items": []} for row in lists}
        for item in items:
            out[item["watchlist"]]["items"].append({"symbol": item["symbol"], "added_at": item["added_at"], "note": item["note"]})
        return list(out.values())

    def symbols(self, name: str) -> list[str]:
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM watchlists WHERE name=?", (name,)).fetchone():
                raise ValueError(f"unknown watchlist: {name}")
            return [row["symbol"] for row in conn.execute("SELECT symbol FROM watchlist_items WHERE watchlist=? ORDER BY added_at", (name,))]

    def create_watchlist(self, name) -> None:
        name = str(name or "").strip()
        if not NAME.match(name):
            raise ValueError("watchlist name must be 1-40 letters, digits, spaces, dots or dashes")
        self._run("INSERT OR IGNORE INTO watchlists VALUES(?, ?)", (name, iso_utc(utc_now())))

    def delete_watchlist(self, name) -> None:
        self._run("DELETE FROM watchlists WHERE name=?", (str(name),))

    def add_symbols(self, name, symbols, note=None) -> None:
        clean = list(dict.fromkeys(clean_symbol(s) for s in symbols))
        now = iso_utc(utc_now())
        # The cap is checked under the same lock as the insert: checking first and
        # inserting later let concurrent adds overshoot it (10 threads took a 497/500
        # list to 507). Only symbols not already on the list count, since the insert
        # ignores duplicates -- re-adding a present symbol to a full list is a no-op,
        # not an overflow.
        with self.lock:
            existing = set(self.symbols(name))
            new = [s for s in clean if s not in existing]
            if len(existing) + len(new) > MAX_WATCHLIST_SYMBOLS:
                raise ValueError(f"a watchlist holds at most {MAX_WATCHLIST_SYMBOLS} symbols")
            with self._connect() as conn:
                conn.executemany("INSERT OR IGNORE INTO watchlist_items VALUES(?, ?, ?, ?)", [(name, s, now, (note or None)) for s in new])

    def remove_symbol(self, name, symbol) -> None:
        self._run("DELETE FROM watchlist_items WHERE watchlist=? AND symbol=?", (name, clean_symbol(symbol)))

    # -- alerts ----------------------------------------------------------
    def rules(self, enabled_only: bool = False) -> list[dict]:
        with self._connect() as conn:
            sql = "SELECT * FROM alert_rules" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY id"
            return [dict(row) for row in conn.execute(sql)]

    def add_rule(self, symbol, kind, level, cooldown_minutes=15, note=None) -> dict:
        symbol = clean_symbol(symbol)
        if kind not in ALERT_KINDS:
            raise ValueError(f"alert kind must be one of {sorted(ALERT_KINDS)}")
        level = float(level)
        cooldown = int(float(cooldown_minutes) * 60)
        if not 0 <= cooldown <= 7 * 86400:
            raise ValueError("cooldown must be between 0 minutes and 7 days")
        if len(self.rules()) >= MAX_ALERTS:
            raise ValueError(f"at most {MAX_ALERTS} alerts")
        rule_id = self._run("INSERT INTO alert_rules(symbol, kind, level, cooldown_seconds, note, created_at) VALUES(?, ?, ?, ?, ?, ?)",
                            (symbol, kind, level, cooldown, (str(note)[:120] if note else None), iso_utc(utc_now())))
        return {"id": rule_id, "symbol": symbol, "kind": kind, "level": level}

    def set_enabled(self, rule_id: int, enabled: bool) -> None:
        self._run("UPDATE alert_rules SET enabled=? WHERE id=?", (1 if enabled else 0, int(rule_id)))
        self.last_state.pop(int(rule_id), None)

    def delete_rule(self, rule_id: int) -> None:
        self._run("DELETE FROM alert_rules WHERE id=?", (int(rule_id),))
        self.last_state.pop(int(rule_id), None)

    def events(self, after_id: int = 0, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM alert_events WHERE id>? ORDER BY id DESC LIMIT ?", (int(after_id), int(limit))).fetchall()
        return [dict(row) for row in rows]

    def evaluate(self, quotes: dict[str, dict], now_epoch: float | None = None) -> list[dict]:
        """Fire rules whose condition turned true; returns the new events."""
        now_epoch = time.time() if now_epoch is None else now_epoch
        fired = []
        for rule in self.rules(enabled_only=True):
            quote = quotes.get(rule["symbol"])
            if not quote:
                continue
            met = condition_met(rule["kind"], rule["level"], quote)
            if met is None:
                continue
            previous = self.last_state.get(rule["id"])
            self.last_state[rule["id"]] = met
            if not met or previous is not False:
                continue  # fire only on an observed false -> true transition
            if rule["last_fired_at"]:
                if now_epoch - parse_utc(rule["last_fired_at"]).timestamp() < rule["cooldown_seconds"]:
                    continue
            stamp = iso_utc(utc_now())
            value = f"{quote.get('price')}" if rule["kind"].startswith("price") else f"{(quote.get('change_percent') or 0) * 100:.2f}%"
            message = f"{rule['symbol']} {ALERT_KINDS[rule['kind']].replace('the level', str(rule['level']))}: {value}"
            with self.lock, self._connect() as conn:
                event_id = conn.execute("INSERT INTO alert_events(rule_id, symbol, fired_at, price, change_percent, message, source) VALUES(?, ?, ?, ?, ?, ?, ?)",
                                      (rule["id"], rule["symbol"], stamp, quote.get("price"), quote.get("change_percent"), message, quote.get("quote_source"))).lastrowid
                conn.execute("UPDATE alert_rules SET last_fired_at=? WHERE id=?", (stamp, rule["id"]))
            fired.append({"id": event_id, "rule_id": rule["id"], "symbol": rule["symbol"], "fired_at": stamp, "message": message})
        return fired


class AlertMonitor(threading.Thread):
    """Checks enabled alert symbols every ``interval`` seconds while any exist."""

    def __init__(self, store: WatchStore, live, interval: float = 15.0):
        super().__init__(name="alert-monitor", daemon=True)
        self.store, self.live, self.interval = store, live, interval
        self.stop_event = threading.Event()
        self.last_run_at = None
        self.last_error = None

    def run(self) -> None:
        while not self.stop_event.wait(self.interval):
            symbols = sorted({rule["symbol"] for rule in self.store.rules(enabled_only=True)})
            if not symbols:
                continue
            try:
                payload = self.live.quotes(symbols[:200], ttl=max(1.0, self.interval - 1))
                self.store.evaluate({row["symbol"]: row for row in payload["rows"]})
                self.last_run_at = iso_utc(utc_now())
                self.last_error = None
            except Exception as exc:  # the monitor must keep running
                self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
                log.warning("alert monitor pass failed: %s", self.last_error)


class WatchlistUniverses:
    """Wraps the universe catalog so `watchlist:<name>` can be scanned like any universe."""

    PREFIX = "watchlist:"

    def __init__(self, catalog, store: WatchStore):
        self.catalog, self.store = catalog, store

    def __getattr__(self, name):
        return getattr(self.catalog, name)

    def get(self, universe_id, *args, **kwargs):
        if str(universe_id).startswith(self.PREFIX):
            name = universe_id[len(self.PREFIX):]
            symbols = self.store.symbols(name)
            if not symbols:
                raise ValueError(f"watchlist {name} is empty")
            return {"universe_id": universe_id, "display_name": f"Watchlist {name}", "symbols": symbols, "catalog_count": len(symbols),
                    "source_status": "user_watchlist", "catalog_quality": "user_defined", "point_in_time": False}
        return self.catalog.get(universe_id, *args, **kwargs)

    def list(self):
        base = self.catalog.list()
        extra = [{"universe_id": f"{self.PREFIX}{w['name']}", "display_name": f"Watchlist · {w['name']}", "catalog_count": len(w["items"])}
                 for w in self.store.watchlists() if w["items"]]
        return [*base, *extra]
