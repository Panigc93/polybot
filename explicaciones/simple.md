# PolyBot — Explicación Simple

## ¿Qué es?

Un bot que gana dinero apostando en Polymarket aprovechando que **los precios de Polymarket van con retraso respecto a Binance**.

---

## La idea en una frase

> BTC ya se movió en Binance, pero Polymarket todavía no lo sabe. El bot entra antes de que lo sepa.

---

## El mercado en el que opera

Cada 5 minutos, Polymarket abre una pregunta:

> "¿Estará BTC más alto o más bajo dentro de 5 minutos?"

Puedes comprar "UP" o "DOWN" entre $0.00 y $1.00. Si aciertas, cobras $1.00 por cada token.

---

## ¿Por qué hay dinero ahí?

```mermaid
sequenceDiagram
    participant Binance
    participant Polymarket
    participant Bot

    Note over Binance: T=0:00 — BTC = $84,000
    Note over Polymarket: UP = 0.50 / DOWN = 0.50

    Note over Binance: T=0:45 — BTC sube a $84,084 (+0.1%)
    Binance-->>Bot: WebSocket: precio actualizado

    Note over Polymarket: UP todavía en 0.56 (lag ~55s)
    Bot->>Polymarket: Compra UP @ 0.56

    Note over Polymarket: T=5:00 — BTC cerró arriba
    Polymarket-->>Bot: Paga $1.00 por share
    Note over Bot: Compró @ 0.56, cobró $1.00 → +$0.44
```

---

## ¿Cómo decide el bot si entrar?

Dos condiciones tienen que cumplirse:

```mermaid
graph TD
    A[BTC se ha movido\ndesde la apertura] --> B{Movimiento\nmayor 0.06%?}
    B -- No --> Z[SKIP - señal muy debil]
    B -- Si --> C{Probabilidad\nmodelo mayor 80%?}
    C -- No --> Z
    C -- Si --> D{Edge\nprob - precio mayor 5%?}
    D -- No --> Z
    D -- Si --> E[COMPRAR]
```

El **modelo** calcula cuánto tiempo queda y cuánto se movió BTC, y estima la probabilidad real usando estadística básica (movimiento browniano).

El **edge** es la diferencia entre esa probabilidad real y el precio que pide Polymarket. Si el mercado no ha reaccionado todavía, hay edge.

---

## Ejemplo concreto

| | |
|---|---|
| BTC apertura | $84,000 |
| BTC ahora | $84,084 (+0.1%) |
| Tiempo restante | 255 segundos |
| Prob. real estimada | 82% |
| Precio "UP" en Polymarket | 0.56 |
| **Edge** | **82% - 56% = 26%** ✓ |
| Apuesta | $14.60 |
| Si gana | +$11.40 |
| Si pierde | -$14.60 |

---

## Cuánto apuesta

Usa **Quarter-Kelly**: una fórmula matemática que apuesta más cuando hay más edge y menos cuando el mercado está incierto. El rango es $5–$25 por trade.

---

## Resultados actuales (DRY RUN)

```
245 trades
203 wins  → 83% win rate
 42 losses

Ganancia neta: +$451.81
Bankroll inicial: $100
Bankroll actual: ~$552
```

> Todo en simulación. No hay dinero real todavía.

---

## Protecciones

- Máximo 1 trade por ventana de 5 minutos
- Límite de pérdida diaria: $500
- Si pierde 5 veces seguidas → pausa 30 minutos
- Si el precio de BTC tiene más de 5s de antigüedad → no opera
