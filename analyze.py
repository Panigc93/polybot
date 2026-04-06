"""Strategy profitability analysis.

Two modes:
  python3 analyze.py sim     -- Monte Carlo simulation (no data needed)
  python3 analyze.py logs    -- Analyze real signals from logs/signals.csv
"""

import sys
import math
import random


# ---- Brownian motion model (same as strategy.py) ----

def estimate_prob(delta_pct: float, seconds: float, vol: float = 0.12) -> float:
    t = max(seconds, 1) / 300
    ev = vol * math.sqrt(t)
    if ev == 0:
        return 1.0 if delta_pct > 0 else 0.0
    z = abs(delta_pct) / ev
    return min(max(0.5 * (1 + math.erf(z / math.sqrt(2))), 0.01), 0.99)


def taker_fee(p: float) -> float:
    """Polymarket taker fee formula: 0.25 * (p*(1-p))^2, max ~1.56% at p=0.5."""
    return 0.25 * (p * (1 - p)) ** 2


def net_return(prob: float, price: float, shares: float = 1.0) -> float:
    """Expected net return per $1 invested, after fees.
    Win: get $1/share, fee paid on buy (embedded in price)
    Loss: get $0
    """
    # Taker fee is on top of price
    fee = taker_fee(price)
    effective_cost = price + fee  # what we actually pay per share
    win_payout = 1.0  # $1 per share
    expectation = prob * win_payout - effective_cost
    return expectation / effective_cost  # return as fraction of investment


# ---- Monte Carlo simulation ----

def simulate(
    n_windows: int = 10000,
    vol: float = 0.12,
    min_prob: float = 0.80,
    min_edge: float = 0.05,
    min_delta: float = 0.06,
    kelly_fraction: float = 0.25,
    min_bet: float = 5.0,
    max_bet: float = 25.0,
    bankroll: float = 1000.0,
):
    """Simulate strategy over N windows. BTC moves are Brownian."""
    trades = 0
    wins = 0
    total_pnl = 0.0
    bank = bankroll
    edges = []
    probs = []
    prices_bought = []

    for _ in range(n_windows):
        # Random BTC move over 5 minutes at vol=12% annualized
        # Per 5-min: σ = 0.12 * sqrt(5/525600) ≈ 0.024% (annualized to per-5min)
        per_period_vol = vol / math.sqrt(365 * 24 * 12)  # 5-min vol
        delta_pct = random.gauss(0, per_period_vol * 100)

        # Market maker's implied probability lags by ~55 seconds
        # Simulation: entry at random point in T-240s to T-10s
        entry_seconds = random.uniform(10, 240)

        if abs(delta_pct) < min_delta:
            continue

        # Model probability
        prob = estimate_prob(delta_pct, entry_seconds, vol)
        if prob < min_prob:
            continue

        # Simulate market price: market lags, offers ~4-8% discount
        # In reality, market price tracks roughly prob - edge_discount
        edge_discount = random.uniform(0.04, 0.10)  # observed 4-10% edge
        market_price = prob - edge_discount
        market_price = max(0.50, min(0.90, market_price))

        edge = prob - market_price
        if edge < min_edge:
            continue

        # Kelly sizing
        b = (1 - market_price) / market_price
        q = 1 - prob
        kelly_f = (b * prob - q) / b
        if kelly_f <= 0:
            continue
        bet = min(max(bank * kelly_f * kelly_fraction, min_bet), max_bet)
        if bet > bank:
            continue

        # Determine outcome: BTC wins if it stayed in same direction
        # The true probability for outcome = prob from model
        fee = taker_fee(market_price)
        cost_per_share = market_price + fee
        shares = bet / cost_per_share
        won = random.random() < prob

        if won:
            revenue = shares * 1.0
            profit = revenue - bet
        else:
            revenue = 0.0
            profit = -bet

        total_pnl += profit
        bank += profit
        trades += 1
        if won:
            wins += 1
        edges.append(edge)
        probs.append(prob)
        prices_bought.append(market_price)

    win_rate = wins / trades if trades > 0 else 0
    avg_edge = sum(edges) / len(edges) if edges else 0
    avg_prob = sum(probs) / len(probs) if probs else 0
    avg_price = sum(prices_bought) / len(prices_bought) if prices_bought else 0
    roi = total_pnl / bankroll if bankroll > 0 else 0
    signals_per_window = trades / n_windows
    trade_rate = trades / n_windows

    print(f"\n{'='*55}")
    print(f"  Monte Carlo: {n_windows:,} windows, vol={vol}, ${bankroll:.0f} bankroll")
    print(f"{'='*55}")
    print(f"  Signal rate:     {trade_rate:.1%} of windows ({trades} trades)")
    print(f"  Avg signals/day: {trade_rate * 12 * 24:.1f} (5-min, 24h)")
    print(f"  Win rate:        {win_rate:.1%}  (need >55% to be profitable)")
    print(f"  Avg model prob:  {avg_prob:.1%}")
    print(f"  Avg market price:{avg_price:.3f}")
    print(f"  Avg edge:        {avg_edge:.1%}")
    print(f"  Net PnL:         ${total_pnl:+.2f}")
    print(f"  ROI on bankroll: {roi:+.1%}")
    print(f"  Final bankroll:  ${bank:.2f}")
    print()

    # Break-even analysis
    print("  Break-even analysis (need edge > fee + 0):")
    for price in [0.55, 0.60, 0.65, 0.68, 0.70, 0.75, 0.80]:
        fee = taker_fee(price)
        min_win_rate = price / 1.0  # win at $1, spent $price
        print(
            f"    price={price:.2f}: fee={fee*100:.2f}%  "
            f"min win rate={min_win_rate:.0%}  "
            f"edge needed={(1-price)*price*0.01:.2f}c"
        )
    print()

    # Sensitivity: what vol assumption gives accurate probabilities?
    print("  Prob calibration (what vol matches real win rate):")
    for v in [0.08, 0.10, 0.12, 0.15, 0.20]:
        # At min_delta=0.06%, entry at T-60s (most common in endgame)
        p = estimate_prob(0.10, 60, v)
        p2 = estimate_prob(0.15, 30, v)
        print(f"    vol={v}: delta=0.10% t=60s → prob={p:.1%} | delta=0.15% t=30s → prob={p2:.1%}")


