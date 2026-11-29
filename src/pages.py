import streamlit as st
import pandas as pd
import requests
import plotly.graph_objects as go
from datetime import date, timedelta
from src.upstox_client import UpstoxClient
from src.analytics import add_indicators, make_chart, summarize_market
from src.backtest import ema_backtest, performance_stats
from src.data_utils import normalize_candles, load_csv
from src.participant_options import parse_participant_report, build_position_table, classify_bias, fetch_nse_participant_reports

DEFAULT_KEYS = {"NIFTY 50":"NSE_INDEX|Nifty 50","BANKNIFTY":"NSE_INDEX|Nifty Bank"}

def _configured_upstox_token():
    """Read the Upstox token from Streamlit Secrets without displaying it."""
    try:
        token = st.secrets.get("UPSTOX_ACCESS_TOKEN", "")
        if not token:
            upstox_section = st.secrets.get("upstox", {})
            if hasattr(upstox_section, "get"):
                token = upstox_section.get("access_token", "")
        return str(token).strip() if token else ""
    except Exception:
        return ""

def _client():
    # Prefer Streamlit Secrets; use session input only as a local fallback.
    token = _configured_upstox_token() or str(st.session_state.get("access_token", "")).strip()
    return UpstoxClient(token) if token else None

def _auth_box():
    secret_token = _configured_upstox_token()
    if secret_token:
        st.success("Upstox connected using Streamlit Secrets. No need to enter the token again.")
        return

    with st.expander("🔐 Connect Upstox (fallback if Streamlit Secrets is not configured)", expanded=not bool(st.session_state.get("access_token"))):
        st.caption("Recommended secret: UPSTOX_ACCESS_TOKEN in Streamlit Cloud → App settings → Secrets.")
        token = st.text_input("Upstox access token", type="password", key="token_input")
        if st.button("Connect token"):
            if token.strip():
                st.session_state["access_token"] = token.strip()
                st.success("Token stored in this browser session only.")
                st.rerun()
            else:
                st.warning("Paste a valid access token.")

def _instrument_picker(prefix=""):
    market = st.selectbox("Market", list(DEFAULT_KEYS), key=f"{prefix}market")
    instrument = st.text_input("Upstox instrument key", value=DEFAULT_KEYS[market], key=f"{prefix}instrument")
    return market, instrument.strip()

def live_page():
    st.header("📡 Live Market")
    st.info("This release uses authenticated Upstox REST quote snapshots with manual refresh; continuous WebSocket streaming is not implemented.")
    _auth_box()
    _, instrument = _instrument_picker("live")
    if st.button("Fetch latest quote", type="primary"):
        client = _client()
        if not client: st.error("Connect your Upstox access token first.")
        else:
            try:
                st.session_state["last_quote"] = client.full_quote(instrument)
                st.session_state["last_quote_instrument"] = instrument
            except Exception as e: st.error(f"Quote request failed: {e}")
    payload = st.session_state.get("last_quote")
    if payload and st.session_state.get("last_quote_instrument") == instrument:
        data = payload.get("data", {})
        item = next(iter(data.values()), {}) if isinstance(data,dict) else {}
        ltp, vol, oi = item.get("last_price",item.get("ltp")), item.get("volume"), item.get("oi")
        cols = st.columns(3)
        cols[0].metric("Last price", f"{ltp:,.2f}" if isinstance(ltp,(int,float)) else "—")
        cols[1].metric("Volume", f"{vol:,}" if isinstance(vol,(int,float)) else "—")
        cols[2].metric("Open interest", f"{oi:,}" if isinstance(oi,(int,float)) else "—")
        st.subheader("Raw quote response")
        with st.expander("Debug response"): st.json(payload)
    else: st.warning("No quote loaded yet. Connect Upstox and fetch a quote.")
    st.caption("Index spot has no executable order book. Use futures/options contracts for market depth.")

def _get_history(instrument, interval, start, end):
    client = _client()
    if not client: raise RuntimeError("Connect Upstox token first.")
    unit = "hours" if interval == "60" else "minutes"
    iv = "1" if interval == "60" else interval
    return client.historical_candles(instrument,unit,iv,start,end)

