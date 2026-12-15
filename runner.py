"""The scan itself: fetch, detect, de-duplicate, alert."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import providers
import scanner
import store
import telegram

USE_LAST_CLOSED_BAR = os.environ.get("USE_LAST_CLOSED_BAR", "0") == "1"


def _drop_forming(candles: list[dict], interval: str) -> list[dict]:
    """Ignore the bar still being built, so a fill is judged on a closed bar."""
    if not USE_LAST_CLOSED_BAR or len(candles) < 2:
        return candles
    minutes = {"1h": 60, "5m": 5}.get(interval, 60)
    now = datetime.now(timezone.utc).timestamp()
    last = candles[-1]["ts"]
    if last + minutes * 60 > now:
        return candles[:-1]
    return candles


def scan_once(symbols: list[str] | None = None, send: bool = True) -> dict:
    symbols = symbols or providers.symbols()
    state = store.load()
    seen = set(state["seen"])
    out: dict = {"scan_at": store.now_iso(), "provider": providers.provider_name(), "symbols": {}, "signals": [], "errors": []}
    last_bars: dict = dict(state.get("last_bars") or {})

    for symbol in symbols:
        try:
            raw = providers.fetch_candles(symbol, "1h")
            candles = _drop_forming(raw, "1h")
            found = scanner.detect(symbol, "1h", candles)
            fresh = [s for s in found if s.key not in seen]
            out["symbols"][symbol] = {
                "bars": len(candles),
                "last_bar": candles[-1]["ts"],
                "fresh_signals": len(fresh),
            }
            last_bars[symbol] = candles[-1]["ts"]
            for sig in fresh:
                entry = sig.as_dict()
                if send:
                    ok, detail = telegram.send(telegram.format_signal(sig))
                else:
                    ok, detail = False, "not_sent_dry_run"
                entry["alert"] = detail
                out["signals"].append(entry)
                seen.add(sig.key)
                state["log"].append({"at": out["scan_at"], **entry})
        except Exception as exc:  # noqa: BLE001
            message = f"{symbol}: {type(exc).__name__}: {exc}"
            out["errors"].append(message)
            out["symbols"][symbol] = {"error": message}

    state["seen"] = sorted(seen)
    state["last_bars"] = last_bars
    state["last_scan"] = out["scan_at"]
    state["last_error"] = "; ".join(out["errors"]) or None
    store.save(state)
    out["new_signals"] = len(out["signals"])
    return out
