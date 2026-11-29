import re
import pandas as pd

PARTICIPANTS = ["FII", "DII", "PRO", "CLIENT"]

# Canonical fields in NSE fao_participant_oi and fao_participant_vol reports.
REPORT_FIELDS = {
    "Index Futures Long": ["future", "index", "long"],
    "Index Futures Short": ["future", "index", "short"],
    "Stock Futures Long": ["future", "stock", "long"],
    "Stock Futures Short": ["future", "stock", "short"],
    "Index Call Long": ["option", "index", "call", "long"],
    "Index Put Long": ["option", "index", "put", "long"],
    "Index Call Short": ["option", "index", "call", "short"],
    "Index Put Short": ["option", "index", "put", "short"],
    "Stock Call Long": ["option", "stock", "call", "long"],
    "Stock Put Long": ["option", "stock", "put", "long"],
    "Stock Call Short": ["option", "stock", "call", "short"],
    "Stock Put Short": ["option", "stock", "put", "short"],
}

def _norm(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value).strip().lower()).strip()

def _find_col(columns, terms):
    for col in columns:
        name = _norm(col)
        if all(term in name for term in terms):
            return col
    return None

def parse_participant_report(raw, report_type="oi"):
    """Parse official NSE participant-wise OI or trading-volume CSV."""
    if raw.empty:
        raise ValueError("CSV is empty.")
    raw = raw.copy()
    raw.columns = [str(c).strip() for c in raw.columns]
    participant_col = next(
        (c for c in raw.columns if _norm(c) in ("client type", "participant", "participant type", "client category")),
        None,
    )
    if participant_col is None:
        participant_col = next((c for c in raw.columns if "client" in _norm(c) and "type" in _norm(c)), None)
    if participant_col is None:
        raise ValueError("Could not identify participant/category column (expected Client Type).")

    found = {label: _find_col(raw.columns, terms) for label, terms in REPORT_FIELDS.items()}
    missing = [label for label, col in found.items() if col is None]
    if missing:
        raise ValueError(
            "Missing NSE participant fields: " + ", ".join(missing)
            + ". Confirm this is the official F&O Participant-wise Open Interest or Trading Volumes CSV."
        )

    data = pd.DataFrame()
    data["Participant"] = raw[participant_col].astype(str).str.upper().str.strip().replace({
        "FOREIGN INSTITUTIONAL INVESTORS": "FII",
        "FOREIGN INSTITUTIONAL INVESTOR": "FII",
        "DOMESTIC INSTITUTIONAL INVESTORS": "DII",
        "DOMESTIC INSTITUTIONAL INVESTOR": "DII",
        "PROPRIETARY": "PRO",
        "PROPRIETARY TRADERS": "PRO",
        "CLIENTS": "CLIENT",
    })
    for label, col in found.items():
        data[label] = pd.to_numeric(
            raw[col].astype(str).str.replace(",", "", regex=False).str.replace("-", "0", regex=False),
            errors="coerce",
        ).fillna(0)

    data = data[data["Participant"].isin(PARTICIPANTS)]
    if data.empty:
        raise ValueError("No FII, DII, PRO or CLIENT rows found.")

    data = data.groupby("Participant", as_index=False)[list(found)].sum()
    data["Net Index Futures"] = data["Index Futures Long"] - data["Index Futures Short"]
    data["Net Stock Futures"] = data["Stock Futures Long"] - data["Stock Futures Short"]
    data["Net Index Calls"] = data["Index Call Long"] - data["Index Call Short"]
    data["Net Index Puts"] = data["Index Put Long"] - data["Index Put Short"]
    data["Net Stock Calls"] = data["Stock Call Long"] - data["Stock Call Short"]
    data["Net Stock Puts"] = data["Stock Put Long"] - data["Stock Put Short"]
    data["Report Type"] = "Trading Volume" if str(report_type).lower().startswith("vol") else "Open Interest"
    return data

