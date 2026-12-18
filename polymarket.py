"""Read-only access to Polymarket's public APIs. No account or key needed; nothing is traded."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import requests

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
DATA = "https://data-api.polymarket.com"
TIMEOUT = 20

# Polymarket series slugs for singles tennis
CATEGORIES = {
    "ATP (tour + Challenger)": "atp",
    "WTA (tour + WTA 125)": "wta",
    "ITF": "itf",
    "UTR": "utr-games",
}

_session = requests.Session()
_session.headers["User-Agent"] = "tennis-edge-paper/1.0"


def _loads(v, default):
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def parse_time(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip().replace(" ", "T")
    if s.endswith("+00"):
        s += ":00"
    s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def match_from_event(ev: dict) -> dict | None:
    """Turn a Gamma event into a flat match row (moneyline market only)."""
    m = next((m for m in ev.get("markets", []) if m.get("sportsMarketType") == "moneyline"), None)
    if not m or m.get("closed") or not m.get("acceptingOrders", True):
        return None
    outcomes = _loads(m.get("outcomes"), [])
    tokens = _loads(m.get("clobTokenIds"), [])
    if len(outcomes) != 2 or len(tokens) != 2:
        return None
    bid, ask = m.get("bestBid"), m.get("bestAsk")
    # bestBid/bestAsk refer to outcome 0. Buying outcome 1 means hitting outcome 0's bid.
    ask0 = float(ask) if ask not in (None, "") else None
    ask1 = round(1 - float(bid), 4) if bid not in (None, "") else None
    if ask0 is not None and not (0 < ask0 < 1):
        ask0 = None
    if ask1 is not None and not (0 < ask1 < 1):
        ask1 = None
    fee = m.get("feeSchedule") or {}
    title = ev.get("title", "")
    return {
        "event_id": ev.get("id"),
        "event_slug": ev.get("slug"),
        "series": ev.get("seriesSlug", ""),
        "tournament": title.split(":")[0] if ":" in title else "",
        "title": title,
        "condition_id": m.get("conditionId"),
        "market_slug": m.get("slug"),
        "p0": outcomes[0],
        "p1": outcomes[1],
        "token0": tokens[0],
        "token1": tokens[1],
        "start": parse_time(m.get("gameStartTime")) or parse_time(ev.get("startTime")),
        "ask0": ask0,
        "ask1": ask1,
        "mid0": round((ask0 + (1 - ask1)) / 2, 4) if ask0 is not None and ask1 is not None else None,
        "spread": float(m["spread"]) if m.get("spread") not in (None, "") else None,
        "liquidity": float(m.get("liquidityNum") or 0),
        "volume": float(m.get("volumeNum") or 0),
        "fee_rate": float(fee.get("rate", 0.05)) if m.get("feesEnabled", True) else 0.0,
        "url": f"https://polymarket.com/event/{ev.get('slug')}",
    }


def list_matches(series: list[str], max_events: int = 1500) -> list[dict]:
    """All open singles match markets for the chosen series."""
    rows: list[dict] = []
    wanted = set(series)
    offset = 0
    while offset < max_events:
        r = _session.get(f"{GAMMA}/events", params={
            "tag_slug": "tennis", "active": "true", "closed": "false",
            "limit": 100, "offset": offset}, timeout=TIMEOUT)
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        for ev in batch:
            if ev.get("seriesSlug") not in wanted:
                continue
            row = match_from_event(ev)
            if row:
                rows.append(row)
        if len(batch) < 100:
            break
        offset += 100
    seen, out = set(), []
    for r in rows:
        if r["condition_id"] not in seen:
            seen.add(r["condition_id"])
            out.append(r)
    return out


def order_book(token_id: str) -> dict:
    r = _session.get(f"{CLOB}/book", params={"token_id": token_id}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def fill_price(token_id: str, dollars: float) -> tuple[float | None, float]:
    """Average price to buy `dollars` worth by taking asks, and how much could be filled."""
    book = order_book(token_id)
    asks = sorted(((float(a["price"]), float(a["size"])) for a in book.get("asks", [])), key=lambda x: x[0])
    spent = shares = 0.0
    for price, size in asks:
        take = min(size, (dollars - spent) / price)
        if take <= 0:
            break
        spent += take * price
        shares += take
        if spent >= dollars - 1e-9:
            break
    return (spent / shares if shares else None), spent


def resolution(market_slugs: list[str]) -> dict[str, int | None]:
    """Winner index 0/1 for each settled market (keyed by market slug), -1 if voided, None if not settled."""
    out: dict[str, int | None] = {}
    for slug in market_slugs:
        r = _session.get(f"{GAMMA}/markets/slug/{slug}", timeout=TIMEOUT)
        if not r.ok:
            out[slug] = None
            continue
        m = r.json()
        prices = [float(p) for p in _loads(m.get("outcomePrices"), [])]
        win = None
        if m.get("closed") and len(prices) == 2:
            if prices[0] >= 0.99:
                win = 0
            elif prices[1] >= 0.99:
                win = 1
            elif abs(prices[0] - 0.5) < 0.01 and abs(prices[1] - 0.5) < 0.01:
                win = -1  # voided / split 50-50
        out[slug] = win
    return out


def price_before(token_id: str, ts: datetime) -> float | None:
    """Last traded/mid price of a token at or before `ts` (for closing line value)."""
    end = int(ts.timestamp())
    r = _session.get(f"{DATA}/v2/prices-history", params={
        "token_id": token_id, "start": end - 6 * 3600, "end": end, "bucket_seconds": 300}, timeout=TIMEOUT)
    if not r.ok:
        return None
    pts = [p for p in r.json().get("data", []) if p.get("timestamp", 0) <= end]
    return float(pts[-1]["price"]) if pts else None


def price_move(token_id: str, hours: int = 12) -> tuple[float | None, float | None]:
    """(price `hours` ago, latest price) for a token, from Polymarket's price history."""
    now = datetime.now(timezone.utc)
    end = int(now.timestamp())
    r = _session.get(f"{DATA}/v2/prices-history", params={
        "token_id": token_id, "start": end - (hours + 2) * 3600, "end": end, "bucket_seconds": 1800}, timeout=TIMEOUT)
    if not r.ok:
        return None, None
    pts = sorted((p["timestamp"], float(p["price"])) for p in r.json().get("data", []))
    if not pts:
        return None, None
    then = [p for t, p in pts if t <= end - hours * 3600]
    return (then[-1] if then else pts[0][1]), pts[-1][1]
