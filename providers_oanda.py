"""OANDA v20 REST candles - the primary market-data route.

Prices come from OANDA's own v20 engine (the feed that fills orders there),
not from a delayed aggregator. Environment:

- ``OANDA_API_TOKEN`` personal access token (read at call time, never logged).
- ``OANDA_ENV`` = ``practice`` (default) or ``live``; the host follows it.

Endpoint: GET /v3/instruments/{instrument}/candles
  granularity=H1|M5, count=N, price=M (mid of bid/ask)

Same shape as every other provider: a list of closed candles
``{"ts": epoch_seconds, "open", "high", "low", "close"}`` sorted by time.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Iterable

import httpx

PRACTICE_HOST = "https://api-fxpractice.oanda.com"
LIVE_HOST = "https://api-fxtrade.oanda.com"

# logical symbol -> OANDA instruments, first one that answers wins
INSTRUMENTS: dict[str, tuple[str, ...]] = {
    "XAUUSD": ("XAU_USD",),
    "BTCUSD": ("BTC_USD",),
    "USDJPY": ("USD_JPY",),
    "GBPUSD": ("GBP_USD",),
    "US100": ("NAS100_USD", "US100_USD", "NAS100_USD"),
}

GRANULARITY = {
    "1m": "M1",
    "5m": "M5",
    "15m": "M15",
    "1h": "H1",
    "4h": "H4",
    "1d": "D",
    "1day": "D",
}

BARS = int(os.environ.get("OANDA_CANDLE_COUNT", "400"))
TIMEOUT = float(os.environ.get("MARKET_HTTP_TIMEOUT", "20"))

_resolved: dict[str, str] = {}


class OandaError(RuntimeError):
    """OANDA did not return usable candles."""


def configured() -> bool:
    return bool(os.environ.get("OANDA_API_TOKEN", "").strip())


def host() -> str:
    env = (os.environ.get("OANDA_ENV", "practice") or "practice").strip().lower()
    return LIVE_HOST if env in ("live", "fxtrade", "production") else PRACTICE_HOST


def resolved_instrument(symbol: str) -> str | None:
    return _resolved.get(symbol.upper())


def _token() -> str:
    token = os.environ.get("OANDA_API_TOKEN", "").strip()
    if not token:
        raise OandaError("OANDA_API_TOKEN is not set")
    return token


def _clean(rows: Iterable[dict]) -> list[dict]:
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
        raise OandaError("no usable candles in the OANDA response")
    return out


def _parse_time(value: str) -> int:
    # "2026-12-15T04:00:00.000000000Z"
    stamp = datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return int(stamp.timestamp())


def parse_payload(payload: dict) -> list[dict]:
    """OANDA candles JSON -> the shared candle shape (closed bars only)."""
    if payload.get("errorMessage"):
        raise OandaError(str(payload["errorMessage"]))
    rows = []
    for candle in payload.get("candles") or []:
        mid = candle.get("mid") or {}
        rows.append(
            {
                "ts": _parse_time(candle["time"]),
                "open": mid.get("o"),
                "high": mid.get("h"),
                "low": mid.get("l"),
                "close": mid.get("c"),
            }
        )
    return _clean(rows)


def fetch(symbol: str, interval: str, count: int | None = None) -> list[dict]:
    symbol = symbol.upper()
    gran = GRANULARITY.get(interval)
    if not gran:
        raise OandaError(f"unsupported interval {interval}")
    if symbol not in INSTRUMENTS:
        raise OandaError(f"unknown symbol {symbol}")

    headers = {
        "Authorization": f"Bearer {_token()}",
        "Accept": "application/json",
        "User-Agent": "msnr-fvg-bot/1.0",
    }
    params = {"granularity": gran, "count": str(int(count) if count else BARS), "price": "M"}

    candidates = list(INSTRUMENTS[symbol])
    known = _resolved.get(symbol)
    if known and known in candidates:
        candidates.remove(known)
        candidates.insert(0, known)

    errors: list[str] = []
    with httpx.Client(timeout=TIMEOUT, headers=headers, follow_redirects=True) as client:
        for inst in candidates:
            url = f"{host()}/v3/instruments/{inst}/candles"
            r = client.get(url, params=params)
            if r.status_code == 404:
                errors.append(f"{inst}: HTTP 404 (instrument not offered on this account)")
                continue
            if r.status_code == 401:
                raise OandaError(
                    "HTTP 401 - token rejected for this host "
                    "(a practice token and a live token are not interchangeable; check OANDA_ENV)"
                )
            if r.status_code != 200:
                raise OandaError(f"{inst} {gran}: HTTP {r.status_code} {r.text[:180]}")
            try:
                payload = r.json()
            except ValueError as exc:
                raise OandaError(f"{inst} {gran}: response was not JSON ({exc})") from exc
            rows = parse_payload(payload)
            _resolved[symbol] = inst
            return rows
    raise OandaError("; ".join(errors) or f"no instrument answered for {symbol}")
