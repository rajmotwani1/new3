import streamlit as st
import pandas as pd
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from streamlit_autorefresh import st_autorefresh

from src.participant_options import fetch_nse_participant_reports, parse_participant_report, build_position_table

UPSTOX_BASE = "https://api.upstox.com"
INDICES = {
    "NIFTY 50": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
}
INDEX_SEARCH = {"NIFTY 50": "NIFTY", "BANKNIFTY": "BANKNIFTY"}
IST = ZoneInfo("Asia/Kolkata")


def _token():
    try:
        token = st.secrets.get("UPSTOX_ACCESS_TOKEN", "")
        if not token:
            section = st.secrets.get("upstox", {})
            if hasattr(section, "get"):
                token = section.get("access_token", "")
        if token:
            return str(token).strip()
    except Exception:
        pass
    return str(st.session_state.get("access_token", "")).strip()


def _upstox_get(path, token, params=None):
    response = requests.get(
        UPSTOX_BASE + path,
        params=params,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=22,
    )
    if response.status_code >= 400:
        try:
            detail = response.json()
        except Exception:
            detail = response.text[:300]
        raise RuntimeError(f"Upstox HTTP {response.status_code}: {detail}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Upstox returned a non-JSON response.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Upstox returned an unexpected response type: {type(payload).__name__}.")
    if payload.get("status") == "error":
        raise RuntimeError(str(payload))
    data = payload.get("data")
    # Some Upstox responses can contain data=null instead of an empty list.
    return data if data is not None else []


@st.cache_data(ttl=600, show_spinner=False)
def _expiry_dates_cached(token, instrument_key):
    contracts = _upstox_get("/v2/option/contract", token, {"instrument_key": instrument_key})
    today = datetime.now(IST).date().isoformat()
    dates = sorted({str(x.get("expiry", "")) for x in contracts if x.get("expiry") and str(x.get("expiry")) >= today})
    if not dates:
        raise ValueError("Upstox did not return upcoming option expiry dates for this index.")
    return dates


def _fetch_chain(token, instrument_key, expiry_date):
    data = _upstox_get(
        "/v2/option/chain",
        token,
        {"instrument_key": instrument_key, "expiry_date": expiry_date},
    )
    if not isinstance(data, list) or not data:
        raise ValueError(f"Upstox returned an empty option chain for expiry {expiry_date}.")
    rows = []
    for item in data:
        call = item.get("call_options") or {}
        put = item.get("put_options") or {}
        cm, pm = call.get("market_data") or {}, put.get("market_data") or {}
        rows.append({
            "Strike": pd.to_numeric(item.get("strike_price"), errors="coerce"),
            "Spot": pd.to_numeric(item.get("underlying_spot_price"), errors="coerce"),
            "PCR": pd.to_numeric(item.get("pcr"), errors="coerce"),
            "CE Key": call.get("instrument_key", ""),
            "CE LTP": pd.to_numeric(cm.get("ltp"), errors="coerce"),
            "CE Close": pd.to_numeric(cm.get("close_price"), errors="coerce"),
            "CE OI": pd.to_numeric(cm.get("oi"), errors="coerce"),
            "CE Prev OI": pd.to_numeric(cm.get("prev_oi"), errors="coerce"),
            "CE Volume": pd.to_numeric(cm.get("volume"), errors="coerce"),
            "CE Bid Price": pd.to_numeric(cm.get("bid_price"), errors="coerce"),
            "CE Bid Qty": pd.to_numeric(cm.get("bid_qty"), errors="coerce"),
            "CE Ask Price": pd.to_numeric(cm.get("ask_price"), errors="coerce"),
            "CE Ask Qty": pd.to_numeric(cm.get("ask_qty"), errors="coerce"),
            "PE Key": put.get("instrument_key", ""),
            "PE LTP": pd.to_numeric(pm.get("ltp"), errors="coerce"),
            "PE Close": pd.to_numeric(pm.get("close_price"), errors="coerce"),
            "PE OI": pd.to_numeric(pm.get("oi"), errors="coerce"),
            "PE Prev OI": pd.to_numeric(pm.get("prev_oi"), errors="coerce"),
            "PE Volume": pd.to_numeric(pm.get("volume"), errors="coerce"),
            "PE Bid Price": pd.to_numeric(pm.get("bid_price"), errors="coerce"),
            "PE Bid Qty": pd.to_numeric(pm.get("bid_qty"), errors="coerce"),
            "PE Ask Price": pd.to_numeric(pm.get("ask_price"), errors="coerce"),
            "PE Ask Qty": pd.to_numeric(pm.get("ask_qty"), errors="coerce"),
        })
    frame = pd.DataFrame(rows).dropna(subset=["Strike"]).sort_values("Strike").reset_index(drop=True)
    if frame.empty:
        raise ValueError("Option chain did not contain valid strike rows.")
    for side in ("CE", "PE"):
        frame[f"{side} Day OI Change"] = frame[f"{side} OI"].fillna(0) - frame[f"{side} Prev OI"].fillna(0)
    return frame


