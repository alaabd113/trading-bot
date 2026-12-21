"""Paper books for the gold-system strategies — one book per strategy.

Each book starts at 1 000 USD, risks 1% of its balance per trade, and runs the
management the backtests counted:
  * LIMIT signals wait up to 16 bars for a bar that trades through the level;
  * MARKET signals fill at the signal price and are evaluated from the next bar;
  * a third at TP1, a third at TP2, the rest at TP3, stop to entry after TP1
    (or after +1R), 672-bar timeout at the last close;
  * the modelled cost (0.0001 x entry) is taken out of every trade's R.

State lives in ``data/strategies/<book_id>.json``. A re-deploy on a host with
no persistent disk wipes it; ``store.restore_from_env()`` rebuilds every book
from ``PAPER_STATE_GZ`` before the loops start. Nothing here touches a broker.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import store

START_BALANCE = float(os.environ.get("STRATEGY_START_BALANCE", "1000"))
RISK_PCT = float(os.environ.get("PAPER_RISK_PCT", "0.01"))
GOLD_UNITS_PER_LOT = 100.0
COST_FRAC = 0.0001
LIMIT_FILL_BARS = 16
MAX_HOLD_BARS = 672  # 7 days of M15 bars (the reference timeout)

BOOKS: dict[str, dict] = {
    "SAC": {
        "name": "هرمس ساك",
        "symbols": ["XAUUSD", "BTCUSD", "US100"],
        "interval": "15m",
        "seconds": 900,
        "max_hold": MAX_HOLD_BARS,
    },
    "FVG4": {
        "name": "فجوة أربع قواعد",
        "symbols": ["XAUUSD", "BTCUSD", "US100"],
        "interval": "15m",
        "seconds": 900,
        "max_hold": MAX_HOLD_BARS,
    },
    "SMC": {
        "name": "عَلاء إس إم سي",
        "symbols": ["XAUUSD", "BTCUSD", "US100"],
        "interval": "15m",
        "seconds": 900,
        "max_hold": MAX_HOLD_BARS,
    },
    "CRT_CLOSE": {
        "name": "سي آر تي إغلاق",
        "symbols": ["XAUUSD"],
        "interval": "15m",
        "seconds": 900,
        "max_hold": MAX_HOLD_BARS,
    },
    "ALAA_ADV": {
        "name": "علاء متطورة",
        "symbols": ["XAUUSD"],
        "interval": "1m",
        "seconds": 60,
        "max_hold": MAX_HOLD_BARS * 15,
    },
}
BOOK_IDS: tuple[str, ...] = tuple(BOOKS)


def _dir() -> Path:
    path = store.data_dir() / "strategies"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _file(book_id: str) -> Path:
    return _dir() / f"{book_id}.json"


def fresh(book_id: str) -> dict:
    return {
        "id": book_id,
        "name": BOOKS[book_id]["name"],
        "created_at": store.now_iso(),
        "start_balance": START_BALANCE,
        "balance": START_BALANCE,
        "next_id": 1,
        "trades": [],
        "pending": [],
        "expired": [],
        "curve": [START_BALANCE],
        "seen": [],
        "notified": [],
        "last_scan": None,
        "last_error": None,
        "last_bars": {},
    }


def load(book_id: str) -> dict:
    path = _file(book_id)
    if not path.exists():
        return fresh(book_id)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return fresh(book_id)
    if not isinstance(state, dict):
        return fresh(book_id)
    for key, value in fresh(book_id).items():
        state.setdefault(key, value)
    state["id"] = book_id
    state["name"] = BOOKS[book_id]["name"]
    return state


def save(state: dict) -> None:
    state["trades"] = state["trades"][-500:]
    state["curve"] = state["curve"][-200:]
    state["seen"] = state["seen"][-500:]
    state["notified"] = (state.get("notified") or [])[-500:]
    state["expired"] = state.get("expired", [])[-50:]
    path = _file(state["id"])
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


def pending_orders(state: dict) -> list[dict]:
    return list(state.get("pending") or [])


def by_key(state: dict, key: str) -> dict | None:
    for trade in state["trades"]:
        if trade.get("key") == key:
            return trade
    for trade in state.get("pending") or []:
        if trade.get("key") == key:
            return trade
    return None


def _busy(state: dict, symbol: str) -> bool:
    if any(t.get("symbol") == symbol for t in open_trades(state)):
        return True
    return any(t.get("symbol") == symbol for t in pending_orders(state))


def _new_trade(state: dict, book_id: str, sig: dict, symbol: str, status: str) -> dict | None:
    entry = float(sig["entry"])
    stop = float(sig["stop"])
    risk_price = abs(entry - stop)
    if risk_price <= 0:
        return None
    risk_usd = round(float(state["balance"]) * RISK_PCT, 2)
    if risk_usd <= 0:
        return None
    units = risk_usd / risk_price
    tp1, tp2 = float(sig["tp1"]), float(sig["tp2"])
    tp3 = float(sig.get("tp3") or tp2)
    key = f"{book_id}|{symbol}|{sig['strategy']}|{int(sig['t'])}|{sig['direction']}|{entry}"
    trade = {
        "id": int(state["next_id"]),
        "key": key,
        "strategy": sig.get("strategy"),
        "book": book_id,
        "symbol": symbol,
        "direction": sig["direction"],
        "entry": entry,
        "stop": stop,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "r1": round(abs(tp1 - entry) / risk_price, 3),
        "r2": round(abs(tp2 - entry) / risk_price, 3),
        "r3": round(abs(tp3 - entry) / risk_price, 3),
        "risk_price": round(risk_price, 8),
        "units": round(units, 6),
        "gold_lot": round(gold_lot(units), 4),
        "risk_usd": risk_usd,
        "status": status,
        "entry_type": sig.get("entry_type") or ("limit" if status == "pending" else "market"),
        "created_at": store.now_iso(),
        "signal_ts": int(sig["t"]),
        "fill_time": int(sig["t"]) if status == "open" else None,
        "expires_ts": int(sig["t"]) + LIMIT_FILL_BARS * BOOKS[book_id]["seconds"]
        if status == "pending"
        else None,
        "opened_at": store.now_iso() if status == "open" else None,
        "exit": None,
        "closed_at": None,
        "pnl": None,
        "r": None,
        "r_gross": None,
        "balance_after": None,
        "result": None,
        "reason": None,
        "hit1": False,
        "hit2": False,
        "hit_tp1": False,
        "hit_tp2": False,
        "hit_tp3": False,
        "max_fav": None,
        "be_armed": False,
        "realized": 0.0,
        "remaining": 1.0,
        "stop_now": stop,
        "eval_ts": int(sig["t"]) if status == "open" else None,
        "alert_open": None,
        "alert_close": None,
        "note": sig.get("reason") or "",
    }
    state["next_id"] = int(state["next_id"]) + 1
    return trade


def create_signal(state: dict, book_id: str, sig: dict, symbol: str) -> dict | None:
    """Take one signal into the book. Returns an event ({type: open}) or None.

    Dedupes by key in ``seen``; while a trade or a pending order exists on the
    symbol the signal is skipped (one position per strategy and symbol, as in
    the backtest).
    """
    key = f"{book_id}|{symbol}|{sig['strategy']}|{int(sig['t'])}|{sig['direction']}|{float(sig['entry'])}"
    if key in set(state["seen"]) or by_key(state, key) is not None:
        return None
    state["seen"].append(key)
    if _busy(state, symbol):
        return None
    status = "pending" if (sig.get("entry_type") == "limit") else "open"
    trade = _new_trade(state, book_id, sig, symbol, status)
    if trade is None:
        return None
    if status == "pending":
        state["pending"].append(trade)
        return None
    state["trades"].append(trade)
    return {"type": "open", "book": book_id, "trade": trade}


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec="seconds")


def _finalize(state: dict, trade: dict, exit_price: float, ts: int, reason: str, realized: float) -> dict:
    risk = float(trade["risk_price"]) or 1.0
    cost_r = COST_FRAC * float(trade["entry"]) / risk
    net_r = realized - cost_r
    trade["r_gross"] = round(realized, 2)
    trade["r"] = round(net_r, 2)
    pnl = round(float(trade["risk_usd"]) * net_r, 2)
    trade["pnl"] = pnl
    trade["exit"] = round(float(exit_price), 4)
    trade["closed_at"] = _iso(ts)
    trade["status"] = "closed"
    trade["reason"] = reason
    state["balance"] = round(float(state["balance"]) + pnl, 2)
    trade["balance_after"] = state["balance"]
    state["curve"].append(state["balance"])
    trade["result"] = "win" if pnl > 0 else ("loss" if pnl < 0 else "flat")
    return {"type": "close", "book": trade.get("book"), "trade": trade}


def advance(state: dict, book_id: str, candles_by_symbol: dict[str, list[dict]]) -> list[dict]:
    """Fill pending limits, walk open trades on closed bars, return open/close events."""
    cfg = BOOKS[book_id]
    seconds = int(cfg["seconds"])
    max_hold = int(cfg["max_hold"])
    events: list[dict] = []

    for trade in list(pending_orders(state)):
        bars = candles_by_symbol.get(trade["symbol"]) or []
        start_ts, end_ts = int(trade["signal_ts"]), int(trade["expires_ts"])
        filled = None
        for bar in bars:
            ts = int(bar["ts"])
            if ts <= start_ts:
                continue
            if ts > end_ts:
                break
            if bar["low"] <= trade["entry"] <= bar["high"]:
                filled = bar
                break
        if filled is not None:
            state["pending"].remove(trade)
            trade["status"] = "open"
            trade["opened_at"] = store.now_iso()
            trade["fill_time"] = int(filled["ts"])
            trade["eval_ts"] = int(filled["ts"])
            state["trades"].append(trade)
            events.append({"type": "open", "book": book_id, "trade": trade})
            continue
        last_ts = max((int(b["ts"]) for b in bars), default=0)
        if last_ts >= end_ts:
            state["pending"].remove(trade)
            trade["status"] = "expired"
            trade["closed_at"] = store.now_iso()
            trade["reason"] = "expired"
            state.setdefault("expired", []).append(trade)

    for trade in list(open_trades(state)):
        bars = candles_by_symbol.get(trade["symbol"]) or []
        entry = float(trade["entry"])
        risk = float(trade["risk_price"])
        if risk <= 0:
            continue
        sign = 1 if trade["direction"] == "buy" else -1
        tp1, tp2, tp3 = float(trade["tp1"]), float(trade["tp2"]), float(trade["tp3"])
        r1, r2, r3 = float(trade["r1"]), float(trade["r2"]), float(trade["r3"])
        be_level = entry + sign * risk * 1.0
        for bar in bars:
            ts = int(bar["ts"])
            if ts <= int(trade["eval_ts"] or trade["fill_time"]):
                continue
            hi, lo = float(bar["high"]), float(bar["low"])
            fav = hi if sign > 0 else lo
            prev_fav = trade.get("max_fav")
            if prev_fav is None or (fav > prev_fav if sign > 0 else fav < prev_fav):
                trade["max_fav"] = round(fav, 4)
            for key, level in (("hit_tp1", tp1), ("hit_tp2", tp2), ("hit_tp3", tp3)):
                if not trade.get(key) and level:
                    if (sign > 0 and hi >= level) or (sign < 0 and lo <= level):
                        trade[key] = True
            stop = float(trade["stop_now"])
            stop_hit = (lo <= stop) if sign > 0 else (hi >= stop)
            if stop_hit:
                if not trade["be_armed"]:
                    realized = trade["realized"] + trade["remaining"] * -1.0
                    events.append(_finalize(state, trade, stop, ts, "stop", realized))
                else:
                    realized = trade["realized"] + trade["remaining"] * (sign * (stop - entry) / risk)
                    events.append(_finalize(state, trade, stop, ts, "be", realized))
                break
            tp1_hit = (hi >= tp1) if sign > 0 else (lo <= tp1)
            tp2_hit = (hi >= tp2) if sign > 0 else (lo <= tp2)
            be_hit = (hi >= be_level) if sign > 0 else (lo <= be_level)
            if not trade["hit1"] and tp1_hit:
                trade["realized"] += (1.0 / 3.0) * r1
                trade["remaining"] -= 1.0 / 3.0
                trade["hit1"] = True
                trade["be_armed"] = True
                trade["stop_now"] = entry
                events.append({"type": "tp1", "book": book_id, "trade": trade})
            if be_hit and not trade["be_armed"]:
                trade["be_armed"] = True
                trade["stop_now"] = entry
            if not trade["hit2"] and tp2_hit:
                trade["realized"] += (1.0 / 3.0) * r2
                trade["remaining"] -= 1.0 / 3.0
                trade["hit2"] = True
                events.append({"type": "tp2", "book": book_id, "trade": trade})
                if abs(tp3 - tp2) < 1e-9:
                    realized = trade["realized"] + trade["remaining"] * r2
                    trade["remaining"] = 0.0
                    events.append(_finalize(state, trade, tp2, ts, "target", realized))
                    break
            if trade["hit2"] and abs(tp3 - tp2) >= 1e-9:
                tp3_hit = (hi >= tp3) if sign > 0 else (lo <= tp3)
                if tp3_hit:
                    realized = trade["realized"] + trade["remaining"] * r3
                    trade["remaining"] = 0.0
                    events.append(_finalize(state, trade, tp3, ts, "target", realized))
                    break
            trade["eval_ts"] = ts
            if (ts - int(trade["fill_time"])) >= (max_hold + 1) * seconds:
                close_price = float(bar["close"])
                realized = trade["realized"] + trade["remaining"] * (sign * (close_price - entry) / risk)
                events.append(_finalize(state, trade, close_price, ts, "timeout", realized))
                break
    return events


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
        "pending": len(pending_orders(state)),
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


def summary(book_id: str, limit: int = 5) -> dict:
    state = load(book_id)
    st = stats(state)
    return {
        "id": book_id,
        "name": BOOKS[book_id]["name"],
        "symbols": BOOKS[book_id]["symbols"],
        "interval": BOOKS[book_id]["interval"],
        "balance": st["balance"],
        "start_balance": st["start_balance"],
        "net": st["net"],
        "closed": st["closed"],
        "open": st["open"],
        "pending": st["pending"],
        "wins": st["wins"],
        "losses": st["losses"],
        "win_rate": st["win_rate"],
        "total_r": st["total_r"],
        "curve": st["curve"][-20:],
        "open_trades": open_trades(state),
        "pending_orders": pending_orders(state),
        "last_trades": last_trades(state, limit),
        "last_scan": state.get("last_scan"),
        "last_error": state.get("last_error"),
        "expired": len(state.get("expired") or []),
    }
