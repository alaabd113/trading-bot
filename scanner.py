"""MSNR FVG detector - the rule set the shadow tests left positive.

Rule (identical to the accepted test, H1):
  bullish gap:  high[i-2] < low[i]        -> gap zone = [high[i-2], low[i]]
  bearish gap:  low[i-2]  > high[i]       -> gap zone = [high[i], low[i-2]]
  entry:        the midpoint of the gap, filled when price trades back into it
  stop:         the far edge of the gap +/- 0.25 ATR(14) of the filling bar
  target:       2R from the entry (Tp1, the only target the close logic uses)
  Tp2/Tp3:      3R and 4R from the same risk distance, optional extras for the alert
  no width filter; the gap dies if price closes past the zone by more than 0.25 ATR,
  or if it is not filled within 120 bars.

Pure Python on purpose: no numpy/pandas in the deployed image.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Iterable

ATR_PERIOD = 14
STOP_BUFFER_ATR = 0.25
FILL_WINDOW = 120          # bars a gap stays live
TARGET_R = 2.0
FRESH_BARS = 2             # a fill this recent is reported as a new signal


@dataclass
class Signal:
    symbol: str
    interval: str
    direction: str          # "buy" | "sell"
    entry: float
    stop: float
    target: float
    risk: float
    gap_low: float
    gap_high: float
    gap_time: int
    fill_time: int
    atr: float
    tp2: float = 0.0
    tp3: float = 0.0
    key: str = field(default="")

    def as_dict(self) -> dict:
        return asdict(self)


def atr(candles: list[dict], period: int = ATR_PERIOD) -> list[float]:
    """Wilder ATR, aligned to the candle list (no look-ahead)."""
    n = len(candles)
    if n == 0:
        return []
    tr = []
    for i, c in enumerate(candles):
        prev_close = candles[i - 1]["close"] if i else c["close"]
        tr.append(
            max(
                c["high"] - c["low"],
                abs(c["high"] - prev_close),
                abs(c["low"] - prev_close),
            )
        )
    out = [0.0] * n
    if n < period:
        avg = sum(tr) / len(tr)
        return [avg] * n
    avg = sum(tr[:period]) / period
    out[period - 1] = avg
    for i in range(period, n):
        avg = (avg * (period - 1) + tr[i]) / period
        out[i] = avg
    for i in range(period - 1):
        out[i] = out[period - 1]
    return out


def _digits(symbol: str) -> int:
    return {"USDJPY": 3, "BTCUSD": 1, "US100": 1, "XAUUSD": 2, "GBPUSD": 5}.get(symbol, 5)


def round_price(symbol: str, value: float) -> float:
    return round(value, _digits(symbol))


def detect(
    symbol: str,
    interval: str,
    candles: list[dict],
    target_r: float = TARGET_R,
    fresh_bars: int = FRESH_BARS,
) -> list[Signal]:
    """Every gap fill inside the last ``fresh_bars`` closed bars."""
    n = len(candles)
    if n < ATR_PERIOD + 5:
        return []
    a = atr(candles)
    high = [c["high"] for c in candles]
    low = [c["low"] for c in candles]
    op = [c["open"] for c in candles]

    found: list[Signal] = []

    for i in range(2, n - 1):
        for direction in ("buy", "sell"):
            if direction == "buy":
                if not high[i - 2] < low[i]:
                    continue
                zl, zh = high[i - 2], low[i]
            else:
                if not low[i - 2] > high[i]:
                    continue
                zl, zh = high[i], low[i - 2]
            if zh <= zl:
                continue

            fill = None
            for j in range(i + 1, min(i + 1 + FILL_WINDOW, n)):
                if direction == "buy":
                    if low[j] < zl - STOP_BUFFER_ATR * a[j]:
                        break
                    if low[j] <= (zl + zh) / 2:
                        fill = (j, min((zl + zh) / 2, op[j]))
                        break
                else:
                    if high[j] > zh + STOP_BUFFER_ATR * a[j]:
                        break
                    if high[j] >= (zl + zh) / 2:
                        fill = (j, max((zl + zh) / 2, op[j]))
                        break
            if not fill:
                continue
            j, entry = fill
            if j < n - fresh_bars:
                continue

            if direction == "buy":
                stop = zl - STOP_BUFFER_ATR * a[j]
                risk = entry - stop
                if risk <= 0:
                    continue
                target = entry + target_r * risk
                tp2 = entry + 3.0 * risk
                tp3 = entry + 4.0 * risk
            else:
                stop = zh + STOP_BUFFER_ATR * a[j]
                risk = stop - entry
                if risk <= 0:
                    continue
                target = entry - target_r * risk
                tp2 = entry - 3.0 * risk
                tp3 = entry - 4.0 * risk

            found.append(
                Signal(
                    symbol=symbol,
                    interval=interval,
                    direction=direction,
                    entry=round_price(symbol, entry),
                    stop=round_price(symbol, stop),
                    target=round_price(symbol, target),
                    risk=round_price(symbol, risk),
                    gap_low=round_price(symbol, zl),
                    gap_high=round_price(symbol, zh),
                    gap_time=int(candles[i]["ts"]),
                    fill_time=int(candles[j]["ts"]),
                    atr=round_price(symbol, a[j]),
                    tp2=round_price(symbol, tp2),
                    tp3=round_price(symbol, tp3),
                    key=f"{symbol}|{interval}|{direction}|{int(candles[i]['ts'])}",
                )
            )

    # one signal per gap key, newest first
    uniq: dict[str, Signal] = {}
    for s in found:
        uniq[s.key] = s
    return sorted(uniq.values(), key=lambda s: s.fill_time, reverse=True)
