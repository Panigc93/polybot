"""Market discovery for Polymarket 5-minute (and 15-minute) BTC Up/Down markets.

The market slug is deterministic: btc-updown-{period}m-{window_ts}
where window_ts = now - (now % period_seconds).
"""

import time
import json
import urllib.request
from dataclasses import dataclass
from typing import Optional


GAMMA_API = "https://gamma-api.polymarket.com"
PERIOD_SECONDS = {5: 300, 15: 900}

# Cloudflare devuelve 403 a User-Agents no-navegador desde el bloqueo DGOJ.
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


@dataclass
class MarketWindow:
    slug: str
    condition_id: str
    token_id_up: str
    token_id_down: str
    window_start: int
    window_end: int
    opening_price: Optional[float] = None
    up_price: float = 0.50
    down_price: float = 0.50

    @property
    def seconds_remaining(self) -> float:
        return max(0, self.window_end - time.time())


def current_window_ts(period_minutes: int = 5) -> int:
    period = PERIOD_SECONDS[period_minutes]
    now = int(time.time())
    return now - (now % period)


def next_window_ts(period_minutes: int = 5) -> int:
    period = PERIOD_SECONDS[period_minutes]
    return current_window_ts(period_minutes) + period


def market_slug(period_minutes: int = 5, window_ts: int = None) -> str:
    ts = window_ts or current_window_ts(period_minutes)
    return f"btc-updown-{period_minutes}m-{ts}"


def fetch_market_by_slug(slug: str) -> Optional[dict]:
    try:
        url = f"{GAMMA_API}/events?slug={slug}"
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        resp = urllib.request.urlopen(req, timeout=10)
        data = json.loads(resp.read().decode())
        if data and len(data) > 0:
            return data[0]
        return None
    except Exception as e:
        print(f"[market] Failed to fetch {slug}: {e}")
        return None


def extract_token_ids(event_data: dict) -> tuple:
    """Extract UP and DOWN token IDs from event data."""
    markets = event_data.get("markets", [])
    if len(markets) < 1:
        raise ValueError("No markets found in event data")

    market = markets[0]
    clob_tokens = market.get("clobTokenIds", [])
    if isinstance(clob_tokens, str):
        clob_tokens = json.loads(clob_tokens)
    if len(clob_tokens) < 2:
        raise ValueError(f"Expected 2 token IDs, got {len(clob_tokens)}")

    outcomes = market.get("outcomes", "")
    if isinstance(outcomes, str):
        outcomes = json.loads(outcomes)

    token_up = None
    token_down = None
    for i, outcome in enumerate(outcomes):
        if outcome.lower() == "up":
            token_up = clob_tokens[i]
        elif outcome.lower() == "down":
            token_down = clob_tokens[i]

    if token_up is None:
        token_up = clob_tokens[0]
    if token_down is None:
        token_down = clob_tokens[1]

    return token_up, token_down


def get_current_market(period_minutes: int = 5) -> Optional[MarketWindow]:
    """Get the current active BTC market with token IDs and prices."""
    wts = current_window_ts(period_minutes)
    slug = market_slug(period_minutes, wts)
    period = PERIOD_SECONDS[period_minutes]

    event = fetch_market_by_slug(slug)
    if not event:
        return None

    try:
        token_up, token_down = extract_token_ids(event)
    except ValueError as e:
        print(f"[market] {e}")
        return None

    condition_id = event.get("markets", [{}])[0].get("conditionId", "")

    market_data = event.get("markets", [{}])[0]
    outcome_prices = market_data.get("outcomePrices", "")
    if isinstance(outcome_prices, str) and outcome_prices:
        outcome_prices = json.loads(outcome_prices)

    outcomes = market_data.get("outcomes", "")
    if isinstance(outcomes, str) and outcomes:
        outcomes = json.loads(outcomes)

    up_price = 0.50
    down_price = 0.50
    if isinstance(outcomes, list) and isinstance(outcome_prices, list):
        for i, outcome in enumerate(outcomes):
            if i < len(outcome_prices):
                if outcome.lower() == "up":
                    up_price = float(outcome_prices[i])
                elif outcome.lower() == "down":
                    down_price = float(outcome_prices[i])

    return MarketWindow(
        slug=slug,
        condition_id=condition_id,
        token_id_up=token_up,
        token_id_down=token_down,
        window_start=wts,
        window_end=wts + period,
        up_price=up_price,
        down_price=down_price,
    )


if __name__ == "__main__":
    print(f"Current window ts: {current_window_ts()}")
    print(f"Market slug: {market_slug()}")
    print(f"Next window in: {next_window_ts() - time.time():.0f}s")

    market = get_current_market()
    if market:
        print(f"\nActive market: {market.slug}")
        print(f"Token UP:   {market.token_id_up[:20]}...")
        print(f"Token DOWN: {market.token_id_down[:20]}...")
        print(f"Closes in:  {market.seconds_remaining:.0f}s")
        print(f"Prices:     UP={market.up_price:.3f} DOWN={market.down_price:.3f}")
    else:
        print("\nNo active market found (may be between windows)")
