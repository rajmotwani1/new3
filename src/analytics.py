import pandas as pd
import plotly.graph_objects as go

def add_indicators(df, ema_fast=9, ema_slow=21):
    out = df.copy()
    out[f"ema_{ema_fast}"] = out["close"].ewm(span=ema_fast, adjust=False).mean()
    out[f"ema_{ema_slow}"] = out["close"].ewm(span=ema_slow, adjust=False).mean()
    typical = (out["high"] + out["low"] + out["close"]) / 3
    vol = out["volume"].fillna(0)
    dates = pd.Series(out.index.date, index=out.index)
    pv = typical * vol
    out["vwap"] = pv.groupby(dates).cumsum() / vol.groupby(dates).cumsum().replace(0, float("nan"))
    out["bar_delta_proxy"] = ((out["close"] - out["open"]) / (out["high"] - out["low"]).replace(0, float("nan")) * vol).fillna(0)
    out["cum_delta_proxy"] = out["bar_delta_proxy"].cumsum()
    return out

def make_chart(df):
    fig = go.Figure()
    fig.add_trace(go.Candlestick(x=df.index, open=df.open, high=df.high, low=df.low, close=df.close, name="Price"))
    for col in [c for c in df.columns if c.startswith("ema_")]:
        fig.add_trace(go.Scatter(x=df.index, y=df[col], name=col.upper(), line=dict(width=1.2)))
    if "vwap" in df:
        fig.add_trace(go.Scatter(x=df.index, y=df.vwap, name="VWAP", line=dict(width=1, dash="dot")))
    fig.update_layout(height=580, xaxis_rangeslider_visible=False, margin=dict(l=10,r=10,t=30,b=10), legend=dict(orientation="h"))
    return fig

def summarize_market(df):
    return {"high": float(df.high.max()), "low": float(df.low.min())}