def backtest_page():
    st.header("🧪 Backtest & Historical Replay")
    st.caption("NIFTY 50 / BANKNIFTY index-candle research · 3-minute default · EMA + optional VWAP filter")
    _auth_box()
    source = st.radio("Historical data source", ["Upstox Historical API", "Upload OHLCV CSV"], horizontal=True, key="bt_source_mode")

    if source == "Upstox Historical API":
        market = st.selectbox("Index", list(DEFAULT_KEYS), key="btmarket")
        instrument = DEFAULT_KEYS[market]
        label = st.selectbox("Timeframe", ["1 min", "3 min", "5 min", "15 min", "30 min", "1 hour"], index=1, key="bt_timeframe")
        interval = {"1 min": "1", "3 min": "3", "5 min": "5", "15 min": "15", "30 min": "30", "1 hour": "60"}[label]
        today = date.today()
        default_end = today - timedelta(days=1)
        while default_end.weekday() >= 5:
            default_end -= timedelta(days=1)
        max_days = 30 if interval in ("1", "3", "5", "15") else 90
        default_start = default_end - timedelta(days=min(25, max_days - 1))
        c1, c2 = st.columns(2)
        start_date = c1.date_input("From date", default_start, key="bt_from_date")
        end_date = c2.date_input("To date", default_end, max_value=today, key="bt_to_date")
        st.caption("Upstox V3 intraday candles: minute intervals up to 15 minutes are limited to roughly one month per request. For longer ranges, use 30-minute / hourly candles or load separate smaller ranges.")
        if st.button("Load historical candles", type="primary", key="bt_load_history"):
            try:
                if start_date > end_date:
                    raise ValueError("From date must be on or before To date.")
                if (end_date - start_date).days >= max_days:
                    raise ValueError(f"Selected range is too large for {label}. Keep it within {max_days} calendar days.")
                raw_candles = _get_history(instrument, interval, start_date.isoformat(), end_date.isoformat())
                loaded = normalize_candles(raw_candles)
                if loaded.empty:
                    raise ValueError("Upstox returned no candles for these dates. Try the previous trading day or a shorter range.")
                st.session_state["bt_df"] = loaded
                st.session_state["bt_source"] = f"Upstox API · {market} · {label} · {start_date} to {end_date}"
                st.session_state["bt_loaded_range"] = (start_date, end_date)
                st.success(f"Loaded {len(loaded):,} candles.")
            except Exception as e:
                st.error(f"Historical data could not be loaded: {e}")
                st.info("Check that the Upstox token is valid, the index key is supported, and the selected dates fall within the API's history limit.")
    else:
        uploaded = st.file_uploader("Upload OHLCV CSV", type=["csv"], key="bt_csv_upload")
        if uploaded:
            try:
                loaded = load_csv(uploaded)
                if loaded.empty:
                    raise ValueError("The uploaded file contains no usable OHLCV rows.")
                st.session_state["bt_df"] = loaded
                st.session_state["bt_source"] = f"Uploaded CSV · {uploaded.name}"
                st.success(f"Loaded {len(loaded):,} candles from CSV.")
            except Exception as e:
                st.error(f"Could not read CSV: {e}")

    df = st.session_state.get("bt_df")
    if df is None or df.empty:
        st.info("Choose NIFTY / BANKNIFTY and a date range, then click Load historical candles. The FII/DII History page is daily cash-flow data and is not an intraday candle backtest source.")
        return

    st.success(f"Loaded {len(df):,} candles · {st.session_state.get('bt_source', 'Historical data')}")
    st.caption(f"Data range: {df.index.min()} to {df.index.max()}")
    with st.expander("Strategy settings", expanded=True):
        c1, c2, c3 = st.columns(3)
        fast = c1.number_input("Fast EMA", 2, 100, 9, key="bt_fast_ema")
        slow = c2.number_input("Slow EMA", 3, 300, 21, key="bt_slow_ema")
        capital = c3.number_input("Initial capital (₹)", 1000, 100000000, 100000, step=10000, key="bt_capital")
        c4, c5 = st.columns(2)
        qty = c4.number_input("Quantity (index units)", 1, 100000, 1, key="bt_qty")
        cost = c5.number_input("Estimated costs (bps per turnover)", 0.0, 100.0, 10.0, key="bt_cost")
        use_vwap = st.checkbox("Require close above session VWAP for BUY", value=True, key="bt_use_vwap")
        flatten = st.checkbox("Exit at end of each trading day", value=True, key="bt_flatten_eod")
    if fast >= slow:
        st.error("Fast EMA must be smaller than Slow EMA.")
        return

    try:
        df = add_indicators(df, int(fast), int(slow))
        stats = summarize_market(df)
        c = st.columns(4)
        c[0].metric("Candles", f"{len(df):,}")
        c[1].metric("Latest close", f"{df.close.iloc[-1]:,.2f}")
        c[2].metric("Period high", f"{stats['high']:,.2f}")
        c[3].metric("Period low", f"{stats['low']:,.2f}")
        st.plotly_chart(make_chart(df), use_container_width=True)
        result = ema_backtest(df, int(fast), int(slow), float(capital), int(qty), float(cost), use_vwap=use_vwap, intraday_flat=flatten)
        metrics = performance_stats(result, float(capital))
        k = st.columns(5)
        k[0].metric("Net P&L", f"₹{metrics['net_pnl']:,.0f}")
        k[1].metric("Return", f"{metrics['return_pct']:.2f}%")
        k[2].metric("Win rate", f"{metrics['win_rate']:.1f}%")
        k[3].metric("Max drawdown", f"{metrics['max_drawdown']:.2f}%")
        k[4].metric("Trades", str(metrics["trades"]))
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=result.index, y=result["equity"], name="Equity"))
        fig.update_layout(height=300, title="Backtest equity curve")
        st.plotly_chart(fig, use_container_width=True)
        st.subheader("Executed signals")
        events = result[result.trade_event != ""][["close", "ema_fast", "ema_slow", "trade_event", "position", "bar_pnl", "equity"]]
        st.dataframe(events.tail(300), use_container_width=True)
        st.download_button("Download backtest CSV", result.to_csv().encode("utf-8"), "backtest_results.csv", "text/csv")
        st.warning("This backtests the index itself using candle prices, not the historical premium of a specific weekly option. Option-buying P&L needs historical CE/PE contract candles, spreads, slippage and expiry-specific data. Results are research estimates, not guaranteed executable returns.")
    except Exception as e:
        st.error(f"Backtest calculation failed: {e}")

