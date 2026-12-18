"""History model: player ratings built from Polymarket's own settled tennis markets.

Free, no API key. Once a day the app pulls newly settled singles markets (ATP, WTA, ITF, UTR),
replays them in date order through an Elo rating, and keeps per-player form and fatigue.
For an upcoming match it returns the model's win chance plus warning flags.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

import store
from names import norm
from polymarket import GAMMA, _loads, parse_time

SERIES_IDS = {"atp": 10365, "wta": 10366, "itf": 11634, "utr-games": 13263}

# How much to trust the history model vs the market, per match type. Fitted on 8,957 settled
# Polymarket matches (15 Sep - 17 Dec 2026), Brier score, walk-forward ratings:
#   ATP: market 0.2026, model 0.2512, 10% blend 0.2032 -> model adds nothing
#   WTA: market 0.2075, model 0.2536, 10% blend 0.2080 -> model adds nothing
#   ITF: market 0.1878, model 0.2278, 10% blend 0.1873 -> tiny help at most
#   UTR: market 0.2199, model 0.2062, 50% blend 0.2042 -> model clearly helps (333 matches only)
MODEL_WEIGHT = {"atp": 0.10, "wta": 0.10, "itf": 0.10, "utr-games": 0.50}

# Situation effects measured on the same sample (actual win % minus price-implied win %),
# applied at half size to allow for luck in a single sample:
#   no match for 30+ days ("rusty"):          -4.9 pts (249 matches) -> -2.5 pts
#   2+ matches in 3 days vs a rested opponent: +3.5 pts (795 matches) -> +1.75 pts
ADJ_RUSTY = -0.025
ADJ_BUSY = 0.0175
START_RATING = 1500.0
TIMEOUT = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    cid TEXT PRIMARY KEY, series TEXT, g REAL, p0 TEXT, p1 TEXT, w INTEGER, title TEXT
);
CREATE INDEX IF NOT EXISTS results_g ON results(g);
"""


def init():
    with store.conn() as c:
        c.executescript(SCHEMA)


# ------------------------------------------------------------------ history download
def _day(series: str, day: datetime) -> list[tuple]:
    rows, s = [], requests.Session()
    a, b = day.strftime("%Y-%m-%dT00:00:00Z"), (day + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
    for off in range(0, 3000, 100):
        r = s.get(f"{GAMMA}/events", params={"series_id": SERIES_IDS[series], "closed": "true", "limit": 100,
                                             "offset": off, "start_date_min": a, "start_date_max": b}, timeout=TIMEOUT)
        r.raise_for_status()
        batch = r.json()
        for ev in batch:
            m = next((m for m in ev.get("markets", []) if m.get("sportsMarketType") == "moneyline"), None)
            if not m:
                continue
            px, out = _loads(m.get("outcomePrices"), []), _loads(m.get("outcomes"), [])
            if len(out) != 2 or any("/" in o for o in out) or len(px) != 2:
                continue
            w = 0 if px[0] == "1" else 1 if px[1] == "1" else None
            if w is None:
                continue
            g = parse_time(m.get("gameStartTime")) or parse_time(ev.get("startDate"))
            if g:
                rows.append((m.get("conditionId"), series, g.timestamp(), out[0], out[1], w, ev.get("title", "")))
        if len(batch) < 100:
            break
    return rows


def sync(days_back: int = 150, progress=None) -> int:
    """Download settled matches not yet stored. First run back-fills `days_back` days."""
    init()
    with store.conn() as c:
        last = c.execute("SELECT MAX(g) FROM results").fetchone()[0]
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days_back) if last is None else \
        datetime.fromtimestamp(last, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=3)
    jobs = [(s, start + timedelta(days=i)) for i in range((today - start).days + 1) for s in SERIES_IDS]
    added = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        for k, rows in enumerate(ex.map(lambda j: _day(*j), jobs), 1):
            if rows:
                with store.conn() as c:
                    before = c.total_changes
                    c.executemany("INSERT OR IGNORE INTO results VALUES (?,?,?,?,?,?,?)", rows)
                    added += c.total_changes - before
            if progress:
                progress(k / len(jobs))
    store.cache_put("model:last_sync", time.time())
    return added


def last_sync() -> float | None:
    return store.cache_get("model:last_sync", 10 ** 9)


def result_count() -> int:
    init()
    with store.conn() as c:
        return c.execute("SELECT COUNT(*) FROM results").fetchone()[0]


# ------------------------------------------------------------------ ratings
@dataclass
class Player:
    rating: float = START_RATING
    n: int = 0
    times: list = field(default_factory=list)
    results: list = field(default_factory=list)


