"""Player-name matching between Polymarket and bookmaker feeds."""
from __future__ import annotations

import re
import unicodedata


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("-", " ")
    s = re.sub(r"[^a-z/ ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[ /]", norm(name)) if len(t) > 1}


def surname(name: str) -> str:
    """Best guess at the surname: handles 'Sinner J.', 'Sinner, Jannik' and 'Jannik Sinner'."""
    raw = name or ""
    if "," in raw:
        return norm(raw.split(",")[0])
    n = norm(raw)
    parts = n.split()
    if not parts:
        return ""
    # 'sinner j' style: trailing single letters are initials
    while len(parts) > 1 and len(parts[-1]) == 1:
        parts.pop()
    if len(parts) != len(n.split()):
        return " ".join(parts)
    return parts[-1]


def same_player(a: str, b: str) -> bool:
    sa, sb = surname(a), surname(b)
    if not sa or not sb:
        return False
    ta, tb = tokens(a), tokens(b)
    # surname of one must appear in the other's tokens
    return (sa.split()[-1] in tb) or (sb.split()[-1] in ta)


def same_match(p1: str, p2: str, q1: str, q2: str) -> int | None:
    """Return 0 if (p1,p2) lines up with (q1,q2), 1 if reversed, None if no match."""
    if same_player(p1, q1) and same_player(p2, q2):
        return 0
    if same_player(p1, q2) and same_player(p2, q1):
        return 1
    return None