def _fetch_futures_quote(token, index_name):
    """Resolve the nearest current-month NSE index future and fetch its full quote."""
    target_key = INDICES[index_name]
    expected_symbols = {"NIFTY 50": {"NIFTY"}, "BANKNIFTY": {"BANKNIFTY", "NIFTYBANK"}}[index_name]
    base_query = {
        "query": INDEX_SEARCH[index_name],
        "exchanges": "NSE",
        "segments": "FO",
        "instrument_types": "FUT",
        "page_number": 1,
        "records": 30,
    }

    candidates = []
    search_errors = []
    # Prefer the current-month contract. If Upstox does not return it, retry
    # without an expiry filter and select the nearest unexpired future.
    for expiry_filter in ("current_month", None):
        params = dict(base_query)
        if expiry_filter:
            params["expiry"] = expiry_filter
        try:
            instruments = _upstox_get("/v2/instruments/search", token, params)
        except Exception as exc:
            search_errors.append(str(exc))
            continue
        if isinstance(instruments, dict):
            instruments = instruments.get("instruments") or instruments.get("data") or []
        if not isinstance(instruments, list):
            search_errors.append(f"Instrument search returned {type(instruments).__name__}, not a list.")
            continue

        found = []
        today = datetime.now(IST).date().isoformat()
        for item in instruments:
            if not isinstance(item, dict):
                continue
            instrument_type = str(item.get("instrument_type") or "").upper()
            underlying_key = str(item.get("underlying_key") or "")
            underlying_symbol = str(item.get("underlying_symbol") or "").upper().replace(" ", "").replace("-", "")
            expiry = str(item.get("expiry") or "")
            symbol_match = underlying_symbol in expected_symbols
            key_match = underlying_key == target_key
            if (
                instrument_type == "FUT"
                and (key_match or symbol_match)
                and item.get("instrument_key")
                and (not expiry or expiry >= today)
            ):
                found.append(item)
        if found:
            candidates = found
            break

    if not candidates:
        detail = "; ".join(search_errors[-2:])
        raise ValueError(
            f"No upcoming NSE {index_name} FUT contract was returned by Upstox. "
            "The option chain can still load independently. "
            + (f"Search detail: {detail}" if detail else "Check the Upstox instrument-search entitlement and response.")
        )

    candidates.sort(key=lambda item: str(item.get("expiry") or "9999-12-31"))
    contract = candidates[0]
    instrument_key = contract["instrument_key"]
    quote_data = _upstox_get(
        "/v2/market-quote/quotes",
        token,
        {"instrument_key": instrument_key},
    )

    quote = {}
    if isinstance(quote_data, dict):
        direct = quote_data.get(instrument_key)
        if isinstance(direct, dict):
            quote = direct
        else:
            quote = next((value for value in quote_data.values() if isinstance(value, dict)), {})
    elif isinstance(quote_data, list):
        quote = next((value for value in quote_data if isinstance(value, dict)), {})

    if not quote:
        raise ValueError(
            f"Upstox returned an empty quote for {contract.get('trading_symbol') or instrument_key}. "
            "Verify that the futures contract is active and the market-quote API is enabled."
        )

    price = pd.to_numeric(quote.get("last_price"), errors="coerce")
    oi = pd.to_numeric(quote.get("oi"), errors="coerce")
    if pd.isna(price) or pd.isna(oi):
        raise ValueError(
            "Upstox futures quote did not include both last_price and OI; "
            f"available fields: {', '.join(map(str, quote.keys()))}"
        )

    return {
        "symbol": contract.get("trading_symbol") or "Index Future",
        "expiry": contract.get("expiry") or "",
        "instrument_key": instrument_key,
        "price": float(price),
        "oi": float(oi),
        "volume": pd.to_numeric(quote.get("volume"), errors="coerce"),
    }