def fii_options_page():
    st.header("🧭 FII / DII / PRO / CLIENT Options Intelligence")
    st.caption("Participant-category aggregate positioning from NSE Participant-wise Open Interest reports; not individual strike-level identity.")
    st.markdown("[Download official NSE derivatives reports](https://www.nseindia.com/all-reports-derivatives)")
    st.info("NSE participant reports cover Index Futures, Stock Futures, Index Options and Stock Options. Open Interest is outstanding positions; Trading Volume counts contracts traded during the session.")

    fetch_col, status_col = st.columns([1, 2])
    with fetch_col:
        fetch_clicked = st.button("⬇️ Fetch latest NSE reports", type="primary", key="fetch_nse_participant_oi")
    with status_col:
        st.caption("Fetches recent OI and Trading Volume reports automatically. Manual CSV upload remains available as backup.")

    if fetch_clicked:
        with st.spinner("Connecting to NSE archives and checking recent trading days..."):
            try:
                reports = fetch_nse_participant_reports(limit=30, lookback_days=75)
                auto_frames = []
                for report in reports:
                    parsed = parse_participant_report(report["raw"], report_type=report["report_type"])
                    parsed["source_file"] = f"NSE Auto · {report['report_date']} · {report['report_type']}"
                    parsed["report_date"] = report["report_date"]
                    parsed["report_type"] = report["report_type"]
                    auto_frames.append(parsed)
                st.session_state["nse_auto_participant_reports"] = auto_frames
                latest_dates = sorted({r["report_date"] for r in reports}, reverse=True)
                st.session_state["nse_auto_participant_status"] = (
                    f"Fetched {len(auto_frames)} report(s) across {len(latest_dates)} session(s); latest {latest_dates[0]}."
                )
                st.success(st.session_state["nse_auto_participant_status"])
            except Exception as e:
                st.error(f"NSE auto-fetch failed: {e}")
                st.caption("You can still upload the CSV manually below. NSE may temporarily restrict automated downloads.")

    if st.session_state.get("nse_auto_participant_status"):
        st.caption("Last fetch: " + st.session_state["nse_auto_participant_status"])

    uploads = st.file_uploader(
        "Or upload NSE Participant-wise OI CSV file(s) (optional backup)",
        type=["csv"], accept_multiple_files=True, key="participant_oi_upload"
    )
    frames = list(st.session_state.get("nse_auto_participant_reports", []))
    errors = []
    for f in uploads or []:
        try:
            parsed = parse_participant_report(pd.read_csv(f), report_type="oi")
            parsed["source_file"] = f"Manual · {f.name}"
            parsed["report_date"] = ""
            parsed["report_type"] = "Open Interest"
            frames.append(parsed)
        except Exception as e:
            errors.append(f"{f.name}: {e}")
    for err in errors:
        st.error(err)

    if not frames:
        st.markdown("Shows index/stock futures and index/stock options positioning, plus participant trading volumes where the NSE report is available.")
        st.info("Click 'Fetch latest NSE reports' to load data automatically, or upload a CSV manually.")
        return

    all_data = pd.concat(frames, ignore_index=True)
    dated = all_data[all_data["report_date"].fillna("").astype(str).str.len() > 0].copy()
    available_dates = sorted(dated["report_date"].astype(str).unique().tolist())
    sessions_to_show = st.selectbox(
        "Trading sessions to analyse",
        [10, 20, 30],
        index=2,
        format_func=lambda n: f"Last {n} sessions",
        key="participant_sessions_to_show",
    )
    if available_dates:
        chosen_dates = set(available_dates[-sessions_to_show:])
        manual_rows = all_data[all_data["report_date"].fillna("").astype(str).str.len() == 0]
        all_data = pd.concat(
            [dated[dated["report_date"].astype(str).isin(chosen_dates)], manual_rows],
            ignore_index=True,
        )
        shown_dates = sorted(chosen_dates)
        st.caption(
            f"Showing {len(shown_dates)} available trading sessions "
            f"({shown_dates[0]} to {shown_dates[-1]}). NSE holidays and unpublished files are skipped."
        )
    names = list(dict.fromkeys(all_data.source_file.tolist()))
    st.success(f"Loaded {len(names)} report(s) in the selected session window. Verify report dates before interpreting changes.")
    report_types = sorted(all_data["report_type"].dropna().unique().tolist()) if "report_type" in all_data.columns else ["Open Interest"]
    chosen_type = st.selectbox("Data type", report_types, index=0, key="participant_report_type")
    type_data = all_data[all_data["report_type"] == chosen_type] if "report_type" in all_data.columns else all_data
    names = list(dict.fromkeys(type_data.source_file.tolist()))
    if not names:
        st.warning("No reports are available for this data type in the selected session window.")
        return
    selected = st.selectbox("Report to inspect", names, index=0, key="participant_selected_report")
    table = build_position_table(type_data[type_data.source_file == selected])
    st.subheader(f"Participant-wise {chosen_type} — Futures & Options")
    st.dataframe(table, use_container_width=True, hide_index=True)
    st.subheader("Net Futures & Options exposure")
    st.bar_chart(table.set_index("Participant")[["Net Index Futures", "Net Stock Futures", "Net Index Calls", "Net Index Puts", "Net Stock Calls", "Net Stock Puts"]])
    st.subheader("Positioning interpretation")
    for _, row in table.iterrows():
        bias, note = classify_bias(row)
        st.write(f"**{row['Participant']} — {bias}** · {note}")

    # Build a session-by-session series for the selected report type.
    dated_type_data = type_data[type_data["report_date"].fillna("").astype(str).str.len() > 0]
    history_rows = []
    for report_date, report_group in dated_type_data.groupby("report_date"):
        try:
            daily_table = build_position_table(report_group)
        except Exception:
            continue
        for _, daily_row in daily_table.iterrows():
            history_rows.append({
                "Date": pd.to_datetime(report_date, errors="coerce"),
                "Participant": daily_row["Participant"],
                "Net Index Futures": daily_row["Net Index Futures"],
                "Net Index Calls": daily_row["Net Index Calls"],
                "Net Index Puts": daily_row["Net Index Puts"],
                "Net Stock Futures": daily_row["Net Stock Futures"],
                "Net Stock Calls": daily_row["Net Stock Calls"],
                "Net Stock Puts": daily_row["Net Stock Puts"],
            })
    history_df = pd.DataFrame(history_rows)
    if not history_df.empty:
        history_df = history_df.dropna(subset=["Date"])
        st.subheader(f"Session-wise participant trend — {chosen_type}")
        trend_cols = st.columns([1, 2])
        participant_choice = trend_cols[0].selectbox(
            "Participant",
            ["FII", "DII", "PRO", "CLIENT"],
            key="participant_history_choice",
        )
        trend_metric = trend_cols[1].selectbox(
            "Measure",
            [
                "Net Index Futures", "Net Index Calls", "Net Index Puts",
                "Net Stock Futures", "Net Stock Calls", "Net Stock Puts",
            ],
            key="participant_history_metric",
        )
        trend = history_df[history_df["Participant"] == participant_choice].sort_values("Date")
        trend = trend.set_index("Date")[[trend_metric]]
        st.line_chart(trend, use_container_width=True)
        st.dataframe(
            history_df[history_df["Participant"] == participant_choice]
            .sort_values("Date", ascending=False),
            use_container_width=True,
            hide_index=True,
        )
        if chosen_type == "Trading Volume":
            st.caption("For Trading Volume, these long-minus-short values describe traded-volume imbalance, not outstanding positions. For positioning, select Open Interest.")

    if len(names) >= 2:
        st.subheader("Change versus previous report")
        current = st.selectbox("Current report", names, index=0, key="current_report")
        previous_options = [x for x in names if x != current]
        previous = st.selectbox("Previous report", previous_options, key="previous_report")
        cur = build_position_table(type_data[type_data.source_file == current]).set_index("Participant")
        prev = build_position_table(type_data[type_data.source_file == previous]).set_index("Participant")
        numeric = [c for c in cur.columns if c in prev.columns]
        delta = cur[numeric].subtract(prev[numeric], fill_value=0)
        delta.insert(0, "Participant", delta.index)
        st.dataframe(delta.reset_index(drop=True), use_container_width=True, hide_index=True)
        st.caption("Current selected report minus previous selected report. Open Interest is an end-of-day outstanding-position snapshot; Trading Volume is the number of contracts traded during that session.")

    st.download_button(
        "Download parsed positioning CSV",
        table.to_csv(index=False).encode("utf-8"),
        "participant_options_positioning.csv",
        "text/csv"
    )
    st.warning("Participant totals are aggregate contracts, not individual orders or strike-level identities. Volume counts contracts traded; OI counts outstanding contracts. Long/short legs can be hedges or multi-leg spreads, so do not treat a single number as a standalone trading signal.")

