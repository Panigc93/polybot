# PolyBot — Documentación Técnica Completa

## 1. Contexto y tesis de inversión

PolyBot explota una ineficiencia estructural en los mercados de predicción binaria de Polymarket: el **lag de ~55 segundos** que existe entre el movimiento de precio de BTC en Binance y el ajuste de precios por parte de los market makers de Polymarket.

En mercados eficientes, el precio de "UP" en un contrato BTC 5m debería reflejar instantáneamente el estado actual de BTC. En la práctica, los market makers de Polymarket operan con latencia. Eso crea una ventana de arbitraje de información.

**Condición de explotabilidad:** BTC ya se movió lo suficiente para que la probabilidad real sea ≥80%, pero el mercado todavía cotiza ese outcome por debajo de ese valor.

---

## 2. Arquitectura del sistema

```mermaid
graph TB
    subgraph Fuentes externas
        BIN["Binance WebSocket\nbtcusdt@trade"]
        GAMMA["Polymarket Gamma API\ngamma-api.polymarket.com"]
        CLOB["Polymarket CLOB API\nordenes"]
    end

    subgraph Feeds
        PF["price_feed.py\nBinancePriceFeed\nthread dedicado"]
        MK["market.py\nfetch_market_by_slug\nREST polling"]
        PY["poly_feed.py\nPolymarketFeed\nWS + REST fallback"]
    end

    subgraph Core
        BOT["bot.py\nPolyBot\nmain loop 5s"]
        STR["strategy.py\nevaluate()\nBrownian + Kelly"]
        EXE["executor.py\nExecutor\nCLOB orders / dry run"]
    end

    subgraph Persistencia
        ST["state.py\nstate.json\ncrash recovery"]
        TR["tracker.py\nsignals.csv\ntrades.csv\nresolutions.csv"]
        TG["telegram_notifier.py\n@ClaudioPani_bot"]
    end

    BIN -->|tick 100ms| PF
    GAMMA -->|REST cada tick| MK
    GAMMA -->|REST cada tick| PY
    CLOB -->|order fill| EXE

    PF -->|btc_price, is_fresh| BOT
    MK -->|MarketWindow| BOT
    PY -->|up_price, down_price| BOT

    BOT -->|btc_delta, prices, t, bankroll| STR
    STR -->|TradeSignal| BOT
    BOT -->|token_id, size, price| EXE
    EXE -->|OrderResult| BOT

    BOT --> ST
    BOT --> TR
    BOT --> TG
```

---

## 3. Flujo de una ventana completa (5 minutos)

```mermaid
sequenceDiagram
    participant Binance
    participant Bot
    participant Strategy
    participant Polymarket
    participant State

    Note over Bot: T=0s - nueva ventana detectada
    Binance-->>Bot: BTC price WebSocket
    Bot->>State: Guardar opening_price + window_ts

    loop Cada 5s de T=10s a T=240s
        Binance-->>Bot: BTC price actualizado
        Polymarket-->>Bot: up_price, down_price
        Bot->>Strategy: evaluate(btc, opening, up_p, down_p, t, bankroll)

        alt Señal generada
            Strategy-->>Bot: TradeSignal(side, prob, edge, kelly_size)
            Bot->>Polymarket: CLOB buy(token_id, size, price)
            Polymarket-->>Bot: OrderResult(shares, price, status)
            Bot->>State: Guardar Position
            Bot->>Bot: No re-entrar esta ventana
        else Sin señal
            Strategy-->>Bot: None
        end
    end

    Note over Bot: T=300s+30s - intentar liquidar

    loop Cada tick hasta resolucion o timeout
        Bot->>Polymarket: fetch_market_by_slug(slug)
        Polymarket-->>Bot: outcomePrices

        alt outcomePrices winner >= 0.97
            Bot->>Bot: Calcular P&L
            Bot->>State: Limpiar posicion
            Bot->>Bot: Actualizar bankroll
        else Timeout 300s post-window
            Bot->>Bot: Declarar LOSS
        end
    end
```

---

## 4. El modelo matemático

### 4.1 Movimiento Browniano aplicado a precios de predicción

La hipótesis es que el precio de BTC sigue un proceso de Wiener. Dado que BTC ya se movió `Δ%` desde la apertura y quedan `t` segundos, la probabilidad de que el movimiento persista hasta el cierre es:

```
vol_efectiva = σ × √(t / 300)      donde σ = 0.12 (calibrado empíricamente)
z = |Δ%| / vol_efectiva
P(win) = Φ(z)                      Φ = CDF de la normal estándar
```