def _fetch_intraday_3m(token, instrument_key):
    payload = _upstox_get(
        f"/v3/historical-candle/intraday/{requests.utils.quote(instrument_key, safe='')}/minutes/3",
        token,
    )
    candles = payload.get("candles", []) if isinstance(payload, dict) else payload
    if not candles:
        return pd.DataFrame()
    frame = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"][:len(candles[0])])
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
    for col in ["open", "high", "low", "close", "volume", "oi"]:
        if col in frame:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["timestamp", "high", "low", "close"]).sort_values("timestamp")
    if frame.empty:
        return frame
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3
    volume = frame["volume"].fillna(0)
    cumulative_volume = volume.cumsum()
    frame["VWAP"] = (typical * volume).cumsum() / cumulative_volume.replace(0, float("nan"))
    frame["EMA 9"] = frame["close"].ewm(span=9, adjust=False).mean()
    frame["EMA 21"] = frame["close"].ewm(span=21, adjust=False).mean()
    return frame


def _snapshot_deltas(chain, key):
    previous = st.session_state.get(key)
    current = chain.set_index("Strike")[["CE LTP", "PE LTP", "CE OI", "PE OI"]].copy()
    if isinstance(previous, pd.DataFrame) and not previous.empty:
        aligned = current.join(previous.add_suffix(" Previous"), how="left")
        for col, prev_col in [
            ("CE LTP", "CE LTP Previous"), ("PE LTP", "PE LTP Previous"),
            ("CE OI", "CE OI Previous"), ("PE OI", "PE OI Previous"),
        ]:
            aligned[f"{col} Refresh Change"] = aligned[col] - aligned[prev_col]
        result = aligned.reset_index()
        st.session_state[key] = current
        return result
    st.session_state[key] = current
    result = current.reset_index()
    for col in ["CE LTP Refresh Change", "PE LTP Refresh Change", "CE OI Refresh Change", "PE OI Refresh Change"]:
        result[col] = pd.NA
    return result


def _fmt(value, decimals=0):
    if value is None or pd.isna(value):
        return "—"
    return f"{value:,.{decimals}f}"


def _participant_panel():
    st.subheader("NSE participant positioning — latest published report")
    st.caption("Exchange-published participant-category snapshot; it is not live individual order flow.")
    if st.button("Fetch latest FII / DII / PRO / CLIENT F&O report", key="smart_fetch_participant"):
        with st.spinner("Checking recent NSE participant reports..."):
            try:
                reports = fetch_nse_participant_reports(limit=1, lookback_days=14)
                oi_reports = [r for r in reports if r["report_type"] == "Open Interest"]
                if not oi_reports:
                    raise RuntimeError("NSE did not return a readable Open Interest report.")
                latest = max(oi_reports, key=lambda r: r["report_date"])
                parsed = parse_participant_report(latest["raw"], report_type="oi")
                st.session_state["smart_participant_table"] = build_position_table(parsed)
                st.session_state["smart_participant_date"] = latest["report_date"]
                st.success(f"Loaded NSE participant OI report: {latest['report_date']}")
            except Exception as exc:
                st.error(f"NSE participant report unavailable: {exc}")
    table = st.session_state.get("smart_participant_table")
    if isinstance(table, pd.DataFrame) and not table.empty:
        st.caption(f"Report date: {st.session_state.get('smart_participant_date', 'unknown')}")
        for participant in ["FII", "DII"]:
            row_data = table[table["Participant"] == participant]
            if not row_data.empty:
                row = row_data.iloc[0]
                cols = st.columns(3)
                cols[0].metric(f"{participant} net index futures", _fmt(row["Net Index Futures"]))
                cols[1].metric(f"{participant} net index calls", _fmt(row["Net Index Calls"]))
                cols[2].metric(f"{participant} net index puts", _fmt(row["Net Index Puts"]))
        with st.expander("Full participant table"):
            st.dataframe(table, use_container_width=True, hide_index=True)


