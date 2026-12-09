"""SQLite persistence: devices, events and hourly presence."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    mac         TEXT PRIMARY KEY,
    ip          TEXT,
    hostname    TEXT,
    vendor      TEXT,
    label       TEXT,
    kind        TEXT,
    randomized  INTEGER NOT NULL DEFAULT 0,
    trusted     INTEGER NOT NULL DEFAULT 0,
    online      INTEGER NOT NULL DEFAULT 0,
    first_seen  REAL NOT NULL,
    last_seen   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    ts    REAL NOT NULL,
    mac   TEXT NOT NULL,
    type  TEXT NOT NULL,          -- new | join | leave
    ip    TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS presence (
    mac   TEXT NOT NULL,
    hour  INTEGER NOT NULL,       -- unix time // 3600
    PRIMARY KEY (mac, hour)
);
CREATE TABLE IF NOT EXISTS speedtests (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL NOT NULL,
    ping    REAL,                 -- ms
    jitter  REAL,                 -- ms
    down    REAL,                 -- Mbps
    up      REAL,                 -- Mbps
    server  TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

DEVICE_COLS = (
    "mac", "ip", "hostname", "vendor", "model", "label", "kind", "randomized",
    "trusted", "online", "first_seen", "last_seen",
)


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(devices)")}
        if "model" not in cols:  # added in 1.1
            self._db.execute("ALTER TABLE devices ADD COLUMN model TEXT")
        self._db.commit()

    # ---------------------------------------------------------------- meta
    def get_meta(self, key: str, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_meta(self, key: str, value) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._db.commit()

    # ------------------------------------------------------------- devices
    def devices(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM devices").fetchall()
        return [dict(r) for r in rows]

    def device(self, mac: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM devices WHERE mac=?", (mac,)).fetchone()
        return dict(row) if row else None

    def upsert_device(self, dev: dict) -> None:
        """Insert a full record, or update only the given fields of an existing one."""
        cols = [c for c in DEVICE_COLS if c in dev]
        sets = [c for c in cols if c != "mac"]
        with self._lock:
            cur = self._db.execute(
                f"UPDATE devices SET {', '.join(f'{c}=?' for c in sets)} WHERE mac=?",
                [dev[c] for c in sets] + [dev["mac"]],
            )
            if cur.rowcount == 0:
                self._db.execute(
                    f"INSERT INTO devices({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                    [dev[c] for c in cols],
                )
            self._db.commit()

    def update_device(self, mac: str, **fields) -> bool:
        fields = {k: v for k, v in fields.items() if k in ("label", "trusted", "kind")}
        if not fields:
            return False
        with self._lock:
            cur = self._db.execute(
                f"UPDATE devices SET {', '.join(f'{k}=?' for k in fields)} WHERE mac=?",
                [*fields.values(), mac],
            )
            self._db.commit()
        return cur.rowcount > 0

    def trust_all(self) -> int:
        with self._lock:
            cur = self._db.execute("UPDATE devices SET trusted=1 WHERE trusted=0")
            self._db.commit()
        return cur.rowcount

    def forget(self, mac: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM devices WHERE mac=?", (mac,))
            self._db.execute("DELETE FROM presence WHERE mac=?", (mac,))
            self._db.commit()
        return cur.rowcount > 0

    # -------------------------------------------------------------- events
    def add_event(self, mac: str, type_: str, ip: str | None, ts: float | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO events(ts, mac, type, ip) VALUES(?, ?, ?, ?)",
                (ts or time.time(), mac, type_, ip),
            )
            self._db.commit()

    def events(self, since: float = 0, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT e.*, d.label, d.hostname, d.vendor, d.model, d.kind, d.randomized "
                "FROM events e LEFT JOIN devices d ON d.mac = e.mac "
                "WHERE e.ts >= ? ORDER BY e.ts DESC, e.id DESC LIMIT ?",
                (since, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------- speed tests
    def add_speedtest(self, r: dict, ts: float | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO speedtests(ts, ping, jitter, down, up, server) VALUES(?, ?, ?, ?, ?, ?)",
                (ts or time.time(), r.get("ping"), r.get("jitter"), r.get("down"), r.get("up"), r.get("server")),
            )
            self._db.commit()

    def speedtests(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM speedtests ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ presence
    def mark_presence(self, macs, ts: float | None = None) -> None:
        hour = int((ts or time.time()) // 3600)
        with self._lock:
            self._db.executemany(
                "INSERT OR IGNORE INTO presence(mac, hour) VALUES(?, ?)",
                [(m, hour) for m in macs],
            )
            self._db.commit()

    def presence(self, hours: int = 24) -> dict[str, set[int]]:
        start = int(time.time() // 3600) - hours + 1
        with self._lock:
            rows = self._db.execute(
                "SELECT mac, hour FROM presence WHERE hour >= ?", (start,)
            ).fetchall()
        out: dict[str, set[int]] = {}
        for r in rows:
            out.setdefault(r["mac"], set()).add(r["hour"])
        return out

    def prune(self, keep_days: int = 30) -> None:
        cutoff = time.time() - keep_days * 86400
        with self._lock:
            self._db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self._db.execute("DELETE FROM presence WHERE hour < ?", (int(cutoff // 3600),))
            self._db.commit()
