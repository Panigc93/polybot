# SPEC: Efficiency Ratio + Filtro Combinado Delta x Eff

## Problema

El bot pierde dinero en mercados choppy. El 08/04/2026 (peor dia: 71% WR, -$48 PnL) el 61% de los losses fueron por mean reversion: BTC zigzaguea, el bot ve un delta positivo y entra, pero BTC se da la vuelta antes de que cierre la ventana.

El modelo Brownian motion solo ve el desplazamiento neto (delta) pero no sabe si BTC llego ahi en linea recta o dando bandazos. Esa informacion se pierde porque `price_feed.py` solo guarda el ultimo precio.

## Evidencia (backtest sobre 448 trades)

| Eff Ratio | WR | Avg PnL/trade |
|-----------|-----|---------------|
| 0.80-1.00 | 97% | +$6.52 |
| 0.60-0.80 | 92% | +$3.52 |
| 0.40-0.60 | 85% | +$2.66 |
| 0.20-0.40 | 74% | -$0.45 |
| 0.00-0.20 | 74% | +$0.68 |

Celda mas toxica: **delta 0.06-0.10 + eff 0.20-0.40** = 75 trades, 67% WR, -$193.60.

Mejor filtro combinado encontrado: **delta<0.12 & eff<0.40** elimina 206 trades que pierden $129, dejando 242 trades con 86% WR y $791 PnL (+20% vs actual).

## Que es el Efficiency Ratio

```
efficiency_ratio = |precio_final - precio_inicial| / suma(|cambio_tick_a_tick|)
```

- 1.0 = movimiento perfectamente direccional (A -> B en linea recta)
- 0.0 = BTC recorrio mucha distancia pero acabo donde empezo (choppy)

## Cambios necesarios

### 1. Buffer de ticks en `price_feed.py`

Guardar los ticks recientes en un buffer circular (deque) con timestamp y precio.

```python
from collections import deque

class BinancePriceFeed:
    def __init__(self):
        # ... existente ...
        self.tick_buffer = deque(maxlen=600)  # ~5-10 min de ticks a 1/s
```

Cada vez que llega un tick (WS o REST), ademas de actualizar `self.state`, append al buffer:

```python
self.tick_buffer.append((time.time(), price))
```

Exponer dos metodos nuevos:

```python
def get_efficiency_ratio(self, since_ts: float) -> float:
    """Calcula eff ratio de los ticks desde since_ts hasta ahora."""
    ticks = [(ts, p) for ts, p in self.tick_buffer if ts >= since_ts]
    if len(ticks) < 2:
        return 1.0  # sin datos, no filtrar
    net = abs(ticks[-1][1] - ticks[0][1])
    path = sum(abs(ticks[i][1] - ticks[i-1][1]) for i in range(1, len(ticks)))
    return net / path if path > 0 else 1.0

def get_realized_vol(self, lookback_seconds: float = 3600) -> float:
    """Vol anualizada desde los ticks de los ultimos N segundos."""
    import math, statistics
    cutoff = time.time() - lookback_seconds
    ticks = [(ts, p) for ts, p in self.tick_buffer if ts >= cutoff]
    if len(ticks) < 10:
        return 0.12  # fallback
    # Log returns entre ticks separados ~5s (agrupar para evitar ruido)
    BUCKET = 5.0
    bucketed = []
    bucket_start = ticks[0][0]
    for ts, p in ticks:
        if ts - bucket_start >= BUCKET:
            bucketed.append(p)
            bucket_start = ts
    if len(bucketed) < 10:
        return 0.12
    log_rets = [math.log(bucketed[i]/bucketed[i-1]) for i in range(1, len(bucketed))]
    std = statistics.stdev(log_rets)
    periods_per_year = 365.25 * 24 * 3600 / BUCKET
    return std * math.sqrt(periods_per_year)
```

### 2. Filtro combinado en `strategy.py`

Nuevo parametro en `StrategyConfig`:

```python
@dataclass
class StrategyConfig:
    # ... existentes ...
    min_eff_ratio: float = 0.40       # umbral eff ratio
    max_delta_for_eff_filter: float = 0.12  # solo aplicar filtro eff si delta < este valor
```

En `evaluate()`, despues de calcular `btc_delta_pct` y antes de generar la senal:

```python
def evaluate(
    ...,
    efficiency_ratio: float = None,  # nuevo parametro
) -> Optional[TradeSignal]:
    ...
    # Filtro combinado: delta bajo + camino erratico = no entrar
    if efficiency_ratio is not None:
        if abs(btc_delta_pct) < config.max_delta_for_eff_filter:
            if efficiency_ratio < config.min_eff_ratio:
                return None
    ...
```

Anadir el mismo check en `get_skip_reason()` para que se loguee:

```python
if efficiency_ratio is not None:
    if abs(btc_delta_pct) < max_delta_for_eff_filter and efficiency_ratio < min_eff_ratio:
        return "low_eff_ratio"
```

### 3. Pasar el eff ratio desde `bot.py`

En `_tick()`, calcular el eff ratio de la ventana actual antes de llamar a `evaluate()`:

```python
# Calcular efficiency ratio de la ventana actual
eff_ratio = self.feed.get_efficiency_ratio(since_ts=market.window_start)

signal = evaluate(
    ...,
    efficiency_ratio=eff_ratio,
)
```

### 4. Pasar el realized vol (ya preparado)

`evaluate()` ya acepta `realized_vol` como parametro pero el bot pasa `None`. Conectar:

```python
realized_vol = self.feed.get_realized_vol(lookback_seconds=3600)

signal = evaluate(
    ...,
    realized_vol=realized_vol,
    efficiency_ratio=eff_ratio,
)
```

### 5. Loguear eff ratio y vol en signals.csv

Anadir columnas `eff_ratio` y `realized_vol` en `tracker.log_signal()` para poder analizar despues.

### 6. (Opcional) Regimen de mercado rolling

Calcular el eff ratio medio de las ultimas 3-5 ventanas cerradas. Si el regimen es choppy (eff < 0.30), subir los umbrales:

```python
if regime_eff < 0.30:
    config.min_prob = 0.90   # (default 0.80)
    config.min_edge = 0.08   # (default 0.05)
```

Esto es mas complejo y se puede dejar para una iteracion posterior si el filtro basico funciona.

## Archivos a modificar

1. `price_feed.py` — buffer de ticks + metodos get_efficiency_ratio / get_realized_vol
2. `strategy.py` — nuevos params en StrategyConfig, filtro en evaluate() y get_skip_reason()
3. `bot.py` — calcular y pasar eff_ratio y realized_vol a evaluate()
4. `tracker.py` — nuevas columnas en signals.csv

## Orden de implementacion

1. Buffer de ticks (prerequisito de todo lo demas)
2. get_efficiency_ratio + filtro combinado en strategy + conexion en bot
3. get_realized_vol + conexion en bot (reemplaza vol=0.12)
4. Nuevas columnas en tracker
5. (Futuro) Regimen rolling

## Riesgos

- **Buffer vacio al arrancar**: los primeros ~5 min no tendran datos suficientes. Fallback: `eff_ratio=1.0` (no filtrar). Ya cubierto en el metodo propuesto.
- **Ticks irregulares REST vs WS**: si el WS se cae y solo llegan REST polls cada 2s, el eff ratio pierde granularidad. Aceptable — sigue siendo mejor que nada.
- **Overfitting**: los umbrales (0.12, 0.40) se calibraron sobre los mismos 448 trades que los validaron. Monitorizar en la proxima run y ajustar si el WR del bucket filtrado cambia.