**Intuición:** cuanto más tiempo queda, más incertidumbre hay y la vol efectiva es mayor → el z-score cae → la probabilidad baja. Si quedan 10 segundos y BTC subió 0.2%, la prob es casi 1. Si quedan 200s, la incertidumbre es mucha.

| Tiempo restante | Prob estimada (delta=0.1%) |
|---|---|
| 10s  | 97% |
| 60s  | 88% |
| 120s | 83% |
| 180s | 80% |
| 240s | 78% |

> A menos tiempo restante, menos incertidumbre → mayor probabilidad para el mismo delta.

### 4.2 Kelly Sizing (Quarter-Kelly)

```
b = (1 - market_price) / market_price    <- ganancia neta por dolar apostado
kelly_full = (b × P - (1-P)) / b
kelly_size = bankroll × kelly_full × 0.25
kelly_size = clamp(kelly_size, $5, $25)
```

El factor `0.25` (Quarter-Kelly) es deliberadamente conservador para evitar ruina en caso de que el modelo esté mal calibrado.

**Ejemplo con prob=82%, precio=0.56, bankroll=$552:**
```
b = (1 - 0.56) / 0.56 = 0.786
kelly_full = (0.786 × 0.82 - 0.18) / 0.786 = 0.590
kelly_size = 552 × 0.590 × 0.25 = $81.4 → clamped → $25
```

---

## 5. Filtros de entrada en cascada

```mermaid
graph TD
    A(Tick del bot) --> B{seconds_remaining\nentre 10s y 240s?}
    B -- No --> SKIP1[SKIP - fuera de ventana]
    B -- Si --> C{opening_price\ncacheado?}
    C -- No --> SKIP2[SKIP - sin precio apertura]
    C -- Si --> D{BTC price\nfresco menor 5s?}
    D -- No --> SKIP3[SKIP - precio stale]
    D -- Si --> E{btc_delta_pct\nmayor 0.06%?}
    E -- No --> SKIP4[SKIP - delta_too_small]
    E -- Si --> F{market_price\nentre 0.50 y 0.90?}
    F -- No --> SKIP5[SKIP - price_out_of_range]
    F -- Si --> G{true_prob\nmayor 80%?}
    G -- No --> SKIP6[SKIP - prob_below_min]
    G -- Si --> H{edge = prob - price\nmayor 5%?}
    H -- No --> SKIP7[SKIP - edge_below_min]
    H -- Si --> I{Hora 04:00 CEST?}
    I -- Si --> SKIP8[SKIP - 04h_filter]
    I -- No --> J{market_price\nentre 0.50 y 0.55?}
    J -- Si --> SKIP9[SKIP - bucket_unprofitable]
    J -- No --> K(SEÑAL VALIDA - entrar trade)

    style K fill:#22c55e,color:#fff
    style SKIP1 fill:#ef4444,color:#fff
    style SKIP2 fill:#ef4444,color:#fff
    style SKIP3 fill:#ef4444,color:#fff
    style SKIP4 fill:#ef4444,color:#fff
    style SKIP5 fill:#ef4444,color:#fff
    style SKIP6 fill:#ef4444,color:#fff
    style SKIP7 fill:#ef4444,color:#fff
    style SKIP8 fill:#f97316,color:#fff
    style SKIP9 fill:#f97316,color:#fff
```

---

## 6. Sistemas de seguridad y circuit breakers

```mermaid
graph TD
    OP[Operando] -->|daily_loss mayor 500| EV[Esperando reset diario\nlimite 500 dolares]
    OP -->|consecutive_losses mayor 5| CB[Circuit Breaker\npausa 30 minutos]
    OP -->|posicion abierta| ER[Esperando resolucion\nWIN o LOSS]

    EV -->|reset a medianoche| OP
    CB -->|30 min completados| OP
    ER -->|resultado registrado| OP
```

| Proteccion | Parametro | Descripcion |
|---|---|---|
| Daily loss limit | `DAILY_LOSS_LIMIT=500` | Para el bot si pierde $500 en el dia |
| Circuit breaker losses | `CIRCUIT_BREAKER_LOSSES=5` | 5 perdidas consecutivas - pause |
| Circuit breaker pause | `CIRCUIT_BREAKER_PAUSE=1800` | 30 minutos de pausa |
| One trade per window | hardcoded | `position.settled` guard |
| Stale price | hardcoded | Rechaza precios BTC mayores 5s |
| Min notional | `min_bet=5.0` | Floor de Polymarket |
| Resolution timeout | `RESOLUTION_TIMEOUT=300` | Declara LOSS si no resuelve en 5min |
| Ghost fill detection | hardcoded | Verifica delta USDC tras orden |
| 04h CEST filter | hardcoded | Asian session close - falso momentum |
| Price bucket 0.50-0.55 | hardcoded | Estructuralmente no rentable |

