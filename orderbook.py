"""Order book availability for Polymarket CLOB.

Queries the public CLOB REST API to calculate available liquidity
at different price levels. Works identically in dry run and live modes
since the order book endpoint requires no authentication.

Usage:
    avail = get_order_availability(token_id, side="BUY", max_usd=25.0)
    if avail:
        print(f"Can fill {avail.fillable_shares} shares @ avg ${avail.avg_price:.3f}")
        print(f"Available liquidity: ${avail.total_liquidity_usd:.2f}")
"""

import json
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

CLOB_API = "https://clob.polymarket.com"


@dataclass
class OrderLevel:
    """Single price level in the order book."""
    price: float
    size: float  # shares available at this level

    @property
    def notional(self) -> float:
        return self.price * self.size


@dataclass
class OrderAvailability:
    """Result of an order availability calculation."""
    token_id: str
    side: str
    levels: list = field(default_factory=list)  # list[OrderLevel]
    # Calculated for a specific USD amount:
    fillable_shares: float = 0.0
    avg_price: float = 0.0
    total_cost_usd: float = 0.0
    unfilled_usd: float = 0.0  # amount that can't be filled (insufficient liquidity)
    worst_fill_price: float = 0.0  # most expensive level actually touched by fill

    @property
    def total_liquidity_usd(self) -> float:
        """Total USD liquidity available across all levels."""
        return sum(l.notional for l in self.levels)

    @property
    def total_shares(self) -> float:
        """Total shares available across all levels."""
        return sum(l.size for l in self.levels)

    @property
    def best_price(self) -> float:
        """Best available price (lowest ask for BUY, highest bid for SELL)."""
        if not self.levels:
            return 0.0
        return self.levels[0].price

    @property
    def worst_price(self) -> float:
        """Worst price in the book."""
        if not self.levels:
            return 0.0
        return self.levels[-1].price

    @property
    def spread(self) -> float:
        """Spread between best and worst fill price."""
        if not self.levels or len(self.levels) < 2:
            return 0.0
        return abs(self.levels[-1].price - self.levels[0].price)

    @property
    def has_liquidity(self) -> bool:
        return self.fillable_shares > 0 and self.total_cost_usd > 0

    @property
    def slippage(self) -> float:
        """Price slippage from best level to average fill price."""
        if not self.levels or self.avg_price <= 0:
            return 0.0
        return abs(self.avg_price - self.best_price)


def fetch_order_book(token_id: str) -> Optional[dict]:
    """Fetch raw order book from CLOB REST API (no auth required)."""
    try:
        url = f"{CLOB_API}/book?token_id={token_id}"
        req = urllib.request.Request(url, headers={"User-Agent": "PolyBot/1.0"})
        resp = urllib.request.urlopen(req, timeout=10)
        return json.loads(resp.read().decode())
    except Exception as e:
        print(f"[orderbook] Failed to fetch book for {token_id[:16]}...: {e}")
        return None


def parse_levels(raw_levels: list, ascending: bool = True) -> list:
    """Parse raw order book levels into OrderLevel objects.

    ascending=True for asks (cheapest first), False for bids (highest first).
    """
    levels = []
    for entry in raw_levels:
        price = float(entry.get("price", 0))
        size = float(entry.get("size", 0))
        if price > 0 and size > 0:
            levels.append(OrderLevel(price=price, size=size))
    levels.sort(key=lambda l: l.price, reverse=not ascending)
    return levels


def calculate_fill(levels: list, max_usd: float) -> tuple:
    """Walk the book to calculate how an order of max_usd would fill.

    Returns (fillable_shares, avg_price, total_cost, unfilled_usd, worst_fill_price).
    worst_fill_price = the most expensive level actually touched by this fill.
    """
    if not levels or max_usd <= 0:
        return 0.0, 0.0, 0.0, max_usd, 0.0

    remaining_usd = max_usd
    total_shares = 0.0
    total_cost = 0.0
    worst_fill_price = 0.0

    for level in levels:
        if remaining_usd <= 0:
            break
        # How many shares can we buy/sell at this level?
        affordable_shares = remaining_usd / level.price
        fill_shares = min(affordable_shares, level.size)
        cost = fill_shares * level.price

        total_shares += fill_shares
        total_cost += cost
        remaining_usd -= cost
        worst_fill_price = level.price

    avg_price = total_cost / total_shares if total_shares > 0 else 0.0
    return total_shares, avg_price, total_cost, max(0, remaining_usd), worst_fill_price


def get_order_availability(
    token_id: str,
    side: str = "BUY",
    max_usd: float = 25.0,
) -> Optional[OrderAvailability]:
    """Calculate order availability from the live order book.

    Works in both dry run and live mode (public endpoint, no auth).

    Args:
        token_id: CLOB token ID for the outcome (UP or DOWN).
        side: "BUY" or "SELL".
        max_usd: Maximum USD to spend (BUY) or notional to sell (SELL).

    Returns:
        OrderAvailability with fill simulation, or None if book unavailable.
    """
    book = fetch_order_book(token_id)
    if not book:
        return None

    if side.upper() == "BUY":
        # To buy, we consume asks (ascending — cheapest first)
        raw = book.get("asks", [])
        levels = parse_levels(raw, ascending=True)
    else:
        # To sell, we consume bids (descending — highest first)
        raw = book.get("bids", [])
        levels = parse_levels(raw, ascending=False)

    if not levels:
        return OrderAvailability(token_id=token_id, side=side.upper(), unfilled_usd=max_usd)

    fillable_shares, avg_price, total_cost, unfilled, worst_fill = calculate_fill(levels, max_usd)

    return OrderAvailability(
        token_id=token_id,
        side=side.upper(),
        levels=levels,
        fillable_shares=fillable_shares,
        avg_price=avg_price,
        total_cost_usd=total_cost,
        unfilled_usd=unfilled,
        worst_fill_price=worst_fill,
    )


def log_availability(avail: OrderAvailability, label: str = "") -> str:
    """Format availability as a one-line log string."""
    prefix = f"[{label}] " if label else ""
    if not avail.has_liquidity:
        return f"{prefix}No liquidity for {avail.side} {avail.token_id[:16]}..."

    return (
        f"{prefix}{avail.side} avail: "
        f"{avail.fillable_shares:.0f} shares @ avg ${avail.avg_price:.3f} "
        f"(${avail.total_cost_usd:.2f}) | "
        f"best=${avail.best_price:.3f} "
        f"slippage=${avail.slippage:.4f} | "
        f"book depth: {avail.total_shares:.0f} shares ${avail.total_liquidity_usd:.2f}"
    )


if __name__ == "__main__":
    from market import get_current_market

    market = get_current_market()
    if not market:
        print("No active market found")
        exit(1)

    print(f"Market: {market.slug}")
    print(f"UP token:   {market.token_id_up[:20]}...")
    print(f"DOWN token: {market.token_id_down[:20]}...")
    print()

    for side_label, token in [("UP", market.token_id_up), ("DOWN", market.token_id_down)]:
        for amount in [5, 10, 25]:
            avail = get_order_availability(token, "BUY", max_usd=amount)
            if avail:
                print(f"  BUY {side_label} ${amount}: {log_availability(avail)}")
            else:
                print(f"  BUY {side_label} ${amount}: book unavailable")
        print()
