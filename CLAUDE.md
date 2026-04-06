# PolyBot — Contexto para Claude Code

## Qué es esto

Bot de trading ficticio (DRY RUN) que opera mercados de predicción BTC Up/Down en Polymarket.
Detecta cuando BTC se mueve en Binance pero Polymarket aún no ha ajustado precio (~55s de lag de market makers).
Entra en la dirección correcta y cobra cuando el mercado resuelve.

**No hay dinero real en juego todavía.**

---

## Cómo funciona

- Cada 5 minutos hay un mercado nuevo: "¿BTC sube o baja en los próximos 5 minutos?"
- El bot observa el movimiento real de BTC en Binance
- Si BTC ya se ha movido significativamente pero el mercado de Polymarket no lo refleja aún → hay edge
- Señal de entrada: `model_prob ≥ 80%` Y `edge (prob - precio_mercado) ≥ 5%`
- El modelo usa movimiento browniano con vol=0.12 y calcula probabilidad vía CDF normal
- Sizing: Quarter-Kelly, entre $5 y $25 por trade
- Hold hasta resolución, sin stops

**Por qué funciona:** los market makers de Polymarket tardan ~55s en ajustar precios. En ese hueco, el precio de mercado no refleja la realidad de Binance. Ahí está el edge.

---

## Estructura de archivos

```
polybot/
├── bot.py              # Main loop (tick cada 5s)
├── strategy.py         # Modelo Brownian motion + Kelly sizing
├── executor.py         # Órdenes CLOB (en dry run: simula)
├── market.py           # Gamma API — descubre mercados activos
├── price_feed.py       # WebSocket Binance — precio BTC en tiempo real
├── state.py            # Persiste posición a state.json
├── tracker.py          # CSV logs en logs/
├── telegram_notifier.py
├── analyze.py          # Monte Carlo + análisis de logs
├── watchdog.sh         # DEPRECATED — reemplazado por systemd
├── .env                # Config con credenciales reales
└── logs/
    ├── bot.log
    ├── signals.csv
    ├── trades.csv
    └── resolutions.csv
```

---

## Parámetros clave (.env)

```
DRY_RUN=true
PERIOD_MINUTES=5
DAILY_LOSS_LIMIT=500.0
CIRCUIT_BREAKER_LOSSES=5
CIRCUIT_BREAKER_PAUSE=1800
TICK_INTERVAL=5.0
RESOLUTION_TIMEOUT=300
TELEGRAM_BOT_TOKEN=configurado
TELEGRAM_CHAT_ID=configurado
```

---

## Estado del proceso

El bot corre como **servicio systemd** (no como proceso manual):

```bash
systemctl --user status polybot       # ver estado
systemctl --user restart polybot      # reiniciar
systemctl --user stop polybot         # parar
journalctl --user -u polybot -f       # logs en tiempo real
```

El bot de Telegram (puente Claude ↔ Telegram) corre con **PM2**:

```bash
pm2 status                            # ver estado
pm2 restart telegram-claude           # reiniciar
pm2 logs telegram-claude              # logs
```

Ambos arrancan automáticamente al iniciar el sistema.

---

## Resultados (actualizado 2026-04-06)

- **245 trades | 203 wins (83%) | 42 losses**
- Ganado: ~$1,125 ficticio
- Perdido: ~$673 ficticio
- **Net: +$451.81** sobre $100 iniciales (bankroll: ~$551.81)

---

## Bugs resueltos

- **Double-trade**: guard cambiado a `not position.settled`
- **opening_price None**: se cachea en `self.opening_price` en el bot, no en `MarketWindow` (que se recrea cada tick)
- **executor dry_run precio**: usa precio real del mercado pasado como parámetro
- **_settle dry_run**: consulta Gamma API para outcome real (`outcomePrices=['1','0']` = resuelto)

---

## Ver resultados rápido

```bash
# Resumen de trades
grep -E "WIN:|LOSS:" logs/bot.log | python3 -c "
import sys, re
wins, losses, gain, loss = 0, 0, 0.0, 0.0
for line in sys.stdin:
    m = re.search(r'\\\$[\d.]+ → \\\$([\d.]+) \(([+-][\d.]+)\)', line)
    if m:
        delta = float(m.group(2))
        if 'WIN:' in line: wins += 1; gain += delta
        else: losses += 1; loss += delta
total = wins + losses
print(f'{total} trades | {wins} wins ({wins/total*100:.0f}%) | {losses} losses | Net: +\${gain+loss:.2f}')
"

# Últimos movimientos
tail -20 logs/bot.log
```

---

## Próximos pasos

1. Acumular ~50 trades para calibrar vol=0.12 vs volatilidad real de BTC
2. Analizar los 3 losses: ¿timeout real o mercado que fue en contra?
3. Cuando se quiera ir live: cambiar `DRY_RUN=false` y añadir `PRIVATE_KEY` real en `.env`
4. Considerar ajustar `RESOLUTION_TIMEOUT` (actualmente 300s)

---

## Telegram

- Las alertas de trades (WIN/LOSS/BUY) las manda directamente `bot.py` via `telegram_notifier.py`
- El bot interactivo (responde mensajes, tiene GSD, pause, etc.) es el proyecto `~/claude-telegram-gsd`
- Bot: `@ClaudioPani_bot`
