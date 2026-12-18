# Tennis edge finder: paper trading

Lists upcoming Polymarket tennis singles matches (ATP, WTA, ITF, UTR), estimates a fair win chance from a **history model built from Polymarket's own settled matches**, and hints **BUY** when Polymarket's price is cheaper than that fair chance after the fee. "Paper buy" records practice bets. **No real orders are placed, and no paid data or API key is needed.**

## Run it

```bash
pip install -r requirements.txt
streamlit run app.py
```

On Streamlit Community Cloud, set the main file to `app.py`. No secrets are needed.

## How it works

1. **Daily history load:** the first time the app opens each day, it downloads newly settled Polymarket singles matches. The first run back-fills 150 days (adjustable in the sidebar) and takes a few minutes.
2. **Player ratings:** every result is replayed in date order through an Elo rating. The app also tracks each player's form (last 10 matches), matches in the last 3 days, and days since their last match.
3. **Fair chance:** the market mid-price, shrunk towards the model by a weight per match type (set from the backtest), plus small adjustments for rust and busy schedules.
4. **Edge:** fair chance − (ask + Polymarket's taker fee `0.05 × p × (1 − p)`).
   - **BUY** when the edge is ≥ 3c, the price is 20–90c, the spread is ≤ 6c, and the match hasn't started.
   - **WATCH** when the edge is 1–3c.
5. **Flags**, shown but never added to the edge:
   - rust, heavy schedule, poor form
   - news headlines (free Google News RSS) with injury or withdrawal words
   - big price moves in the last 12 hours
6. **After each match:** "Check results" records the winner, your profit or loss including the fee, and CLV (price at the start − your price).

## Backtest behind the settings

8,957 settled Polymarket matches, 15 Sep – 17 Dec 2026. Ratings were built only from earlier results.

| Type | Market Brier | Model Brier | Model weight used |
|---|---|---|---|
| ATP | 0.2026 | 0.2512 | 10% |
| WTA | 0.2075 | 0.2536 | 10% |
| ITF | 0.1878 | 0.2278 | 10% |
| UTR | 0.2199 | 0.2062 | 50% |

Lower Brier means more accurate predictions.

- On ATP, WTA and ITF, the market beat the model, so expect very few BUY hints there.
- On UTR, the model beat the market. That's promising, but it comes from only 333 matches, so paper trading has to confirm it.

## Streamlit Cloud storage

Streamlit Cloud wipes local files when the app restarts or sleeps. The history re-downloads by itself, but your paper trades don't: use **Paper trades → Download backup (CSV)** regularly, and restore after a restart.

## Tests

```bash
pip install pytest
pytest -q tests
```

Research tool, not financial advice. Judge it after 100+ paper bets.
