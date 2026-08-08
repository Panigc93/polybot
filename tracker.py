"""CSV logging for PolyBot: signals, trades, resolutions, sessions.

Files written to LOG_DIR (default: ./logs/):
  signals.csv     — every evaluated signal (traded or not)
  trades.csv      — executed buys
  resolutions.csv — settled positions (win/loss)
  sessions.csv    — per-session summary on shutdown
"""

import csv
import os
import time


LOG_DIR = os.getenv("LOG_DIR", "logs")


def _path(filename: str) -> str:
    os.makedirs(LOG_DIR, exist_ok=True)
    return os.path.join(LOG_DIR, filename)


def _append(filename: str, headers: list, row: dict):
    path = _path(filename)
    write_header = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        if write_header:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in headers})


SIGNAL_HEADERS = [
    "ts", "slug", "side", "btc_price", "opening_price", "btc_delta_pct",
    "true_prob", "market_price", "edge", "kelly_size", "seconds_remaining",
    "traded", "skip_reason", "eff_ratio", "realized_vol",
]

TRADE_HEADERS = [
    "ts", "slug", "side", "token_id", "price", "amount_usd", "shares",
    "order_id", "status", "dry_run",
]

RESOLUTION_HEADERS = [
    "ts", "slug", "side", "token_id", "buy_price", "shares", "amount_spent",
    "received", "profit_usd", "won",
]

SESSION_HEADERS = [
    "ts", "total_trades", "wins", "losses", "win_rate", "total_pnl", "bankroll",
]


def log_signal(slug: str, side: str, btc_price: float, opening_price: float,
               btc_delta_pct: float, true_prob: float, market_price: float,
               edge: float, kelly_size: float, seconds_remaining: float,
               traded: bool, skip_reason: str = "",
               eff_ratio: float = None, realized_vol: float = None):
    _append("signals.csv", SIGNAL_HEADERS, {
        "ts": round(time.time(), 2),
        "slug": slug,
        "side": side,
        "btc_price": round(btc_price, 2),
        "opening_price": round(opening_price, 2),
        "btc_delta_pct": round(btc_delta_pct, 4),
        "true_prob": round(true_prob, 4),
        "market_price": round(market_price, 4),
        "edge": round(edge, 4),
        "kelly_size": round(kelly_size, 2),
        "seconds_remaining": round(seconds_remaining, 1),
        "traded": int(traded),
        "skip_reason": skip_reason,
        "eff_ratio": round(eff_ratio, 4) if eff_ratio is not None else "",
        "realized_vol": round(realized_vol, 4) if realized_vol is not None else "",
    })


def log_trade(slug: str, side: str, token_id: str, price: float,
              amount_usd: float, shares: float, order_id: str,
              status: str, dry_run: bool):
    _append("trades.csv", TRADE_HEADERS, {
        "ts": round(time.time(), 2),
        "slug": slug,
        "side": side,
        "token_id": token_id[:24],
        "price": round(price, 4),
        "amount_usd": round(amount_usd, 2),
        "shares": round(shares, 2),
        "order_id": order_id,
        "status": status,
        "dry_run": int(dry_run),
    })


def log_resolution(slug: str, side: str, token_id: str, buy_price: float,
                   shares: float, amount_spent: float, received: float,
                   profit_usd: float, won: bool):
    _append("resolutions.csv", RESOLUTION_HEADERS, {
        "ts": round(time.time(), 2),
        "slug": slug,
        "side": side,
        "token_id": token_id[:24],
        "buy_price": round(buy_price, 4),
        "shares": round(shares, 2),
        "amount_spent": round(amount_spent, 2),
        "received": round(received, 2),
        "profit_usd": round(profit_usd, 2),
        "won": int(won),
    })


def log_session(stats: dict):
    _append("sessions.csv", SESSION_HEADERS, {
        "ts": round(time.time(), 2),
        "total_trades": stats.get("total_trades", 0),
        "wins": stats.get("wins", 0),
        "losses": stats.get("losses", 0),
        "win_rate": round(stats.get("win_rate", 0), 1),
        "total_pnl": round(stats.get("pnl", 0), 2),
        "bankroll": round(stats.get("bankroll", 0), 2),
    })
