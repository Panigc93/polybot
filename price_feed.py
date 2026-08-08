"""Real-time BTC price feed from Binance WebSocket.

Subscribes to BTCUSDT trade stream for tick-by-tick price updates.
Falls back to REST API polling if WebSocket fails.
"""

import json
import math
import statistics
import time
import threading
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from typing import Optional, Callable


BINANCE_WS_URL = "wss://stream.binance.com:443/ws/btcusdt@trade"
BINANCE_REST_URL = "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"


@dataclass
class PriceState:
    price: float = 0.0
    timestamp: float = 0.0
    source: str = "none"
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def update(self, price: float, source: str = "ws"):
        with self._lock:
            self.price = price
            self.timestamp = time.time()
            self.source = source

    def get(self) -> tuple:
        with self._lock:
            return self.price, time.time() - self.timestamp

    @property
    def is_fresh(self) -> bool:
        _, age = self.get()
        return age < 5.0 and self.price > 0


class BinancePriceFeed:
    def __init__(self):
        self.state = PriceState()
        self._ws_thread: Optional[threading.Thread] = None
        self._running = False
        self._on_price: Optional[Callable] = None
        self.tick_buffer: deque = deque(maxlen=3600)

    def _seed_buffer(self):
        """Fetch recent 1-min klines from Binance REST to seed the tick buffer on startup."""
        try:
            url = "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m&limit=60"
            req = urllib.request.Request(url, headers={"User-Agent": "PolyBot/1.0"})
            resp = urllib.request.urlopen(req, timeout=10)
            klines = json.loads(resp.read())
            for k in klines:
                ts = int(k[6]) / 1000  # close time
                price = float(k[4])    # close price
                self.tick_buffer.append((ts, price))
            print(f"[price] Seeded buffer with {len(klines)} klines (1h history)")
        except Exception as e:
            print(f"[price] Failed to seed buffer: {e}")

    def start(self, on_price: Callable = None):
        self._on_price = on_price
        self._running = True
        self._seed_buffer()
        self._ws_thread = threading.Thread(target=self._ws_loop, daemon=True)
        self._ws_thread.start()
        threading.Thread(target=self._rest_poll_loop, daemon=True).start()
        print("[price] BTC price feed starting...")

    def stop(self):
        self._running = False

    def _ws_loop(self):
        try:
            import websockets
            import asyncio

            async def connect():
                while self._running:
                    try:
                        async with websockets.connect(BINANCE_WS_URL) as ws:
                            print("[price] WebSocket connected to Binance")
                            while self._running:
                                msg = await asyncio.wait_for(ws.recv(), timeout=30)
                                data = json.loads(msg)
                                price = float(data.get("p", 0))
                                if price > 0:
                                    self.state.update(price, source="ws")
                                    self.tick_buffer.append((time.time(), price))
                                    if self._on_price:
                                        self._on_price(price)
                    except Exception as e:
                        if self._running:
                            print(f"[price] WebSocket error: {e}, reconnecting in 3s...")
                            await asyncio.sleep(3)

            asyncio.run(connect())
        except ImportError:
            print("[price] websockets not installed — using REST polling only")

    def _rest_poll_loop(self):
        time.sleep(3)
        while self._running:
            try:
                if not self.state.is_fresh:
                    req = urllib.request.Request(
                        BINANCE_REST_URL,
                        headers={"User-Agent": "PolyBot/1.0"},
                    )
                    resp = urllib.request.urlopen(req, timeout=5)
                    data = json.loads(resp.read().decode())
                    price = float(data.get("price", 0))
                    if price > 0:
                        self.state.update(price, source="rest")
                        self.tick_buffer.append((time.time(), price))
                        if self._on_price:
                            self._on_price(price)
            except Exception:
                pass
            time.sleep(2)

    def get_price(self) -> tuple:
        """Returns (price, is_fresh)."""
        price, age = self.state.get()
        return price, self.state.is_fresh

    def get_efficiency_ratio(self, since_ts: float) -> float:
        """Efficiency ratio of price path since since_ts. 1.0=directional, 0.0=choppy."""
        ticks = [(ts, p) for ts, p in list(self.tick_buffer) if ts >= since_ts]
        if len(ticks) < 2:
            return 1.0
        net = abs(ticks[-1][1] - ticks[0][1])
        path = sum(abs(ticks[i][1] - ticks[i - 1][1]) for i in range(1, len(ticks)))
        return net / path if path > 0 else 1.0

    def get_realized_vol(self, lookback_seconds: float = 3600) -> float:
        """Annualized vol from recent ticks. Falls back to REST klines if buffer insufficient."""
        cutoff = time.time() - lookback_seconds
        ticks = [(ts, p) for ts, p in list(self.tick_buffer) if ts >= cutoff]
        if len(ticks) >= 20:
            BUCKET = 5.0
            bucketed = []
            bucket_start = ticks[0][0]
            for ts, p in ticks:
                if ts - bucket_start >= BUCKET:
                    bucketed.append(p)
                    bucket_start = ts
            if len(bucketed) >= 10:
                log_rets = [math.log(bucketed[i] / bucketed[i - 1]) for i in range(1, len(bucketed))]
                std = statistics.stdev(log_rets)
                periods_per_year = 365.25 * 24 * 3600 / BUCKET
                return std * math.sqrt(periods_per_year)
        # Buffer insufficient — fetch from Binance REST
        return self._fetch_vol_from_klines()

    def _fetch_vol_from_klines(self) -> float:
        """Fetch 1-min klines from Binance and calculate annualized vol."""
        try:
            url = "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m&limit=60"
            req = urllib.request.Request(url, headers={"User-Agent": "PolyBot/1.0"})
            resp = urllib.request.urlopen(req, timeout=5)
            klines = json.loads(resp.read())
            closes = [float(k[4]) for k in klines]
            if len(closes) < 10:
                return 0.12
            log_rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
            std = statistics.stdev(log_rets)
            periods_per_year = 365.25 * 24 * 60
            return std * math.sqrt(periods_per_year)
        except Exception:
            return 0.12

    def wait_for_price(self, timeout: float = 30) -> float:
        """Block until we have a valid price. Returns price or 0 on timeout."""
        start = time.time()
        while time.time() - start < timeout:
            if self.state.is_fresh:
                return self.state.price
            time.sleep(0.1)
        return 0.0


if __name__ == "__main__":
    feed = BinancePriceFeed()
    feed.start()
    print("Waiting for first price...")
    price = feed.wait_for_price(timeout=15)
    if price:
        print(f"BTC price: ${price:,.2f} (source: {feed.state.source})")
    else:
        print("Timeout waiting for price")
    for i in range(10):
        time.sleep(1)
        p, fresh = feed.get_price()
        print(f"  [{i+1}s] ${p:,.2f} {'OK' if fresh else 'STALE'}")
    feed.stop()
