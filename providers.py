"""Market data for the FVG scanner.

Routes, tried in order (see ``provider_chain``):

1. ``oanda`` - OANDA v20 REST, the broker's own practice/live feed. Used when
   ``OANDA_API_TOKEN`` is set. No delay on top of the broker's own prices.
2. ``twelvedata`` - used when ``TWELVEDATA_API_KEY`` is set. Free tier is
   delayed and capped (8 credits/min, 800/day), so it is the backup.
3. ``yahoo`` - public chart endpoint, no key. Last resort: Yahoo refuses
   datacenter IPs (HTTP 429), so on a cloud host this one only exists as a
   local fallback.

Every provider returns the same shape: a list of closed candles
``{"ts": int_epoch_seconds, "open", "high", "low", "close"}`` sorted by time.
Keys are read from the env at call time and are never written to a file or a log.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Iterable

import httpx

import providers_oanda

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
    # Twelve Data's free plan carries no index feed (NDX is not served), so the
    # Nasdaq-100 is read through QQQ, the ETF that tracks the same index.
    "US100": "QQQ",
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


_LAST_OK: str | None = None


def provider_chain() -> list[str]:
    """The routes to try, in order, from what is configured."""
    forced = os.environ.get("MARKET_PROVIDER", "").strip().lower()
    order: list[str] = []
    if forced and forced != "auto":
        order.append(forced)
    if providers_oanda.configured():
        order.append("oanda")
    if os.environ.get("TWELVEDATA_API_KEY", "").strip():
        order.append("twelvedata")
    order.append("yahoo")
    seen: list[str] = []
    for name in order:
        if name not in seen:
            seen.append(name)
    return seen


def provider_name() -> str:
    """The route that actually served the last candles (a forced provider only decides who goes first)."""
    if _LAST_OK:
        return _LAST_OK
    forced = os.environ.get("MARKET_PROVIDER", "").strip().lower()
    if forced and forced != "auto":
        return forced
    chain = provider_chain()
    return chain[0] if chain else "none"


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
    if interval not in YAHOO_INTERVAL:
        raise ProviderError(f"yahoo: interval {interval} is not supported here")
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
    if interval not in ("1h", "5m"):
        raise ProviderError(f"twelvedata: interval {interval} is not supported here")
    params = {
        "symbol": TWELVEDATA_SYMBOL[symbol],
        "interval": interval,
        "outputsize": "400",
        "order": "ASC",
        "timezone": "UTC",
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
        # "2026-12-15 04:00:00", asked for in UTC with the timezone param above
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


def fetch_candles(symbol: str, interval: str, count: int | None = None) -> list[dict]:
    """Fetch one symbol's candles from the configured provider (with fallback)."""
    global _LAST_OK
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        raise ProviderError(f"unknown symbol {symbol}")

    errors = []
    for name in provider_chain():
        try:
            if name == "oanda":
                rows = providers_oanda.fetch(symbol, interval, count)
            elif name == "twelvedata":
                rows = _twelvedata(symbol, interval)
            elif name == "yahoo":
                rows = _yahoo(symbol, interval)
            else:
                raise ProviderError(f"unknown provider {name}")
        except Exception as exc:  # noqa: BLE001 - fall through to the next route
            errors.append(f"{name}: {exc}")
            continue
        _LAST_OK = name
        return rows
    raise ProviderError("; ".join(errors))
