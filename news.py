"""Free news check: Google News RSS headlines from the last 2 days, flagged by keyword.

Used only as a warning next to a hint. News cannot be back-tested, so it never changes the edge.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests

import store

WARN_WORDS = ["injur", "withdr", "retire", "illness", "ill ", "sick", "blister", "wrist", "knee", "ankle", "back pain",
              "shoulder", "hamstring", "abdominal", "medical timeout", "physio", "pulls out", "pulled out", "doubtful",
              "fitness", "strain", "tear", "surgery", "walkover", "covid", "fever"]


def search_url(player: str) -> str:
    return f"https://news.google.com/search?q={quote_plus(chr(34) + player + chr(34) + ' tennis')}&hl=en"


def headlines(player: str, max_age_s: int = 30 * 60) -> list[dict]:
    """Recent headlines mentioning the player with tennis, each marked if it hits a warning word."""
    key = f"news:{player.lower()}"
    cached = store.cache_get(key, max_age_s)
    if cached is not None:
        return cached
    q = f'"{player}" tennis when:2d'
    url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en"
    out: list[dict] = []
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 tennis-edge-paper"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        surname = player.split()[-1].lower() if player.split() else ""
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            if surname and surname not in title.lower():
                continue
            low = title.lower()
            hit = next((w.strip() for w in WARN_WORDS if w in low), None)
            when = item.findtext("pubDate")
            try:
                when = parsedate_to_datetime(when).isoformat() if when else None
            except (TypeError, ValueError):
                pass
            out.append({"title": re.sub(r"\s+", " ", title), "link": item.findtext("link"), "when": when, "warning": hit})
            if len(out) >= 8:
                break
    except Exception as e:  # network or parse problem: no flags rather than a crash
        out = [{"title": f"News check failed: {e}", "link": None, "when": None, "warning": None}]
    store.cache_put(key, out)
    return out


def warnings(player: str) -> list[dict]:
    return [h for h in headlines(player) if h.get("warning")]
