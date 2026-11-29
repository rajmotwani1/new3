import pandas as pd

def normalize_candles(candles):
    if not candles:
        raise ValueError("No candles returned. Check instrument key, dates and market-data entitlement.")
    df = pd.DataFrame(candles, columns=["timestamp","open","high","low","close","volume","oi"][:len(candles[0])])
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    for col in ["open","high","low","close","volume","oi"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["timestamp","open","high","low","close"]).sort_values("timestamp").drop_duplicates("timestamp").set_index("timestamp")
    if "volume" not in df: df["volume"] = 0
    if "oi" not in df: df["oi"] = 0
    return df

def load_csv(file):
    df = pd.read_csv(file)
    aliases = {c.lower().strip(): c for c in df.columns}
    required = ["timestamp","open","high","low","close","volume"]
    missing = [c for c in required if c not in aliases]
    if missing: raise ValueError("Missing columns: " + ", ".join(missing))
    df = df.rename(columns={aliases[c]: c for c in required})
    if "oi" not in [c.lower().strip() for c in df.columns]: df["oi"] = 0
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    for c in ["open","high","low","close","volume","oi"]: df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["timestamp","open","high","low","close"]).sort_values("timestamp").set_index("timestamp")
