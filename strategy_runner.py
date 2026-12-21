"""Run the gold-system strategies on closed candles and drive their paper books.

Every cycle (STRATEGY_INTERVAL_MINUTES, default 5):
  1. Fetch closed candles from the configured provider (OANDA first):
     XAUUSD M1/M5/M15/H1/H4/D1, BTCUSD and US100 M15/H4.
  2. Advance pending orders and open trades of every strategy book on the
     closed bars that appeared since the last pass.
  3. On a new closed bar, run the strategy's detection with the same gates
     the backtest used (v31_gate, opposing-ADX filter, 0.00375 x entry cap)
     and take the signal into the book (one position per strategy and symbol).
  4. Send one short Telegram message per opened / closed trade.

It never trades: paper only, no broker, no MT5.
"""

from __future__ import annotations

import os
import threading
import time

import portfolio
import providers
import strategies
import store
import stratbooks
import strategy_messages
import telegram

INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}

# symbol -> [(interval, count)]
PLAN: dict[str, list[tuple[str, int]]] = {
    "XAUUSD": [("1m", 700), ("5m", 700), ("15m", 600), ("1h", 600), ("4h", 600), ("1d", 600)],
    "BTCUSD": [("15m", 300), ("4h", 200)],
    "US100": [("15m", 300), ("4h", 200)],
}

_RUN_LOCK = threading.Lock()


def _closed(rows: list[dict], interval: str, now_ts: int) -> list[dict]:
    seconds = INTERVAL_SECONDS.get(interval, 60)
    return [r for r in rows if int(r["ts"]) + seconds <= now_ts + 5]


def fetch_all(now_ts: int) -> tuple[dict, list[str]]:
    """All closed candles the strategies need: candles[symbol][interval]."""
    candles: dict[str, dict[str, list[dict]]] = {}
    errors: list[str] = []
    for symbol, plan in PLAN.items():
        candles[symbol] = {}
        for interval, count in plan:
            try:
                rows = providers.fetch_candles(symbol, interval, count)
                candles[symbol][interval] = _closed(rows, interval, now_ts)
            except Exception as exc:  # noqa: BLE001 - one series must not stop the rest
                errors.append(f"{symbol} {interval}: {type(exc).__name__}: {exc}")
                candles[symbol][interval] = []
    return candles, errors


def _window(candles: dict, symbol: str, interval: str, n: int) -> list[dict]:
    rows = (candles.get(symbol) or {}).get(interval) or []
    return strategies.enrich(rows[-n:])


def _fresh(sig: dict, seconds: int, now_ts: int) -> bool:
    """A signal is only taken while its bar closed recently (not a stale replay)."""
    age = now_ts - (int(sig["t"]) + seconds)
    return age <= max(2 * seconds, 600)


def _qth_gates(sig: dict, window: list[dict]) -> bool:
    cur_close = window[-1]["c"]
    a14 = strategies.atr(window)
    if not strategies.v31_gate(sig, cur_close, a14):
        return False
    if strategies.adx_blocks(sig, strategies.wilder_dmi_adx(window)):
        return False
    if not strategies.risk_cap_ok(sig):
        return False
    return True


