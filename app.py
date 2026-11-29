import streamlit as st
from src.pages import live_page, backtest_page, institutional_page, fii_options_page
from src.smart_money import smart_money_page

st.set_page_config(page_title="India Smart Money Pro", page_icon="📊", layout="wide")
st.markdown("""
<style>
.block-container {padding-top: 1.2rem; padding-bottom: 2rem;}
[data-testid="stMetric"] {background: rgba(120,120,120,.07); padding: 12px; border-radius: 10px;}
</style>
""", unsafe_allow_html=True)
st.title("🇮🇳 India Smart Money Pro")
st.caption("NIFTY 50 • BANKNIFTY | Live market workspace + institutional positioning + historical research")
with st.sidebar:
    st.header("Navigation")
    section = st.radio("Choose workspace", [
        "Live Market",
        "Smart Money Tracker",
        "Backtest & Replay",
        "FII Options Intelligence",
        "FII / DII History",
    ])
    st.divider()
    st.caption("Market snapshots are sourced from Upstox. NSE participant reports are published snapshots, not live order flow.")
if section == "Live Market":
    live_page()
elif section == "Smart Money Tracker":
    smart_money_page()
elif section == "Backtest & Replay":
    backtest_page()
elif section == "FII Options Intelligence":
    fii_options_page()
else:
    institutional_page()
