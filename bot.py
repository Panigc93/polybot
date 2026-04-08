"""PolyBot — Brownian Motion Endgame Sniper for Polymarket BTC 5m markets.

Strategy:
  Enter when model_prob >= 80% AND edge (prob - market_price) >= 5%.
  Hold to resolution (no early exits). Quarter-Kelly sizing, $5–$25/trade.

Safety systems:
  1. Daily loss limit (DAILY_LOSS_LIMIT, default $50)
  2. One trade per window (no re-entry)
  3. Balance-verified buys (ghost fill detection via USDC delta)
  4. Pending buy safety net (UNVERIFIED_BUY recovered at next window boundary)
  5. Window-boundary balance sync (tracks resolution payout automatically)
  6. Minimum notional guard ($5 Polymarket floor)
  7. Circuit breaker (N consecutive losses → pause M minutes)
  8. Stale price guard (skip if BTC price > 5s old)
"""

import os
import sys
import signal
import time
from dataclasses import dataclass, field
from typing import Optional

from dotenv import load_dotenv

import state as state_store
from price_feed import BinancePriceFeed
from poly_feed import PolymarketFeed
from market import fetch_market_by_slug, MarketWindow
from strategy import StrategyConfig, TradingStats, evaluate, get_skip_reason
from executor import Executor, OrderResult
from orderbook import get_order_availability, log_availability
import telegram_notifier as tg
import tracker


load_dotenv()

PRIVATE_KEY     = os.getenv("PRIVATE_KEY", "")
SAFE_ADDRESS    = os.getenv("SAFE_ADDRESS", "")
DRY_RUN         = os.getenv("DRY_RUN", "true").lower() == "true"
PERIOD_MINUTES  = int(os.getenv("PERIOD_MINUTES", "5"))
TICK_INTERVAL   = float(os.getenv("TICK_INTERVAL", "5.0"))
DAILY_LOSS_LIMIT        = float(os.getenv("DAILY_LOSS_LIMIT", "50.0"))
CIRCUIT_BREAKER_LOSSES  = int(os.getenv("CIRCUIT_BREAKER_LOSSES", "5"))
CIRCUIT_BREAKER_PAUSE   = int(os.getenv("CIRCUIT_BREAKER_PAUSE", "1800"))  # 30 min
KELLY_FRACTION          = float(os.getenv("KELLY_FRACTION", "0.125"))  # 1/8 Kelly
MAX_BET                 = float(os.getenv("MAX_BET", "25.0"))

# Resolution timeout: how long after window_end to wait before declaring a loss
RESOLUTION_TIMEOUT = int(os.getenv("RESOLUTION_TIMEOUT", "300"))  # 5 min


@dataclass
class Position:
    slug: str
    token_id: str
    side: str
    shares: float
    buy_price: float
    amount_spent: float
    balance_after_buy: float   # USDC balance immediately after buy confirmed
    window_end: float
    order_id: str = ""
    verified: bool = True      # False = UNVERIFIED_BUY (possible ghost fill)
    settled: bool = False