def _candidates(book_id: str, candles: dict, now_ts: int, cache: dict | None = None) -> list[tuple[str, dict]]:
    """Fresh, gated signals for one book on this cycle."""
    out: list[tuple[str, dict]] = []
    if book_id == "SAC":
        seconds = 900
        for symbol in stratbooks.BOOKS["SAC"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            if len(m15) < 40:
                continue
            sig = strategies.eval_hermes_sac(m15)
            if sig and _fresh(sig, seconds, now_ts) and _qth_gates(sig, m15):
                out.append((symbol, sig))
    elif book_id == "FVG4":
        seconds = 900
        for symbol in stratbooks.BOOKS["FVG4"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            h4 = _window(candles, symbol, "4h", 100)
            if len(m15) < 40 or len(h4) < 20:
                continue
            sig = strategies.eval_fvg_four_rules(m15, h4)
            if sig and _fresh(sig, seconds, now_ts) and _qth_gates(sig, m15):
                out.append((symbol, sig))
    elif book_id == "SMC":
        seconds = 900
        for symbol in stratbooks.BOOKS["SMC"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            if len(m15) < 40:
                continue
            sig = strategies.eval_alaa_smc_gold(m15)
            if sig and _fresh(sig, seconds, now_ts) and _qth_gates(sig, m15):
                out.append((symbol, sig))
    elif book_id == "CRT_CLOSE":
        seconds = 900
        for symbol in stratbooks.BOOKS["CRT_CLOSE"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            if len(m15) < 20:
                continue
            orig = strategies.eval_crt_cisd_gold(m15)
            if not orig or not _fresh(orig, seconds, now_ts) or not _qth_gates(orig, m15):
                continue
            sig = strategies.eval_crt_cisd_close(m15, strategies.CRT_STOP_WIDEN_USD)
            if not sig:
                continue
            dead = (sig["direction"] == "buy" and sig["entry"] >= sig["tp1"]) or (
                sig["direction"] == "sell" and sig["entry"] <= sig["tp1"]
            )
            if dead:
                continue
            if strategies.risk_cap_ok(sig):
                out.append((symbol, sig))
    elif book_id == "ALAA_ADV":
        data = {}
        for tf in strategies.TFS:
            data[tf] = _window(candles, "XAUUSD", tf, strategies.NEED[tf])
        if cache is not None and "alaa" in cache:
            sig, _diag = cache["alaa"]
        else:
            sig, _diag = strategies.alaa_advanced_signal(data)
            if cache is not None:
                cache["alaa"] = (sig, _diag)
        if sig and _fresh(sig, 60, now_ts) and strategies.risk_cap_ok(sig):
            out.append(("XAUUSD", sig))
    return out


def _new_bar(book: dict, book_id: str, symbol: str, candles: dict) -> bool:
    """True when the book's own interval has a closed bar it has not seen yet."""
    interval = stratbooks.BOOKS[book_id]["interval"]
    rows = (candles.get(symbol) or {}).get(interval) or []
    if not rows:
        return False
    last_ts = int(rows[-1]["ts"])
    seen = (book.get("last_bars") or {}).get(symbol)
    return seen != last_ts


def _mark_bar(book: dict, book_id: str, symbol: str, candles: dict) -> None:
    interval = stratbooks.BOOKS[book_id]["interval"]
    rows = (candles.get(symbol) or {}).get(interval) or []
    if rows:
        book.setdefault("last_bars", {})[symbol] = int(rows[-1]["ts"])


_EVENT_MARKERS = {
    "open": "alert_open",
    "tp1": "alert_tp1",
    "tp2": "alert_tp2",
    "close": "alert_close",
}


def event_key(ev: dict) -> str:
    """One stable key per book trade event (trade key + event type)."""
    trade = ev.get("trade") or {}
    return f"{trade.get('key')}|{ev.get('type')}"


def _already_announced(book: dict, trade: dict, ev_type: str, known: set) -> bool:
    """True when this event was already sent (ledger or marker on the trade)."""
    if event_key({"trade": trade, "type": ev_type}) in known:
        return True
    marker = _EVENT_MARKERS.get(ev_type)
    return bool(marker and trade.get(marker) == "sent")


def announce_events(
    book: dict, book_id: str, events: list[dict], candles: dict, send: bool = True
) -> dict:
    """Send one message per opened/closed book event, once.

    ``book["notified"]`` keeps the event keys that were already announced and
    is saved with the book; the trade's own alert_* "sent" marker counts as
    well. After a restart restores an older snapshot, an event that was
    already sent is therefore never sent a second time.
    """
    cfg = stratbooks.BOOKS[book_id]
    notified = list(book.get("notified") or [])
    known = set(notified)
    opened = 0
    closed = 0
    blocked = 0
    for ev in events:
        trade = ev["trade"]
        ev_type = ev.get("type")
        key = event_key(ev)
        if _already_announced(book, trade, ev_type, known):
            marker = _EVENT_MARKERS.get(ev_type)
            if marker and not trade.get(marker):
                trade[marker] = "duplicate_blocked"
            blocked += 1
            continue
        ok = False
        detail = None
        if ev_type == "open":
            opened += 1
            rows_now = (candles.get(trade["symbol"]) or {}).get(cfg["interval"]) or []
            now_price = float(rows_now[-1]["close"]) if rows_now else float(trade["entry"])
            ok, detail = portfolio.open_signal(
                book_id,
                trade,
                strategy_messages.strategy_open_message(book_id, trade, now_price=now_price),
                send=send,
            )
            trade["alert_open"] = detail
        elif ev_type in ("tp1", "tp2"):
            level = 1 if ev_type == "tp1" else 2
            ok, detail = portfolio.update_signal(
                book_id,
                trade,
                f"tp{level}",
                strategy_messages.strategy_tp_message(book_id, trade, level),
                send=send,
            )
            trade[f"alert_tp{level}"] = detail
        elif ev_type == "close":
            closed += 1
            summary = stratbooks.stats(book)
            ok, detail = portfolio.update_signal(
                book_id,
                trade,
                "close",
                strategy_messages.strategy_close_message(book_id, trade, summary),
                send=send,
            )
            trade["alert_close"] = detail
        if send and ok and key not in known:
            notified.append(key)
            known.add(key)
    book["notified"] = notified[-500:]
    if blocked:
        book["duplicate_sends_blocked"] = int(book.get("duplicate_sends_blocked") or 0) + blocked
    return {"opened": opened, "closed": closed, "blocked": blocked}


def run_once(send: bool = True) -> dict:
    with _RUN_LOCK:
        if store.kv_get("maintenance"):
            return {
                "scan_at": store.now_iso(),
                "books": {},
                "errors": [],
                "skipped": "maintenance",
            }
        now_ts = int(time.time())
        out: dict = {"scan_at": store.now_iso(), "books": {}, "errors": []}
        candles, errors = fetch_all(now_ts)
        out["errors"] = errors
        cache: dict = {}
        for book_id in stratbooks.BOOK_IDS:
            cfg = stratbooks.BOOKS[book_id]
            book = stratbooks.load(book_id)
            book_errors = []
            events: list[dict] = []

            by_symbol = {
                s: (candles.get(s) or {}).get(cfg["interval"]) or [] for s in cfg["symbols"]
            }
            events.extend(stratbooks.advance(book, book_id, by_symbol))

            take = []
            for symbol in cfg["symbols"]:
                rows = (candles.get(symbol) or {}).get(cfg["interval"]) or []
                if not rows:
                    continue
                if book_id != "ALAA_ADV" and not _new_bar(book, book_id, symbol, candles):
                    continue
                take.append(symbol)
            if take:
                for symbol, sig in _candidates(book_id, candles, now_ts, cache):
                    if symbol not in take:
                        continue
                    ev = stratbooks.create_signal(book, book_id, sig, symbol)
                    if ev:
                        events.append(ev)
            for symbol in cfg["symbols"]:
                _mark_bar(book, book_id, symbol, candles)

            counts = announce_events(book, book_id, events, candles, send=send)
            opened = counts["opened"]
            closed = counts["closed"]

            book["last_scan"] = out["scan_at"]
            book_errors.extend(errors)
            if book_id == "ALAA_ADV":
                data = {
                    tf: _window(candles, "XAUUSD", tf, strategies.NEED[tf])
                    for tf in strategies.TFS
                }
                if "alaa" in cache:
                    _sig, diag = cache["alaa"]
                else:
                    _sig, diag = strategies.alaa_advanced_signal(data)
                    cache["alaa"] = (_sig, diag)
                book["diag"] = diag
            book["last_error"] = "; ".join(book_errors) or None
            stratbooks.save(book)
            out["books"][book_id] = {
                "balance": float(book["balance"]),
                "open": len(stratbooks.open_trades(book)),
                "pending": len(stratbooks.pending_orders(book)),
                "opened": opened,
                "closed": closed,
                "duplicate_sends_blocked": int(book.get("duplicate_sends_blocked") or 0),
                "error": book["last_error"],
            }
        return out
