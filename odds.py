"""Sharp bookmaker odds from OddsPapi's free plan (250 requests a month), with caching.

Docs: https://oddspapi.io/docs  ·  tennis sportId 12  ·  match-winner market 121 (outcomes 121 = player 1, 122 = player 2)
Every network call is counted against the monthly budget, and answers are cached so a page
refresh never spends a request twice.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone

import requests

import store
from names import same_match

BASE = "https://api.oddspapi.io/v4"
PROVIDER = "oddspapi"
SPORT_TENNIS = 12
MATCH_WINNER = "121"
SHARP_ORDER = ["pinnacle", "betfair-ex", "betfair-exchange", "singbet", "sbobet"]
TIMEOUT = 25


class BudgetExceeded(RuntimeError):
    pass


def _get(endpoint: str, params: dict, api_key: str, budget: int):
    used = store.requests_this_month(PROVIDER)
    if used >= budget:
        raise BudgetExceeded(f"Monthly budget of {budget} OddsPapi requests used up.")
    ok = False
    try:
        r = requests.get(f"{BASE}/{endpoint}", params={**params, "apiKey": api_key}, timeout=TIMEOUT)
        ok = r.ok
        if r.status_code == 429:
            raise RuntimeError("OddsPapi says too many requests: wait a minute and try again.")
        if r.status_code in (401, 403):
            raise RuntimeError("OddsPapi rejected the API key. Check it in the sidebar or secrets.")
        r.raise_for_status()
        return r.json()
    finally:
        store.log_request(PROVIDER, endpoint, ok)


def fixtures(api_key: str, budget: int, days: int = 2, max_age_s: int = 6 * 3600) -> list[dict]:
    """Upcoming tennis fixtures (cached for 6 hours: one request covers the next `days` days)."""
    today = datetime.now(timezone.utc).date()
    key = f"oddspapi:fixtures:{today}:{days}"
    cached = store.cache_get(key, max_age_s)
    if cached is not None:
        return cached
    data = _get("fixtures", {"sportId": SPORT_TENNIS, "from": str(today),
                             "to": str(today + timedelta(days=days))}, api_key, budget)
    rows = data if isinstance(data, list) else data.get("data", data.get("fixtures", []))
    keep = [{
        "fixtureId": f.get("fixtureId"),
        "p1": f.get("participant1Name", ""),
        "p2": f.get("participant2Name", ""),
        "start": f.get("startTime"),
        "tournament": f.get("tournamentName", ""),
        "category": f.get("categoryName", ""),
        "status": f.get("statusName", ""),
        "hasOdds": f.get("hasOdds", True),
    } for f in rows if f.get("fixtureId")]
    store.cache_put(key, keep)
    return keep


def _parse_time(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def find_fixture(fx: list[dict], p0: str, p1: str, start: datetime | None) -> tuple[dict, int] | None:
    """Find the OddsPapi fixture for a Polymarket match. Returns (fixture, orientation)."""
    for f in fx:
        o = same_match(p0, p1, f["p1"], f["p2"])
        if o is None:
            continue
        fs = _parse_time(f["start"])
        if start and fs and abs((fs - start).total_seconds()) > 36 * 3600:
            continue
        return f, o
    return None


def _price(outcome: dict) -> float | None:
    players = outcome.get("players", {})
    entry = players.get("0") if isinstance(players, dict) else (players[0] if players else None)
    if isinstance(entry, list):
        entry = entry[-1] if entry else None
    if not entry or entry.get("active") is False:
        return None
    try:
        p = float(entry.get("price"))
    except (TypeError, ValueError):
        return None
    return p if p > 1 else None


def match_odds(api_key: str, budget: int, fixture_id, max_age_s: int = 20 * 60) -> dict | None:
    """Match-winner odds for one fixture: sharp book if present, otherwise the median of all books."""
    key = f"oddspapi:odds:{fixture_id}"
    data = store.cache_get(key, max_age_s)
    if data is None:
        data = _get("odds", {"fixtureId": fixture_id}, api_key, budget)
        store.cache_put(key, data)
    return parse_odds(data)


def parse_odds(data: dict | None) -> dict | None:
    """Pick sharp match-winner odds out of an OddsPapi /odds answer."""
    books = (data or {}).get("bookmakerOdds", {})
    pairs: dict[str, tuple[float, float]] = {}
    for slug, b in books.items():
        if b.get("suspended") or b.get("bookmakerIsActive") is False:
            continue
        mk = (b.get("markets") or {}).get(MATCH_WINNER)
        if not mk:
            continue
        oc = mk.get("outcomes", {})
        a, c = _price(oc.get("121", {})), _price(oc.get("122", {}))
        if a and c:
            pairs[slug] = (a, c)
    if not pairs:
        return None
    sharp = next((s for s in SHARP_ORDER if s in pairs), None)
    if sharp is None:
        sharp = next((s for s in pairs if "betfair" in s and "ex" in s), None)
    if sharp:
        a, c = pairs[sharp]
        return {"odds1": a, "odds2": c, "source": sharp, "books": len(pairs)}
    a = statistics.median(p[0] for p in pairs.values())
    c = statistics.median(p[1] for p in pairs.values())
    return {"odds1": a, "odds2": c, "source": f"median of {len(pairs)} books", "books": len(pairs)}


def describe(data) -> str:
    """Short plain-text summary of an OddsPapi /odds answer, for troubleshooting."""
    if not isinstance(data, dict):
        return f"Unexpected answer type: {type(data).__name__}"
    books = data.get("bookmakerOdds")
    if not books:
        return f"No bookmaker odds in the answer. Top-level fields: {', '.join(list(data)[:12]) or 'none'}"
    parts = []
    for slug, b in list(books.items())[:6]:
        mk = list((b.get("markets") or {}).keys())[:8]
        parts.append(f"{slug}: markets {', '.join(mk) or 'none'}" + (" (suspended)" if b.get("suspended") else ""))
    return f"{len(books)} bookmakers. " + "; ".join(parts)
