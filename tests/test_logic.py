import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["TENNIS_EDGE_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")

import pytest  # noqa: E402

import odds  # noqa: E402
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


def test_parse_odds_prefers_pinnacle():
    def book(a, b, **kw):
        return {"markets": {"121": {"outcomes": {"121": {"players": {"0": {"price": a, "active": True}}},
                                                 "122": {"players": {"0": {"price": b, "active": True}}}}}}, **kw}
    data = {"bookmakerOdds": {"bet365": book(1.5, 2.6), "pinnacle": book(1.55, 2.55), "dead": book(1.1, 9, suspended=True)}}
    r = odds.parse_odds(data)
    assert r["source"] == "pinnacle" and r["odds1"] == 1.55
    data["bookmakerOdds"].pop("pinnacle")
    data["bookmakerOdds"]["unibet"] = book(1.6, 2.4)
    r = odds.parse_odds(data)
    assert r["source"].startswith("median") and r["odds1"] == pytest.approx(1.55)


def test_find_fixture_orientation():
    start = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    fx = [{"fixtureId": 9, "p1": "Zhang, Shuai", "p2": "Alexandrova, Ekaterina", "start": "2026-12-19T12:30:00Z"}]
    f, o = odds.find_fixture(fx, "Ekaterina Alexandrova", "Shuai Zhang", start)
    assert f["fixtureId"] == 9 and o == 1
    assert odds.find_fixture(fx, "Ekaterina Alexandrova", "Shuai Zhang", start + timedelta(days=3)) is None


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