def _fetch_nse_fii_dii_latest():
    """Fetch the latest NSE cash-market FII/FPI and DII snapshot (not full history)."""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/reports/fii-dii",
    })
    session.get("https://www.nseindia.com/", timeout=18)
    session.get("https://www.nseindia.com/reports/fii-dii", timeout=18)
    response = session.get("https://www.nseindia.com/api/fiidiiTradeReact", timeout=22)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise ValueError("NSE returned an empty or unexpected response.")
    rows = []
    for item in payload:
        category = str(item.get("category", "")).strip()
        if not category:
            continue
        raw_date = str(item.get("date", "")).strip()
        parsed_date = pd.to_datetime(raw_date, format="%d-%b-%Y", errors="coerce")
        if pd.isna(parsed_date):
            parsed_date = pd.to_datetime(raw_date, errors="coerce")
        rows.append({
            "Date": parsed_date,
            "Category": category,
            "Buy (₹ Cr)": pd.to_numeric(str(item.get("buyValue", 0)).replace(",", ""), errors="coerce"),
            "Sell (₹ Cr)": pd.to_numeric(str(item.get("sellValue", 0)).replace(",", ""), errors="coerce"),
            "Net (₹ Cr)": pd.to_numeric(str(item.get("netValue", 0)).replace(",", ""), errors="coerce"),
            "Source": "NSE live API",
        })
    frame = pd.DataFrame(rows).dropna(subset=["Date"])
    if frame.empty:
        raise ValueError("NSE response did not contain usable dated FII/DII rows.")
    return frame


