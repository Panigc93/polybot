# Dry-Run Constraints & Known Gaps

Dry-run mode (`DRY_RUN=true`) simulates trading without touching the Polymarket CLOB.
This document tracks every known divergence between dry-run and live behavior so the
transition to `DRY_RUN=false` can be made with confidence.

---

## C3. Random fallback pollutes calibration data

**File:** `bot.py:485-486`

When the Gamma API is unavailable during dry-run settlement, the bot falls back to:

```python
won = random.random() < 0.60
```

This silently injects fake wins at 60%, inflating win rate and PnL in `resolutions.csv`.
The entire point of dry-run is calibration — random outcomes defeat that purpose.

**Impact:** Historical results in `resolutions.csv` may include fabricated outcomes with
no way to distinguish them from real Gamma-verified resolutions.

**Fix:** Either retry indefinitely (dry run has no urgency) or add a `resolution_source`
column to `resolutions.csv` (`gamma` vs `fallback_random`) so contaminated rows can be
filtered during analysis.

---

## DR1. Dry-run buy path skips live validation guards

**File:** `executor.py:157-167`

The dry-run buy path returns immediately without checking:

| Guard | Live path | Dry-run path |
|-------|-----------|--------------|
| `MAX_BUY_PRICE` ($0.90 cap) | Checked at line 184 | **Skipped** |
| `POLY_MIN_NOTIONAL` ($5 floor) | Checked at line 199 | **Skipped** |
| `calculate_order_size()` | Used at line 191 | **Own inline math** |

A signal at $0.92 would be rejected live but fills in dry run. A $3 order would be
rejected live but fills in dry run. This means dry-run trade counts and results don't
reflect what live would actually execute.

**Fix:** Route dry-run through the same validation as live, only diverging at the
actual CLOB submission step.

---

## DR2. Dry-run price rounding mismatch

**File:** `executor.py:159 vs 182`

- Dry run: `sim_price = round(price, 4)` (4 decimal places)
- Live: `market_price = round(market_price, 2)` (2 decimal places)

This can produce different share counts for the same signal, since integer share math
depends on the price.

**Fix:** Use `round(price, 2)` in both paths.

---

## H3. `get_balance()` returns hardcoded 100.0

**File:** `executor.py:117-118`

```python
if self.dry_run:
    return 100.0
```

The bot works around this by loading bankroll from `resolutions.csv` on startup, so
the constant is mostly unused. However:

- `_recover_unverified_buy()` calls `get_balance()` unconditionally — in dry run it
  always gets 100.0, making the recovery logic meaningless.
- `_enter_trade` explicitly guards with `if not DRY_RUN` before calling it, confirming
  the return value is known to be wrong.

**Fix:** Either track simulated balance in the executor, or make `get_balance()` raise
in dry-run mode so callers are forced to use the CSV-derived bankroll.

---

## M4. No taker fee modeling in dry-run execution

**File:** `executor.py:160-161`

Dry-run buy calculates:

```python
shares_sim = int(amount_usd * 100 / (sim_price * 100)) or 1
actual_amount = shares_sim * sim_price
```

Polymarket charges a taker fee (up to ~1.56% at price 0.50). `analyze.py` correctly
models this via `taker_fee()`, but the executor doesn't. Dry-run PnL is systematically
optimistic — the gap widens at lower prices where the fee is highest.

**Fix:** Apply the same fee formula used in `analyze.py:taker_fee()` to dry-run fills.

---

## L3. Duplicated probability model in analyze.py

**File:** `analyze.py:15` vs `strategy.py`

`estimate_prob()` in `analyze.py` is a copy-paste of `estimate_true_probability()` from
`strategy.py`. If the model is recalibrated in one file but not the other, Monte Carlo
simulations will diverge from live behavior — the simulation won't match what the bot
actually does.

**Fix:** `from strategy import estimate_true_probability` in `analyze.py`.

---

## DR3. Dead code: sell(), cancel_order(), cancel_all(), get_market_price()

**File:** `executor.py`

The bot's strategy is "hold to resolution" — positions settle via balance change or
Gamma API, never by selling. These methods are never called by `bot.py`:

- `sell()` (line 292)
- `cancel_order()` (line 422) — only called internally by `sell()`
- `cancel_all()` (line 432)
- `get_market_price()` (line 127) — bot always passes price to `buy()`

Not harmful, but adds surface area. These should be tested before going live if the
strategy ever changes to include early exits.

---

## Summary: Pre-Live Checklist

Before setting `DRY_RUN=false`:

- [ ] Route dry-run buy through live validation guards (DR1)
- [ ] Fix price rounding to 2 decimals in dry run (DR2)
- [ ] Eliminate random settlement fallback or flag it in CSV (C3)
- [ ] Add taker fee modeling to dry-run execution (M4)
- [ ] Fix `get_balance()` dry-run behavior (H3)
- [ ] Deduplicate probability model (L3)
- [ ] Audit `resolutions.csv` for `fallback_random` contamination
- [ ] Run parallel dry-run with all fixes and compare to current results
