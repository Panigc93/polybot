"""Live dashboard for PolyBot — stats + price chart + log viewer on port 3030.

Usage:
    python3 dashboard.py
    PORT=9090 python3 dashboard.py
"""

import csv
import json
import os
import subprocess
import time
import threading
from collections import deque
from http.server import HTTPServer, BaseHTTPRequestHandler

from price_feed import BinancePriceFeed
from poly_feed import PolymarketFeed

PORT = int(os.getenv("PORT", "3030"))
HOST = os.getenv("DASHBOARD_HOST", "127.0.0.1")
LOG_DIR = os.getenv("LOG_DIR", "logs")
PERIOD_MINUTES = int(os.getenv("PERIOD_MINUTES", "5"))

# Rolling price buffer: ~10 min at 1s sampling
PRICE_HISTORY = deque(maxlen=600)
_history_lock = threading.Lock()

# Feeds (started on server boot)
_binance = BinancePriceFeed()
_poly = PolymarketFeed(PERIOD_MINUTES)


def _collect_prices():
    """Sample prices every 1s into rolling buffer."""
    time.sleep(2)
    while True:
        btc, fresh = _binance.get_price()
        up, down, age = _poly.state.get()
        if btc > 0:
            point = {"ts": time.time(), "btc": btc}
            if _poly.state.is_fresh:
                point["up"] = round(up, 4)
                point["down"] = round(down, 4)
            with _history_lock:
                PRICE_HISTORY.append(point)
        time.sleep(1)


def start_feeds():
    _binance.start()
    _poly.refresh_market()
    _poly.start()
    threading.Thread(target=_collect_prices, daemon=True).start()
    print("[dashboard] Price feeds started")


# ── existing helpers ──────────────────────────────────────────────

def read_journal_lines(n: int = 300) -> str:
    try:
        result = subprocess.run(
            ["journalctl", "--user", "-u", "polybot", "-n", str(n), "--no-pager", "-o", "short-iso"],
            capture_output=True, text=True, timeout=5,
        )
        out = result.stdout.strip()
        if result.returncode == 0 and out and out != "-- No entries --":
            return result.stdout
    except Exception:
        pass
    log_path = os.path.join(LOG_DIR, "bot.log")
    if os.path.exists(log_path):
        with open(log_path) as f:
            lines = f.readlines()
        return "".join(lines[-n:])
    return "(no log output available)"


def read_csv(filename: str) -> list:
    path = os.path.join(LOG_DIR, filename)
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def compute_stats() -> dict:
    resolutions = read_csv("resolutions.csv")
    trades = read_csv("trades.csv")
    signals = read_csv("signals.csv")

    wins = [r for r in resolutions if r.get("won") == "1"]
    losses = [r for r in resolutions if r.get("won") == "0"]
    total = len(resolutions)
    win_count = len(wins)
    loss_count = len(losses)
    wr = round(win_count / total * 100, 1) if total else 0.0

    profits = [float(r.get("profit_usd", 0)) for r in resolutions]
    total_pnl = round(sum(profits), 2)
    gross_profit = round(sum(p for p in profits if p > 0), 2)
    gross_loss = round(sum(p for p in profits if p < 0), 2)
    avg_win = round(gross_profit / win_count, 2) if win_count else 0.0
    avg_loss = round(gross_loss / loss_count, 2) if loss_count else 0.0
    profit_factor = round(gross_profit / abs(gross_loss), 2) if gross_loss else float("inf")
    best_trade = round(max(profits), 2) if profits else 0.0
    worst_trade = round(min(profits), 2) if profits else 0.0

    total_spent = sum(float(r.get("amount_spent", 0)) for r in resolutions)
    roi = round(total_pnl / total_spent * 100, 1) if total_spent else 0.0

    streak = 0
    streak_type = ""
    for r in reversed(resolutions):
        w = r.get("won") == "1"
        label = "W" if w else "L"
        if not streak_type:
            streak_type = label
        if label == streak_type:
            streak += 1
        else:
            break

    traded = [s for s in signals if s.get("traded") == "1"]
    edges = [float(s.get("edge", 0)) for s in traded if s.get("edge")]
    avg_edge = round(sum(edges) / len(edges) * 100, 1) if edges else 0.0

    skipped = [s for s in signals if s.get("traded") == "0"]
    skip_reasons = {}
    for s in skipped:
        reason = s.get("skip_reason", "unknown") or "unknown"
        skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

    today_start = int(time.time()) - (int(time.time()) % 86400)
    today_res = [r for r in resolutions if float(r.get("ts", 0)) >= today_start]
    today_pnl = round(sum(float(r.get("profit_usd", 0)) for r in today_res), 2)
    today_wins = len([r for r in today_res if r.get("won") == "1"])
    today_losses = len([r for r in today_res if r.get("won") == "0"])

    return {
        "total_trades": total,
        "wins": win_count,
        "losses": loss_count,
        "win_rate": wr,
        "total_pnl": total_pnl,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor if profit_factor != float("inf") else 999.0,
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "roi": roi,
        "streak": streak,
        "streak_type": streak_type,
        "avg_edge": avg_edge,
        "signals_total": len(signals),
        "signals_traded": len(traded),
        "signals_skipped": len(skipped),
        "skip_reasons": skip_reasons,
        "today_pnl": today_pnl,
        "today_wins": today_wins,
        "today_losses": today_losses,
        "today_trades": len(today_res),
        "open_trades": len(trades) - total,
    }


