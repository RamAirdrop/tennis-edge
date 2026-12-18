"""Pure pricing logic: fair probabilities, Polymarket fees, edge and the buy/watch/skip hint.

Kept free of network and Streamlit code so it can be unit-tested.
"""
from __future__ import annotations

from dataclasses import dataclass

# Polymarket sports taker fee: fee = shares * rate * p * (1 - p)  (makers pay nothing)
DEFAULT_FEE_RATE = 0.05


def fair_probs(odds_a: float, odds_b: float) -> tuple[float, float]:
    """Remove the bookmaker margin from two decimal odds (proportional method)."""
    if not odds_a or not odds_b or odds_a <= 1 or odds_b <= 1:
        raise ValueError("decimal odds must be greater than 1")
    ia, ib = 1 / odds_a, 1 / odds_b
    return ia / (ia + ib), ib / (ia + ib)


def margin(odds_a: float, odds_b: float) -> float:
    """Bookmaker overround, e.g. 0.03 for a 3% margin."""
    return 1 / odds_a + 1 / odds_b - 1


def fee_per_share(price: float, fee_rate: float = DEFAULT_FEE_RATE) -> float:
    """Taker fee in dollars for one share bought at `price`."""
    return fee_rate * price * (1 - price)


def effective_cost(price: float, fee_rate: float = DEFAULT_FEE_RATE) -> float:
    """What one $1-payout share really costs when you take the ask."""
    return price + fee_per_share(price, fee_rate)


def edge(fair: float, ask: float, fee_rate: float = DEFAULT_FEE_RATE) -> float:
    """Expected profit per share in dollars (0.03 = 3 cents) after the taker fee."""
    return fair - effective_cost(ask, fee_rate)


def expected_roi(fair: float, ask: float, fee_rate: float = DEFAULT_FEE_RATE) -> float:
    """Expected return per $1 spent (including fee)."""
    return fair / effective_cost(ask, fee_rate) - 1


@dataclass
class Settings:
    stake: float = 25.0
    min_edge: float = 0.03       # dollars per share
    watch_edge: float = 0.01
    min_price: float = 0.20
    max_price: float = 0.90
    min_minutes_to_start: int = 5
    max_spread: float = 0.06
    fee_rate: float = DEFAULT_FEE_RATE


@dataclass
class Hint:
    signal: str          # BUY / WATCH / SKIP / NO ODDS / STARTED
    side: int | None     # 0 or 1 = which player
    edge: float | None
    reason: str


def hint(asks: tuple[float | None, float | None], fair: tuple[float, float] | None,
         minutes_to_start: float | None, spread: float | None, s: Settings) -> Hint:
    """Decide the hint for one match. asks[i] is the price to buy player i."""
    if minutes_to_start is not None and minutes_to_start < s.min_minutes_to_start:
        return Hint("STARTED", None, None, "Match has started or is about to: no pre-match entry.")
    if fair is None:
        return Hint("NO ODDS", None, None, "No sharp odds yet. Fetch them or type them in.")
    best = None
    for i in (0, 1):
        a = asks[i]
        if a is None or not (0 < a < 1):
            continue
        e = edge(fair[i], a, s.fee_rate)
        if best is None or e > best[1]:
            best = (i, e, a)
    if best is None:
        return Hint("SKIP", None, None, "No price available to buy.")
    i, e, a = best
    if a < s.min_price or a > s.max_price:
        return Hint("SKIP", i, e, f"Best value is priced at {a*100:.0f}c, outside {s.min_price*100:.0f}-{s.max_price*100:.0f}c.")
    if spread is not None and spread > s.max_spread:
        return Hint("SKIP", i, e, f"Spread {spread*100:.0f}c is too wide; the price is unreliable.")
    if e >= s.min_edge:
        return Hint("BUY", i, e, f"Polymarket is {e*100:.1f}c cheaper than the fair price after fees.")
    if e >= s.watch_edge:
        return Hint("WATCH", i, e, f"Small edge of {e*100:.1f}c. Wait for a better price.")
    return Hint("SKIP", i, e, "Polymarket price is at or above the fair price.")


def settle_pnl(stake: float, ask: float, won: bool, fee_rate: float = DEFAULT_FEE_RATE) -> tuple[float, float, float]:
    """Return (shares, fee, pnl) for a paper trade of `stake` dollars at `ask`."""
    shares = stake / ask
    fee = shares * fee_per_share(ask, fee_rate)
    pnl = (shares - stake - fee) if won else (-stake - fee)
    return shares, fee, pnl
