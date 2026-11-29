import pandas as pd


def ema_backtest(df, fast, slow, capital, qty, cost_bps, use_vwap=False, intraday_flat=True):
    """Long-only EMA crossover backtest; optional VWAP filter and end-of-day flatten."""
    if df is None or df.empty:
        raise ValueError("No candles available for backtesting.")
    if fast >= slow:
        raise ValueError("Fast EMA must be smaller than Slow EMA.")
    out = df.copy().sort_index()
    fast_ema = out["close"].ewm(span=int(fast), adjust=False).mean()
    slow_ema = out["close"].ewm(span=int(slow), adjust=False).mean()
    signal = fast_ema > slow_ema
    if use_vwap:
        if "vwap" not in out.columns:
            typical = (out["high"] + out["low"] + out["close"]) / 3
            volume = out["volume"].fillna(0)
            session = pd.Series(out.index.date, index=out.index)
            out["vwap"] = (typical * volume).groupby(session).cumsum() / volume.groupby(session).cumsum().replace(0, float("nan"))
        signal = signal & (out["close"] > out["vwap"])

    # Use the previous completed candle's signal to avoid look-ahead bias.
    session_dates = pd.Series(out.index.date, index=out.index)
    held_position = signal.groupby(session_dates).shift(1).fillna(False).astype(float)
    position = held_position.copy()
    if intraday_flat:
        last_bar_each_day = session_dates.ne(session_dates.shift(-1))
        # Keep exposure for the final candle's price move, then record the EOD exit at its close.
        position.loc[last_bar_each_day] = 0.0

    out["ema_fast"] = fast_ema
    out["ema_slow"] = slow_ema
    out["signal"] = signal.astype(int)
    out["position"] = position
    changes = position.diff().fillna(position)
    out["trade_event"] = ""
    out.loc[changes > 0, "trade_event"] = "BUY"
    out.loc[changes < 0, "trade_event"] = "EXIT"
    if intraday_flat:
        out.loc[last_bar_each_day & (held_position > 0), "trade_event"] = "EXIT (EOD)"
    gross = out["close"].diff().fillna(0) * held_position * int(qty)
    turnover = changes.abs() * out["close"] * int(qty)
    costs = turnover * (float(cost_bps) / 10000.0)
    out["bar_pnl"] = gross - costs
    out["equity"] = float(capital) + out["bar_pnl"].cumsum()
    return out


def performance_stats(result, capital):
    if result is None or result.empty:
        return {"net_pnl": 0.0, "return_pct": 0.0, "win_rate": 0.0, "max_drawdown": 0.0, "trades": 0}
    equity = result["equity"].astype(float)
    net = float(equity.iloc[-1] - float(capital))
    peak = equity.cummax()
    drawdown = (equity / peak.replace(0, float("nan")) - 1.0) * 100
    closed_trade_pnls = []
    active_pnl = 0.0
    for _, row in result.iterrows():
        active_pnl += float(row["bar_pnl"])
        if str(row["trade_event"]).startswith("EXIT"):
            closed_trade_pnls.append(active_pnl)
            active_pnl = 0.0
    # Count a final open position as an unrealized trade in the report.
    if active_pnl != 0:
        closed_trade_pnls.append(active_pnl)
    return {
        "net_pnl": net,
        "return_pct": net / float(capital) * 100 if capital else 0.0,
        "win_rate": sum(x > 0 for x in closed_trade_pnls) / len(closed_trade_pnls) * 100 if closed_trade_pnls else 0.0,
        "max_drawdown": float(drawdown.min()) if len(drawdown) else 0.0,
        "trades": len(closed_trade_pnls),
    }