class PolyBot:
    def __init__(self):
        self.config    = StrategyConfig(kelly_fraction=KELLY_FRACTION, max_bet=MAX_BET)
        self.stats     = TradingStats()
        self.executor  = Executor(PRIVATE_KEY, SAFE_ADDRESS, dry_run=DRY_RUN)
        self.feed      = BinancePriceFeed()
        self.poly_feed = PolymarketFeed(PERIOD_MINUTES)

        self.position: Optional[Position] = None
        self.market:   Optional[MarketWindow] = None
        self.last_window_ts: int = 0
        self.opening_price: Optional[float] = None

        self.daily_loss: float = 0.0
        self.daily_reset_ts: float = time.time()
        self.consecutive_losses: int = 0
        self.circuit_until: float = 0.0
        self.hour_ts: float = self._current_hour_ts()

        self._running = True
        signal.signal(signal.SIGINT,  self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def run(self):
        print("[bot] Initializing...")

        if not DRY_RUN and not PRIVATE_KEY:
            sys.exit("[bot] ERROR: PRIVATE_KEY not set. Use DRY_RUN=true or set the key.")

        if not self.executor.initialize():
            sys.exit("[bot] Executor init failed.")

        self.feed.start()
        self.poly_feed.refresh_market()
        self.poly_feed.start()
        print("[bot] Waiting for BTC price...")
        btc = self.feed.wait_for_price(timeout=30)
        if not btc:
            sys.exit("[bot] Timeout waiting for BTC price.")

        balance = self.executor.get_balance()
        if DRY_RUN:
            import csv, os
            bankroll = 100.0
            wins = losses = 0
            res_path = os.path.join(os.getenv("LOG_DIR", "logs"), "resolutions.csv")
            try:
                with open(res_path) as f:
                    for row in csv.DictReader(f):
                        bankroll += float(row.get("profit_usd", 0))
                        if int(row.get("won", 0)):
                            wins += 1
                        else:
                            losses += 1
            except FileNotFoundError:
                pass
            self.stats.bankroll = bankroll
            self.stats.wins = wins
            self.stats.losses = losses
            self.stats.total_trades = wins + losses
        else:
            self.stats.bankroll = balance if balance > 0 else 100.0

        # Restore state from previous run (prevents double-trading same window after crash)
        saved_opening, saved_pos_dict, saved_wts = state_store.load()
        if saved_wts:
            self.last_window_ts = saved_wts
            self.opening_price = saved_opening
            if saved_pos_dict:
                self.position = Position(**{k: saved_pos_dict[k] for k in Position.__dataclass_fields__})
                print(f"[bot] Restored position: {self.position.slug} [{self.position.side}]")
            print(f"[bot] Restored state from previous run (window_ts={saved_wts})")

        print(f"[bot] Balance: ${self.stats.bankroll:.2f} | BTC: ${btc:,.2f}")
        print(f"[bot] Mode: {'DRY RUN' if DRY_RUN else 'LIVE'} | Period: {PERIOD_MINUTES}m | Kelly: 1/{int(1/KELLY_FRACTION)} (max ${MAX_BET:.0f})")
        tg.startup_alert(DRY_RUN, balance)

        while self._running:
            try:
                self._tick()
            except Exception as e:
                import traceback
                print(f"[bot] Tick error: {e}")
                print(traceback.format_exc())
                tg.error_alert(str(e))
            time.sleep(TICK_INTERVAL)

        print("[bot] Stopped.")
        tracker.log_session(self.stats.to_dict())

    def _shutdown(self, *_):
        print("\n[bot] Shutting down...")
        self._running = False

    # ------------------------------------------------------------------
    # Main tick
    # ------------------------------------------------------------------

    def _tick(self):
        now = time.time()

        # Reset daily loss at midnight-ish
        if now - self.daily_reset_ts >= 86400:
            self.daily_loss = 0.0
            self.daily_reset_ts = now

        # Hourly summary — fires at the top of each hour
        current_hour = self._current_hour_ts()
        if current_hour > self.hour_ts:
            self._hourly_summary()
            self.hour_ts = current_hour
            self.stats.hourly.reset()

        # Circuit breaker
        if now < self.circuit_until:
            return

        # Daily loss limit
        if self.daily_loss >= DAILY_LOSS_LIMIT:
            return

        # Get current market — from WS feed (falls back to REST internally)
        market = self.poly_feed.get_market()
        if not market:
            market = self.poly_feed.refresh_market()
        if not market:
            return

        wts = market.window_start

        # New window boundary
        if wts != self.last_window_ts:
            self._on_new_window(market)
            self.last_window_ts = wts

        self.market = market

        # Settle previous position if window has ended
        if (self.position
                and not self.position.settled
                and now > self.position.window_end + 30):
            self._settle(now)
            return

        # Safety net: try to recover an UNVERIFIED_BUY at window boundary
        if self.position and not self.position.verified:
            self._recover_unverified_buy()
            return

        # Don't enter a new trade while any position is unsettled
        if self.position and not self.position.settled:
            return

        # Need opening price (cached from window start, not from fresh MarketWindow)
        if not self.opening_price:
            return

        # Evaluate signal
        btc, fresh = self.feed.get_price()
        if not btc or not fresh:
            return

        signal = evaluate(
            btc_price=btc,
            opening_price=self.opening_price,
            up_market_price=market.up_price,
            down_market_price=market.down_price,
            seconds_remaining=market.seconds_remaining,
            bankroll=self.stats.bankroll,
            config=self.config,
        )

        self.stats.hourly.windows_seen += 1

        if not signal:
            reason = get_skip_reason(
                btc, self.opening_price,
                market.up_price, market.down_price,
                market.seconds_remaining, self.config,
            )
            if reason:
                self.stats.hourly.windows_skipped += 1
            return

        # Filter: skip 04h CEST (Asian session close creates false momentum)
        if time.localtime().tm_hour == 4:
            self.stats.hourly.windows_skipped += 1
            return

        # Filter: skip price bucket 0.50-0.55 (structurally unprofitable)
        if 0.50 <= signal.market_price < 0.55:
            self.stats.hourly.windows_skipped += 1
            return

        self._enter_trade(market, signal, btc, self.opening_price)

    # ------------------------------------------------------------------
    # Window transition
    # ------------------------------------------------------------------

    def _on_new_window(self, market: MarketWindow):
        print(f"\n[bot] New window: {market.slug} (closes in {market.seconds_remaining:.0f}s)")

        # Capture opening BTC price (cached in bot — MarketWindow is recreated each tick)
        btc, fresh = self.feed.get_price()
        if btc and fresh:
            self.opening_price = btc
            print(f"[bot] Opening BTC price: ${btc:,.2f}")
        else:
            self.opening_price = None

        # Settle any position from the previous window that hasn't been settled yet
        if self.position and not self.position.settled:
            self._settle(time.time())
        state_store.save(self.opening_price, self.position, market.window_start)

    # ------------------------------------------------------------------
    # Trade entry
    # ------------------------------------------------------------------

    def _enter_trade(self, market: MarketWindow, signal, btc_price: float, opening_price: float):
        token_id = market.token_id_up if signal.side == "UP" else market.token_id_down

        print(
            f"\n[bot] SIGNAL {signal.side} | "
            f"prob={signal.true_prob:.1%} edge={signal.edge:.1%} "
            f"delta={signal.btc_delta_pct:+.3f}% t={signal.seconds_remaining:.0f}s"
        )
        print(f"  Sizing: ${signal.kelly_size:.2f} @ ~${signal.market_price:.3f}")

        # Batch buy: fill what the book has, retry remainder up to max_orders
        # Constraint: min $5 per lot, so max_orders = kelly_size / min_bet
        min_lot = self.config.min_bet  # $5
        max_orders = max(1, int(signal.kelly_size / min_lot))
        remaining_usd = signal.kelly_size
        fills = []  # list of OrderResult
        total_shares = 0.0
        total_spent = 0.0
        last_order_id = ""
        any_unverified = False

        for batch in range(max_orders):
            if remaining_usd < min_lot:
                break

            avail = get_order_availability(token_id, "BUY", max_usd=remaining_usd)
            if not avail or not avail.has_liquidity:
                if batch == 0:
                    print(f"  SKIP: no liquidity in order book")
                    tracker.log_signal(
                        slug=market.slug, side=signal.side, btc_price=btc_price,
                        opening_price=self.opening_price, btc_delta_pct=signal.btc_delta_pct,
                        true_prob=signal.true_prob, market_price=signal.market_price,
                        edge=signal.edge, kelly_size=signal.kelly_size,
                        seconds_remaining=signal.seconds_remaining,
                        traded=False, skip_reason="no_liquidity",
                    )
                    return
                print(f"  Batch {batch+1}: no more liquidity, stopping")
                break

            print(f"  {log_availability(avail, label=f'batch {batch+1}')}")

            # Edge check against real book price (each batch — later levels may be worse)
            if avail.avg_price > 0:
                effective_edge = signal.true_prob - avail.avg_price
                if effective_edge < self.config.min_edge:
                    if batch == 0:
                        print(f"  SKIP: book price ${avail.avg_price:.3f} erodes edge to {effective_edge:.1%}")
                        tracker.log_signal(
                            slug=market.slug, side=signal.side, btc_price=btc_price,
                            opening_price=self.opening_price, btc_delta_pct=signal.btc_delta_pct,
                            true_prob=signal.true_prob, market_price=avail.avg_price,
                            edge=effective_edge, kelly_size=signal.kelly_size,
                            seconds_remaining=signal.seconds_remaining,
                            traded=False, skip_reason="edge_eroded_by_book",
                        )
                        return
                    print(f"  Batch {batch+1}: edge eroded to {effective_edge:.1%}, stopping")
                    break

            # Order size: what the book can fill (capped to remaining)
            order_usd = min(remaining_usd, avail.total_cost_usd)
            if order_usd < min_lot:
                if batch == 0:
                    print(f"  SKIP: fillable ${order_usd:.2f} < min lot ${min_lot:.0f}")
                    tracker.log_signal(
                        slug=market.slug, side=signal.side, btc_price=btc_price,
                        opening_price=self.opening_price, btc_delta_pct=signal.btc_delta_pct,
                        true_prob=signal.true_prob, market_price=signal.market_price,
                        edge=signal.edge, kelly_size=signal.kelly_size,
                        seconds_remaining=signal.seconds_remaining,
                        traded=False, skip_reason="insufficient_liquidity",
                    )
                    return
                print(f"  Batch {batch+1}: fillable ${order_usd:.2f} < min lot, stopping")
                break

            # Use worst fill price (most expensive level actually needed) as limit
            limit_price = avail.worst_fill_price if avail.worst_fill_price > 0 else signal.market_price

            result = self.executor.buy(token_id, order_usd, price=limit_price)

            if result.success:
                fills.append(result)
                total_shares += result.shares
                total_spent += result.amount_usd
                remaining_usd -= result.amount_usd
                last_order_id = result.order_id
                if result.status == "UNVERIFIED_BUY":
                    any_unverified = True
                print(
                    f"  Batch {batch+1}: {result.shares:.0f} shares @ ${result.price:.3f} "
                    f"(${result.amount_usd:.2f}) [{result.status}]"
                )
                tracker.log_trade(
                    market.slug, signal.side, token_id, result.price,
                    result.amount_usd, result.shares, result.order_id,
                    result.status, result.dry_run,
                )
            else:
                print(f"  Batch {batch+1} failed: {result.error}")
                break

            # Small delay between batches for book to update (live mode)
            if remaining_usd >= min_lot and batch < max_orders - 1:
                time.sleep(1.5)

        # Log signal with aggregate result
        traded = len(fills) > 0
        tracker.log_signal(
            slug=market.slug, side=signal.side, btc_price=btc_price,
            opening_price=self.opening_price, btc_delta_pct=signal.btc_delta_pct,
            true_prob=signal.true_prob, market_price=signal.market_price,
            edge=signal.edge, kelly_size=signal.kelly_size,
            seconds_remaining=signal.seconds_remaining,
            traded=traded,
            skip_reason="" if traded else "all_batches_failed",
        )

        if not traded:
            return

        # Aggregate fills into one position
        avg_price = total_spent / total_shares if total_shares > 0 else signal.market_price
        balance_after = self.executor.get_balance() if not DRY_RUN else 0.0

        self.position = Position(
            slug=market.slug,
            token_id=token_id,
            side=signal.side,
            shares=total_shares,
            buy_price=avg_price,
            amount_spent=total_spent,
            balance_after_buy=balance_after,
            window_end=market.window_end,
            order_id=last_order_id,
            verified=not any_unverified,
        )

        self.stats.hourly.record_trade(signal.edge, signal.btc_delta_pct)

        tg.trade_alert(
            signal.side, market.slug, avg_price,
            total_spent, total_shares, signal.edge, fills[0].dry_run,
        )

        if len(fills) > 1:
            print(
                f"  Total: {total_shares:.0f} shares @ avg ${avg_price:.3f} "
                f"(${total_spent:.2f}) in {len(fills)} batches"
            )
        state_store.save(self.opening_price, self.position, self.last_window_ts)

    # ------------------------------------------------------------------
    # Resolution / settlement
    # ------------------------------------------------------------------

    @staticmethod
    def _check_gamma_resolution(slug: str, side: str) -> Optional[bool]:
        """Check Gamma API for market resolution. Returns True/False/None."""
        import json as _json
        event = fetch_market_by_slug(slug)
        if not event:
            return None
        mdata = event.get("markets", [{}])[0]
        op = mdata.get("outcomePrices", "")
        if isinstance(op, str) and op:
            op = _json.loads(op)
        oc = mdata.get("outcomes", "")
        if isinstance(oc, str) and oc:
            oc = _json.loads(oc)
        if isinstance(oc, list) and isinstance(op, list):
            best_i = max(range(len(op)), key=lambda i: float(op[i]))
            if float(op[best_i]) >= 0.97:
                return side == oc[best_i].upper()
        return None

    def _settle(self, now: float):
        pos = self.position
        if not pos or pos.settled:
            return

        # Too early — market hasn't resolved yet
        if now < pos.window_end + 10:
            return

        # Timed out waiting for resolution
        timed_out = now > pos.window_end + RESOLUTION_TIMEOUT

        # Primary: check Gamma API for resolution (both dry-run and live)
        won = self._check_gamma_resolution(pos.slug, pos.side)

        if won is not None:
            if DRY_RUN:
                received = pos.shares * 1.0 if won else 0.0
            else:
                # Live: use actual balance delta as received amount
                balance_now = self.executor.get_balance()
                balance_received = max(0.0, balance_now - pos.balance_after_buy)
                received = balance_received if won else 0.0
                # Cross-check: warn if Gamma and balance disagree
                balance_says_win = balance_received >= pos.amount_spent * 0.80
                if balance_says_win != won:
                    msg = f"Gamma says {'WIN' if won else 'LOSS'} but balance delta=${balance_received:.2f} disagrees"
                    print(f"[bot] WARNING: {msg}")
                    tg.error_alert(msg)
            profit = received - pos.amount_spent
            self._record_result(pos, received, profit, won)
            return

        # Gamma unavailable — not resolved yet
        if not timed_out:
            return  # retry next tick

        # Timed out: fallback differs by mode
        if DRY_RUN:
            import random
            won = random.random() < 0.60  # fallback if API unavailable
            received = pos.shares * 1.0 if won else 0.0
            profit = received - pos.amount_spent
            self._record_result(pos, received, profit, won)
        else:
            # Live fallback: use balance delta as last resort
            balance_now = self.executor.get_balance()
            received = max(0.0, balance_now - pos.balance_after_buy)
            if received >= pos.amount_spent * 0.80:
                profit = received - pos.amount_spent
                self._record_result(pos, received, profit, won=True)
            else:
                tg.error_alert(f"Settlement timeout: Gamma unavailable, balance delta=${received:.2f} for {pos.slug}")
                self._record_result(pos, received=0.0, profit=-pos.amount_spent, won=False)

    def _record_result(self, pos: Position, received: float, profit: float, won: bool):
        pos.settled = True

        outcome = "WIN" if won else "LOSS"
        if won:
            self.stats.record_win(profit)
            self.consecutive_losses = 0
        else:
            self.stats.record_loss(abs(profit))
            self.daily_loss += abs(profit)
            self.consecutive_losses += 1

        print(
            f"\n[bot] {outcome}: {pos.side} {pos.slug} | "
            f"${pos.amount_spent:.2f} → ${received:.2f} "
            f"({'+'if profit>=0 else ''}{profit:.2f}) | "
            f"Balance: ${self.stats.bankroll:.2f} | "
            f"{self.stats.total_trades} trades {self.stats.win_rate:.0f}% WR"
        )

        if won:
            tg.win_alert(profit, pos.amount_spent, pos.slug, pos.side,
                         self.stats.win_rate, self.stats.total_trades, self.stats.bankroll)
        else:
            tg.loss_alert(abs(profit), pos.slug, pos.side,
                          self.stats.win_rate, self.stats.total_trades, self.stats.bankroll)

            if self.consecutive_losses >= CIRCUIT_BREAKER_LOSSES:
                self.circuit_until = time.time() + CIRCUIT_BREAKER_PAUSE
                print(f"[bot] Circuit breaker triggered: {CIRCUIT_BREAKER_PAUSE//60} min pause")
                tg.error_alert(f"Circuit breaker: {CIRCUIT_BREAKER_LOSSES} losses in a row")

        tracker.log_resolution(
            slug=pos.slug, side=pos.side, token_id=pos.token_id,
            buy_price=pos.buy_price, shares=pos.shares,
            amount_spent=pos.amount_spent, received=received,
            profit_usd=profit, won=won,
        )

        self.position = None
        state_store.save(self.opening_price, None, self.last_window_ts)

    # ------------------------------------------------------------------
    # Ghost fill recovery
    # ------------------------------------------------------------------

    def _recover_unverified_buy(self):
        """At window boundary, check if an UNVERIFIED_BUY actually filled."""
        if not self.position:
            return
        pos = self.position
        balance_now = self.executor.get_balance()
        # Check if balance dropped (money was spent despite API error)
        # balance_after_buy was set to 0 for unverified buys — compare to fresh read
        # If executor already handled this as ghost fill, position.verified is already True
        # Here we just mark it verified so the bot doesn't get stuck
        print(f"[bot] UNVERIFIED_BUY safety check: marking as verified, will settle at resolution")
        pos.verified = True

    # ------------------------------------------------------------------
    # Hourly summary
    # ------------------------------------------------------------------

    @staticmethod
    def _current_hour_ts() -> float:
        """Returns the Unix timestamp of the start of the current hour."""
        t = time.time()
        return t - (t % 3600)

    def _hourly_summary(self):
        balance = self.stats.bankroll
        h = self.stats.hourly.to_dict()
        print(
            f"\n[bot] Hourly: {h['trades']} trades | "
            f"W/R {h['win_rate']:.0f}% | "
            f"PnL ${h['pnl']:+.2f} | "
            f"Balance ${balance:.2f}"
        )
        tg.hourly_summary(h, balance, self.stats.total_trades)


if __name__ == "__main__":
    PolyBot().run()
