"""Paper portfolio: a 1 000 USD book that takes every FVG signal.

Sizing: 1% of the current balance is risked per trade, so the stop distance
sets the size (the gold-equivalent lot is reported for scale). Each closed
trade moves the balance, and the balance is what the next trade sizes from.

State lives in ``data/paper.json`` (DATA_DIR). On a host without a persistent
disk it starts fresh after a redeploy; ``PAPER_RESET=1`` clears it on purpose.
Nothing here touches a broker, MT5 or real money.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import store

START_BALANCE = float(os.environ.get("PAPER_START_BALANCE", "1000"))
RISK_PCT = float(os.environ.get("PAPER_RISK_PCT", "0.01"))
GOLD_UNITS_PER_LOT = 100.0  # one gold lot is 100 oz, so 0.01 lot is 1 oz


def _file() -> Path:
    return store.data_dir() / "paper.json"


def fresh() -> dict:
    return {
        "created_at": store.now_iso(),
        "start_balance": START_BALANCE,
        "balance": START_BALANCE,
        "next_id": 1,
        "trades": [],
        "curve": [START_BALANCE],
    }


def load() -> dict:
    path = _file()
    if path.exists() and os.environ.get("PAPER_RESET") == "1":
        path.unlink()
    if not path.exists():
        return fresh()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return fresh()
    if not isinstance(state, dict):
        return fresh()
    for key, value in fresh().items():
        state.setdefault(key, value)
    return state


def save(state: dict) -> None:
    state["trades"] = state["trades"][-500:]
    state["curve"] = state["curve"][-200:]
    path = _file()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def gold_lot(units: float) -> float:
    return units / GOLD_UNITS_PER_LOT


def open_trades(state: dict) -> list[dict]:
    return [t for t in state["trades"] if t.get("status") == "open"]


def by_key(state: dict, key: str) -> dict | None:
    for trade in state["trades"]:
        if trade.get("key") == key:
            return trade
    return None


def open_from_signal(
    state: dict,
    sig,
    fill_price: float | None = None,
    opened_ts: int | None = None,
) -> dict | None:
    """Open one paper trade for a signal, once. Returns the trade or None.

    When ``fill_price`` is given the entry is the market price at signal time
    (what a platform fill gets at that moment) and the stop and targets keep
    the signal's own distances from it, so the trade is judged the way the
    platform judges it: same risk distance, entry from the fill.
    """
    if by_key(state, sig.key) is not None:
        return None
    zone_entry = float(sig.entry)
    risk_price = abs(zone_entry - float(sig.stop))
    if risk_price <= 0:
        return None
    risk_usd = round(state["balance"] * RISK_PCT, 2)
    if risk_usd <= 0:
        return None
    entry = float(fill_price) if fill_price else zone_entry
    shift = entry - zone_entry
    sign = 1.0 if sig.direction == "buy" else -1.0
    stop = float(sig.stop) + shift
    target = float(sig.target) + shift
    units = risk_usd / risk_price
    tp2 = getattr(sig, "tp2", None)
    tp3 = getattr(sig, "tp3", None)
    if not tp2 or not tp3:
        tp2 = tp2 or round(zone_entry + sign * 3.0 * risk_price, 8)
        tp3 = tp3 or round(zone_entry + sign * 4.0 * risk_price, 8)
    tp2 = float(tp2) + shift
    tp3 = float(tp3) + shift
    entry_ts = int(opened_ts) if opened_ts is not None else int(datetime.now(timezone.utc).timestamp())
    trade = {
        "id": int(state["next_id"]),
        "key": sig.key,
        "symbol": sig.symbol,
        "direction": sig.direction,
        "entry": round(entry, 8),
        "zone_entry": round(zone_entry, 8),
        "stop": round(stop, 8),
        "target": round(target, 8),
        "tp1": round(target, 8),
        "tp2": round(tp2, 8),
        "tp3": round(tp3, 8),
        "hit_tp1": False,
        "hit_tp2": False,
        "hit_tp3": False,
        "max_fav": None,
        "risk_price": round(risk_price, 8),
        "units": round(units, 6),
        "gold_lot": round(gold_lot(units), 4),
        "risk_usd": risk_usd,
        "status": "open",
        "opened_at": store.now_iso(),
        "fill_time": int(sig.fill_time),
        "entry_ts": entry_ts,
        "exit": None,
        "closed_at": None,
        "pnl": None,
        "r": None,
        "balance_after": None,
        "result": None,
        "reason": None,
    }
    state["next_id"] = int(state["next_id"]) + 1
    state["trades"].append(trade)
    return trade


def _walk(trade: dict, candles: list[dict]):
    """First stop/target touch on a closed bar, plus target hits from max excursion."""
    stop = trade["stop"]
    target = trade["target"]
    buy = trade["direction"] == "buy"
    tp_levels = (
        float(trade.get("tp1") or target),
        float(trade.get("tp2") or 0.0),
        float(trade.get("tp3") or 0.0),
    )
    hits = [False, False, False]
    max_fav = None
    for candle in candles:
        ts = int(candle["ts"])
        if ts <= int(trade["fill_time"]):
            continue
        hi = float(candle["high"])
        lo = float(candle["low"])
        fav = hi if buy else lo
        if max_fav is None or (fav > max_fav if buy else fav < max_fav):
            max_fav = fav
        for idx, level in enumerate(tp_levels):
            if level and not hits[idx]:
                if (buy and hi >= level) or (not buy and lo <= level):
                    hits[idx] = True
        if buy:
            if lo <= stop:
                return stop, ts, "stop", hits, max_fav
            if hi >= target:
                return target, ts, "target", hits, max_fav
        else:
            if hi >= stop:
                return stop, ts, "stop", hits, max_fav
            if lo <= target:
                return target, ts, "target", hits, max_fav
    return None


def _walk_minutes(trade: dict, minutes: list[dict]):
    """First stop/target touch on 1-minute bars from the entry moment on.

    The trade is followed from the minute it was opened (``entry_ts``), the
    way the platform follows an open position: whichever level the price
    touches first, in time order, decides the result.
    """
    stop = trade["stop"]
    target = trade["target"]
    buy = trade["direction"] == "buy"
    start = int(trade.get("entry_ts") or trade["fill_time"])
    tp_levels = (
        float(trade.get("tp1") or target),
        float(trade.get("tp2") or 0.0),
        float(trade.get("tp3") or 0.0),
    )
    hits = [False, False, False]
    max_fav = None
    for candle in minutes:
        ts = int(candle["ts"])
        if ts < start:
            continue
        hi = float(candle["high"])
        lo = float(candle["low"])
        fav = hi if buy else lo
        if max_fav is None or (fav > max_fav if buy else fav < max_fav):
            max_fav = fav
        for idx, level in enumerate(tp_levels):
            if level and not hits[idx]:
                if (buy and hi >= level) or (not buy and lo <= level):
                    hits[idx] = True
        if buy:
            if lo <= stop:
                return stop, ts, "stop", hits, max_fav
            if hi >= target:
                return target, ts, "target", hits, max_fav
        else:
            if hi >= stop:
                return stop, ts, "stop", hits, max_fav
            if lo <= target:
                return target, ts, "target", hits, max_fav
    return None


def _book(state: dict, trade: dict, exit_price: float, ts: int, reason: str) -> dict:
    direction = 1 if trade["direction"] == "buy" else -1
    gross = (float(exit_price) - float(trade["entry"])) * direction * float(trade["units"])
    pnl = round(gross, 2)
    trade["status"] = "closed"
    trade["exit"] = round(float(exit_price), 8)
    trade["closed_at"] = datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
    trade["pnl"] = pnl
    trade["risk_usd"] = trade["risk_usd"] or 1.0
    trade["r"] = round(pnl / float(trade["risk_usd"]), 2)
    trade["result"] = "win" if pnl > 0 else ("loss" if pnl < 0 else "flat")
    trade["reason"] = reason
    state["balance"] = round(float(state["balance"]) + pnl, 2)
    trade["balance_after"] = state["balance"]
    state["curve"].append(state["balance"])
    return trade


def evaluate(
    state: dict,
    candles_by_symbol: dict[str, list[dict]],
    minute_by_symbol: dict[str, list[dict]] | None = None,
) -> list[dict]:
    """Close every open trade whose stop or target was touched.

    A trade opened from the live fill (``entry_ts``) is walked on 1-minute
    bars from that moment; an older trade without it falls back to the closed
    hourly bars. Without minute data the hourly walk is used too.
    """
    closed: list[dict] = []
    for trade in open_trades(state):
        candles = candles_by_symbol.get(trade["symbol"]) or []
        minutes = (minute_by_symbol or {}).get(trade["symbol"]) or []
        if trade.get("entry_ts") and minutes:
            hit = _walk_minutes(trade, minutes)
        elif candles:
            hit = _walk(trade, candles)
        else:
            continue
        if not hit:
            continue
        exit_price, ts, reason, hits, max_fav = hit
        trade["hit_tp1"], trade["hit_tp2"], trade["hit_tp3"] = hits
        trade["max_fav"] = round(max_fav, 8) if max_fav is not None else None
        closed.append(_book(state, trade, exit_price, ts, reason))
    return closed


def close_at_market(state: dict, trade: dict, price_now: float, reason: str = "manual") -> dict:
    """Close an open trade at the last known price (the dismiss button)."""
    ts = int(datetime.now(timezone.utc).timestamp())
    return _book(state, trade, float(price_now), ts, reason)


def stats(state: dict) -> dict:
    closed = [t for t in state["trades"] if t.get("status") == "closed"]
    opened = open_trades(state)
    pnls = [t.get("pnl") or 0.0 for t in closed]
    wins = [p for p in pnls if p > 0]
    best = max(closed, key=lambda t: t.get("pnl") or 0.0) if closed else None
    worst = min(closed, key=lambda t: t.get("pnl") or 0.0) if closed else None
    r_values = [t.get("r") or 0.0 for t in closed]
    return {
        "balance": float(state["balance"]),
        "start_balance": float(state["start_balance"]),
        "net": round(float(state["balance"]) - float(state["start_balance"]), 2),
        "closed": len(closed),
        "open": len(opened),
        "wins": len(wins),
        "losses": len(closed) - len(wins),
        "win_rate": round(100.0 * len(wins) / len(closed), 1) if closed else 0.0,
        "total_r": round(sum(r_values), 2),
        "best": best,
        "worst": worst,
        "curve": list(state["curve"]),
    }


def last_trades(state: dict, limit: int = 10) -> list[dict]:
    closed = [t for t in state["trades"] if t.get("status") == "closed"]
    return closed[-limit:][::-1]