def _load_fii_dii_archive():
    url = "https://raw.githubusercontent.com/rajmotwani1/new3/main/data/fii_dii_history.csv"
    response = requests.get(url, timeout=18, headers={"Cache-Control": "no-cache"})
    if response.status_code == 404:
        return pd.DataFrame()
    response.raise_for_status()
    from io import StringIO
    raw = pd.read_csv(StringIO(response.text))
    if raw.empty:
        return pd.DataFrame()
    frame = pd.DataFrame({
        "Date": pd.to_datetime(raw.get("date"), errors="coerce"),
        "Category": raw.get("category", "").astype(str),
        "Buy (₹ Cr)": pd.to_numeric(raw.get("buy_value_cr"), errors="coerce"),
        "Sell (₹ Cr)": pd.to_numeric(raw.get("sell_value_cr"), errors="coerce"),
        "Net (₹ Cr)": pd.to_numeric(raw.get("net_value_cr"), errors="coerce"),
        "Source": "NSE archived via GitHub Actions",
    })
    return frame.dropna(subset=["Date"])


def _load_chartmine_fii_dii_history():
    """Load the public daily history table; source figures are NSE provisional data compiled by ChartMine."""
    from io import StringIO
    url = "https://chartmine.ai/fii-dii-data/"
    response = requests.get(
        url,
        timeout=25,
        headers={"User-Agent": "Mozilla/5.0 (compatible; IndiaSmartMoneyPro/1.0)"},
    )
    response.raise_for_status()
    tables = pd.read_html(StringIO(response.text))
    if not tables:
        raise ValueError("ChartMine history page did not expose a readable HTML table.")

    def norm(value):
        return "".join(ch for ch in str(value).lower() if ch.isalnum())

    def find_column(columns, tokens):
        for column in columns:
            key = norm(column)
            if all(token in key for token in tokens):
                return column
        return None

    def numeric(value):
        if pd.isna(value):
            return pd.NA
        # ChartMine renders values like +₹1,634 Cr; strip display text safely.
        cleaned = "".join(
            ch for ch in str(value).replace("−", "-").replace("–", "-")
            if ch.isdigit() or ch in ".-"
        )
        return pd.to_numeric(cleaned, errors="coerce")

    for table in tables:
        table.columns = [
            " ".join(str(c) if not isinstance(c, tuple) else " ".join(map(str, c)) for c in [col]).strip()
            for col in table.columns
        ]
        date_col = next((c for c in table.columns if "date" in norm(c)), None)
        if date_col is None:
            continue

        # Wide history layout: one row per session with separate FII and DII columns.
        fii_net = find_column(table.columns, ["fii", "net"])
        dii_net = find_column(table.columns, ["dii", "net"])
        if fii_net and dii_net:
            fii_buy = next((c for c in table.columns if "fii" in norm(c) and ("buy" in norm(c) or "bought" in norm(c))), None)
            fii_sell = next((c for c in table.columns if "fii" in norm(c) and ("sell" in norm(c) or "sold" in norm(c))), None)
            dii_buy = next((c for c in table.columns if "dii" in norm(c) and ("buy" in norm(c) or "bought" in norm(c))), None)
            dii_sell = next((c for c in table.columns if "dii" in norm(c) and ("sell" in norm(c) or "sold" in norm(c))), None)
            rows = []
            for _, row in table.iterrows():
                parsed_date = pd.to_datetime(row[date_col], errors="coerce")
                if pd.isna(parsed_date):
                    continue
                for group, buy_col, sell_col, net_col in [
                    ("FII / FPI", fii_buy, fii_sell, fii_net),
                    ("DII", dii_buy, dii_sell, dii_net),
                ]:
                    rows.append({
                        "Date": parsed_date,
                        "Category": group,
                        "Buy (₹ Cr)": numeric(row[buy_col]) if buy_col else pd.NA,
                        "Sell (₹ Cr)": numeric(row[sell_col]) if sell_col else pd.NA,
                        "Net (₹ Cr)": numeric(row[net_col]),
                        "Source": "NSE provisional · compiled by ChartMine",
                    })
            frame = pd.DataFrame(rows).dropna(subset=["Date", "Net (₹ Cr)"])
            if not frame.empty:
                return frame

        # Long history layout: one row per date/category.
        category_col = next(
            (c for c in table.columns if norm(c) in {"category", "participant", "investorcategory", "group"}),
            None,
        )
        net_col = next(
            (c for c in table.columns if "net" in norm(c) and ("fii" not in norm(c) and "dii" not in norm(c))),
            None,
        )
        if category_col and net_col:
            rows = []
            buy_col = next((c for c in table.columns if "buy" in norm(c) or "bought" in norm(c)), None)
            sell_col = next((c for c in table.columns if "sell" in norm(c) or "sold" in norm(c)), None)
            for _, row in table.iterrows():
                category = str(row[category_col]).upper()
                if "FII" not in category and "FPI" not in category and "DII" not in category:
                    continue
                parsed_date = pd.to_datetime(row[date_col], errors="coerce")
                if pd.isna(parsed_date):
                    continue
                rows.append({
                    "Date": parsed_date,
                    "Category": "FII / FPI" if ("FII" in category or "FPI" in category) else "DII",
                    "Buy (₹ Cr)": pd.to_numeric(row[buy_col], errors="coerce") if buy_col else pd.NA,
                    "Sell (₹ Cr)": pd.to_numeric(row[sell_col], errors="coerce") if sell_col else pd.NA,
                    "Net (₹ Cr)": numeric(row[net_col]),
                    "Source": "NSE provisional · compiled by ChartMine",
                })
            frame = pd.DataFrame(rows).dropna(subset=["Date", "Net (₹ Cr)"])
            if not frame.empty:
                return frame

    raise ValueError("Could not identify date-wise FII/DII columns on the ChartMine history page.")


