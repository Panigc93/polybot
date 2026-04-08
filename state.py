"""Persistent state for PolyBot — survives crashes and restarts.

Saves/loads position and opening_price to JSON.
Prevents double-trading the same window after a crash.
"""

import json
import os
import tempfile
import time


STATE_FILE = os.getenv("STATE_FILE", "state.json")


def save(opening_price, position, last_window_ts: int):
    data = {
        "ts": time.time(),
        "last_window_ts": last_window_ts,
        "opening_price": opening_price,
        "position": None,
    }
    if position:
        data["position"] = {
            "slug": position.slug,
            "token_id": position.token_id,
            "side": position.side,
            "shares": position.shares,
            "buy_price": position.buy_price,
            "amount_spent": position.amount_spent,
            "balance_after_buy": position.balance_after_buy,
            "window_end": position.window_end,
            "order_id": position.order_id,
            "verified": position.verified,
            "settled": position.settled,
        }
    try:
        dir_name = os.path.dirname(STATE_FILE) or "."
        fd, tmp = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.rename(tmp, STATE_FILE)
    except Exception as e:
        print(f"[state] Save failed: {e}")


def load():
    """Returns (opening_price, position_dict_or_None, last_window_ts)."""
    if not os.path.exists(STATE_FILE):
        return None, None, 0
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
        # Discard state older than 30 minutes
        if time.time() - data.get("ts", 0) > 1800:
            return None, None, 0
        return (
            data.get("opening_price"),
            data.get("position"),
            data.get("last_window_ts", 0),
        )
    except Exception as e:
        print(f"[state] Load failed: {e}")
        return None, None, 0


def clear():
    try:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
    except Exception:
        pass
