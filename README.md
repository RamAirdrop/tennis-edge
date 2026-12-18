# Tennis edge finder: paper trading

Lists upcoming Polymarket tennis singles matches, compares each price with sharp bookmaker odds, and hints **BUY** when Polymarket is cheaper than the fair price after Polymarket's fee. You then "paper buy" to record a practice bet. **No real orders are ever placed.**

## Run it on your computer

```bash
pip install -r requirements.txt
streamlit run app.py
```

## Host it on Streamlit Community Cloud

1. Put this folder in a GitHub repository. Leave `.streamlit/secrets.toml` out; `.gitignore` already excludes it.
2. On share.streamlit.io, choose **New app**, pick the repository and set the main file to `app.py`.
3. Under **App settings → Secrets**, paste:
   ```toml
   ODDSPAPI_KEY = "your-key"
   ODDSPAPI_BUDGET = "250"
   ```
4. **Important:** Streamlit Cloud wipes local files when the app restarts or goes to sleep, and that includes `paper_trades.db`. Use **Paper trades → Download backup (CSV)** regularly, and **Restore from a backup CSV** after a restart. Running the app on your own computer avoids this.

## Free bookmaker odds

- Sign up at **oddspapi.io** for the free plan (250 requests a month, includes Pinnacle).
- 1 request loads the fixture list for the next 2 days (cached for 6 hours).
- 1 request gets odds for one match (cached for 20 minutes).
- That's enough for about 6–7 matches a day. The sidebar shows how many requests you've used.
- **No key?** Type decimal odds in by hand from Pinnacle, Betfair Exchange or an odds-comparison site. Typed odds cost nothing.

The OddsPapi code follows their published examples: sportId 12, market 121. I couldn't test it against a live key. If odds don't appear, check the error message in the app.

## The logic

| Step | Formula |
|---|---|
| Fair chance | `fairA = (1/oddsA) / (1/oddsA + 1/oddsB)` |
| Polymarket taker fee per share | `0.05 × p × (1 − p)` |
| Real cost of one share | `p + fee` |
| Edge | `fair − real cost` |
| **BUY** | edge ≥ 3c, price 20–90c, spread ≤ 6c, more than 5 minutes before the start |
| **WATCH** | edge 1–3c |

Every threshold can be changed in the sidebar.

After each match, press **Check results and closing prices**. It records the result, your profit or loss including the fee, and **CLV** (closing line value) = price at match start − your price.

## When to consider real money

After **100+ settled paper bets**, only if:
- average CLV is positive, **and**
- profit is positive.

Otherwise, keep paper trading or adjust the settings. This is a research tool, not financial advice. Check that Polymarket is legal where you live.

## Tests

```bash
pip install pytest
pytest -q tests
```