def get_prices_payload() -> dict:
    """Current prices + rolling history for the chart."""
    btc, fresh = _binance.get_price()
    up, down, age = _poly.state.get()
    with _history_lock:
        history = list(PRICE_HISTORY)
    return {
        "current": {
            "btc": btc,
            "btc_fresh": fresh,
            "btc_source": _binance.state.source,
            "up": round(up, 4),
            "down": round(down, 4),
            "poly_fresh": _poly.state.is_fresh,
            "poly_source": _poly.state.source,
        },
        "history": history,
    }


# ── HTML ──────────────────────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>PolyBot</title>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  html, body { height: 100%; overflow: hidden; }
  body { background: #0a0a0a; color: #aaa; font-family: 'SF Mono', 'Fira Code', 'Consolas', monospace; font-size: 12px; display: flex; flex-direction: column; }

  /* --- Cards --- */
  .card-grid {
    padding: 12px; border-bottom: 1px solid #222;
    display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px;
  }
  .card {
    background: #141414; border: 1px solid #222; border-radius: 6px;
    padding: 10px 12px;
  }
  .card .label { color: #666; font-size: 10px; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 4px; }
  .card .value { font-size: 18px; font-weight: bold; color: #ddd; transition: color 0.4s; }
  .card .sub { font-size: 10px; color: #555; margin-top: 2px; }
  .positive { color: #4f4 !important; }
  .negative { color: #f44 !important; }
  .neutral  { color: #fa0 !important; }

  /* --- Section headers --- */
  .section-hdr {
    padding: 8px 12px; color: #555; font-size: 10px; text-transform: uppercase;
    letter-spacing: 1px; border-bottom: 1px solid #1a1a1a; background: #0d0d0d;
  }

  /* --- Price chart --- */
  #chart-wrap {
    padding: 0 12px 12px; border-bottom: 1px solid #222; background: #0a0a0a;
  }
  #chart-legend {
    display: flex; gap: 16px; padding: 8px 0 4px; font-size: 10px; color: #666;
  }
  #chart-legend span { display: flex; align-items: center; gap: 4px; }
  #chart-legend .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  #price-chart { width: 100%; height: 220px; display: block; }

  /* --- Skip reasons --- */
  #skip-reasons { padding: 8px 12px; border-bottom: 1px solid #222; }
  #skip-reasons .reason { display: inline-block; background: #1a1a1a; border: 1px solid #282828; border-radius: 4px; padding: 3px 8px; margin: 2px 4px 2px 0; font-size: 10px; }
  #skip-reasons .reason .cnt { color: #fa0; }

  /* --- Log viewer --- */
  #log-wrap { display: flex; flex-direction: column; flex: 1; min-height: 0; }
  #log {
    flex: 1; min-height: 0; max-height: calc(100vh - 60px);
    padding: 12px; line-height: 1.6; white-space: pre-wrap; word-wrap: break-word;
    overflow-y: auto; scroll-behavior: smooth;
  }
  .tag { font-weight: bold; }
  .t-bot { color: #48f; }
  .t-signal { color: #4f4; }
  .t-skip { color: #666; }
  .t-win { color: #4f4; font-weight: bold; }
  .t-loss { color: #f44; font-weight: bold; }
  .t-error { color: #f44; }
  .t-executor { color: #fa0; }
  .t-orderbook { color: #888; }
  .t-batch { color: #8cf; }
  .t-dashboard { color: #888; }

  /* --- Log toolbar --- */
  #log-toolbar {
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 12px; background: #0d0d0d; border-bottom: 1px solid #1a1a1a;
  }
  #log-toolbar .hdr { color: #555; font-size: 10px; text-transform: uppercase; letter-spacing: 1px; }
  #refresh-btn {
    background: #222; color: #aaa; border: 1px solid #444;
    border-radius: 4px; padding: 5px 14px; font-size: 11px;
    font-family: inherit; cursor: pointer; touch-action: manipulation;
    transition: background 0.15s, color 0.15s;
  }
  #refresh-btn:hover { background: #333; color: #ddd; }
  #refresh-btn:active { background: #555; }
  #refresh-btn.loading { color: #666; pointer-events: none; }
  #refresh-status { color: #444; font-size: 10px; margin-left: 8px; }

  @media (max-width: 600px) {
    html, body { height: auto; overflow: auto; -webkit-overflow-scrolling: touch; }
    body { font-size: 11px; }
    .card-grid { grid-template-columns: repeat(2, 1fr); gap: 6px; padding: 8px; }
    .card { padding: 8px 10px; }
    .card .label { font-size: 9px; }
    .card .value { font-size: 14px; }
    .card .sub { font-size: 9px; }
    #price-chart { height: 160px; }
    #chart-wrap { padding: 0 8px 8px; }
    #chart-legend { font-size: 9px; gap: 10px; padding: 6px 0 2px; }
    #log-wrap { flex: none; min-height: 0; }
    #log {
      padding: 8px; line-height: 1.5; font-size: 10px;
      max-height: none; height: 50vh; overflow-y: auto;
      word-break: break-all;
    }
    #log-toolbar { padding: 6px 8px; }
    #refresh-btn { padding: 6px 16px; font-size: 12px; }
    .section-hdr { padding: 6px 8px; }
    #skip-reasons { padding: 6px 8px; }
    #skip-reasons .reason { font-size: 9px; padding: 2px 6px; }
  }
</style>
</head>
<body>

<!-- Live Prices -->
<div class="card-grid" id="prices">
  <div class="card"><div class="label">BTC (Binance)</div><div class="value" id="p-btc">--</div><div class="sub" id="p-btc-src">--</div></div>
  <div class="card"><div class="label">Polymarket UP</div><div class="value neutral" id="p-up">--</div><div class="sub" id="p-up-src">--</div></div>
</div>

<!-- Chart -->
<div id="chart-wrap">
  <div id="chart-legend">
    <span><span class="dot" style="background:#48f"></span> BTC (Binance)</span>
    <span><span class="dot" style="background:#fa0"></span> Polymarket UP</span>
  </div>
  <canvas id="price-chart"></canvas>
</div>

<!-- Stats -->
<div class="section-hdr">Trading Stats</div>
<div class="card-grid" id="stats">
  <div class="card"><div class="label">Win Rate</div><div class="value" id="s-wr">--</div><div class="sub" id="s-wl">-W / -L</div></div>
  <div class="card"><div class="label">Total P&L</div><div class="value" id="s-pnl">--</div><div class="sub" id="s-roi">ROI --</div></div>
  <div class="card"><div class="label">Today</div><div class="value" id="s-today-pnl">--</div><div class="sub" id="s-today-wl">-W / -L</div></div>
  <div class="card"><div class="label">Profit Factor</div><div class="value" id="s-pf">--</div><div class="sub" id="s-gp-gl">+$-- / -$--</div></div>
  <div class="card"><div class="label">Avg Win / Loss</div><div class="value" id="s-avgw">--</div><div class="sub" id="s-avgl">--</div></div>
  <div class="card"><div class="label">Best / Worst</div><div class="value" id="s-best">--</div><div class="sub" id="s-worst">--</div></div>
  <div class="card"><div class="label">Streak</div><div class="value" id="s-streak">--</div><div class="sub" id="s-open">-- open</div></div>
  <div class="card"><div class="label">Avg Edge</div><div class="value" id="s-edge">--</div><div class="sub" id="s-signals">-- signals</div></div>
</div>

<!-- Skip reasons -->
<div class="section-hdr">Skip Reasons</div>
<div id="skip-reasons">--</div>

<!-- Log -->
<div id="log-wrap">
  <div id="log-toolbar">
    <span class="hdr">Live Log</span>
    <span><button id="refresh-btn">&#x21bb; Refresh</button><span id="refresh-status"></span></span>
  </div>
  <div id="log"></div>
</div>

<script>
var MAX_LINES = 2000;
var TAG_CLASSES = {
  'bot':'t-bot','signal':'t-signal','skip':'t-skip','win':'t-win',
  'loss':'t-loss','error':'t-error','executor':'t-executor',
  'orderbook':'t-orderbook','batch':'t-batch','dashboard':'t-dashboard'
};

function classifyLine(t) {
  var l = t.toLowerCase();
  if (l.indexOf('win:')!==-1) return 't-win';
  if (l.indexOf('loss:')!==-1) return 't-loss';
  if (l.indexOf('signal')!==-1 && l.indexOf('skip')===-1) return 't-signal';
  if (l.indexOf('skip')!==-1) return 't-skip';
  if (l.indexOf('error')!==-1 || l.indexOf('failed')!==-1) return 't-error';
  if (l.indexOf('batch')!==-1) return 't-batch';
  return '';
}

function renderLine(text) {
  var div = document.createElement('div');
  var re = /\[([^\]]+)\]/g, lastIdx = 0, match, hasTag = false;
  while ((match = re.exec(text)) !== null) {
    if (match.index > lastIdx) div.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
    var span = document.createElement('span');
    span.className = 'tag ' + (TAG_CLASSES[match[1].toLowerCase()] || 't-bot');
    span.textContent = match[0];
    div.appendChild(span);
    lastIdx = re.lastIndex; hasTag = true;
  }
  if (lastIdx < text.length) div.appendChild(document.createTextNode(text.slice(lastIdx)));
  if (!hasTag) { var cls = classifyLine(text); if (cls) div.className = cls; }
  return div;
}

function pnlClass(v) { return v > 0 ? 'positive' : v < 0 ? 'negative' : ''; }

/* ── Price chart — continuous scroll + smooth splines ───────── */

var priceBuf = [];          // persistent client-side buffer
var CHART_WINDOW = 300;     // seconds visible on x-axis (5 min)
var BUFFER_MAX = 900;       // trim buffer beyond this

// Catmull-Rom spline through points (smooth, no overshoot)
function smoothLine(ctx, pts) {
  if (pts.length < 2) return;
  ctx.moveTo(pts[0][0], pts[0][1]);
  if (pts.length === 2) { ctx.lineTo(pts[1][0], pts[1][1]); return; }
  for (var i = 0; i < pts.length - 1; i++) {
    var p0 = pts[Math.max(0, i - 1)];
    var p1 = pts[i];
    var p2 = pts[i + 1];
    var p3 = pts[Math.min(pts.length - 1, i + 2)];
    var t = 0.25;
    ctx.bezierCurveTo(
      p1[0] + (p2[0] - p0[0]) * t, p1[1] + (p2[1] - p0[1]) * t,
      p2[0] - (p3[0] - p1[0]) * t, p2[1] - (p3[1] - p1[1]) * t,
      p2[0], p2[1]);
  }
}

// Merge server history into local buffer (deduplicate by ts)
function mergeHistory(serverData) {
  if (!serverData || serverData.length === 0) return;
  var lastTs = priceBuf.length > 0 ? priceBuf[priceBuf.length - 1].ts : 0;
  for (var i = 0; i < serverData.length; i++) {
    if (serverData[i].ts > lastTs) {
      priceBuf.push(serverData[i]);
      lastTs = serverData[i].ts;
    }
  }
  if (priceBuf.length > BUFFER_MAX) priceBuf = priceBuf.slice(priceBuf.length - BUFFER_MAX);
}

// Smoothly animated Y-axis ranges (prevent jarring rescales)
var smoothBtcMin = 0, smoothBtcMax = 0, smoothPolyMin = 0, smoothPolyMax = 0;
var rangesInit = false;
var RANGE_LERP = 0.08; // how fast axes adapt (0=frozen, 1=instant)

function renderFrame() {
  var canvas = document.getElementById('price-chart');
  var dpr = window.devicePixelRatio || 1;
  var rect = canvas.parentElement.getBoundingClientRect();
  var W = rect.width, H = parseInt(getComputedStyle(canvas).height) || 220;

  // Only resize canvas when dimensions actually change (avoids flicker)
  if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
    canvas.width = W * dpr; canvas.height = H * dpr;
    canvas.style.width = W + 'px'; canvas.style.height = H + 'px';
  }
  var ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  // Visible window: right edge = now, left edge = now - CHART_WINDOW
  var nowTs = Date.now() / 1000;
  var tsMax = nowTs;
  var tsMin = nowTs - CHART_WINDOW;

  // Filter visible points
  var vis = [];
  for (var i = 0; i < priceBuf.length; i++) {
    if (priceBuf[i].ts >= tsMin - 5 && priceBuf[i].ts <= tsMax + 1) vis.push(priceBuf[i]);
  }

  if (vis.length < 2) {
    ctx.fillStyle = '#333'; ctx.font = '12px monospace'; ctx.textAlign = 'center';
    ctx.fillText('Waiting for price data\u2026', W / 2, H / 2);
    requestAnimationFrame(renderFrame);
    return;
  }

  var pad = { top: 12, bottom: 28, left: 72, right: 62 };
  var cw = W - pad.left - pad.right;
  var ch = H - pad.top - pad.bottom;
  var tsRange = tsMax - tsMin || 1;

  // Compute target Y ranges
  var tBtcMin = Infinity, tBtcMax = -Infinity;
  var tPolyMin = Infinity, tPolyMax = -Infinity;
  var hasUp = false;
  for (var i = 0; i < vis.length; i++) {
    if (vis[i].btc < tBtcMin) tBtcMin = vis[i].btc;
    if (vis[i].btc > tBtcMax) tBtcMax = vis[i].btc;
    if (vis[i].up != null) {
      hasUp = true;
      if (vis[i].up < tPolyMin) tPolyMin = vis[i].up;
      if (vis[i].up > tPolyMax) tPolyMax = vis[i].up;
    }
  }
  var btcPadV = (tBtcMax - tBtcMin) * 0.15 || 10;
  tBtcMin -= btcPadV; tBtcMax += btcPadV;
  if (!hasUp) { tPolyMin = 0; tPolyMax = 1; }
  else {
    var polyPadV = (tPolyMax - tPolyMin) * 0.2 || 0.05;
    tPolyMin = Math.max(0, tPolyMin - polyPadV);
    tPolyMax = Math.min(1, tPolyMax + polyPadV);
  }

  // Smooth-lerp the axis ranges
  if (!rangesInit) {
    smoothBtcMin = tBtcMin; smoothBtcMax = tBtcMax;
    smoothPolyMin = tPolyMin; smoothPolyMax = tPolyMax;
    rangesInit = true;
  } else {
    smoothBtcMin += (tBtcMin - smoothBtcMin) * RANGE_LERP;
    smoothBtcMax += (tBtcMax - smoothBtcMax) * RANGE_LERP;
    smoothPolyMin += (tPolyMin - smoothPolyMin) * RANGE_LERP;
    smoothPolyMax += (tPolyMax - smoothPolyMax) * RANGE_LERP;
  }

  function xPos(ts) { return pad.left + (ts - tsMin) / tsRange * cw; }
  function yBtc(v) { var r = smoothBtcMax - smoothBtcMin || 1; return pad.top + (1 - (v - smoothBtcMin) / r) * ch; }
  function yPoly(v) { var r = smoothPolyMax - smoothPolyMin || 1; return pad.top + (1 - (v - smoothPolyMin) / r) * ch; }

  // Grid
  ctx.strokeStyle = '#1a1a1a'; ctx.lineWidth = 1;
  for (var g = 0; g <= 4; g++) {
    var gy = pad.top + (g / 4) * ch;
    ctx.beginPath(); ctx.moveTo(pad.left, gy); ctx.lineTo(W - pad.right, gy); ctx.stroke();
  }

  // Time labels — continuous scroll
  ctx.fillStyle = '#444'; ctx.font = '10px monospace'; ctx.textAlign = 'center';
  var step = 60; // label every 60s
  var firstLabel = Math.ceil(tsMin / step) * step;
  for (var ts = firstLabel; ts <= tsMax; ts += step) {
    var d = new Date(ts * 1000);
    var label = ('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2)+':'+('0'+d.getSeconds()).slice(-2);
    var tx = xPos(ts);
    ctx.fillText(label, tx, H - 6);
    ctx.strokeStyle = '#151515'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(tx, pad.top); ctx.lineTo(tx, pad.top + ch); ctx.stroke();
  }

  // Left Y (BTC)
  ctx.fillStyle = '#48f'; ctx.font = '10px monospace'; ctx.textAlign = 'right';
  for (var g = 0; g <= 4; g++) {
    var val = smoothBtcMax - (g / 4) * (smoothBtcMax - smoothBtcMin);
    ctx.fillText('$' + val.toFixed(0), pad.left - 6, pad.top + (g / 4) * ch + 3);
  }
  // Right Y (Poly)
  ctx.fillStyle = '#fa0'; ctx.textAlign = 'left';
  for (var g = 0; g <= 4; g++) {
    var val = smoothPolyMax - (g / 4) * (smoothPolyMax - smoothPolyMin);
    ctx.fillText(val.toFixed(2), W - pad.right + 6, pad.top + (g / 4) * ch + 3);
  }

  // Build screen-space point arrays
  var btcPts = [], upPts = [];
  for (var i = 0; i < vis.length; i++) {
    btcPts.push([xPos(vis[i].ts), yBtc(vis[i].btc)]);
    if (vis[i].up != null) upPts.push([xPos(vis[i].ts), yPoly(vis[i].up)]);
  }

  // BTC line
  if (btcPts.length >= 2) {
    ctx.beginPath(); ctx.strokeStyle = '#48f'; ctx.lineWidth = 1.5;
    smoothLine(ctx, btcPts); ctx.stroke();
  }
  // Poly UP line
  if (upPts.length >= 2) {
    ctx.beginPath(); ctx.strokeStyle = '#fa0'; ctx.lineWidth = 1.5;
    smoothLine(ctx, upPts); ctx.stroke();
  }

  // Pulsing dot on latest value
  var pulse = 0.5 + 0.5 * Math.sin(Date.now() / 400);
  if (btcPts.length > 0) {
    var lb = btcPts[btcPts.length - 1];
    ctx.beginPath(); ctx.arc(lb[0], lb[1], 3 + pulse * 2, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(68,136,255,' + (0.15 + pulse * 0.15) + ')'; ctx.fill();
    ctx.beginPath(); ctx.arc(lb[0], lb[1], 2.5, 0, Math.PI * 2);
    ctx.fillStyle = '#48f'; ctx.fill();
  }
  if (upPts.length > 0) {
    var lu = upPts[upPts.length - 1];
    ctx.beginPath(); ctx.arc(lu[0], lu[1], 3 + pulse * 2, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(255,170,0,' + (0.15 + pulse * 0.15) + ')'; ctx.fill();
    ctx.beginPath(); ctx.arc(lu[0], lu[1], 2.5, 0, Math.PI * 2);
    ctx.fillStyle = '#fa0'; ctx.fill();
  }

  requestAnimationFrame(renderFrame);
}

// Start the render loop once
requestAnimationFrame(renderFrame);

/* ── Price cards ────────────────────────────────────────────── */

function updatePrices() {
  fetch('/api/prices').then(function(r) { return r.json(); }).then(function(d) {
    var c = d.current;
    document.getElementById('p-btc').textContent = c.btc > 0 ? '$' + c.btc.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}) : '--';
    document.getElementById('p-btc-src').textContent = c.btc_fresh ? c.btc_source + ' \u2713' : 'stale';
    document.getElementById('p-up').textContent = c.up > 0 ? c.up.toFixed(4) : '--';
    document.getElementById('p-up-src').textContent = c.poly_fresh ? c.poly_source + ' \u2713' : 'stale';
    mergeHistory(d.history);
  }).catch(function() {});
}

/* ── Stats ──────────────────────────────────────────────────── */

function updateStats() {
  fetch('/api/stats').then(function(r){return r.json();}).then(function(s) {
    var wr = document.getElementById('s-wr');
    wr.textContent = s.win_rate + '%';
    wr.className = 'value ' + (s.win_rate >= 50 ? 'positive' : 'negative');
    document.getElementById('s-wl').textContent = s.wins + 'W / ' + s.losses + 'L (' + s.total_trades + ')';

    var pnl = document.getElementById('s-pnl');
    pnl.textContent = (s.total_pnl >= 0 ? '+' : '') + '$' + s.total_pnl.toFixed(2);
    pnl.className = 'value ' + pnlClass(s.total_pnl);
    document.getElementById('s-roi').textContent = 'ROI ' + s.roi + '%';

    var tp = document.getElementById('s-today-pnl');
    tp.textContent = (s.today_pnl >= 0 ? '+' : '') + '$' + s.today_pnl.toFixed(2);
    tp.className = 'value ' + pnlClass(s.today_pnl);
    document.getElementById('s-today-wl').textContent = s.today_wins + 'W / ' + s.today_losses + 'L (' + s.today_trades + ')';

    document.getElementById('s-pf').textContent = s.profit_factor >= 999 ? '\u221e' : s.profit_factor.toFixed(2);
    document.getElementById('s-gp-gl').textContent = '+$' + s.gross_profit.toFixed(2) + ' / -$' + Math.abs(s.gross_loss).toFixed(2);

    var aw = document.getElementById('s-avgw');
    aw.textContent = '+$' + s.avg_win.toFixed(2);
    aw.className = 'value positive';
    document.getElementById('s-avgl').textContent = 'Avg loss: -$' + Math.abs(s.avg_loss).toFixed(2);

    var best = document.getElementById('s-best');
    best.textContent = '+$' + s.best_trade.toFixed(2);
    best.className = 'value positive';
    document.getElementById('s-worst').textContent = 'Worst: -$' + Math.abs(s.worst_trade).toFixed(2);

    var sk = document.getElementById('s-streak');
    sk.textContent = s.streak + s.streak_type;
    sk.className = 'value ' + (s.streak_type === 'W' ? 'positive' : s.streak_type === 'L' ? 'negative' : '');
    document.getElementById('s-open').textContent = s.open_trades + ' open';

    document.getElementById('s-edge').textContent = s.avg_edge + '%';
    document.getElementById('s-signals').textContent = s.signals_traded + ' traded / ' + s.signals_skipped + ' skipped';

    var sr = document.getElementById('skip-reasons');
    var reasons = s.skip_reasons || {};
    var keys = Object.keys(reasons).sort(function(a,b){return reasons[b]-reasons[a];});
    if (keys.length === 0) { sr.textContent = 'none'; return; }
    sr.textContent = '';
    for (var i = 0; i < keys.length; i++) {
      var sp = document.createElement('span');
      sp.className = 'reason';
      sp.textContent = keys[i] + ' ';
      var cnt = document.createElement('span');
      cnt.className = 'cnt';
      cnt.textContent = reasons[keys[i]];
      sp.appendChild(cnt);
      sr.appendChild(sp);
    }
  });
}

function updateLog() {
  fetch('/api/log').then(function(r){return r.text();}).then(function(text) {
    var lines = text.split('\n');
    var log = document.getElementById('log');
    var wasAtBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 50;
    log.textContent = '';
    for (var i = 0; i < lines.length; i++) { if (lines[i]) log.appendChild(renderLine(lines[i])); }
    while (log.childNodes.length > MAX_LINES) log.removeChild(log.firstChild);
    if (wasAtBottom) log.scrollTop = log.scrollHeight;
  });
}

function updateAll() { updatePrices(); updateStats(); updateLog(); }

document.getElementById('refresh-btn').addEventListener('click', function() {
  var btn = this;
  btn.classList.add('loading');
  btn.textContent = '\u21bb Loading\u2026';
  updateAll();
  setTimeout(function() {
    btn.classList.remove('loading');
    btn.textContent = '\u21bb Refresh';
    var log = document.getElementById('log');
    log.scrollTop = log.scrollHeight;
    var now = new Date();
    document.getElementById('refresh-status').textContent = 'updated ' + now.toLocaleTimeString();
  }, 400);
});

// Prices fetch fast (1s) — chart renders continuously via rAF
updatePrices();
setInterval(updatePrices, 1000);
// Stats + log update slower (5s)
updateStats(); updateLog();
setInterval(function() { updateStats(); updateLog(); }, 5000);
</script>
</body>
</html>"""


# ── HTTP server ───────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML.encode())
        elif self.path == "/api/log":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(read_journal_lines(300).encode())
        elif self.path == "/api/stats":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(json.dumps(compute_stats()).encode())
        elif self.path == "/api/prices":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(json.dumps(get_prices_payload()).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    start_feeds()
    server = HTTPServer((HOST, PORT), Handler)
    print(f"[dashboard] http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] Stopped.")
