"""Tennis edge finder: Polymarket prices vs a history model built from Polymarket's own results.

Run:  streamlit run app.py
Paper trading only. Nothing here places real orders; it reads public data and records practice bets.
No paid API is needed.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import model
import news
import polymarket as pm
import store
from edge import Settings, edge, effective_cost, expected_roi, fair_probs, hint, settle_pnl

st.set_page_config(page_title="Tennis edge · paper trading", page_icon="🎾", layout="wide")
store.init()
model.init()
TEST = bool(os.environ.get("TE_TEST"))

# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("Settings")
    cats = st.multiselect("Match types", list(pm.CATEGORIES), default=list(pm.CATEGORIES))
    hours = st.slider("Show matches starting within (hours)", 1, 72, 24)
    tz_name = st.selectbox("Your time zone", ["Asia/Kolkata", "UTC", "Europe/London", "America/New_York", "Australia/Sydney"])
    st.divider()
    stake = st.number_input("Paper stake per bet ($)", 1.0, 1000.0, 25.0, 1.0)
    min_edge_c = st.slider("Minimum edge for BUY (cents, after fees)", 1.0, 10.0, 3.0, 0.5)
    price_rng = st.slider("Allowed price range (cents)", 1, 99, (20, 90))
    max_spread_c = st.slider("Maximum bid-ask spread (cents)", 1, 20, 6)
    max_per_day = st.number_input("Maximum paper bets per day", 1, 50, 6)
    st.divider()
    st.subheader("History model")
    days_back = st.number_input("Days of history on first load", 30, 365, 150, 10)
    n_hist = model.result_count()
    ls = model.last_sync()
    st.caption(f"{n_hist:,} settled matches stored · last update "
               f"{datetime.fromtimestamp(ls, ZoneInfo(tz_name)).strftime('%d %b %H:%M') if ls else 'never'}")
    update_now = st.button("Update history now", width="stretch")

S = Settings(stake=stake, min_edge=min_edge_c / 100, min_price=price_rng[0] / 100,
             max_price=price_rng[1] / 100, max_spread=max_spread_c / 100)
TZ = ZoneInfo(tz_name)


def local(dt: datetime | None) -> str:
    return dt.astimezone(TZ).strftime("%d %b %H:%M") if dt else "?"


# ---------------------------------------------------------------- daily history refresh
def refresh_history(force: bool = False) -> None:
    ls = model.last_sync()
    if not force and ls and time.time() - ls < 20 * 3600 and model.result_count() > 0:
        return
    first = model.result_count() == 0
    msg = (f"First run: downloading {days_back} days of settled Polymarket tennis matches. This takes a few minutes, once."
           if first else "Daily update: adding yesterday's results…")
    bar = st.progress(0.0, text=msg)
    try:
        added = model.sync(days_back=int(days_back), progress=lambda f: bar.progress(f, text=msg))
        bar.empty()
        st.toast(f"History updated: {added:,} new results.")
        load_ratings.clear()
    except Exception as e:
        bar.empty()
        st.warning(f"Could not update history ({e}). Using what's stored.")


@st.cache_resource(show_spinner="Building player ratings…")
def load_ratings(_stamp: float | None):
    return model.load_ratings()


@st.cache_data(ttl=90, show_spinner="Loading Polymarket tennis markets…")
def load_matches(series: tuple[str, ...]) -> list[dict]:
    return pm.list_matches(list(series))


if not TEST:
    refresh_history(force=update_now)
players = load_ratings(model.last_sync())


# ---------------------------------------------------------------- per-match evaluation
def evaluate(m: dict, manual: dict) -> dict:
    now = datetime.now(timezone.utc)
    mins = (m["start"] - now).total_seconds() / 60 if m["start"] else None
    pred = model.predict(players, m["p0"], m["p1"], m["start"])
    mo = manual.get(m["condition_id"])
    if mo:
        fair0 = fair_probs(mo["odds0"], mo["odds1"])[0]
        source = f"typed: {mo['source'] or 'odds'}"
    else:
        fair0 = model.fair_chance(pred, m.get("mid0"), m["series"])
        source = "model" if pred.elo0 is not None else ("situation only" if pred.adj0 else "")
    fair = (fair0, 1 - fair0) if fair0 is not None else None
    if fair and not mo and pred.elo0 is None and not pred.adj0:
        fair = None  # no history and no situation effect: nothing to say
    s = Settings(**{**S.__dict__, "fee_rate": m["fee_rate"]})
    h = hint((m["ask0"], m["ask1"]), fair, mins, m["spread"], s)
    if h.signal == "NO ODDS":
        h.reason = "Not enough history for these players yet (fewer than 5 settled matches each)."
    return {"m": m, "pred": pred, "fair": fair, "hint": h, "mins": mins, "source": source}


def build_table(matches: list[dict]) -> tuple[pd.DataFrame, dict]:
    manual = store.manual_odds()
    rows, evals = [], {}
    for m in matches:
        if m["start"]:
            mins = (m["start"] - datetime.now(timezone.utc)).total_seconds() / 60
            if mins > hours * 60 or mins < -180:
                continue
        ev = evaluate(m, manual)
        evals[m["condition_id"]] = ev
        h, pred, fair = ev["hint"], ev["pred"], ev["fair"]
        side_name = m["p0"] if h.side == 0 else m["p1"] if h.side == 1 else ""
        rows.append({
            "Signal": h.signal.replace("NO ODDS", "NO HISTORY"),
            "Buy": side_name if h.signal in ("BUY", "WATCH") else "",
            "Edge (c)": round(h.edge * 100, 1) if h.edge is not None else None,
            "Start": local(m["start"]),
            "In (h)": round(ev["mins"] / 60, 1) if ev["mins"] is not None else None,
            "Match": f"{m['p0']} vs {m['p1']}",
            "Type": m["series"].replace("-games", "").upper(),
            "Price A": m["ask0"], "Fair A": round(fair[0], 3) if fair else None,
            "Model A": round(pred.elo0, 3) if pred.elo0 is not None else None,
            "Price B": m["ask1"], "Fair B": round(fair[1], 3) if fair else None,
            "Spread": m["spread"],
            "Flags": len(pred.flags),
            "Why": h.reason,
            "_cid": m["condition_id"], "_mins": ev["mins"], "_edge": h.edge if h.edge is not None else -9,
        })
    df = pd.DataFrame(rows)
    if not df.empty:
        order = {"BUY": 0, "WATCH": 1, "SKIP": 2, "NO HISTORY": 3, "STARTED": 4}
        df["_o"] = df["Signal"].map(order)
        df = df.sort_values(["_o", "_edge", "_mins"], ascending=[True, False, True])
    return df, evals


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


# ---------------------------------------------------------------- UI: matches
def player_panel(name: str, info: dict) -> None:
    f = info.get("form10")
    st.markdown(f"**{name}**")
    st.caption(" · ".join([
        f"rating {info['rating'] or '–'}",
        f"{info['matches']} matches in history",
        f"{info['last3days']} in last 3 days",
        f"last played {info['days_since']} days ago" if info["days_since"] is not None else "no recent match",
        f"won {f*100:.0f}% of last 10" if f is not None else "no form yet",
    ]))
    if st.button(f"Check news: {name}", key=f"newsbtn_{name}"):
        st.session_state[f"news_{name}"] = news.headlines(name)
    for hl in st.session_state.get(f"news_{name}", []):
        mark = f"⚠ {hl['warning']} · " if hl.get("warning") else ""
        st.markdown(f"- {mark}[{hl['title']}]({hl['link']})" if hl.get("link") else f"- {hl['title']}")
    st.caption(f"[Search news yourself]({news.search_url(name)})")


def render_matches() -> None:
    series = tuple(pm.CATEGORIES[c] for c in cats)
    c1, c2 = st.columns([1, 3])
    if c1.button("Refresh Polymarket prices", width="stretch"):
        load_matches.clear()
    c2.write(f"Paper bets today: **{bets_today()} / {max_per_day}** · history: **{len(players):,} players** rated")
    if not series:
        st.info("Pick at least one match type in the sidebar.")
        return
    try:
        matches = load_matches(series)
    except Exception as e:
        st.error(f"Could not load Polymarket markets: {e}")
        return
    by_cid = {m["condition_id"]: m for m in matches}
    df, evals = build_table(matches)
    if df.empty:
        st.info("No open singles matches in this window.")
        return

    counts = df["Signal"].value_counts()
    k = st.columns(4)
    k[0].metric("BUY hints", int(counts.get("BUY", 0)))
    k[1].metric("WATCH", int(counts.get("WATCH", 0)))
    k[2].metric("No history yet", int(counts.get("NO HISTORY", 0)))
    k[3].metric("Matches listed", len(df))

    show = st.multiselect("Show signals", ["BUY", "WATCH", "SKIP", "NO HISTORY", "STARTED"], default=["BUY", "WATCH", "SKIP"])
    view = df[df["Signal"].isin(show)]
    st.dataframe(view.drop(columns=[c for c in view.columns if c.startswith("_")]), width="stretch", hide_index=True,
                 column_config={"Price A": st.column_config.NumberColumn(format="%.3f"),
                                "Price B": st.column_config.NumberColumn(format="%.3f"),
                                "Why": st.column_config.TextColumn(width="large")})

    st.subheader("Check a match")
    opts = list(view["_cid"])
    if not opts:
        return
    label = {r["_cid"]: f"{r['Signal']:10} · {r['Start']} · {r['Match']}" for _, r in view.iterrows()}
    cid = st.selectbox("Match", opts, format_func=lambda c: label[c])
    m, ev = by_cid[cid], evals[cid]
    pred, h, fair = ev["pred"], ev["hint"], ev["fair"]

    left, right = st.columns(2)
    with left:
        st.markdown(f"**{m['p0']}** vs **{m['p1']}**  \n{m['title']}  \nStarts {local(m['start'])} · [Open on Polymarket]({m['url']})")
        st.write(f"Buy price: {m['p0']} **{m['ask0']}** · {m['p1']} **{m['ask1']}** · spread {m['spread']}")
        for i, name in ((0, m["p0"]), (1, m["p1"])):
            player_panel(name, pred.info[i])
        if st.button("Check price movement (last 12h)"):
            try:
                then, now_p = pm.price_move(m["token0"])
                st.session_state[f"move_{cid}"] = (then, now_p)
            except Exception as e:
                st.session_state[f"move_{cid}"] = (None, None)
                st.warning(f"Price history unavailable: {e}")
        mv = st.session_state.get(f"move_{cid}")
        if mv and mv[0] is not None:
            d = mv[1] - mv[0]
            st.write(f"{m['p0']}: {mv[0]*100:.0f}c → {mv[1]*100:.0f}c ({d*100:+.0f}c in 12h)")
            if abs(d) >= 0.08:
                st.caption("Big move. Historically, after a 8c+ drop the player won about 3 pts more often than the new "
                           "price said: markets slightly overreact. Read the news before acting.")
        with st.expander("Optional: type bookmaker odds to override the model"):
            with st.form(f"manual_{cid}"):
                a, b, src = st.columns(3)
                o0 = a.number_input(m["p0"], 1.01, 100.0, 2.0, 0.01, key=f"o0_{cid}")
                o1 = b.number_input(m["p1"], 1.01, 100.0, 2.0, 0.01, key=f"o1_{cid}")
                source = src.text_input("Source", "Pinnacle", key=f"src_{cid}")
                if st.form_submit_button("Save odds"):
                    store.save_manual_odds(cid, o0, o1, source)
                    st.rerun()

    with right:
        st.markdown(f"### {h.signal.replace('NO ODDS', 'NO HISTORY')}")
        st.write(h.reason)
        for f in pred.flags:
            st.warning(f)
        if fair:
            lines = []
            for i, (name, ask) in enumerate(((m["p0"], m["ask0"]), (m["p1"], m["ask1"]))):
                if ask:
                    model_p = None if pred.elo0 is None else (pred.elo0 if i == 0 else 1 - pred.elo0)
                    lines.append({"Player": name,
                                  "History model": f"{model_p*100:.1f}%" if model_p is not None else "–",
                                  "Fair chance used": f"{fair[i]*100:.1f}%",
                                  "Polymarket ask": f"{ask*100:.1f}c",
                                  "Cost incl. fee": f"{effective_cost(ask, m['fee_rate'])*100:.2f}c",
                                  "Edge": f"{edge(fair[i], ask, m['fee_rate'])*100:+.1f}c",
                                  "Expected return": f"{expected_roi(fair[i], ask, m['fee_rate'])*100:+.1f}%"})
            st.table(pd.DataFrame(lines))
            w = model.MODEL_WEIGHT.get(m["series"], 0.1)
            st.caption(f"Fair chance = {w:.0%} history model + {1-w:.0%} market price, plus "
                       f"{pred.adj0*100:+.1f} pts for rest or rust. Source: {ev['source']}.")

        side = h.side
        already = store.has_open_trade(cid)
        allow_any = st.checkbox("Let me paper-buy even without a BUY hint (tracked separately as 'own pick')")
        pick = st.radio("Player", [m["p0"], m["p1"]], index=side or 0, horizontal=True) if allow_any else \
            (m["p0"] if side == 0 and h.signal == "BUY" else m["p1"] if side == 1 and h.signal == "BUY" else None)
        can = (h.signal == "BUY" or allow_any) and pick and not already and bets_today() < max_per_day \
            and (ev["mins"] is None or ev["mins"] > S.min_minutes_to_start)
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
            fair_p = fair[s_idx] if fair else None
            shares, fee, _ = settle_pnl(stake, fp, True, m["fee_rate"])
            store.add_trade(condition_id=cid, market_slug=m["market_slug"], title=m["title"], series=m["series"],
                            player=pick, opponent=m["p1"] if s_idx == 0 else m["p0"], side=s_idx, token_id=token,
                            start_ts=m["start"].timestamp() if m["start"] else None, stake=stake, ask=ask, fill_price=fp,
                            fair=fair_p, edge=edge(fair_p, fp, m["fee_rate"]) if fair_p else None,
                            odds_source=ev["source"], fee_rate=m["fee_rate"], shares=shares, fee=fee,
                            note="hint" if h.signal == "BUY" and not allow_any else "own pick")
            st.success(f"Paper trade saved: {shares:.1f} shares of {pick} at {fp*100:.1f}c (fee ${fee:.2f}).")


# ---------------------------------------------------------------- page
st.title("Tennis edge finder")
st.caption("Compares Polymarket prices with a history model built from Polymarket's own results. "
           "**Paper trading only**: no real orders are placed, and no paid data is used.")
tab_m, tab_t, tab_s, tab_h = st.tabs(["Matches and hints", "Paper trades", "Scorecard", "How it works"])

with tab_m:
    render_matches()

with tab_t:
    if st.button("Check results and closing prices", type="primary"):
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
                "close_price", "clv", "fee", "pnl", "note", "odds_source", "series", "title"]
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
        st.markdown("**By match type and by hint vs own pick**")
        c1, c2 = st.columns(2)
        c1.dataframe(d.groupby("series").agg(bets=("pnl", "size"), profit=("pnl", "sum"), avg_edge=("edge", "mean")).round(3))
        c2.dataframe(d.groupby("note").agg(bets=("pnl", "size"), profit=("pnl", "sum"), avg_edge=("edge", "mean")).round(3))
        n = len(done)
        if n < 100:
            st.info(f"{n} settled bets so far. Results this early are mostly luck: judge after about 100 bets, "
                    "and watch average CLV. That settles faster than profit.")
        elif clv.mean() > 0 and done["pnl"].sum() > 0:
            st.success("After 100+ bets you are beating the closing price and making money: the edge looks real.")
        else:
            st.warning("After 100+ bets the edge is not showing. Do not move to real money yet.")

with tab_h:
    w = model.MODEL_WEIGHT
    st.markdown(f"""
