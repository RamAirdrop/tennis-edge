"""SQLite storage for paper trades, typed-in odds, cached API answers and the API request log."""
from __future__ import annotations

import calendar
import json
import os
import sqlite3
import time
from contextlib import contextmanager

DB_PATH = os.environ.get("TENNIS_EDGE_DB", "paper_trades.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    condition_id TEXT NOT NULL,
    market_slug TEXT,
    title TEXT,
    series TEXT,
    player TEXT,
    opponent TEXT,
    side INTEGER,
    token_id TEXT,
    start_ts REAL,
    stake REAL,
    ask REAL,
    fill_price REAL,
    fair REAL,
    edge REAL,
    odds_source TEXT,
    fee_rate REAL,
    shares REAL,
    fee REAL,
    status TEXT DEFAULT 'OPEN',      -- OPEN / WON / LOST / VOID
    pnl REAL,
    close_price REAL,
    clv REAL,
    settled_at REAL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS manual_odds (
    condition_id TEXT PRIMARY KEY,
    odds0 REAL, odds1 REAL, source TEXT, saved_at REAL
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY, saved_at REAL, value TEXT
);
CREATE TABLE IF NOT EXISTS api_log (
    ts REAL, provider TEXT, endpoint TEXT, ok INTEGER
);
"""


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)


# ---------- cache ----------
def cache_get(key: str, max_age_s: float):
    with conn() as c:
        r = c.execute("SELECT saved_at, value FROM cache WHERE key=?", (key,)).fetchone()
    if r and time.time() - r["saved_at"] <= max_age_s:
        return json.loads(r["value"])
    return None


def cache_put(key: str, value) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)", (key, time.time(), json.dumps(value)))


# ---------- API request budget ----------
def log_request(provider: str, endpoint: str, ok: bool) -> None:
    with conn() as c:
        c.execute("INSERT INTO api_log VALUES (?,?,?,?)", (time.time(), provider, endpoint, int(ok)))


def requests_this_month(provider: str) -> int:
    t = time.gmtime()
    start = calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0))
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM api_log WHERE provider=? AND ts>=?", (provider, start)).fetchone()[0]


# ---------- manual odds ----------
def save_manual_odds(condition_id: str, odds0: float, odds1: float, source: str) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO manual_odds VALUES (?,?,?,?,?)",
                  (condition_id, odds0, odds1, source, time.time()))


def manual_odds() -> dict[str, dict]:
    with conn() as c:
        return {r["condition_id"]: dict(r) for r in c.execute("SELECT * FROM manual_odds")}


# ---------- trades ----------
def add_trade(**t) -> int:
    t.setdefault("created_at", time.time())
    cols = ",".join(t)
    with conn() as c:
        cur = c.execute(f"INSERT INTO trades ({cols}) VALUES ({','.join('?' * len(t))})", tuple(t.values()))
        return cur.lastrowid


def update_trade(trade_id: int, **fields) -> None:
    sets = ",".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE trades SET {sets} WHERE id=?", (*fields.values(), trade_id))


def delete_trade(trade_id: int) -> None:
    with conn() as c:
        c.execute("DELETE FROM trades WHERE id=?", (trade_id,))


def trades(status: str | None = None) -> list[dict]:
    q, a = "SELECT * FROM trades", ()
    if status:
        q, a = q + " WHERE status=?", (status,)
    with conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY created_at DESC", a)]


def has_open_trade(condition_id: str) -> bool:
    with conn() as c:
        return c.execute("SELECT 1 FROM trades WHERE condition_id=? AND status='OPEN'", (condition_id,)).fetchone() is not None


def import_trades(rows: list[dict]) -> int:
    """Restore trades from a CSV backup (skips rows whose id already exists)."""
    n = 0
    with conn() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(trades)")]
        for r in rows:
            vals = {k: (None if v == "" else v) for k, v in r.items() if k in cols}
            if not vals.get("condition_id"):
                continue
            if vals.get("id") and c.execute("SELECT 1 FROM trades WHERE id=?", (vals["id"],)).fetchone():
                continue
            c.execute(f"INSERT INTO trades ({','.join(vals)}) VALUES ({','.join('?' * len(vals))})", tuple(vals.values()))
            n += 1
    return n
