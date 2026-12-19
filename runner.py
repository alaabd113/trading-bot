"""The scan itself: fetch, detect, alert, and drive the paper book.

One pass = pull H1 candles for every symbol, detect fresh FVG fills, open a
paper trade per new signal, then walk every open paper trade against the same
candles and close the ones whose stop or target was touched. It never trades:
no MT5, no broker, no orders.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timezone

import market
import messages
import paper
import portfolio
import providers
import scanner
import store
import telegram

USE_LAST_CLOSED_BAR = os.environ.get("USE_LAST_CLOSED_BAR", "0") == "1"

# One scan at a time: the loop, POST /scan and the button all call this.
_SCAN_LOCK = threading.Lock()


def _drop_forming(candles: list[dict], interval: str) -> list[dict]:
    """Ignore the bar still being built, so a fill is judged on a closed bar."""
    if not USE_LAST_CLOSED_BAR or len(candles) < 2:
        return candles
    minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}.get(interval, 60)
    now = datetime.now(timezone.utc).timestamp()
    last = candles[-1]["ts"]
    if last + minutes * 60 > now:
        return candles[:-1]
    return candles


def _candles(symbols: list[str]) -> tuple[dict[str, list[dict]], list[str]]:
    got: dict[str, list[dict]] = {}
    errors: list[str] = []
    for symbol in symbols:
        try:
            got[symbol] = _drop_forming(providers.fetch_candles(symbol, "1h"), "1h")
        except Exception as exc:  # noqa: BLE001 - one symbol must not stop the rest
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
    return got, errors


def scan_once(symbols: list[str] | None = None, send: bool = True) -> dict:
    symbols = symbols or providers.symbols()
    with _SCAN_LOCK:
        if store.kv_get("maintenance"):
            return {
                "scan_at": store.now_iso(),
                "provider": providers.provider_name(),
                "symbols": {},
                "signals": [],
                "closed": [],
                "errors": [],
                "new_signals": 0,
                "skipped": "maintenance",
                "paper": paper.stats(paper.load()),
            }
        state = store.load()
        seen = set(state["seen"])
        book = paper.load()
        out: dict = {
            "scan_at": store.now_iso(),
            "provider": providers.provider_name(),
            "symbols": {},
            "signals": [],
            "closed": [],
            "errors": [],
        }
        last_bars: dict = dict(state.get("last_bars") or {})
        last_prices: dict = dict(state.get("last_prices") or {})
        changed_book = False

        candles_by_symbol, errors = _candles(symbols)
        out["errors"].extend(errors)
        for symbol in symbols:
            candles = candles_by_symbol.get(symbol)
            if not candles:
                out["symbols"][symbol] = {"error": "no candles"}
                continue
            last_bars[symbol] = candles[-1]["ts"]
            last_prices[symbol] = candles[-1]["close"]
            found = scanner.detect(symbol, "1h", candles)
            fresh = [s for s in found if s.key not in seen]
            out["symbols"][symbol] = {
                "bars": len(candles),
                "last_bar": candles[-1]["ts"],
                "price": candles[-1]["close"],
                "fresh_signals": len(fresh),
            }
            for sig in fresh:
                trade = paper.open_from_signal(book, sig)
                if trade:
                    changed_book = True
                else:
                    trade = paper.by_key(book, sig.key)
                now_price = float(candles[-1]["close"])
                if trade is not None:
                    ok, detail = portfolio.open_signal(
                        "H1",
                        trade,
                        messages.signal_message(sig, trade, now_price=now_price),
                        keyboard=messages.signal_keyboard(sig.key),
                        admin_extra=messages.admin_signal_keyboard(sig.key),
                        send=send,
                    )
                elif send:
                    ok, detail = telegram.send(
                        messages.signal_message(sig, None, now_price=now_price),
                        messages.signal_keyboard(sig.key),
                    )
                else:
                    ok, detail = False, "not_sent_dry_run"
                entry = sig.as_dict()
                entry["alert"] = detail
                entry["paper_trade_id"] = trade["id"] if trade else None
                out["signals"].append(entry)
                seen.add(sig.key)
                state["log"].append({"at": out["scan_at"], **entry})

        closed = [t for t in paper.evaluate(book, candles_by_symbol) if t.get("exit") is not None]
        if closed:
            changed_book = True
            summary = paper.stats(book)
            for trade in closed:
                ok, detail = portfolio.update_signal(
                    "H1", trade, "close", messages.close_message(trade, summary), send=send
                )
                trade["alert"] = detail
                out["closed"].append(trade)

        if changed_book:
            paper.save(book)

        state["seen"] = sorted(seen)
        state["last_bars"] = last_bars
        state["last_prices"] = last_prices
        state["last_scan"] = out["scan_at"]
        state["last_error"] = "; ".join(out["errors"]) or None
        store.save(state)

    out["new_signals"] = len(out["signals"])
    out["paper"] = paper.stats(book)
    return out


def market_snapshot() -> list[dict]:
    """Trend, nearest levels and last price for every symbol, read now."""
    symbols = providers.symbols()
    candles_by_symbol, errors = _candles(symbols)
    rows = market.analyse_all(candles_by_symbol, symbols)
    store.kv_set(
        "last_analysis",
        {
            "at": store.now_iso(),
            "symbols": [r["symbol"] for r in rows],
            "errors": errors,
            "trend": {r["symbol"]: r["trend"] for r in rows},
        },
    )
    if errors:
        state = store.load()
        state["last_error"] = "; ".join(errors)
        store.save(state)
    return rows


def market_read(symbols: list[str] | None = None, symbol: str | None = None) -> dict:
    """A multi-timeframe read (4h/1h/15m) from the bot's own provider candles."""
    wanted = [symbol] if symbol else (symbols or providers.symbols())
    out: dict = {
        "at": store.now_iso(),
        "provider": providers.provider_name(),
        "pairs": {},
        "errors": [],
    }
    for sym in wanted:
        by_tf: dict[str, list[dict]] = {}
        for tf in market.READ_TFS:
            try:
                by_tf[tf] = _drop_forming(providers.fetch_candles(sym, tf), tf)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"{sym} {tf}: {type(exc).__name__}: {exc}")
                by_tf[tf] = []
        try:
            out["pairs"][sym] = market.read_pair(sym, by_tf)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"{sym}: {type(exc).__name__}: {exc}")
    return out


def status_snapshot(loop: dict | None = None) -> dict:
    """Everything /health and the status button report, from the live state."""
    state = store.load()
    stats = paper.stats(paper.load())
    bars = state.get("last_bars") or {}
    newest = max(bars.values()) if bars else None
    now = datetime.now(timezone.utc)
    analysis = store.kv_get("last_analysis") or {}
    return {
        "provider": providers.provider_name(),
        "provider_chain": providers.provider_chain(),
        "symbols": providers.symbols(),
        "telegram_configured": telegram.configured(),
        "last_scan": state.get("last_scan"),
        "last_error": state.get("last_error"),
        "newest_bar_age_seconds": int(now.timestamp() - newest) if newest else None,
        "paper_balance": stats["balance"],
        "paper_open": stats["open"],
        "paper_closed": stats["closed"],
        "paper_win_rate": stats["win_rate"],
        "last_analysis": analysis.get("at"),
        "alerts_sent": len(state.get("log") or []),
        "loop": loop or {},
    }