**Each day (automatically, the first time the app opens)**
1. Downloads newly settled Polymarket singles matches (ATP, WTA, ITF, UTR). The first run back-fills {days_back} days.
2. Replays every result in date order through an **Elo rating** for each player, and keeps each player's recent form,
   matches in the last 3 days, and days since their last match.

**For each upcoming match**
1. **History model:** each player's win chance from their ratings (needs 5+ settled matches per player).
2. **Fair chance:** the market mid-price, shrunk towards the model by a weight set from the backtest:
   ATP {w['atp']:.0%}, WTA {w['wta']:.0%}, ITF {w['itf']:.0%}, UTR {w['utr-games']:.0%}.
   Then adjusted for rest and rust (−2.5 pts if a player hasn't played for 30+ days, +1.75 pts for a player on a run of 2+ matches in 3 days against a rested opponent).
3. **Real cost** = ask + Polymarket's fee `{S.fee_rate}·p·(1−p)` per share.
4. **Edge** = fair chance − real cost.
   - **BUY** when the edge is ≥ {min_edge_c:.1f}c, the price is {price_rng[0]}–{price_rng[1]}c, the spread is ≤ {max_spread_c}c and the match hasn't started.
   - **WATCH** when the edge is 1–{min_edge_c:.1f}c.
5. **Flags** (shown, never added to the edge): rust, heavy schedule, poor form, news headlines with injury or withdrawal words, big price moves.

**What the backtest found** (8,957 settled Polymarket matches, 15 Sep – 17 Dec 2026, ratings built only from earlier results)
- **ATP, WTA and ITF:** the market price beat the history model. Buying on model edges lost 2–20%. That's why the model weight there is only 10%, so expect very few BUY hints on these types.
- **UTR:** the model beat the market price, so its weight is 50%. Model-edge bets returned +17% to +64%, but on only 54–256 bets in one period, and UTR spreads are often wide. Treat this as a hypothesis for paper trading to confirm, not a fact.
- **Rust:** players with no match for 30+ days won 4.9 pts less often than their price implied (249 matches).
- **Busy schedule:** players with 2+ matches in 3 days, against a rested opponent, won 3.5 pts more often than priced (795 matches). These are usually players who keep winning.
- **Big price drops:** after an 8c+ fall in 12 hours, players won 2.9 pts more often than the new price implied: a slight overreaction.

**After each match:** "Check results" records the winner, your profit or loss including the fee, and **CLV** (price at the start − your price).

This is a research tool, not financial advice. Judge it after 100+ paper bets.
""")
