import requests
from urllib.parse import quote

BASE = "https://api.upstox.com"

class UpstoxClient:
    def __init__(self, access_token: str):
        if not access_token: raise ValueError("Missing Upstox access token")
        self.session = requests.Session()
        self.session.headers.update({"Authorization":f"Bearer {access_token}","Accept":"application/json","Content-Type":"application/json"})
    def _get(self, path, params=None):
        response = self.session.get(BASE + path, params=params, timeout=25)
        if response.status_code >= 400:
            try: detail = response.json()
            except Exception: detail = response.text[:500]
            raise RuntimeError(f"Upstox HTTP {response.status_code}: {detail}")
        data = response.json()
        if data.get("status") == "error": raise RuntimeError(str(data))
        return data
    def full_quote(self, instrument_key):
        return self._get("/v3/market-quote/quotes", {"instrument_key":instrument_key})
    def historical_candles(self, instrument_key, unit, interval, start_date, end_date):
        key = quote(instrument_key, safe="")
        path = f"/v3/historical-candle/{key}/{unit}/{interval}/{end_date}/{start_date}"
        return self._get(path).get("data", {}).get("candles", [])
