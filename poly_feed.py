"""Real-time Polymarket price feed via CLOB WebSocket.

Subscribes to the active BTC Up/Down market and provides live UP/DOWN prices.
Falls back to Gamma API REST polling (existing market.py) if WebSocket fails.
"""

import json
import time
import threading
import asyncio
from dataclasses import dataclass, field
from typing import Optional

from market import get_current_market, MarketWindow, current_window_ts

POLY_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"


@dataclass
class PolyPriceState:
    up_price: float = 0.50
    down_price: float = 0.50
    timestamp: float = 0.0
    source: str = "none"
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def update(self, up: float, down: float, source: str = "ws"):
        with self._lock:
            self.up_price = up
            self.down_price = down
            self.timestamp = time.time()
            self.source = source

    def get(self):
        with self._lock:
            return self.up_price, self.down_price, time.time() - self.timestamp

    @property
    def is_fresh(self) -> bool:
        _, _, age = self.get()
        return age < 15.0 and self.timestamp > 0


class PolymarketFeed:
    """Real-time Polymarket price feed.

    Maintains a WebSocket connection to the CLOB and updates prices for the
    active market window. Resubscribes automatically when the window changes.
    Falls back to REST if WebSocket is unavailable.
    """

    def __init__(self, period_minutes: int = 5):
        self.period_minutes = period_minutes
        self.state = PolyPriceState()
        self._market: Optional[MarketWindow] = None
        self._subscribed_window_ts: Optional[int] = None
        self._running = False
        self._ws_thread: Optional[threading.Thread] = None
        self._rest_thread: Optional[threading.Thread] = None
        self._ws_resubscribe = threading.Event()

    def start(self):
        self._running = True
        self._ws_thread = threading.Thread(target=self._ws_loop, daemon=True)
        self._ws_thread.start()
        self._rest_thread = threading.Thread(target=self._rest_poll_loop, daemon=True)
        self._rest_thread.start()
        print("[poly] Polymarket feed starting...")

    def stop(self):
        self._running = False

    def get_market(self) -> Optional[MarketWindow]:
        """Return the current market with live prices injected."""
        with self.state._lock:
            if self._market is None:
                return None
            # Inject live prices into a copy-like structure
            self._market.up_price = self.state.up_price
            self._market.down_price = self.state.down_price
            return self._market

    def refresh_market(self) -> Optional[MarketWindow]:
        """Fetch the current market via REST and trigger WS resubscription."""
        market = get_current_market(self.period_minutes)
        if market:
            wts = current_window_ts(self.period_minutes)
            if wts != self._subscribed_window_ts:
                self._market = market
                self._subscribed_window_ts = wts
                self._ws_resubscribe.set()
                # Seed prices from REST until WS takes over
                self.state.update(market.up_price, market.down_price, source="rest")
        return self._market

    def _ws_loop(self):
        try:
            import websockets

            async def connect():
                current_token_up = None
                current_token_down = None

                while self._running:
                    # Wait until we have a market to subscribe to
                    if self._market is None:
                        await asyncio.sleep(1)
                        continue

                    try:
                        async with websockets.connect(POLY_WS_URL, open_timeout=10) as ws:
                            print(f"[poly] WebSocket connected to Polymarket CLOB")

                            # Subscribe to both UP and DOWN tokens
                            current_token_up = self._market.token_id_up
                            current_token_down = self._market.token_id_down
                            sub = {"type": "subscribe", "assets_ids": [current_token_up, current_token_down]}
                            await ws.send(json.dumps(sub))
                            self._ws_resubscribe.clear()

                            while self._running:
                                # Check if window changed → need to resubscribe
                                if self._ws_resubscribe.is_set():
                                    print(f"[poly] New window detected, resubscribing...")
                                    break

                                try:
                                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                                except asyncio.TimeoutError:
                                    continue

                                self._handle_message(raw, current_token_up, current_token_down)

                    except Exception as e:
                        if self._running:
                            print(f"[poly] WebSocket error: {e}, reconnecting in 3s...")
                            await asyncio.sleep(3)

            asyncio.run(connect())
        except ImportError:
            print("[poly] websockets not installed — using REST only")

    def _handle_message(self, raw: str, token_up: str, token_down: str):
        try:
            data = json.loads(raw)
        except Exception:
            return

        # Handle list (initial book snapshot)
        if isinstance(data, list):
            for book in data:
                self._apply_book(book, token_up, token_down)
            return

        # Handle price_changes event
        if "price_changes" in data:
            for change in data["price_changes"]:
                asset_id = change.get("asset_id", "")
                best_bid = change.get("best_bid")
                if best_bid is None:
                    continue
                price = float(best_bid)
                up, down, _ = self.state.get()
                if asset_id == token_up:
                    self.state.update(price, 1.0 - price, source="ws")
                elif asset_id == token_down:
                    self.state.update(1.0 - price, price, source="ws")

        # Handle last_trade_price event
        elif data.get("event_type") == "last_trade_price":
            asset_id = data.get("asset_id", "")
            price = float(data.get("price", 0))
            if price > 0:
                if asset_id == token_up:
                    self.state.update(price, 1.0 - price, source="ws")
                elif asset_id == token_down:
                    self.state.update(1.0 - price, price, source="ws")

    def _apply_book(self, book: dict, token_up: str, token_down: str):
        asset_id = book.get("asset_id", "")
        bids = book.get("bids", [])
        if not bids:
            return
        # Best bid = highest bid price
        best_bid = max(float(b["price"]) for b in bids)
        if asset_id == token_up:
            self.state.update(best_bid, 1.0 - best_bid, source="ws")
        elif asset_id == token_down:
            self.state.update(1.0 - best_bid, best_bid, source="ws")

    def _rest_poll_loop(self):
        """Fallback: refresh market every 5s via REST if WS prices are stale."""
        time.sleep(2)
        while self._running:
            try:
                # Always refresh market to detect window changes
                self.refresh_market()
                # Only log REST price if WS is stale
                if not self.state.is_fresh:
                    print(f"[poly] REST fallback — WS prices stale")
            except Exception:
                pass
            time.sleep(5)


if __name__ == "__main__":
    feed = PolymarketFeed()
    # Seed initial market
    feed.refresh_market()
    feed.start()
    print("Watching prices for 30s...")
    for i in range(30):
        time.sleep(1)
        up, down, age = feed.state.get()
        src = feed.state.source
        m = feed.get_market()
        slug = m.slug if m else "none"
        print(f"  [{i+1}s] UP={up:.3f} DOWN={down:.3f} age={age:.1f}s src={src} | {slug}")
    feed.stop()
