# Open Issues -- Live Bot Implementation

Issues affecting the real (`DRY_RUN=false`) bot. Ordered by priority for go-live.
For dry-run-only issues see [DRY_RUN_CONSTRAINTS.md](DRY_RUN_CONSTRAINTS.md).

---

## Critical

### C1. Race condition in poly_feed `get_market()`

**File:** `poly_feed.py:73-81`
**Risk:** Stale or inconsistent market data mid-tick

`get_market()` returns a mutable reference to `self._market`. The REST poll thread
can replace `self._market` at any time via `refresh_market()`. The main thread holds
the old reference, but if `get_market()` is called twice in one tick and the REST
thread swapped between calls, the second call returns a different market window while
the bot treats them as the same.

**Fix:** Return a shallow copy from `get_market()`:
```python
import copy
return copy.copy(self._market)
```

- [ ] Return copy from `get_market()`
- [ ] Add test: concurrent refresh doesn't corrupt main-thread market

---

### C2. Live settlement relies solely on USDC balance delta

**File:** `bot.py:493-505`
**Risk:** Misclassified wins/losses in live mode

Settlement detects outcomes by comparing `balance_now - balance_after_buy`. Any
external USDC movement (deposit, withdrawal, another dapp) will corrupt the delta:
- External deposit during window -> loss looks like a win
- External withdrawal -> win looks like a loss

Dry-run already uses Gamma API resolution -- live should too.

**Fix:** Use Gamma API `outcomePrices` as primary signal (same as dry-run path).
Fall back to balance delta only if Gamma is unavailable after timeout.

- [ ] Add Gamma API resolution check to live settlement
- [ ] Use balance delta as secondary confirmation only
- [ ] Alert via Telegram if Gamma and balance disagree

---

## High

### H1. State saved with stale `last_window_ts`

**File:** `bot.py:274-294`
**Risk:** Re-entry into settled position after crash

In `_on_new_window()`, `state_store.save()` is called before `self.last_window_ts = wts`
is assigned (that happens in the caller at line 207). If the bot crashes between
`_on_new_window` returning and line 207, it restores the old window timestamp.

**Fix:** Pass `market.window_start` directly to `state_store.save()`:
```python
state_store.save(self.opening_price, self.position, market.window_start)
```

- [ ] Fix state save to use new window timestamp

---

### H4. Narrow race: `opening_price` can be None in `_enter_trade`

**File:** `bot.py:325-331`
**Risk:** `TypeError` crash on `round(None, 2)` in tracker

`self.opening_price` is checked at line 228 before calling `evaluate()`, but
`_on_new_window()` can set it to `None` (line 283) if BTC price isn't fresh.
If a new window fires between the check and `_enter_trade`, the tracker call crashes.

**Fix:** Pass `opening_price` as a parameter to `_enter_trade` (captured at check time)
instead of reading `self.opening_price` inside the method.

- [ ] Pass opening_price as parameter to _enter_trade

---

### H5. Dashboard binds 0.0.0.0 with no authentication

**File:** `dashboard.py:398`
**Risk:** Trading stats + journal logs (wallet addresses, order IDs) exposed on LAN

**Fix:** Bind to `127.0.0.1` by default. Add optional `DASHBOARD_HOST` env var.
For remote access, use SSH tunnel or add a shared secret from `.env`.

- [ ] Change default bind to `127.0.0.1`
- [ ] Add `DASHBOARD_HOST` env var
- [ ] Document SSH tunnel for remote access

---

### H6. XSS via unsafe DOM rendering in dashboard

**File:** `dashboard.py:323-329`
**Risk:** XSS if skip reasons ever come from external input

Skip reason rendering uses unsafe DOM insertion with dict keys. Currently safe
(all keys are hardcoded strings), but fragile.

**Fix:** Use `textContent` for the key, create the count span via safe DOM methods:
```javascript
sp.textContent = keys[i] + ' ';
var cnt = document.createElement('span');
cnt.className = 'cnt';
cnt.textContent = reasons[keys[i]];
sp.appendChild(cnt);
```

- [ ] Replace unsafe DOM insertion with textContent + DOM construction

---

## Medium

### M1. `PERIOD_SECONDS` KeyError on unsupported periods

**File:** `market.py:16`
**Risk:** Unhandled crash with unhelpful error

`PERIOD_SECONDS = {5: 300, 15: 900}`. Any `PERIOD_MINUTES` value other than 5 or 15
causes a bare `KeyError`.

**Fix:** Add validation at startup or use `.get()` with a clear error:
```python
if period_minutes not in PERIOD_SECONDS:
    raise ValueError(f"Unsupported PERIOD_MINUTES={period_minutes}. Use 5 or 15.")
```

- [ ] Add startup validation for PERIOD_MINUTES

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

### M5. Non-atomic `state.json` writes

**File:** `state.py:37-39`
**Risk:** Corrupt state file on crash = bot fails to restart

```python
with open(STATE_FILE, "w") as f:
    json.dump(data, f, indent=2)
```

Kill mid-write = truncated JSON = `json.load()` fails on restart.

**Fix:** Write to temp file + `os.rename()` (atomic on POSIX):
```python
import tempfile
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(STATE_FILE))
with os.fdopen(fd, 'w') as f:
    json.dump(data, f, indent=2)
os.rename(tmp, STATE_FILE)
```

- [ ] Implement atomic write for state.json

---

### M6. Poly feed assumes UP+DOWN prices sum to 1.0

**File:** `poly_feed.py:164-166`
**Risk:** Slightly wrong price for the non-updated side

When one side's WebSocket price updates, the other is set to `1.0 - price`. CLOB
spread can cause momentary dislocations where this isn't true.

**Fix:** Track each side independently. Only set the side that actually updated.

- [ ] Track UP and DOWN prices independently in WS handler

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

### M8. Silent fallback to REST polling -- no alerting

**File:** `price_feed.py:83`, `poly_feed.py:139`
**Risk:** 55s edge evaporates with 2-5s stale REST prices

Both feeds silently fall back to REST if WebSocket fails. Only a one-line print.
The strategy depends on sub-second price updates.

**Fix:** Send a Telegram alert when falling back to REST. Add a `feed_mode` field
to signal logs so degraded periods can be filtered in analysis.

- [ ] Telegram alert on WS->REST fallback
- [ ] Log feed mode in signals.csv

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

- [ ] **C1** -- Return copy from `get_market()`
- [ ] **C2** -- Gamma API resolution in live settlement
- [ ] **H1** -- Fix stale window timestamp in state save
- [ ] **H5** -- Dashboard bind to localhost
- [ ] **M5** -- Atomic state.json writes

Should fix:

- [ ] **H4** -- Pass opening_price as parameter
- [ ] **H6** -- Replace unsafe DOM rendering with textContent
- [ ] **M1** -- Validate PERIOD_MINUTES at startup
- [ ] **M6** -- Track UP/DOWN prices independently
- [ ] **M8** -- Alert on WS fallback
