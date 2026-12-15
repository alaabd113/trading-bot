"""The market read: H1 trend from structure plus EMA, nearest levels, last price.

Trend is a four-point score, not a guess:
  +1 last swing high above the one before it, -1 below it
  +1 last swing low above the one before it,  -1 below it
  +1 price above EMA20,                      -1 below it
  +1 EMA20 rising over five bars,             -1 falling
Three points or more is up, minus three or less is down, the rest is range
(an equal pair scores nothing; a series with no swings to read uses two).
"""

from __future__ import annotations

import scanner

EMA_PERIOD = 20
PIVOT_SPAN = 2
LOOKBACK = 120


def ema(values: list[float], period: int = EMA_PERIOD) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(value * k + out[-1] * (1.0 - k))
    return out


def pivots(candles: list[dict], span: int = PIVOT_SPAN) -> tuple[list[float], list[float]]:
    """Swing highs and lows: a bar that is the extreme of its span on each side."""
    highs: list[float] = []
    lows: list[float] = []
    for i in range(span, len(candles) - span):
        window = candles[i - span : i + span + 1]
        high = candles[i]["high"]
        low = candles[i]["low"]
        if high >= max(c["high"] for c in window):
            highs.append(float(high))
        if low <= min(c["low"] for c in window):
            lows.append(float(low))
    return highs, lows


def analyse(symbol: str, candles: list[dict]) -> dict:
    bars = candles[-LOOKBACK:]
    if len(bars) < EMA_PERIOD + 3:
        raise ValueError(f"{symbol}: not enough candles ({len(bars)})")
    closes = [float(c["close"]) for c in bars]
    price_now = closes[-1]
    line = ema(closes)
    slope = line[-1] - line[-6] if len(line) >= 6 else 0.0
    highs, lows = pivots(bars)

    eps = max(abs(line[-1]) * 1e-6, 1e-9)
    score = 0
    for pair in (highs, lows):
        if len(pair) >= 2:
            if pair[-1] > pair[-2]:
                score += 1
            elif pair[-1] < pair[-2]:
                score -= 1
    if price_now > line[-1] + eps:
        score += 1
    elif price_now < line[-1] - eps:
        score -= 1
    if slope > eps:
        score += 1
    elif slope < -eps:
        score -= 1

    # With both swing highs and lows to compare, three points make a trend.
    # A series with no swings to read leans on momentum alone, so two do.
    structure = len(highs) >= 2 and len(lows) >= 2
    threshold = 3 if structure else 2
    trend = "up" if score >= threshold else ("down" if score <= -threshold else "range")

    above = [h for h in highs if h > price_now]
    below = [l for l in lows if l < price_now]
    resistance = min(above) if above else max(float(c["high"]) for c in bars[-30:])
    support = max(below) if below else min(float(c["low"]) for c in bars[-30:])

    return {
        "symbol": symbol,
        "price": scanner.round_price(symbol, price_now),
        "trend": trend,
        "score": score,
        "ema": scanner.round_price(symbol, line[-1]),
        "slope": scanner.round_price(symbol, slope),
        "support": scanner.round_price(symbol, support),
        "resistance": scanner.round_price(symbol, resistance),
        "at": int(bars[-1]["ts"]),
        "bars": len(bars),
    }


def analyse_all(candles_by_symbol: dict[str, list[dict]], order: list[str] | None = None) -> list[dict]:
    rows: list[dict] = []
    for symbol in order or list(candles_by_symbol):
        candles = candles_by_symbol.get(symbol) or []
        if not candles:
            continue
        try:
            rows.append(analyse(symbol, candles))
        except ValueError:
            continue
    return rows
