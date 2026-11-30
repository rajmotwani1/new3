"""Live NIFTY/BANKNIFTY market depth and institutional positioning dashboard."""
import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh
from src.market_stream import MarketStreamManager, extract_market_fields
from src.smart_money import INDICES, _token, _expiry_dates_cached, _fetch_chain, _fetch_futures_quote, _participant_panel

@st.cache_resource(show_spinner=False)
def _manager(token):
    return MarketStreamManager(token)

def _fmt(x, d=2):
    try: return "—" if x is None else f"{float(x):,.{d}f}"
    except (TypeError, ValueError): return "—"

def _resolve(token, expiries, width):
    keys, labels, spots, futures = [], {}, {}, {}
    for name in ("NIFTY 50", "BANKNIFTY"):
        spot = INDICES[name]; keys.append(spot); labels[spot] = name + " Spot"; spots[name] = spot
        try:
            fut = _fetch_futures_quote(token, name)
            fk = fut.get("instrument_key")
            if fk: keys.append(fk); labels[fk] = f"{name} Futures {fut.get('expiry','')}"; futures[name] = fk
        except Exception as exc: st.warning(f"{name} futures lookup: {exc}")
        chain = _fetch_chain(token, spot, expiries[name])
        spot_px = pd.to_numeric(chain["Spot"], errors="coerce").dropna()
        if spot_px.empty: continue
        atm_i = (chain["Strike"] - float(spot_px.iloc[0])).abs().idxmin()
        atm = float(chain.loc[atm_i, "Strike"])
        step = float(chain["Strike"].sort_values().diff().dropna().median()) if len(chain) > 1 else 50
        near = chain[chain["Strike"].between(atm-width*step, atm+width*step)]
        for _, row in near.iterrows():
            for side in ("CE", "PE"):
                k = str(row.get(f"{side} Key") or "")
                if k: keys.append(k); labels[k] = f"{name} {float(row['Strike']):g} {side}"
    return list(dict.fromkeys(keys))[:45], labels, spots, futures

def _row(key, feed, labels):
    f = extract_market_fields(feed); bids = [float(q.get('bidQ',0) or 0) for q in f['depth'] if isinstance(q,dict)]
    asks = [float(q.get('askQ',0) or 0) for q in f['depth'] if isinstance(q,dict)]
    b, a = sum(bids), sum(asks); total = b+a
    change = float(f['ltp'])-float(f['close']) if f['ltp'] is not None and f['close'] not in (None,0) else None
    return {"Contract": labels.get(key,key), "LTP": f['ltp'], "Change": change, "Volume": f['volume'], "OI": f['oi'],
            "Last trade qty": f['last_trade_qty'], "Bid depth qty": b, "Ask depth qty": a,
            "Depth imbalance %": ((b-a)/total*100) if total else None, "fields": f}

def live_page():
    st.header("🐋 Live Market & Institutional Order Flow")
    st.caption("NIFTY 50 + BANKNIFTY · Upstox WebSocket V3 · live futures/options depth")
    token = _token()
    if not token:
        st.error("UPSTOX_ACCESS_TOKEN not found in Streamlit Secrets."); return
    with st.expander("Stream settings", expanded=True):
        c1,c2,c3 = st.columns(3)
        width = c1.selectbox("Option strikes around ATM (each side)",[2,3,5],index=1)
        d30 = c2.toggle("Try 30-level depth (Plus)",value=True)
        refresh = c3.selectbox("Dashboard refresh",[1,2,3],index=0,format_func=lambda x:f"{x} sec")
        expiries = {}
        for name in ("NIFTY 50","BANKNIFTY"):
            try:
                dates = _expiry_dates_cached(token,INDICES[name])
                expiries[name] = st.selectbox(f"{name} expiry",dates,index=min(1,len(dates)-1),key=f"live_exp_{name}")
            except Exception as exc: st.error(f"{name} expiry lookup: {exc}"); return
        if st.button("Connect / refresh instruments",type="primary"):
            try:
                keys,labels,spots,futures = _resolve(token,expiries,width)
                _manager(token).start(keys,prefer_30_levels=d30)
                st.session_state.update(live_keys=keys,live_labels=labels,live_spots=spots,live_futures=futures)
                st.success(f"WebSocket connection requested for {len(keys)} instruments.")
            except Exception as exc: st.error(f"Could not prepare subscriptions: {exc}")
    if not st.session_state.get("live_keys"):
        st.info("Select expiry dates and click Connect / refresh instruments to start."); return
    st_autorefresh(interval=refresh*1000,key="live_ws_refresh")
    snap = _manager(token).snapshot(); feeds=snap["feeds"]; labels=st.session_state.live_labels
    st.caption(f"Connection: {snap['status']} · Feed mode: {snap['mode']} · Last tick: {snap['last_message_at'] or 'waiting'}")
    if snap["error"]: st.warning("WebSocket detail: "+snap["error"])
    if snap["mode"]=="full": st.info("Standard feed active: 5-level depth. Your account may not have D30 entitlement.")
    if not feeds: st.warning("Waiting for first ticks. If market is closed, no new live ticks will arrive."); return
    rows=[_row(k,feeds[k],labels) for k in st.session_state.live_keys if k in feeds]
    st.subheader("Live index overview")
    cols=st.columns(2)
    for col,name in zip(cols,("NIFTY 50","BANKNIFTY")):
        key=st.session_state.live_spots.get(name); r=next((x for x in rows if x['Contract']==labels.get(key)),None)
        if r: col.metric(name,_fmt(r['LTP']),_fmt(r['Change'])); col.caption("Spot index · OI/depth is shown on futures and options")
    st.subheader("Live futures and option contracts")
    df=pd.DataFrame(rows)
    if not df.empty:
        st.dataframe(df[["Contract","LTP","Change","Volume","OI","Last trade qty","Bid depth qty","Ask depth qty","Depth imbalance %"]],use_container_width=True,hide_index=True)
    st.subheader("Large visible orders / order-book imbalance")
    st.caption("Visible resting liquidity only. Not proof of execution or FII/DII identity; orders can be cancelled.")
    book=[]
    for r in rows:
        depth=r['fields']['depth']
        if depth:
            book.append({"Contract":r['Contract'],"Levels received":len(depth),"Largest bid qty":max((float(q.get('bidQ',0) or 0) for q in depth if isinstance(q,dict)),default=0),
                         "Largest ask qty":max((float(q.get('askQ',0) or 0) for q in depth if isinstance(q,dict)),default=0),"Depth imbalance %":r['Depth imbalance %']})
    if book: st.dataframe(pd.DataFrame(book),use_container_width=True,hide_index=True)
    else: st.info("No market depth received yet. Check feed entitlement and subscribed contracts.")
    available={r['Contract']:r for r in rows if r['fields']['depth']}
    if available:
        selected=st.selectbox("Inspect contract depth",list(available))
        depth=available[selected]['fields']['depth'][:(30 if snap['mode']=='full_d30' else 5)]
        table=pd.DataFrame([{"Level":i,"Bid Qty":q.get('bidQ'),"Bid Price":q.get('bidP'),"Ask Price":q.get('askP'),"Ask Qty":q.get('askQ')} for i,q in enumerate(depth,1)])
        st.caption(f"{selected} · {len(table)} levels received")
        st.dataframe(table,use_container_width=True,hide_index=True)
    st.subheader("FII / DII participant positioning")
    st.caption("NSE published aggregate participant report, not live participant-by-participant orders.")
    _participant_panel()
    st.info("Daily FII/FPI and DII cash-market flow remains available in the existing FII / DII History workspace.")