def smart_money_page():
    st.header("🐋 FII / DII Smart Money Tracker")
    st.caption("NIFTY 50 and BANKNIFTY only · 3-minute trend/VWAP + Upstox option-chain and futures snapshots")
    token = _token()
    if not token:
        st.warning("Upstox token not found. Add UPSTOX_ACCESS_TOKEN in Streamlit Cloud → App settings → Secrets.")
        return

    controls = st.columns([1.2, 1.7, 1, 1])
    index_name = controls[0].selectbox("Index", list(INDICES), key="smart_index")
    instrument_key = INDICES[index_name]
    try:
        expiry_dates = _expiry_dates_cached(token, instrument_key)
    except Exception as exc:
        st.error(f"Could not load actual expiry dates from Upstox: {exc}")
        return
    default_expiry_index = min(1, len(expiry_dates) - 1)
    expiry_date = controls[1].selectbox(
        "Actual option expiry date",
        expiry_dates,
        index=default_expiry_index,
        format_func=lambda x: datetime.strptime(x, "%Y-%m-%d").strftime("%d %b %Y (%A)"),
        key=f"smart_expiry_date_{index_name}",
    )
    refresh_seconds = controls[2].selectbox("Refresh", [30, 60, 120], index=0, format_func=lambda x: f"{x} sec", key="smart_refresh_seconds")
    auto_refresh = controls[3].toggle("Auto refresh", value=True, key="smart_auto_refresh")
    if auto_refresh:
        st_autorefresh(interval=int(refresh_seconds * 1000), limit=None, key="smart_money_autorefresh")

    st.caption(f"Selected expiry: {datetime.strptime(expiry_date, '%Y-%m-%d').strftime('%A, %d %B %Y')}")
    try:
        with st.spinner(f"Fetching {index_name} option chain..."):
            chain = _fetch_chain(token, instrument_key, expiry_date)
        summary_spot = float(chain["Spot"].dropna().iloc[0]) if chain["Spot"].notna().any() else None
        intraday = pd.DataFrame()
        try:
            intraday = _fetch_intraday_3m(token, instrument_key)
        except Exception as intraday_exc:
            st.warning(f"3-minute candle/VWAP data unavailable: {intraday_exc}")
        futures = None
        try:
            futures = _fetch_futures_quote(token, index_name)
        except Exception as futures_exc:
            st.warning(f"Index futures data unavailable: {futures_exc}")
        now = datetime.now(IST)
        st.caption(f"Last API snapshot: {now:%d %b %Y, %I:%M:%S %p IST} · Auto refresh: {refresh_seconds}s")
        if summary_spot is not None:
            st.metric(f"{index_name} spot", f"{summary_spot:,.2f}")

        # Track quote-to-quote movement separately from day OI change.
        delta_key = f"smart_snapshot_{index_name}_{expiry_date}"
        deltas = _snapshot_deltas(chain, delta_key)
        chain = chain.merge(deltas[[
            "Strike", "CE LTP Refresh Change", "PE LTP Refresh Change",
            "CE OI Refresh Change", "PE OI Refresh Change"
        ]], on="Strike", how="left")

        st.subheader("3-minute price action + VWAP")
        if not intraday.empty:
            last = intraday.iloc[-1]
            prev = intraday.iloc[-2] if len(intraday) > 1 else last
            close = float(last["close"])
            vwap = float(last["VWAP"]) if pd.notna(last["VWAP"]) else None
            ema9, ema21 = float(last["EMA 9"]), float(last["EMA 21"])
            candle_up = close > float(last["open"])
            trend_up = ema9 > ema21
            above_vwap = vwap is not None and close > vwap
            c = st.columns(4)
            c[0].metric("Last 3m close", f"{close:,.2f}", f"{close-float(prev['close']):+.2f} vs prior bar")
            c[1].metric("3m VWAP", _fmt(vwap, 2), "Above" if above_vwap else "Below")
            c[2].metric("EMA 9 / EMA 21", f"{ema9:,.2f} / {ema21:,.2f}", "Bullish" if trend_up else "Bearish")
            c[3].metric("Last candle", "Bullish" if candle_up else "Bearish")
            st.line_chart(intraday.set_index("timestamp")[["close", "VWAP", "EMA 9", "EMA 21"]], height=260)
        else:
            close = vwap = None
            trend_up = above_vwap = candle_up = False
            st.info("No current-session 3-minute candles returned. Option-chain and participant sections remain available.")

        st.subheader("Live index futures confirmation")
        st.caption("Futures buildup compares price and OI against the previous app refresh; the first snapshot establishes the baseline.")
        if not isinstance(futures, dict):
            fut_bias = "Unavailable"
            st.info(
                "Futures snapshot is unavailable for this refresh. "
                "The option-chain analysis continues independently; check the detailed "
                "'Index futures data unavailable' message above."
            )
        else:
            try:
                prev_future = st.session_state.get(f"smart_future_{index_name}")
                fut_price = float(futures["price"]) if pd.notna(futures.get("price")) else None
                fut_oi = float(futures["oi"]) if pd.notna(futures.get("oi")) else None
                price_change = (
                    fut_price - prev_future["price"]
                    if prev_future and fut_price is not None and prev_future.get("price") is not None
                    else None
                )
                oi_change = (
                    fut_oi - prev_future["oi"]
                    if prev_future and fut_oi is not None and prev_future.get("oi") is not None
                    else None
                )
                if fut_price is not None and fut_oi is not None:
                    st.session_state[f"smart_future_{index_name}"] = {
                        "price": fut_price,
                        "oi": fut_oi,
                    }
                if price_change is not None and oi_change is not None:
                    if price_change > 0 and oi_change > 0:
                        fut_bias = "Long buildup"
                    elif price_change < 0 and oi_change > 0:
                        fut_bias = "Short buildup"
                    elif price_change > 0 and oi_change < 0:
                        fut_bias = "Short covering"
                    elif price_change < 0 and oi_change < 0:
                        fut_bias = "Long unwinding"
                    else:
                        fut_bias = "Mixed / unchanged"
                else:
                    fut_bias = "Collecting first comparison"
                cols = st.columns(4)
                cols[0].metric("Current futures", _fmt(fut_price, 2), futures.get("symbol", "Index Future"))
                cols[1].metric(
                    "Futures OI",
                    _fmt(fut_oi),
                    f"{oi_change:+,.0f} since refresh" if oi_change is not None else None,
                )
                cols[2].metric("Futures price change", _fmt(price_change, 2), futures.get("expiry", ""))
                cols[3].metric("Futures buildup", fut_bias)
            except Exception as fut_exc:
                fut_bias = "Unavailable"
                st.warning(f"Futures confirmation could not be calculated: {fut_exc}")

        st.subheader("Option-chain positioning")
        call_oi = float(chain["CE OI"].fillna(0).sum())
        put_oi = float(chain["PE OI"].fillna(0).sum())
        pcr = put_oi / call_oi if call_oi else None
        call_day_change = float(chain["CE Day OI Change"].fillna(0).sum())
        put_day_change = float(chain["PE Day OI Change"].fillna(0).sum())
        metrics = st.columns(4)
        metrics[0].metric("Option-chain PCR (OI)", _fmt(pcr, 2))
        metrics[1].metric("CE day OI change", _fmt(call_day_change))
        metrics[2].metric("PE day OI change", _fmt(put_day_change))
        metrics[3].metric("CE / PE volume", f"{_fmt(chain['CE Volume'].sum())} / {_fmt(chain['PE Volume'].sum())}")

        # Intraday refresh-to-refresh clues only become valid after at least two snapshots.
        c_oi_up_prem_down = chain[(chain["CE OI Refresh Change"] > 0) & (chain["CE LTP Refresh Change"] < 0)]["CE OI Refresh Change"].sum(min_count=1)
        p_oi_up_prem_down = chain[(chain["PE OI Refresh Change"] > 0) & (chain["PE LTP Refresh Change"] < 0)]["PE OI Refresh Change"].sum(min_count=1)
        c_oi_up_prem_up = chain[(chain["CE OI Refresh Change"] > 0) & (chain["CE LTP Refresh Change"] > 0)]["CE OI Refresh Change"].sum(min_count=1)
        p_oi_up_prem_up = chain[(chain["PE OI Refresh Change"] > 0) & (chain["PE LTP Refresh Change"] > 0)]["PE OI Refresh Change"].sum(min_count=1)
        activity = st.columns(4)
        activity[0].metric("CE OI↑ + premium↓ (refresh)", _fmt(c_oi_up_prem_down))
        activity[1].metric("PE OI↑ + premium↓ (refresh)", _fmt(p_oi_up_prem_down))
        activity[2].metric("CE OI↑ + premium↑ (refresh)", _fmt(c_oi_up_prem_up))
        activity[3].metric("PE OI↑ + premium↑ (refresh)", _fmt(p_oi_up_prem_up))
        st.caption("Refresh changes compare this snapshot with the previous app refresh. Day OI change compares current OI with previous-day OI. Neither identifies the individual buyer/writer.")

        st.subheader("Key option-chain levels")
        ce_wall_row = chain.loc[chain["CE OI"].fillna(0).idxmax()]
        pe_wall_row = chain.loc[chain["PE OI"].fillna(0).idxmax()]
        walls = st.columns(2)
        walls[0].metric("Highest Call OI strike", _fmt(ce_wall_row["Strike"]), "Resistance watch")
        walls[1].metric("Highest Put OI strike", _fmt(pe_wall_row["Strike"]), "Support watch")

        st.subheader("ATM option chain")
        width = st.slider("Strikes on each side of ATM", 3, 15, 8, key=f"smart_width_{index_name}")
        if summary_spot is not None:
            atm_idx = (chain["Strike"] - summary_spot).abs().idxmin()
            atm_strike = float(chain.loc[atm_idx, "Strike"])
            step = float(chain["Strike"].sort_values().diff().dropna().median()) if len(chain) > 1 else 50.0
            selected = chain[chain["Strike"].between(atm_strike - width * step, atm_strike + width * step)].copy()
        else:
            selected = chain.copy()
        display_cols = [
            "Strike", "CE LTP", "CE LTP Refresh Change", "CE OI", "CE Day OI Change",
            "CE OI Refresh Change", "CE Volume", "PE LTP", "PE LTP Refresh Change",
            "PE OI", "PE Day OI Change", "PE OI Refresh Change", "PE Volume",
        ]
        st.dataframe(selected[display_cols].sort_values("Strike"), use_container_width=True, hide_index=True, height=520)
        st.download_button("Download current option-chain snapshot", chain.to_csv(index=False).encode("utf-8"), f"{index_name.lower().replace(' ', '_')}_option_chain.csv", "text/csv")

        st.subheader("Intraday option-buying signal checklist")
        bullish_points = []
        bearish_points = []
        if trend_up and above_vwap:
            bullish_points.append("3-minute EMA trend is up and spot is above VWAP")
        if not trend_up and vwap is not None and close < vwap:
            bearish_points.append("3-minute EMA trend is down and spot is below VWAP")
        if fut_bias in ("Long buildup", "Short covering"):
            bullish_points.append(f"Index futures show {fut_bias.lower()}")
        if fut_bias in ("Short buildup", "Long unwinding"):
            bearish_points.append(f"Index futures show {fut_bias.lower()}")
        if pcr is not None and pcr > 1:
            bullish_points.append("PCR is above 1 (supporting clue only)")
        elif pcr is not None and pcr < 0.8:
            bearish_points.append("PCR is below 0.8 (supporting clue only)")
        if call_day_change > 0 and put_day_change < 0:
            bearish_points.append("Day OI change shows call-side addition and put-side reduction")
        elif put_day_change > 0 and call_day_change < 0:
            bullish_points.append("Day OI change shows put-side addition and call-side reduction")

        if len(bullish_points) >= 3 and len(bullish_points) > len(bearish_points):
            signal = "BUY CE bias — wait for 3-minute trigger"
            st.success(signal)
            reasons = bullish_points
        elif len(bearish_points) >= 3 and len(bearish_points) > len(bullish_points):
            signal = "BUY PE bias — wait for 3-minute trigger"
            st.error(signal)
            reasons = bearish_points
        else:
            signal = "NO TRADE / WAIT — mixed or insufficient confirmation"
            st.warning(signal)
            reasons = bullish_points + bearish_points
        st.write("**Evidence:**")
        if reasons:
            for reason in reasons:
                st.write(f"- {reason}")
        else:
            st.write("- Waiting for price, VWAP and derivatives confirmation.")
        st.caption("This is a rule-based bias checklist, not a guaranteed entry or a personalized investment recommendation. Confirm with completed 3-minute candles, spreads, liquidity and defined risk.")

        signal_record = {
            "Time IST": now.strftime("%Y-%m-%d %H:%M:%S"),
            "Index": index_name,
            "Expiry": expiry_date,
            "Spot": summary_spot,
            "PCR": pcr,
            "Futures bias": fut_bias,
            "Signal": signal,
        }
        history_key = f"smart_signal_history_{index_name}"
        history = st.session_state.get(history_key, [])
        if not history or history[-1].get("Signal") != signal or history[-1].get("Expiry") != expiry_date:
            history.append(signal_record)
        st.session_state[history_key] = history[-200:]
        with st.expander("Recent signal history"):
            st.dataframe(pd.DataFrame(st.session_state[history_key]).tail(50), use_container_width=True, hide_index=True)
    except Exception as exc:
        st.error(f"Could not load Smart Money data: {exc}")
        st.info("Check that your Upstox token is valid, the selected expiry is available, and your API plan supports the requested market data.")

    st.divider()
    _participant_panel()
    st.warning("NSE participant OI is an exchange-published snapshot, not live. Upstox option-chain and futures values are API snapshots refreshed at the selected interval. Signal logic estimates market bias; it cannot identify a specific FII's live orders or guarantee direction.")
