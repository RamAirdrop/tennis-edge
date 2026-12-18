"""Tennis edge finder: Polymarket vs sharp bookmaker odds, paper trading only.

Run:  streamlit run app.py
Nothing here places real orders. It only reads public prices and records paper trades.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import odds as op
import polymarket as pm
import store
from edge import Settings, edge, effective_cost, expected_roi, fair_probs, hint, margin, settle_pnl

st.set_page_config(page_title="Tennis edge · paper trading", page_icon="🎾", layout="wide")
store.init()


# ---------------------------------------------------------------- settings
def secret(name: str, default: str = "") -> str:
    try:
        return st.secrets.get(name, os.environ.get(name, default))
    except Exception:
        return os.environ.get(name, default)


with st.sidebar:
    st.header("Settings")
    api_key = st.text_input("OddsPapi API key", value=secret("ODDSPAPI_KEY"), type="password",
                            help="Free key from oddspapi.io (250 requests a month). Leave empty to type odds by hand.")
    budget = st.number_input("Monthly OddsPapi request limit", 10, 100000, int(secret("ODDSPAPI_BUDGET", "250")), 10)
    used = store.requests_this_month(op.PROVIDER)
    st.progress(min(used / budget, 1.0), text=f"{used} of {budget} requests used this month")

    cats = st.multiselect("Match types", list(pm.CATEGORIES), default=list(pm.CATEGORIES))
    hours = st.slider("Show matches starting within (hours)", 1, 72, 24)
    tz_name = st.selectbox("Your time zone", ["Asia/Kolkata", "UTC", "Europe/London", "America/New_York", "Australia/Sydney"])
    st.divider()
    stake = st.number_input("Paper stake per bet ($)", 1.0, 1000.0, 25.0, 1.0)
    min_edge_c = st.slider("Minimum edge for BUY (cents, after fees)", 1.0, 10.0, 3.0, 0.5)
    price_rng = st.slider("Allowed price range (cents)", 1, 99, (20, 90))
    max_spread_c = st.slider("Maximum bid-ask spread (cents)", 1, 20, 6)
    max_per_day = st.number_input("Maximum paper bets per day", 1, 50, 6)

S = Settings(stake=stake, min_edge=min_edge_c / 100, min_price=price_rng[0] / 100,
             max_price=price_rng[1] / 100, max_spread=max_spread_c / 100)
TZ = ZoneInfo(tz_name)


def local(dt: datetime | None) -> str:
    return dt.astimezone(TZ).strftime("%d %b %H:%M") if dt else "?"


# ---------------------------------------------------------------- data
@st.cache_data(ttl=90, show_spinner="Loading Polymarket tennis markets…")
def load_matches(series: tuple[str, ...]) -> list[dict]:
    return pm.list_matches(list(series))


def cached_fixtures() -> list[dict] | None:
    today = datetime.now(timezone.utc).date()
    return store.cache_get(f"oddspapi:fixtures:{today}:2", 6 * 3600)


def sharp_for(m: dict, manual: dict, fx: list[dict] | None) -> dict | None:
    """Fair odds for a match from typed-in odds or already-cached OddsPapi data (never spends a request)."""
    mo = manual.get(m["condition_id"])
    if mo:
        return {"odds0": mo["odds0"], "odds1": mo["odds1"], "source": f"typed: {mo['source'] or 'manual'}",
                "age_min": (time.time() - mo["saved_at"]) / 60}
    if not fx:
        return None
    found = op.find_fixture(fx, m["p0"], m["p1"], m["start"])
    if not found:
        return None
    f, o = found
    raw = store.cache_get(f"oddspapi:odds:{f['fixtureId']}", 3 * 3600)
    if raw is None:
        return {"fixture": f, "orient": o}
    with store.conn() as c:
        row = c.execute("SELECT saved_at FROM cache WHERE key=?", (f"oddspapi:odds:{f['fixtureId']}",)).fetchone()
    age = (time.time() - row["saved_at"]) / 60 if row else None
    res = op.parse_odds(raw)  # cached answer only: no request spent
    if not res:
        return {"fixture": f, "orient": o}
    a, b = (res["odds1"], res["odds2"]) if o == 0 else (res["odds2"], res["odds1"])
    return {"odds0": a, "odds1": b, "source": res["source"], "age_min": age, "fixture": f, "orient": o}


def build_table(matches: list[dict]) -> pd.DataFrame:
    manual = store.manual_odds()
    fx = cached_fixtures()
    now = datetime.now(timezone.utc)
    rows = []
    for m in matches:
        mins = (m["start"] - now).total_seconds() / 60 if m["start"] else None
        if mins is not None and (mins > hours * 60 or mins < -180):
            continue
        sh = sharp_for(m, manual, fx)
        fair = None
        if sh and sh.get("odds0"):
            try:
                fair = fair_probs(sh["odds0"], sh["odds1"])
            except ValueError:
                fair = None
        s = Settings(**{**S.__dict__, "fee_rate": m["fee_rate"]})
        h = hint((m["ask0"], m["ask1"]), fair, mins, m["spread"], s)
        side_name = m["p0"] if h.side == 0 else m["p1"] if h.side == 1 else ""
        rows.append({
            "Signal": h.signal,
            "Buy": side_name if h.signal in ("BUY", "WATCH") else "",
            "Edge (c)": round(h.edge * 100, 1) if h.edge is not None else None,
            "Start": local(m["start"]),
            "In (h)": round(mins / 60, 1) if mins is not None else None,
            "Match": f"{m['p0']} vs {m['p1']}",
            "Event": m["tournament"] or m["series"].upper(),
            "Price A": m["ask0"], "Fair A": round(fair[0], 3) if fair else None,
            "Price B": m["ask1"], "Fair B": round(fair[1], 3) if fair else None,
            "Spread": m["spread"],
            "Liquidity $": round(m["liquidity"]),
            "Odds from": (sh or {}).get("source", ""),
            "Odds age (min)": round(sh["age_min"]) if sh and sh.get("age_min") is not None else None,
            "Why": h.reason,
            "_cid": m["condition_id"], "_mins": mins, "_edge": h.edge if h.edge is not None else -9,
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    order = {"BUY": 0, "WATCH": 1, "NO ODDS": 2, "SKIP": 3, "STARTED": 4}
    df["_o"] = df["Signal"].map(order)
    return df.sort_values(["_o", "_edge", "_mins"], ascending=[True, False, True])


def bets_today() -> int:
    day = datetime.now(TZ).date()
    return sum(1 for t in store.trades() if datetime.fromtimestamp(t["created_at"], TZ).date() == day)


# ---------------------------------------------------------------- settlement
def settle_open() -> tuple[int, int]:
    open_t = store.trades("OPEN")
    if not open_t:
        return 0, 0
    res = pm.resolution(sorted({t["market_slug"] for t in open_t if t["market_slug"]}))
    settled = clv_done = 0
    now = datetime.now(timezone.utc)
    for t in open_t:
        start = datetime.fromtimestamp(t["start_ts"], timezone.utc) if t["start_ts"] else None
        if t["close_price"] is None and start and now > start + timedelta(minutes=5):
            try:
                cp = pm.price_before(t["token_id"], start)
            except Exception:
                cp = None
            if cp is not None:
                store.update_trade(t["id"], close_price=cp, clv=cp - t["fill_price"])
                clv_done += 1
        w = res.get(t["market_slug"])
        if w is None:
            continue
        if w == -1:
            store.update_trade(t["id"], status="VOID", pnl=0.0, settled_at=time.time())
        else:
            won = w == t["side"]
            _, fee, pnl = settle_pnl(t["stake"], t["fill_price"], won, t["fee_rate"])
            store.update_trade(t["id"], status="WON" if won else "LOST", pnl=pnl, fee=fee, settled_at=time.time())
        settled += 1
    return settled, clv_done


# ---------------------------------------------------------------- UI
st.title("Tennis edge finder")
st.caption("Compares Polymarket prices with sharp bookmaker odds before each match. **Paper trading only**: no real orders are placed.")

tab_m, tab_t, tab_s, tab_h = st.tabs(["Matches and hints", "Paper trades", "Scorecard", "How it works"])

def render_matches():
    series = tuple(pm.CATEGORIES[c] for c in cats)
    c1, c2, c3 = st.columns([1, 1, 2])
    if c1.button("Refresh Polymarket prices", width="stretch"):
        load_matches.clear()
    fx_cached = cached_fixtures()
    if c2.button("Load bookmaker fixture list (1 request)", width="stretch", disabled=not api_key or fx_cached is not None,
                 help="Needed once every 6 hours so the app can match Polymarket games to bookmaker games."):
        try:
            op.fixtures(api_key, budget)
            st.rerun()
        except Exception as e:
            st.error(f"OddsPapi: {e}")
    c3.write(f"Bookmaker fixture list: **{'loaded' if fx_cached else 'not loaded'}** · "
             f"Paper bets today: **{bets_today()} / {max_per_day}**")

    if not series:
        st.info("Pick at least one match type in the sidebar.")
        return
    try:
        matches = load_matches(series)
    except Exception as e:
        st.error(f"Could not load Polymarket markets: {e}")
        return
    by_cid = {m["condition_id"]: m for m in matches}
    df = build_table(matches)
    if df.empty:
        st.info("No open singles matches in this window.")
        return

    counts = df["Signal"].value_counts()
    k = st.columns(4)
    k[0].metric("BUY hints", int(counts.get("BUY", 0)))
    k[1].metric("WATCH", int(counts.get("WATCH", 0)))
    k[2].metric("Need odds", int(counts.get("NO ODDS", 0)))
    k[3].metric("Matches listed", len(df))

    show = st.multiselect("Show signals", ["BUY", "WATCH", "NO ODDS", "SKIP", "STARTED"], default=["BUY", "WATCH", "NO ODDS"])
    view = df[df["Signal"].isin(show)]
    st.dataframe(view.drop(columns=[c for c in view.columns if c.startswith("_")]), width="stretch", hide_index=True,
                 column_config={"Price A": st.column_config.NumberColumn(format="%.3f"),
                                "Price B": st.column_config.NumberColumn(format="%.3f"),
                                "Why": st.column_config.TextColumn(width="large")})

    st.subheader("Check a match")
    opts = list(view["_cid"])
    if not opts:
        return
    label = {r["_cid"]: f"{r['Signal']:7} · {r['Start']} · {r['Match']}" for _, r in view.iterrows()}
    cid = st.selectbox("Match", opts, format_func=lambda c: label[c])
    m = by_cid[cid]
    row = df[df["_cid"] == cid].iloc[0]

    left, right = st.columns(2)
    with left:
        st.markdown(f"**{m['p0']}** vs **{m['p1']}**  \n{m['title']}  \nStarts {local(m['start'])} · [Open on Polymarket]({m['url']})")
        st.write(f"Buy price: {m['p0']} **{m['ask0']}** · {m['p1']} **{m['ask1']}** · spread {m['spread']}")

        st.markdown("**Sharp odds**")
        fx = cached_fixtures()
        if api_key:
            if fx is None:
                st.caption("Load the bookmaker fixture list first (button above).")
            else:
                found = op.find_fixture(fx, m["p0"], m["p1"], m["start"])
                if not found:
                    st.caption("This match isn't in OddsPapi's list. Type the odds in below.")
                elif st.button("Get sharp odds for this match (1 request)"):
                    try:
                        res = op.match_odds(api_key, budget, found[0]["fixtureId"])
                        st.success(f"Got odds from {res['source']}" if res else "No match-winner odds yet for this game.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"OddsPapi: {e}")
        with st.form(f"manual_{cid}"):
            st.caption("Or type decimal odds from Pinnacle, Betfair Exchange or an odds-comparison site (free, no request used).")
            a, b, src = st.columns([1, 1, 1])
            o0 = a.number_input(m["p0"], 1.01, 100.0, 2.0, 0.01, key=f"o0_{cid}")
            o1 = b.number_input(m["p1"], 1.01, 100.0, 2.0, 0.01, key=f"o1_{cid}")
            source = src.text_input("Source", "Pinnacle", key=f"src_{cid}")
            if st.form_submit_button("Save odds"):
                store.save_manual_odds(cid, o0, o1, source)
                st.rerun()

    with right:
        st.markdown(f"### {row['Signal']}")
        st.write(row["Why"])
        if row["Fair A"] is not None and not pd.isna(row["Fair A"]):
            fa, fb = float(row["Fair A"]), float(row["Fair B"])
            lines = []
            for name, fair_p, ask in ((m["p0"], fa, m["ask0"]), (m["p1"], fb, m["ask1"])):
                if ask:
                    lines.append({"Player": name, "Fair chance": f"{fair_p*100:.1f}%", "Polymarket ask": f"{ask*100:.1f}c",
                                  "Cost incl. fee": f"{effective_cost(ask, m['fee_rate'])*100:.2f}c",
                                  "Edge": f"{edge(fair_p, ask, m['fee_rate'])*100:+.1f}c",
                                  "Expected return": f"{expected_roi(fair_p, ask, m['fee_rate'])*100:+.1f}%"})
            st.table(pd.DataFrame(lines))

        side = 0 if row["Buy"] == m["p0"] else 1 if row["Buy"] == m["p1"] else None
        already = store.has_open_trade(cid)
        allow_any = st.checkbox("Let me paper-buy even without a BUY hint (tracked separately as 'own pick')")
        pick = st.radio("Player", [m["p0"], m["p1"]], index=side or 0, horizontal=True) if allow_any else (row["Buy"] or None)
        can = (row["Signal"] == "BUY" or allow_any) and pick and not already and bets_today() < max_per_day \
            and (row["_mins"] is None or row["_mins"] > S.min_minutes_to_start)
        if already:
            st.info("You already have an open paper trade on this match.")
        elif bets_today() >= max_per_day:
            st.warning("Daily limit reached. Change it in the sidebar if you really want more.")
        if st.button(f"Paper buy ${stake:.0f} on {pick or '…'}", type="primary", disabled=not can):
            s_idx = 0 if pick == m["p0"] else 1
            token = m["token0"] if s_idx == 0 else m["token1"]
            ask = m["ask0"] if s_idx == 0 else m["ask1"]
            try:
                fp, filled = pm.fill_price(token, stake)
            except Exception:
                fp, filled = None, 0.0
            if fp is None or filled < stake * 0.99:
                st.warning("Order book too thin to fill the full stake; recording at the displayed ask.")
                fp = ask
            fair_p = None
            if row["Fair A"] is not None and not pd.isna(row["Fair A"]):
                fair_p = float(row["Fair A"]) if s_idx == 0 else float(row["Fair B"])
            shares, fee, _ = settle_pnl(stake, fp, True, m["fee_rate"])
            store.add_trade(condition_id=cid, market_slug=m["market_slug"], title=m["title"], series=m["series"],
                            player=pick, opponent=m["p1"] if s_idx == 0 else m["p0"], side=s_idx, token_id=token,
                            start_ts=m["start"].timestamp() if m["start"] else None, stake=stake, ask=ask, fill_price=fp,
                            fair=fair_p, edge=edge(fair_p, fp, m["fee_rate"]) if fair_p else None,
                            odds_source=row["Odds from"], fee_rate=m["fee_rate"], shares=shares, fee=fee,
                            note="hint" if row["Signal"] == "BUY" and not allow_any else "own pick")
            st.success(f"Paper trade saved: {shares:.1f} shares of {pick} at {fp*100:.1f}c (fee ${fee:.2f}).")



with tab_m:
    render_matches()

with tab_t:
    a, b = st.columns([1, 3])
    if a.button("Check results and closing prices", type="primary"):
        with st.spinner("Checking Polymarket…"):
            n, c = settle_open()
        st.success(f"Settled {n} trade(s); recorded closing price for {c}.")
    t = pd.DataFrame(store.trades())
    if t.empty:
        st.info("No paper trades yet. Use the Matches tab.")
    else:
        t["Placed"] = pd.to_datetime(t["created_at"], unit="s", utc=True).dt.tz_convert(TZ).dt.strftime("%d %b %H:%M")
        t["Start"] = pd.to_datetime(t["start_ts"], unit="s", utc=True).dt.tz_convert(TZ).dt.strftime("%d %b %H:%M")
        cols = ["id", "Placed", "Start", "player", "opponent", "status", "stake", "fill_price", "fair", "edge",
                "close_price", "clv", "fee", "pnl", "note", "odds_source", "title"]
        st.dataframe(t[cols], width="stretch", hide_index=True,
                     column_config={"fill_price": st.column_config.NumberColumn("Bought at", format="%.3f"),
                                    "fair": st.column_config.NumberColumn("Fair", format="%.3f"),
                                    "edge": st.column_config.NumberColumn("Edge", format="%.3f"),
                                    "close_price": st.column_config.NumberColumn("Price at start", format="%.3f"),
                                    "clv": st.column_config.NumberColumn("CLV", format="%+.3f"),
                                    "pnl": st.column_config.NumberColumn("P/L $", format="%+.2f"),
                                    "fee": st.column_config.NumberColumn("Fee $", format="%.2f")})
        st.download_button("Download backup (CSV)", t.drop(columns=["Placed", "Start"]).to_csv(index=False),
                           "paper_trades_backup.csv", "text/csv")
        with st.expander("Delete a trade"):
            did = st.number_input("Trade id", 0, step=1)
            if st.button("Delete"):
                store.delete_trade(int(did))
                st.rerun()
    with st.expander("Restore from a backup CSV"):
        up = st.file_uploader("Backup file", type="csv")
        if up is not None and st.button("Import"):
            n = store.import_trades(pd.read_csv(up).to_dict("records"))
            st.success(f"Imported {n} trade(s).")

with tab_s:
    t = pd.DataFrame(store.trades())
    done = t[t["status"].isin(["WON", "LOST"])] if not t.empty else t
    if done.empty:
        st.info("The scorecard fills in once paper trades settle.")
    else:
        staked = done["stake"].sum()
        k = st.columns(5)
        k[0].metric("Settled bets", len(done))
        k[1].metric("Profit / loss", f"${done['pnl'].sum():+,.2f}")
        k[2].metric("Return on stake", f"{done['pnl'].sum() / staked * 100:+.1f}%")
        k[3].metric("Win rate", f"{(done['status'] == 'WON').mean() * 100:.0f}%")
        clv = t["clv"].dropna()
        k[4].metric("Average CLV", f"{clv.mean() * 100:+.2f}c" if len(clv) else "–",
                    help="Price at match start minus the price you bought at. Positive on average = you beat the market.")

        d = done.copy()
        d["when"] = pd.to_datetime(d["settled_at"], unit="s", utc=True).dt.tz_convert(TZ)
        st.markdown("**Profit by day**")
        st.bar_chart(d.groupby(d["when"].dt.strftime("%Y-%m-%d"))["pnl"].sum())
        st.markdown("**Profit by month**")
        st.bar_chart(d.groupby(d["when"].dt.strftime("%Y-%m"))["pnl"].sum())
        st.markdown("**Hints vs your own picks**")
        st.dataframe(d.groupby("note").agg(bets=("pnl", "size"), profit=("pnl", "sum"), avg_edge=("edge", "mean")).round(3))

        n = len(done)
        if n < 100:
            st.info(f"{n} settled bets so far. Results this early are mostly luck: judge the strategy after about 100 bets, "
                    "and watch average CLV. That settles faster than profit.")
        elif clv.mean() > 0 and done["pnl"].sum() > 0:
            st.success("After 100+ bets you are beating the closing price and making money: the edge looks real.")
        else:
            st.warning("After 100+ bets the edge is not showing. Do not move to real money yet.")

with tab_h:
    st.markdown(f"""
