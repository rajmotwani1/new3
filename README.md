# India Smart Money Pro V2

Streamlit research workspace for NIFTY 50 and BANKNIFTY with Live Market, Smart Money Tracker, Backtest & Replay, FII/DII History, and FII Options Intelligence.

## Included
- Upstox V3 REST quote snapshots and 3-minute intraday candle/VWAP context.
- Smart Money Tracker for NIFTY 50 and BANKNIFTY with actual option expiry dates loaded from Upstox, option-chain OI/PCR/volume, refresh-to-refresh premium/OI changes, ATM chain, current-month index futures quote/OI where the instrument-search endpoint returns the contract, and a rule-based CE/PE/NO-TRADE bias checklist.
- NSE participant-wise F&O Open Interest and Trading Volume reports for FII, DII, PRO and CLIENT across index futures, stock futures, index options and stock options, with selectable 10/20/30-session history and participant-wise trend comparisons.
- Automatic NSE cash-market FII/FPI and DII flow dashboard. GitHub Actions archives the latest daily snapshot on weekdays at 8:00 PM IST; history builds from the first successful run. NSE's public endpoint exposes the latest session only, so it cannot backfill older dates.
- Upstox V3 historical candle loading with date-range validation, 3-minute default, EMA crossover backtest, optional session-VWAP filter, and end-of-day flattening.
- OHLCV CSV upload, charts, performance metrics and CSV export.

## Run locally
Python 3.10+:
```bash
pip install -r requirements.txt
streamlit run app.py
```

## Deploy
Use Streamlit Community Cloud with repository root as the app directory and `app.py` as the main file. Add the token under App settings → Secrets as `UPSTOX_ACCESS_TOKEN = "your_token"` (or `[upstox]` then `access_token = "your_token"`). The app reads Streamlit Secrets automatically, so you do not need to paste the token on each page. Never commit real access tokens to GitHub. If the broker token expires, update the Streamlit Secret with a fresh token.

## Data limitations and interpretation
- NSE participant positioning is aggregate category data and a published snapshot, not live individual orders or participant identity at each strike.
- Upstox option-chain and quote data are API snapshots; auto-refresh polls at the selected interval and is not a guaranteed exchange WebSocket tick feed.
- The Smart Money signal is a rule-based bias checklist, not a guaranteed trade entry. OI/premium changes can reflect spreads, hedges, volatility and other activity.
- Futures buildup is calculated from the difference between successive app snapshots, so the first snapshot has no refresh-to-refresh comparison.
- Backtest results use index OHLC candles as a directional research proxy. They do not reproduce the historical premium/P&L of a selected CE/PE contract, option bid-ask spread, slippage or exact fills.
- Upstox V3 historical candle API allows up to one month per request for minute intervals up to 15 minutes; longer intervals allow longer ranges. See the [Upstox historical candle documentation](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/).


## FII Options Intelligence history
The participant report page attempts to retrieve up to 30 trading sessions (using a 75-calendar-day search window) for both Open Interest and Trading Volume. The UI lets you inspect the latest 10, 20, or 30 available sessions. NSE archive files may be missing, delayed, or blocked; the app reports the actual dates retrieved and does not fabricate missing sessions. Open Interest is the outstanding-position snapshot; Trading Volume is the contracts traded during that session.


## FII Options Intelligence history
The participant report page attempts to retrieve up to 30 trading sessions (using a 75-calendar-day search window) for both Open Interest and Trading Volume. The UI lets you inspect the latest 10, 20, or 30 available sessions. NSE archive files may be missing, delayed, or blocked; the app reports the actual dates retrieved and does not fabricate missing sessions. Open Interest is the outstanding-position snapshot; Trading Volume is the contracts traded during that session.
