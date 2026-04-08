# Open Issues -- Live Bot Implementation

Issues affecting the real (`DRY_RUN=false`) bot. Ordered by priority for go-live.
For dry-run-only issues see [DRY_RUN_CONSTRAINTS.md](DRY_RUN_CONSTRAINTS.md).

---

## Critical

### ~~C1. Race condition in poly_feed `get_market()`~~ FIXED

**File:** `poly_feed.py:73-81`

- [x] Return copy from `get_market()` — returns `copy.copy()` snapshot under lock

---

### ~~C2. Live settlement relies solely on USDC balance delta~~ FIXED

**File:** `bot.py:452-515`

- [x] Gamma API is primary resolution source for both dry-run and live
- [x] Balance delta used as secondary confirmation in live mode
- [x] Telegram alert when Gamma and balance disagree

---

## High

### ~~H1. State saved with stale `last_window_ts`~~ FIXED

**File:** `bot.py:288`

- [x] State save uses `market.window_start` directly

---

### ~~H4. Narrow race: `opening_price` can be None in `_enter_trade`~~ FIXED

**File:** `bot.py:268,294`

- [x] `opening_price` passed as parameter to `_enter_trade`, captured at check time

---

### ~~H5. Dashboard binds 0.0.0.0 with no authentication~~ FIXED

**File:** `dashboard.py:21,700`

- [x] Default bind `127.0.0.1`
- [x] Configurable via `DASHBOARD_HOST` env var

---

### ~~H6. XSS via unsafe DOM rendering in dashboard~~ FIXED

**File:** `dashboard.py:618`

- [x] Replaced with `textContent` + DOM construction

---

## Medium

### ~~M1. `PERIOD_SECONDS` KeyError on unsupported periods~~ FIXED

**File:** `market.py:36`

- [x] `current_window_ts()` raises `ValueError` with clear message for unsupported periods

---

### M2. Hourly stats cross-boundary attribution

**File:** `bot.py:180-185`
**Risk:** Misleading hourly summaries

Trade entered in hour H, settled in H+1 -- the result is credited to H+1's hourly
stats. Entry is logged in H via `record_trade()` but resolution lands in H+1.

**Fix:** Accept this as inherent to the design (resolution happens after the fact).
Add a note in the hourly summary that results reflect settlement time, not entry time.

- [ ] Document or adjust hourly attribution

---

### M3. `calculate_order_size` can exceed budget by 20%

**File:** `executor.py:73-76`
**Risk:** Insufficient-balance errors in live mode

The $5 minimum notional bump allows spending up to 120% of `max_usd`. At `max_usd=$5`
and price `$0.96`, this tries to spend `$5.76`.

**Fix:** Ensure the caller's bankroll check accounts for the 20% overshoot, or cap
the bump to available balance.

- [ ] Add balance check after notional bump in live mode

---

### ~~M5. Non-atomic `state.json` writes~~ FIXED

**File:** `state.py:37-42`

- [x] Atomic write via `tempfile.mkstemp()` + `os.rename()`

---

### ~~M6. Poly feed assumes UP+DOWN prices sum to 1.0~~ FIXED

**File:** `poly_feed.py:155-190`

- [x] WS handler, last_trade_price, and book snapshot all track UP/DOWN independently

---

### M7. `seconds_remaining` returns different values per call

**File:** `market.py:32`
**Risk:** Inconsistent time comparisons within a single tick

```python
@property
def seconds_remaining(self) -> float:
    return max(0, self.window_end - time.time())
```

Multiple reads in one tick get slightly different values.

**Fix:** Snapshot `seconds_remaining` once per tick in the main loop and pass it
through, or compute it at construction time.

- [ ] Snapshot seconds_remaining once per tick

---

### ~~M8. Silent fallback to REST polling -- no alerting~~ FIXED

**File:** `price_feed.py:84`, `poly_feed.py:141`

- [x] Telegram alert sent when falling back to REST in both feeds

---

## Low

### L1. `signal` variable shadows `signal` module

**File:** `bot.py:236`
**Impact:** Confusing but not buggy (module only used in `__init__`)

- [ ] Rename to `trade_signal`

### L2. TOCTOU in `PriceState.is_fresh`

**File:** `price_feed.py:37-39`
**Impact:** Lock released before second read. GIL-safe but non-portable.

- [ ] Read both values inside the lock

### L4. Dashboard reads full CSVs every 3 seconds

**File:** `dashboard.py:46-129`
**Impact:** CPU cost grows with trade count. Fine at hundreds, slow at thousands.

- [ ] Cache stats with TTL, or tail-read only new rows

### L5. Telegram failures silently swallowed

**File:** `telegram_notifier.py:33`
**Impact:** Persistent API issues invisible.

- [ ] Add basic logging on Telegram send failure

---

## Checklist: Go-Live Blockers

Must fix before `DRY_RUN=false`:

- [x] **C1** -- Return copy from `get_market()`
- [x] **C2** -- Gamma API resolution in live settlement
- [x] **H1** -- Fix stale window timestamp in state save
- [x] **H5** -- Dashboard bind to localhost
- [x] **M5** -- Atomic state.json writes

Should fix:

- [x] **H4** -- Pass opening_price as parameter
- [x] **H6** -- Replace unsafe DOM rendering with textContent
- [x] **M1** -- Validate PERIOD_MINUTES at startup
- [x] **M6** -- Track UP/DOWN prices independently
- [x] **M8** -- Alert on WS fallback