# ---- Log analysis ----

def analyze_logs(path: str = "logs/signals.csv"):
    import csv
    import os
    if not os.path.exists(path):
        print(f"No signals log found at {path}. Run the bot first.")
        return

    rows = []
    with open(path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)

    if not rows:
        print("No signals logged yet.")
        return

    total = len(rows)
    traded = sum(1 for r in rows if r.get("traded") == "1")
    skip_reasons = {}
    for r in rows:
        if r.get("traded") != "1":
            reason = r.get("skip_reason", "unknown")
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

    print(f"\n{'='*45}")
    print(f"  Signal log: {total} evaluations")
    print(f"{'='*45}")
    print(f"  Traded: {traded} ({traded/total:.1%})")
    print(f"  Skipped: {total - traded} ({(total-traded)/total:.1%})")
    print(f"  Skip reasons:")
    for reason, count in sorted(skip_reasons.items(), key=lambda x: -x[1]):
        print(f"    {reason}: {count}")

    if traded > 0:
        traded_rows = [r for r in rows if r.get("traded") == "1"]
        avg_edge = sum(float(r["edge"]) for r in traded_rows) / traded
        avg_prob = sum(float(r["true_prob"]) for r in traded_rows) / traded
        avg_price = sum(float(r["market_price"]) for r in traded_rows) / traded
        print(f"\n  Traded signals:")
        print(f"    Avg model prob:  {avg_prob:.1%}")
        print(f"    Avg market price:{avg_price:.3f}")
        print(f"    Avg edge:        {avg_edge:.1%}")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "sim"

    if mode == "logs":
        analyze_logs()
    else:
        # Run simulation with different vol assumptions
        print("Strategy: Brownian Motion Endgame Sniper")
        print("Config: min_prob=80%, min_edge=5%, entry T-240s to T-10s")

        simulate(n_windows=50000, vol=0.12, bankroll=1000.0)

        print("\n--- Sensitivity: vol calibration ---")
        for v in [0.08, 0.10, 0.12, 0.15]:
            simulate(n_windows=20000, vol=v, bankroll=1000.0)