def k_factor(n: int) -> float:
    return 250 / (n + 5) ** 0.4


def expected(ra: float, rb: float) -> float:
    return 1 / (1 + 10 ** ((rb - ra) / 400))


def build(rows: list[tuple]) -> dict[str, Player]:
    """rows: (g, p0, p1, w) in any order. Returns ratings keyed by normalised name."""
    players: dict[str, Player] = {}
    for g, p0, p1, w in sorted(rows, key=lambda r: r[0]):
        a = players.setdefault(norm(p0), Player())
        b = players.setdefault(norm(p1), Player())
        e = expected(a.rating, b.rating)
        s = 1.0 if w == 0 else 0.0
        a.rating += k_factor(a.n) * (s - e)
        b.rating -= k_factor(b.n) * (s - e)
        for p, res in ((a, s), (b, 1 - s)):
            p.n += 1
            p.times.append(g)
            p.results.append(res)
    return players


def load_ratings() -> dict[str, Player]:
    init()
    with store.conn() as c:
        rows = c.execute("SELECT g, p0, p1, w FROM results").fetchall()
    return build([tuple(r) for r in rows])


# ------------------------------------------------------------------ prediction
def fatigue(p: Player | None, at: float) -> tuple[int, float | None]:
    """Matches in the 72h before `at`, and days since the last match before `at`."""
    if not p or not p.times:
        return 0, None
    recent = [t for t in p.times if at - 72 * 3600 <= t < at]
    before = [t for t in p.times if t < at]
    return len(recent), ((at - before[-1]) / 86400 if before else None)


def form(p: Player | None, last: int = 10) -> float | None:
    if not p or not p.results:
        return None
    r = p.results[-last:]
    return sum(r) / len(r)


@dataclass
class Prediction:
    elo0: float | None          # pure history-model chance that player 0 wins (None: not enough history)
    n0: int
    n1: int
    adj0: float                 # situation adjustment for player 0 (rust, busy schedule)
    flags: list[str]
    info: dict


def predict(players: dict[str, Player], name0: str, name1: str, start: datetime | None,
            min_matches: int = 5) -> Prediction:
    a, b = players.get(norm(name0)), players.get(norm(name1))
    n0, n1 = (a.n if a else 0), (b.n if b else 0)
    at = (start or datetime.now(timezone.utc)).timestamp()
    flags: list[str] = []
    info, adj0 = {}, 0.0
    busy, rusty = [], []
    for i, (name, p) in enumerate(((name0, a), (name1, b))):
        m72, days = fatigue(p, at)
        f = form(p)
        info[i] = {"rating": round(p.rating) if p else None, "matches": p.n if p else 0, "last3days": m72,
                   "days_since": None if days is None else round(days, 1), "form10": f}
        busy.append(m72 >= 2)
        rusty.append(days is not None and days > 30)
        if days is not None and days > 30:
            flags.append(f"{name}: no match for {days:.0f} days (rusty players won 4.9 pts less than priced)")
        if m72 >= 3:
            flags.append(f"{name}: {m72} matches in the last 3 days")
        if f is not None and p.n >= 8 and f <= 0.2:
            flags.append(f"{name}: won only {round(f*min(10, p.n))} of last {min(10, p.n)}")
    if rusty[0] and not rusty[1]:
        adj0 += ADJ_RUSTY
    if rusty[1] and not rusty[0]:
        adj0 -= ADJ_RUSTY
    if busy[0] and info[1]["last3days"] == 0:
        adj0 += ADJ_BUSY
    if busy[1] and info[0]["last3days"] == 0:
        adj0 -= ADJ_BUSY
    if n0 < min_matches or n1 < min_matches:
        return Prediction(None, n0, n1, adj0, flags, info)
    return Prediction(expected(a.rating, b.rating), n0, n1, adj0, flags, info)


def fair_chance(pred: Prediction, mid0: float | None, series: str) -> float | None:
    """Fair chance player 0 wins: market mid shrunk towards the model, plus situation adjustment."""
    if mid0 is None:
        return None
    w = MODEL_WEIGHT.get(series, 0.1)
    base = mid0 if pred.elo0 is None else w * pred.elo0 + (1 - w) * mid0
    return min(max(base + pred.adj0, 0.01), 0.99)


def blend(model_p: float, market_p: float, weight: float) -> float:
    """Shrink the model towards the market price: weight 0 = market only, 1 = model only."""
    return weight * model_p + (1 - weight) * market_p
