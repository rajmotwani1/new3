#!/usr/bin/env python3
"""Daily NSE FII/FPI and DII cash-market flow collector.

NSE's public endpoint exposes the latest session, not a full historical range.
This scheduled job appends each day's snapshot to a versioned CSV in the repo.
"""
from __future__ import annotations

import csv
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "fii_dii_history.csv"
API = "https://www.nseindia.com/api/fiidiiTradeReact"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/reports/fii-dii",
}

FIELDS = ["date", "category", "buy_value_cr", "sell_value_cr", "net_value_cr", "fetched_at_utc", "source"]


def fetch_rows():
    session = requests.Session()
    session.headers.update(HEADERS)
    session.get("https://www.nseindia.com/", timeout=20)
    time.sleep(1)
    session.get("https://www.nseindia.com/reports/fii-dii", timeout=20)
    time.sleep(1)
    response = session.get(API, timeout=25)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise RuntimeError(f"Unexpected NSE response: {type(payload).__name__}")
    result = []
    fetched = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for item in payload:
        category = str(item.get("category", "")).strip()
        if not category:
            continue
        date_raw = str(item.get("date", "")).strip()
        try:
            report_date = datetime.strptime(date_raw, "%d-%b-%Y").date().isoformat()
        except ValueError:
            report_date = date_raw
        def number(key):
            value = item.get(key, 0)
            try:
                return float(str(value).replace(",", "").strip() or 0)
            except (TypeError, ValueError):
                return 0.0
        result.append({
            "date": report_date,
            "category": category,
            "buy_value_cr": number("buyValue"),
            "sell_value_cr": number("sellValue"),
            "net_value_cr": number("netValue"),
            "fetched_at_utc": fetched,
            "source": "NSE api/fiidiiTradeReact",
        })
    if not result:
        raise RuntimeError("No FII/DII categories found in NSE response.")
    return result


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    last_error = None
    rows = None
    for attempt in range(5):
        try:
            rows = fetch_rows()
            break
        except Exception as exc:
            last_error = exc
            print(f"NSE fetch attempt {attempt + 1}/5 failed: {exc}", file=sys.stderr)
            if attempt < 4:
                time.sleep(60)
    if rows is None:
        raise RuntimeError(f"NSE fetch failed after retries: {last_error}")

    existing = {}
    if OUT.exists():
        with OUT.open("r", newline="", encoding="utf-8-sig") as file:
            for row in csv.DictReader(file):
                existing[(row.get("date", ""), row.get("category", ""))] = row

    for row in rows:
        existing[(row["date"], row["category"])] = row

    ordered = sorted(existing.values(), key=lambda r: (r.get("date", ""), r.get("category", "")))
    with OUT.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(ordered)

    latest = max(row["date"] for row in rows)
    print(f"Saved {len(rows)} NSE rows for {latest}; archive now has {len(ordered)} rows.")


if __name__ == "__main__":
    main()
