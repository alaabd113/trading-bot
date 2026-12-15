"""Market data for the FVG scanner.

Two routes, tried in order:

1. ``yahoo`` (default) - the public Yahoo Finance chart endpoint. No API key.
2. ``twelvedata`` - used only when ``TWELVEDATA_API_KEY`` is set in the
   environment. The key is read from the env at call time and is never
   written to a file or a log.

Every provider returns the same shape: a list of closed candles
``{"ts": int_epoch_seconds, "open", "high", "low", "close"}`` sorted by time.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Iterable

import httpx

# Logical symbols used by the strategy -> each provider's own ticker.
SYMBOLS: tuple[str, ...] = ("XAUUSD", "BTCUSD", "USDJPY", "GBPUSD", "US100")

YAHOO_SYMBOL = {
    "XAUUSD": "GC=F",     # spot XAUUSD is not on Yahoo; gold futures GC=F is the proxy
    "BTCUSD": "BTC-USD",
    "USDJPY": "JPY=X",
    "GBPUSD": "GBPUSD=X",
    "US100": "^NDX",
}

TWELVEDATA_SYMBOL = {
    "XAUUSD": "XAU/USD",
    "BTCUSD": "BTC/USD",
    "USDJPY": "USD/JPY",
    "GBPUSD": "GBP/USD",
    "US100": "NDX",
}

YAHOO_RANGE = {"1h": "3mo", "5m": "5d"}
YAHOO_INTERVAL = {"1h": "1h", "5m": "5m"}

TIMEOUT = float(os.environ.get("MARKET_HTTP_TIMEOUT", "20"))
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


class ProviderError(RuntimeError):
    """A provider did not return usable candles."""


def provider_name() -> str:
    return os.environ.get("MARKET_PROVIDER", "yahoo").strip().lower() or "yahoo"


def symbols() -> list[str]:
    raw = os.environ.get("SYMBOLS", "").strip()
    if not raw:
        return list(SYMBOLS)
    wanted = [s.strip().upper() for s in raw.split(",") if s.strip()]
    return [s for s in wanted if s in YAHOO_SYMBOL] or list(SYMBOLS)


def _clean(rows: Iterable[dict]) -> list[dict]:
    """Drop empty bars, de-duplicate timestamps, sort oldest first."""
    seen: dict[int, dict] = {}
    for r in rows:
        if None in (r.get("open"), r.get("high"), r.get("low"), r.get("close")):
            continue
        ts = int(r["ts"])
        seen[ts] = {
            "ts": ts,
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
        }
    out = [seen[k] for k in sorted(seen)]
    if not out:
        raise ProviderError("no usable candles in the provider response")
    return out


def _yahoo(symbol: str, interval: str) -> list[dict]:
    ticker = YAHOO_SYMBOL[symbol]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    params = {
        "interval": YAHOO_INTERVAL[interval],
        "range": YAHOO_RANGE[interval],
        "includePrePost": "false",
        "events": "div,splits",
    }
    with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
        r = client.get(url, params=params)
    if r.status_code != 200:
        raise ProviderError(f"yahoo {ticker} {interval}: HTTP {r.status_code}")
    try:
        result = r.json()["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        stamps = result["timestamp"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ProviderError(f"yahoo {ticker} {interval}: unexpected payload ({exc})") from exc
    rows = [
        {
            "ts": stamps[i],
            "open": quote["open"][i],
            "high": quote["high"][i],
            "low": quote["low"][i],
            "close": quote["close"][i],
        }
        for i in range(len(stamps))
    ]
    return _clean(rows)


def _twelvedata(symbol: str, interval: str) -> list[dict]:
    key = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    if not key:
        raise ProviderError("TWELVEDATA_API_KEY is not set")
    params = {
        "symbol": TWELVEDATA_SYMBOL[symbol],
        "interval": interval,
        "outputsize": "400",
        "order": "ASC",
        "apikey": key,
    }
    with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
        r = client.get("https://api.twelvedata.com/time_series", params=params)
    if r.status_code != 200:
        raise ProviderError(f"twelvedata {symbol} {interval}: HTTP {r.status_code}")
    payload = r.json()
    if payload.get("status") == "error":
        raise ProviderError(f"twelvedata {symbol} {interval}: {payload.get('message')}")
    values = payload.get("values") or []
    if not values:
        raise ProviderError(f"twelvedata {symbol} {interval}: no candles")
    rows = []
    for v in values:
        # "2026-12-15 04:00:00", in the symbol's own market time (UTC for these)
        stamp = datetime.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S")
        rows.append(
            {
                "ts": int(stamp.replace(tzinfo=timezone.utc).timestamp()),
                "open": v["open"],
                "high": v["high"],
                "low": v["low"],
                "close": v["close"],
            }
        )
    return _clean(rows)


def fetch_candles(symbol: str, interval: str) -> list[dict]:
    """Fetch one symbol's candles from the configured provider (with fallback)."""
    symbol = symbol.upper()
    if symbol not in YAHOO_SYMBOL:
        raise ProviderError(f"unknown symbol {symbol}")
    order = [provider_name()]
    if os.environ.get("TWELVEDATA_API_KEY", "").strip() and "twelvedata" not in order:
        order.append("twelvedata")
    if "yahoo" not in order:
        order.append("yahoo")

    errors = []
    for name in order:
        try:
            if name == "twelvedata":
                return _twelvedata(symbol, interval)
            return _yahoo(symbol, interval)
        except Exception as exc:  # noqa: BLE001 - fall through to the next route
            errors.append(f"{name}: {exc}")
    raise ProviderError("; ".join(errors))