**What the app does**

1. **Lists matches:** it reads every open singles match market on Polymarket for the types you picked, with the price to buy each player.
2. **Gets a fair price:** from sharp bookmaker odds, either fetched from OddsPapi (Pinnacle first, then Betfair Exchange, else the median of all books) or typed in by you. It removes the bookmaker margin:
   `fair A = (1/oddsA) / (1/oddsA + 1/oddsB)`.
3. **Includes Polymarket's fee:** the taker fee is `shares × {S.fee_rate} × p × (1−p)`, so the real cost of one share at price p is `p + {S.fee_rate}·p·(1−p)`.
4. **Edge** = fair chance − real cost. Example: fair 45%, ask 40c, so the fee is 1.2c, the cost is 41.2c, and the edge is **+3.8c**.
5. **Hint:**
   - **BUY** when the edge is ≥ {min_edge_c:.1f}c, the price is {price_rng[0]}–{price_rng[1]}c, the spread is ≤ {max_spread_c}c and the match hasn't started.
   - **WATCH** when the edge is 1–{min_edge_c:.1f}c.
   - **SKIP** otherwise.
6. **Paper buy:** it simulates taking ${stake:.0f} from the live order book and stores the fill price and fee.
7. **Settlement and CLV:** after the match it reads Polymarket's result and the price just before the start. **CLV** (closing line value) = price at start − your price. A positive average means you regularly bought before the market moved your way, the best early sign of a real edge.

**Free odds budget**

OddsPapi's free plan gives 250 requests a month:
- 1 request loads the fixture list for 2 days (kept for 6 hours).
- 1 request gets odds for one match (kept for 20 minutes).

That's about 6–7 matches a day. For more matches, type odds in from Pinnacle or an odds-comparison site; typed odds use no requests.

**Limits**
- ITF and UTR matches often have no bookmaker odds and thin order books.
- Old odds can mislead: check "Odds age" before acting.
- This is a research tool, not financial advice.
""")
