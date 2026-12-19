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


# --------------------------------------------------------------------------- market read (4h/1h/15m)

READ_TFS = ("4h", "1h", "15m")
TREND_WEIGHT = {"4h": 30, "1h": 20, "15m": 10}


def atr14(candles: list[dict]) -> float:
    if len(candles) < 2:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        c, prev = candles[i], candles[i - 1]
        trs.append(
            max(
                float(c["high"]) - float(c["low"]),
                abs(float(c["high"]) - float(prev["close"])),
                abs(float(c["low"]) - float(prev["close"])),
            )
        )
    window = trs[-14:]
    return sum(window) / len(window) if window else 0.0


def read_pair(symbol: str, candles_by_tf: dict[str, list[dict]]) -> dict:
    """Multi-timeframe read with a documented scenario balance.

    Scenario rules (deterministic, from the bot's own candles):
      start 50/50; 4h trend +-30, 1h +-20, 15m +-10; price above EMA200 +10
      (below -10); price in the lower quarter of the support/resistance range
      +10 (upper quarter -10); more than 2 ATR away from EMA200 trims 5 from
      the stretched side. Clamped to 5..95; bearish = 100 - bullish.
    Levels are real pivot/extreme levels from the candles, never invented.
    """
    trends: dict[str, dict] = {}
    for tf in READ_TFS:
        rows = candles_by_tf.get(tf) or []
        if len(rows) >= EMA_PERIOD + 3:
            try:
                trends[tf] = analyse(symbol, rows)
            except ValueError:
                continue
    base = trends.get("1h") or trends.get("15m") or trends.get("4h")
    if not base:
        raise ValueError(f"{symbol}: not enough candles for a read")
    base_rows = candles_by_tf.get("1h") or candles_by_tf.get("15m") or candles_by_tf.get("4h") or []
    closes = [float(c["close"]) for c in base_rows]
    price_now = closes[-1]
    ema200 = ema(closes, 200)[-1]
    above = price_now >= ema200
    dist_atr = abs(price_now - ema200) / max(atr14(base_rows), 1e-9)
    support = float(base["support"])
    resistance = float(base["resistance"])
    pos = 0.5
    if resistance > support:
        pos = (price_now - support) / (resistance - support)
    bull = 50
    for tf, weight in TREND_WEIGHT.items():
        tr = (trends.get(tf) or {}).get("trend")
        if tr == "up":
            bull += weight
        elif tr == "down":
            bull -= weight
    bull += 10 if above else -10
    if pos <= 0.25:
        bull += 10
    elif pos >= 0.75:
        bull -= 10
    if dist_atr >= 2.0:
        bull += -5 if above else 5
    bull = max(5, min(95, int(round(bull))))
    bear = 100 - bull
    return {
        "symbol": symbol,
        "price": scanner.round_price(symbol, price_now),
        "trends": {tf: trends[tf]["trend"] if tf in trends else None for tf in READ_TFS},
        "ema200": scanner.round_price(symbol, ema200),
        "above_ema200": above,
        "ema200_dist_pct": round(100.0 * (price_now - ema200) / ema200, 2) if ema200 else 0.0,
        "support": scanner.round_price(symbol, support),
        "resistance": scanner.round_price(symbol, resistance),
        "range_pos": round(pos, 2),
        "bullish_pct": bull,
        "bearish_pct": bear,
        "at": int(base_rows[-1]["ts"]),
        "bars": len(base_rows),
    }