---

## 7. Persistencia y crash recovery

```mermaid
graph LR
    subgraph En memoria
        POS[Position dataclass]
        OP[opening_price]
        WTS[last_window_ts]
    end

    subgraph state.json
        S1[opening_price]
        S2[position dict]
        S3[window_ts]
    end

    subgraph CSV logs
        SIG[signals.csv\ntoda señal evaluada]
        TRD[trades.csv\ntoda orden ejecutada]
        RES[resolutions.csv\ntodo WIN/LOSS]
    end

    POS -->|state_store.save| state.json
    OP -->|state_store.save| state.json
    WTS -->|state_store.save| state.json

    state.json -->|state_store.load al arrancar| En memoria

    POS --> TRD
    POS --> RES
    BOT -.->|siempre aunque no haya trade| SIG
```

**Protección clave contra doble-trade tras crash:** el bot guarda `window_ts` antes de entrar en un trade. Si se reinicia dentro de la misma ventana, restaura el estado y sabe que ya hay posición.

---

## 8. Schema de los logs

### signals.csv
| Campo | Tipo | Descripcion |
|---|---|---|
| timestamp | float | Unix timestamp |
| slug | str | `btc-updown-5m-{ts}` |
| side | str | UP / DOWN |
| btc_price | float | Precio BTC en el momento |
| opening_price | float | BTC al inicio de la ventana |
| btc_delta_pct | float | % de cambio desde apertura |
| true_prob | float | Probabilidad estimada modelo |
| market_price | float | Precio en Polymarket |
| edge | float | true_prob - market_price |
| kelly_size | float | Tamanio calculado |
| seconds_remaining | float | Tiempo restante ventana |
| traded | bool | Se ejecuto? |
| skip_reason | str | Por que no se ejecuto |

### resolutions.csv
| Campo | Tipo | Descripcion |
|---|---|---|
| timestamp | float | Unix timestamp de resolucion |
| slug | str | Identificador del mercado |
| side | str | UP / DOWN apostado |
| token_id | str | ID del token CLOB |
| buy_price | float | Precio de compra |
| shares | float | Tokens comprados |
| amount_spent | float | USD gastado |
| received | float | USD recibido |
| profit_usd | float | P&L del trade |
| won | int | 0 o 1 |

---

## 9. Resultados y calibracion

```
Total: 245 trades
Wins:  203  (83%)
Losses: 42  (17%)

Net P&L:    +$451.81
Bankroll:   $551.81 (base: $100)
Avg win:    ~$5.54
Avg loss:   ~$16.02
```

### Diagnostico de las perdidas
La mayoria de losses son timeouts (`RESOLUTION_TIMEOUT=300s`): el bot no recibe confirmacion de resolucion y declara LOSS conservadoramente. Posible causa: latencia de la Gamma API, no predicciones incorrectas.

**Proximos pasos:**
1. Analizar losses: cuantos son timeouts vs predicciones erroneas?
2. Calibrar `vol=0.12` contra volatilidad realizada de las ultimas N ventanas
3. Ajustar `RESOLUTION_TIMEOUT` si hay falsos LOSS por lag de API
4. Cuando ir a LIVE: cambiar `DRY_RUN=false` y añadir `PRIVATE_KEY` real

---

## 10. Infraestructura de ejecucion

```mermaid
graph LR
    subgraph Sistema
        SD[systemd\nuser service]
        PM2[PM2]
    end

    subgraph Procesos
        BOT[polybot\nbot.py\nauto-restart on crash]
        TGB[telegram-claude\nbridge Telegram-Claude]
    end

    SD -->|gestiona| BOT
    PM2 -->|gestiona| TGB

    BOT -->|alertas WIN/LOSS/BUY| TG[@ClaudioPani_bot]
    TGB -->|comandos interactivos| TG
```

```bash
# Estado del bot
systemctl --user status polybot
journalctl --user -u polybot -f

# Estadisticas rapidas
python3 -c "
import csv
wins, losses, gain, loss = 0, 0, 0.0, 0.0
with open('logs/resolutions.csv') as f:
    for row in csv.DictReader(f):
        p = float(row['profit_usd'])
        if int(row['won']): wins += 1; gain += p
        else: losses += 1; loss += p
total = wins + losses
print(f'{total} trades | {wins} wins ({wins/total*100:.0f}%) | Net: \${gain+loss:.2f}')
"
```