def build_position_table(parsed):
    cols = [
        "Participant",
        "Index Futures Long", "Index Futures Short", "Net Index Futures",
        "Stock Futures Long", "Stock Futures Short", "Net Stock Futures",
        "Index Call Long", "Index Call Short", "Net Index Calls",
        "Index Put Long", "Index Put Short", "Net Index Puts",
        "Stock Call Long", "Stock Call Short", "Net Stock Calls",
        "Stock Put Long", "Stock Put Short", "Net Stock Puts",
    ]
    return parsed[cols].sort_values("Participant").reset_index(drop=True)

def classify_bias(row):
    fut = float(row.get("Net Index Futures", 0))
    call_net = float(row.get("Net Index Calls", 0))
    put_net = float(row.get("Net Index Puts", 0))
    if fut > 0 and call_net > 0 and put_net < 0:
        return "Bullish tilt", "Net long index futures and calls, with net short puts; verify spreads and price trend."
    if fut < 0 and call_net < 0 and put_net > 0:
        return "Bearish / hedged tilt", "Net short index futures and calls, with net long puts; may include hedges or multi-leg strategies."
    if fut > 0:
        return "Futures net long", "Index futures are net long; cross-check stock futures and options positioning."
    if fut < 0:
        return "Futures net short", "Index futures are net short; cross-check options and the cash-market trend."
    if call_net > 0 and put_net < 0:
        return "Bullish options tilt", "Net long calls and net short puts; verify spreads and hedges."
    if call_net < 0 and put_net > 0:
        return "Bearish / hedged options tilt", "Net short calls and net long puts; may include hedges or multi-leg strategies."
    return "Mixed / near-neutral", "Net exposures are mixed or close to zero. Compare daily changes and futures positions."

def fetch_nse_participant_reports(limit=30, lookback_days=75):
    """Fetch newest NSE participant-wise OI and trading-volume reports."""
    from datetime import date, datetime, timedelta
    from zoneinfo import ZoneInfo
    from io import BytesIO
    import requests

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
        "Referer": "https://www.nseindia.com/",
    })
    found = []
    errors = []
    today = datetime.now(ZoneInfo('Asia/Kolkata')).date()

    for offset in range(max(1, int(lookback_days))):
        report_day = today - timedelta(days=offset)
        if report_day.weekday() >= 5:
            continue
        date_tag = report_day.strftime("%d%m%Y")
        for report_type, prefix in (("Open Interest", "fao_participant_oi"), ("Trading Volume", "fao_participant_vol")):
            filename = f"{prefix}_{date_tag}.csv"
            url = f"https://archives.nseindia.com/content/nsccl/{filename}"
            try:
                response = session.get(url, timeout=18)
                if response.status_code != 200 or not response.content:
                    continue
                content_type = response.headers.get("Content-Type", "").lower()
                if "html" in content_type or response.content.lstrip().lower().startswith(b"<!doctype html"):
                    continue
                raw = None
                parse_error = None
                for read_kwargs in ({}, {"header": 1}, {"header": 2}):
                    try:
                        candidate = pd.read_csv(BytesIO(response.content), **read_kwargs)
                        parse_participant_report(candidate, report_type=report_type)
                        raw = candidate
                        break
                    except Exception as exc:
                        parse_error = exc
                if raw is None:
                    errors.append(f"{filename}: {parse_error}")
                    continue
                found.append({
                    "report_date": report_day.isoformat(),
                    "filename": filename,
                    "report_type": report_type,
                    "raw": raw,
                    "url": url,
                })
            except requests.RequestException as exc:
                errors.append(f"{filename}: {exc}")
        # Only count days where both files were retrieved, if available.
        day_types = {r["report_type"] for r in found if r["report_date"] == report_day.isoformat()}
        if len(day_types) == 2 and len({r["report_date"] for r in found if r["report_type"] == "Open Interest"}) >= max(1, int(limit)):
            break

    if not found:
        detail = "; ".join(errors[-2:]) if errors else "No report file was found in the recent trading-day window."
        raise RuntimeError(
            "Could not download readable NSE participant reports. NSE may be blocking automated requests or the archive may not be published yet. "
            + detail
        )
    return found

# Backwards-compatible name used by earlier versions of the app.
def fetch_nse_participant_oi_reports(limit=30, lookback_days=75):
    return [r for r in fetch_nse_participant_reports(limit, lookback_days) if r["report_type"] == "Open Interest"]
