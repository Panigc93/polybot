# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What is this

Dry-run trading bot for Polymarket BTC 5-minute Up/Down prediction markets.
Exploits ~55s lag between BTC moves on Binance and Polymarket market maker repricing.
Entry signal: `model_prob >= 80%` AND `edge >= 5%`. Quarter-Kelly sizing ($5-$25). Hold to resolution.

**No real money yet** — `DRY_RUN=true`.

## Commands

```bash
# Run the bot
python3 bot.py

# Service management (production)
systemctl --user status polybot
systemctl --user restart polybot
journalctl --user -u polybot -f

# Analysis
python3 analyze.py sim     # Monte Carlo simulation
python3 analyze.py logs    # Analyze logs/signals.csv

# Live dashboard
python3 dashboard.py        # HTTP stats + log viewer on port 3030

# Quick results
tail -20 logs/bot.log
```

## Architecture

The bot runs a synchronous tick loop (every 5s) with two WebSocket feeds running in background threads:

```
bot.py (main loop)
  ├── price_feed.py    BinancePriceFeed — WS btcusdt@trade, REST fallback
  ├── poly_feed.py     PolymarketFeed — WS CLOB prices, REST fallback via market.py
  ├── orderbook.py     Order book availability — public CLOB REST (works dry run + live)
  ├── strategy.py      evaluate() → TradeSignal or None
  ├── executor.py      Executor.buy() → OrderResult (dry run simulates, live uses py-clob-client)
  ├── state.py         JSON persistence (state.json) — survives crashes
  ├── tracker.py       CSV append to logs/{signals,trades,resolutions,sessions}.csv
  ├── telegram_notifier.py   fire-and-forget alerts via urllib
  └── dashboard.py     Live stats + log viewer HTTP server (port 3030)
```

**Tick flow:** New window detected → cache opening BTC price → settle previous position → evaluate signal → check order book availability → enter trade if conditions met.

**Key design decisions:**
- `opening_price` is cached in `PolyBot`, not in `MarketWindow` (which is recreated each tick)
- Position guard: `not position.settled` prevents double-trading same window
- Executor uses integer shares to avoid CLOB float precision rejection
- Fill verification via USDC balance delta (not order API) — catches ghost fills
- `UNVERIFIED_BUY` never cancelled — recovered at next window boundary
- Dry-run settlement queries Gamma API for real resolution outcome (calibration data)
- Order book availability check uses public CLOB REST API — works identically in dry run and live
- Batch buy uses `worst_fill_price` from order book (most expensive level actually needed) as limit price
- `calculate_order_size` bumps by 1 share if truncation drops below $5 Polymarket minimum (up to 20% over budget)

**Safety systems:** daily loss limit, circuit breaker (N consecutive losses → pause), stale price guard (>5s), 04h hour filter, price bucket 0.50-0.55 filter, Polymarket $5 minimum notional guard.

## Configuration (.env)

```
DRY_RUN=true
PERIOD_MINUTES=5
DAILY_LOSS_LIMIT=50.0
CIRCUIT_BREAKER_LOSSES=5
CIRCUIT_BREAKER_PAUSE=1800
TICK_INTERVAL=5.0
RESOLUTION_TIMEOUT=300
KELLY_FRACTION=0.125
MAX_BET=25.0
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
```

To go live: `DRY_RUN=false` + set `PRIVATE_KEY` (and optionally `SAFE_ADDRESS`).

## Status (updated 2026-04-09)

Logs reset. No trades recorded yet in current cycle.
All 5 go-live blockers resolved (C1, C2, H1, H5, M5).
All 5 should-fix issues resolved (H4, H6, M1, M6, M8).
7 remaining: M2, M3, M7 (medium, accepted/low-risk), L1-L4, L5 (low).
See [ISSUES.md](ISSUES.md) and [DRY_RUN_CONSTRAINTS.md](DRY_RUN_CONSTRAINTS.md).

## Known bugs (resolved)

- **Double-trade**: guard changed to `not position.settled`
- **opening_price None**: cached in `self.opening_price` on bot, not `MarketWindow`
- **executor dry_run price**: uses real market price passed as parameter
- **_settle dry_run**: queries Gamma API for real outcome (`outcomePrices=['1','0']` = resolved)

## Open issues

See [ISSUES.md](ISSUES.md) for all open bugs and improvements, prioritized for live deployment.
See [DRY_RUN_CONSTRAINTS.md](DRY_RUN_CONSTRAINTS.md) for dry-run vs live divergences.

## Telegram

- Trade alerts (WIN/LOSS/BUY) sent by `bot.py` via `telegram_notifier.py`
- Interactive bot (Claude bridge) is a separate project at `~/claude-telegram-gsd`
- Bot: `@ClaudioPani_bot`