def institutional_page():
    st.header("🏦 FII / DII History")
    st.caption("Automatic NSE cash-market FII/FPI and DII daily flows. Values are ₹ crore.")
    st.markdown("[Official NSE FII/DII report](https://www.nseindia.com/reports/fii-dii) · [NSE reports archive](https://www.nseindia.com/all-reports)")

    st.info("Historical daily figures are loaded from a public NSE-data compilation (ChartMine) where available, with your GitHub archive and the latest NSE snapshot used as additional sources. NSE's live API itself returns only the latest session.")

    refresh_col, archive_col = st.columns([1, 2])
    with refresh_col:
        refresh_live = st.button("🔄 Fetch latest from NSE", type="primary", key="refresh_fii_dii")
    with archive_col:
        st.caption("Daily archive schedule: weekdays at 8:00 PM IST. You can also run it manually from GitHub Actions.")

    if refresh_live:
        with st.spinner("Fetching latest FII/DII snapshot from NSE..."):
            try:
                st.session_state["fii_dii_live_latest"] = _fetch_nse_fii_dii_latest()
                st.success("Latest NSE snapshot fetched successfully.")
            except Exception as e:
                st.error(f"Could not fetch live NSE data: {e}")

    archive = pd.DataFrame()
    try:
        archive = _load_fii_dii_archive()
    except Exception as e:
        st.warning(f"Could not load GitHub history archive yet: {e}")

    frames = []
    # Historical backfill source: public daily table compiled from NSE provisional releases.
    # Keep the GitHub archive and latest NSE snapshot as additional sources/fallbacks.
    try:
        chartmine_history = _load_chartmine_fii_dii_history()
        if not chartmine_history.empty:
            frames.append(chartmine_history)
    except Exception as exc:
        st.caption(f"External historical backfill unavailable right now: {exc}")
    if not archive.empty:
        frames.append(archive)
    live = st.session_state.get("fii_dii_live_latest")
    if isinstance(live, pd.DataFrame) and not live.empty:
        frames.append(live)
    history = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    if not history.empty:
        history["Category"] = history["Category"].astype(str).str.strip()
        history["Group"] = history["Category"].apply(
            lambda x: "FII / FPI" if ("FII" in x.upper() or "FPI" in x.upper()) else ("DII" if "DII" in x.upper() else x)
        )
        history = history[history["Group"].isin(["FII / FPI", "DII"])]
        history = history.sort_values("Date").drop_duplicates(["Date", "Group"], keep="last")
        latest_date = history["Date"].max()
        latest = history[history["Date"] == latest_date]
        st.caption(f"Latest available report date: {latest_date:%d %b %Y} · {history['Date'].nunique()} archived trading sessions")

        fii = latest[latest["Group"] == "FII / FPI"]
        dii = latest[latest["Group"] == "DII"]
        metric_cols = st.columns(2)
        if not fii.empty:
            metric_cols[0].metric("FII / FPI Net (₹ Cr)", f"{fii['Net (₹ Cr)'].iloc[-1]:,.2f}")
        else:
            metric_cols[0].metric("FII / FPI Net (₹ Cr)", "—")
        if not dii.empty:
            metric_cols[1].metric("DII Net (₹ Cr)", f"{dii['Net (₹ Cr)'].iloc[-1]:,.2f}")
        else:
            metric_cols[1].metric("DII Net (₹ Cr)", "—")

        period = st.selectbox("History range", ["Last 10 sessions", "Last 30 sessions", "Last 90 sessions", "All available"], index=1, key="fii_dii_period")
        unique_dates = sorted(history["Date"].dropna().unique())
        count = {"Last 10 sessions": 10, "Last 30 sessions": 30, "Last 90 sessions": 90}.get(period, len(unique_dates))
        chosen_dates = unique_dates[-count:]
        view = history[history["Date"].isin(chosen_dates)].copy()
        pivot = view.pivot_table(index="Date", columns="Group", values="Net (₹ Cr)", aggfunc="last").sort_index()
        st.subheader("Daily net institutional flows")
        st.line_chart(pivot, use_container_width=True)
        st.subheader("FII / DII daily data")
        display = view.pivot_table(
            index="Date", columns="Group",
            values=["Buy (₹ Cr)", "Sell (₹ Cr)", "Net (₹ Cr)"], aggfunc="last"
        ).sort_index(ascending=False)
        display.columns = [f"{metric} — {group}" for metric, group in display.columns]
        display_view = display.reset_index()
        if "Date" in display_view.columns:
            display_view["Date"] = pd.to_datetime(display_view["Date"], errors="coerce").dt.strftime("%d-%b-%Y")
        st.dataframe(display_view, use_container_width=True, hide_index=True)
        st.download_button(
            "Download FII/DII history CSV",
            view[["Date", "Group", "Buy (₹ Cr)", "Sell (₹ Cr)", "Net (₹ Cr)", "Source"]].to_csv(index=False).encode("utf-8"),
            "fii_dii_history.csv",
            "text/csv",
        )
        st.caption("NSE cash-market FII/FPI and DII data is provisional and may be revised. Net value is buy value minus sell value.")
    else:
        st.warning("No archived FII/DII history is available yet. Click 'Fetch latest from NSE' for the latest session; the daily GitHub archive will start building after its first successful scheduled run.")

    st.divider()
    with st.expander("Manual CSV/XLSX upload (backup)"):
        uploaded = st.file_uploader("Upload NSE FII/DII report", type=["csv", "xlsx"], key="institutional_upload")
        if uploaded:
            try:
                raw = pd.read_excel(uploaded) if uploaded.name.lower().endswith(".xlsx") else pd.read_csv(uploaded)
                st.success(f"Loaded {len(raw)} rows from {uploaded.name}")
                st.dataframe(raw, use_container_width=True, height=350)
                st.download_button("Download source copy", raw.to_csv(index=False).encode(), "institutional_source.csv", "text/csv")
            except Exception as e:
                st.error(f"Could not parse report: {e}")
