"""Telegram notifications for PolyBot.

Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in env to enable.
All sends are fire-and-forget (background thread) — never blocks the main loop.
"""

import os
import json
import threading
import urllib.request


BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


def _send(text: str):
    if not BOT_TOKEN or not CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        payload = json.dumps({
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
        }).encode()
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass


def send_async(text: str):
    threading.Thread(target=_send, args=(text,), daemon=True).start()


def trade_alert(side: str, slug: str, price: float, amount_usd: float,
                shares: float, edge: float, dry_run: bool):
    tag = "[DRY]" if dry_run else "[LIVE]"
    send_async(
        f"{tag} <b>BUY {side}</b>\n"
        f"Market: {slug}\n"
        f"Price: ${price:.3f} | Edge: {edge*100:.1f}%\n"
        f"Amount: ${amount_usd:.2f} ({shares:.0f} shares)"
    )


def win_alert(profit: float, amount_spent: float, slug: str, side: str,
              win_rate: float, total_trades: int, balance: float = 0.0):
    send_async(
        f"WIN +${profit:.2f} (spent ${amount_spent:.2f})\n"
        f"{slug} [{side}]\n"
        f"W/R: {win_rate:.0f}% over {total_trades} trades\n"
        f"Balance: ${balance:.2f}"
    )


def loss_alert(loss: float, slug: str, side: str, win_rate: float, total_trades: int,
               balance: float = 0.0):
    send_async(
        f"LOSS -${loss:.2f}\n"
        f"{slug} [{side}]\n"
        f"W/R: {win_rate:.0f}% over {total_trades} trades\n"
        f"Balance: ${balance:.2f}"
    )


def hourly_summary(stats: dict, balance: float, total_trades: int = 0):
    trades = stats.get("trades", 0)
    send_async(
        f"<b>Hourly Summary</b>\n"
        f"Esta hora: {trades} trades | W/R: {stats.get('win_rate', 0):.0f}%\n"
        f"Total acumulado: {total_trades} trades\n"
        f"PnL hora: ${stats.get('pnl', 0):+.2f} | Balance: ${balance:.2f}\n"
        f"Windows: {stats.get('windows_seen', 0)} seen / "
        f"{stats.get('windows_skipped', 0)} skipped\n"
        f"Avg edge: {stats.get('avg_edge', 0)*100:.1f}%"
    )


def startup_alert(dry_run: bool, balance: float):
    mode = "DRY RUN" if dry_run else "LIVE"
    send_async(f"PolyBot started [{mode}]\nBalance: ${balance:.2f}")


def error_alert(message: str):
    send_async(f"<b>ERROR</b>: {message[:300]}")
