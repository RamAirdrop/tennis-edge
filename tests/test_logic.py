import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["TENNIS_EDGE_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")

import pytest  # noqa: E402

import polymarket as pm  # noqa: E402
import store  # noqa: E402
from edge import Settings, edge, effective_cost, fair_probs, fee_per_share, hint, margin, settle_pnl  # noqa: E402
from names import same_match, surname  # noqa: E402


def test_fair_and_margin():
    a, b = fair_probs(1.90, 1.95)
    assert a + b == pytest.approx(1)
    assert a == pytest.approx((1 / 1.9) / (1 / 1.9 + 1 / 1.95))
    assert margin(1.9, 1.95) == pytest.approx(1 / 1.9 + 1 / 1.95 - 1)
    with pytest.raises(ValueError):
        fair_probs(1.0, 2.0)


def test_fee_matches_polymarket_table():
    # Polymarket docs: 100 shares at $0.40, sports rate 0.05 -> $1.20 fee
    assert 100 * fee_per_share(0.40, 0.05) == pytest.approx(1.20)
    assert effective_cost(0.40) == pytest.approx(0.412)
    assert edge(0.45, 0.40) == pytest.approx(0.038)


def test_hint_rules():
    s = Settings()
    fair = (0.45, 0.55)
    assert hint((0.40, 0.61), fair, 120, 0.02, s).signal == "BUY"
    h = hint((0.40, 0.61), fair, 120, 0.02, s)
    assert h.side == 0 and h.edge == pytest.approx(0.038)
    assert hint((0.42, 0.59), fair, 120, 0.02, s).signal == "WATCH"
    assert hint((0.47, 0.54), fair, 120, 0.02, s).signal == "SKIP"
    assert hint((0.40, 0.61), fair, 2, 0.02, s).signal == "STARTED"
    assert hint((0.40, 0.61), None, 120, 0.02, s).signal == "NO ODDS"
    assert hint((0.40, 0.61), fair, 120, 0.10, s).signal == "SKIP"          # spread too wide
    assert hint((0.10, 0.91), (0.16, 0.84), 120, 0.02, s).signal == "SKIP"  # longshot outside range


def test_settle_pnl():
    shares, fee, pnl = settle_pnl(25, 0.40, True)
    assert shares == pytest.approx(62.5)
    assert fee == pytest.approx(62.5 * 0.012)
    assert pnl == pytest.approx(62.5 - 25 - 0.75)
    assert settle_pnl(25, 0.40, False)[2] == pytest.approx(-25.75)


@pytest.mark.parametrize("a,b", [
    ("Sinner J.", "Jannik Sinner"),
    ("Sinner, Jannik", "Jannik Sinner"),
    ("De Minaur, Alex", "Alex de Minaur"),
    ("Jimenez Kasintseva, Victoria", "Victoria Jimenez Kasintseva"),
    ("Auger-Aliassime F.", "Felix Auger Aliassime"),
])
def test_same_player(a, b):
    assert same_match(a, "Zverev A.", b, "Alexander Zverev") == 0
    assert same_match(a, "Zverev A.", "Alexander Zverev", b) == 1


def test_different_players():
    assert same_match("Andy Murray", "Jamie Murray", "Andy Roddick", "Jamie Smith") is None
    assert surname("Sinner J.") == "sinner"


SAMPLE_EVENT = {
    "id": "1", "slug": "wta-a-b", "title": "Limoges: Ekaterina Alexandrova vs Shuai Zhang", "seriesSlug": "wta",
    "markets": [{
        "sportsMarketType": "moneyline", "conditionId": "0xabc", "slug": "wta-a-b",
        "outcomes": '["Ekaterina Alexandrova", "Shuai Zhang"]', "clobTokenIds": '["111", "222"]',
        "gameStartTime": "2026-12-19 12:00:00+00", "bestBid": 0.70, "bestAsk": 0.72, "spread": 0.02,
        "liquidityNum": 5000, "volumeNum": 10000, "acceptingOrders": True, "closed": False,
        "feesEnabled": True, "feeSchedule": {"rate": 0.05, "exponent": 1},
    }, {"sportsMarketType": "tennis_first_set_winner"}],
}


def test_match_from_event():
    r = pm.match_from_event(SAMPLE_EVENT)
    assert r["p0"] == "Ekaterina Alexandrova" and r["ask0"] == 0.72
    assert r["ask1"] == pytest.approx(0.30)       # buy player 2 = 1 - best bid of player 1
    assert r["start"] == datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    assert r["fee_rate"] == 0.05 and r["market_slug"] == "wta-a-b"
    closed = {**SAMPLE_EVENT, "markets": [{**SAMPLE_EVENT["markets"][0], "closed": True}]}
    assert pm.match_from_event(closed) is None


def test_store_roundtrip_and_budget():
    store.init()
    tid = store.add_trade(condition_id="0xabc", market_slug="wta-a-b", side=0, stake=25, fill_price=0.4, fee_rate=0.05)
    assert store.has_open_trade("0xabc")
    store.update_trade(tid, status="WON", pnl=36.75)
    assert store.trades("WON")[0]["pnl"] == 36.75
    store.log_request("oddspapi", "odds", True)
    assert store.requests_this_month("oddspapi") == 1
    store.save_manual_odds("0xabc", 1.5, 2.6, "Pinnacle")
    assert store.manual_odds()["0xabc"]["odds1"] == 2.6


import model  # noqa: E402


def test_model_ratings_and_prediction():
    t0 = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()
    rows = [(t0 + i * 86400, "Ann Strong", f"Weak {i}", 0) for i in range(8)] + \
           [(t0 + i * 86400, f"Other {i}", "Bob Middle", 0) for i in range(8)]
    pl = model.build(rows)
    assert pl["ann strong"].rating > 1500 > pl["bob middle"].rating
    start = datetime.fromtimestamp(t0 + 8 * 86400, timezone.utc)
    p = model.predict(pl, "Ann Strong", "Bob Middle", start)
    assert p.elo0 > 0.8 and p.n0 == 8
    # Ann played on the previous 3 days, Bob too -> no busy adjustment; neither rusty
    assert p.adj0 == 0
    f = model.fair_chance(p, 0.60, "utr-games")
    assert f == pytest.approx(0.5 * p.elo0 + 0.5 * 0.60)
    assert model.fair_chance(p, 0.60, "atp") == pytest.approx(0.1 * p.elo0 + 0.9 * 0.60)
    unknown = model.predict(pl, "New Player", "Bob Middle", start)
    assert unknown.elo0 is None


def test_model_rust_and_busy_adjustments():
    t0 = datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp()
    rows = [(t0 + i * 3600, "Rusty Ray", f"X{i}", 0) for i in range(6)]          # all early September
    late = t0 + 60 * 86400
    rows += [(late - 2 * 86400 + i * 3600, "Busy Bea", f"Y{i}", 0) for i in range(6)]  # 6 matches in last 2 days
    pl = model.build(rows)
    p = model.predict(pl, "Rusty Ray", "Busy Bea", datetime.fromtimestamp(late, timezone.utc))
    assert p.adj0 == pytest.approx(model.ADJ_RUSTY - model.ADJ_BUSY)
    assert any("no match for" in f for f in p.flags)
    assert any("matches in the last 3 days" in f for f in p.flags)
