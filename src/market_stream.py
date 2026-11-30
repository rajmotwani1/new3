"""Thread-safe Upstox V3 market WebSocket manager for Streamlit."""
from __future__ import annotations
import threading
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone

class MarketStreamManager:
    def __init__(self, access_token: str):
        self.token = access_token
        self.lock = threading.RLock()
        self.streamer = None
        self.thread = None
        self.keys = ()
        self.feeds = {}
        self.events = deque(maxlen=100)
        self.status = "Disconnected"
        self.error = ""
        self.mode = "full_d30"
        self.fallback_attempted = False
        self.last_message_at = None

    def start(self, keys, prefer_30_levels=True):
        keys = tuple(dict.fromkeys(k for k in keys if k))
        if not keys:
            raise ValueError("No valid Upstox instrument keys selected")
        with self.lock:
            if self.keys == keys and self.thread and self.thread.is_alive():
                return
            self._stop_locked()
            self.keys, self.mode = keys, ("full_d30" if prefer_30_levels else "full")
            self.fallback_attempted, self.error, self.feeds = False, "", {}
            self.status = "Connecting"
            self._launch_locked()

    def _launch_locked(self):
        try:
            import upstox_client
            cfg = upstox_client.Configuration()
            cfg.access_token = self.token
            api = upstox_client.ApiClient(cfg)
            streamer = upstox_client.MarketDataStreamerV3(api)
            streamer.auto_reconnect(True, 5, 20)

            def on_open():
                with self.lock:
                    self.status = f"Connected · {self.mode}"
                    self.events.appendleft({"time": datetime.now(timezone.utc).isoformat(), "event": "connected"})
                streamer.subscribe(list(self.keys), self.mode)

            def on_message(message):
                if not isinstance(message, dict):
                    return
                feeds = message.get("feeds", {})
                if not isinstance(feeds, dict):
                    return
                with self.lock:
                    for key, value in feeds.items():
                        if isinstance(value, dict):
                            self.feeds[key] = value
                    self.last_message_at = datetime.now(timezone.utc).isoformat()
                    self.status = f"Live · {self.mode}"

            def on_error(error):
                msg = str(error)
                with self.lock:
                    self.error = msg[:600]
                    self.events.appendleft({"time": datetime.now(timezone.utc).isoformat(), "event": "error", "detail": msg[:250]})
                    low = msg.lower()
                    d30_reject = any(x in low for x in ("full_d30", "d30", "subscription mode", "not permitted", "not allowed", "entitlement", "market depth"))
                    if self.mode == "full_d30" and not self.fallback_attempted and d30_reject:
                        self.fallback_attempted = True
                        old = self.streamer
                        self.mode = "full"
                        self.status = "D30 unavailable · switching to 5-level feed"
                        try:
                            if old:
                                old.disconnect()
                        except Exception:
                            pass
                        self._launch_locked()

            def on_close():
                with self.lock:
                    if self.status.startswith(("Live", "Connected")):
                        self.status = "Connection closed"

            streamer.on("open", on_open)
            streamer.on("message", on_message)
            streamer.on("error", on_error)
            streamer.on("close", on_close)
            self.streamer = streamer
            self.thread = threading.Thread(target=streamer.connect, name="upstox-market-stream", daemon=True)
            self.thread.start()
        except Exception as exc:
            self.status, self.error = "Setup failed", str(exc)[:600]

    def _stop_locked(self):
        old = self.streamer
        self.streamer = self.thread = None
        if old:
            try: old.disconnect()
            except Exception: pass
        self.status = "Disconnected"

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "mode": self.mode, "error": self.error,
                    "feeds": deepcopy(self.feeds), "events": list(self.events),
                    "last_message_at": self.last_message_at, "instrument_keys": list(self.keys)}


def extract_market_fields(feed):
    full = feed.get("fullFeed", {}) if isinstance(feed, dict) else {}
    market = full.get("marketFF", {}) if isinstance(full, dict) else {}
    if not market and isinstance(full, dict):
        market = full.get("indexFF", {})
    ltpc = market.get("ltpc", {}) if isinstance(market, dict) else {}
    details = market.get("eFeedDetails", {}) if isinstance(market, dict) else {}
    depth = market.get("marketLevel", {}).get("bidAskQuote", []) if isinstance(market, dict) else []
    return {"ltp": ltpc.get("ltp"), "close": ltpc.get("cp"), "last_trade_qty": ltpc.get("ltq"),
            "volume": details.get("vtt", details.get("volume")), "oi": details.get("oi"),
            "average_price": details.get("atp"), "total_buy_qty": details.get("tbq"),
            "total_sell_qty": details.get("tsq"), "depth": depth if isinstance(depth, list) else []}
