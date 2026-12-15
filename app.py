"""Render web service for the MSNR FVG bot.

Endpoints
  GET  /health   -> liveness + what the loop is doing (never a secret)
  POST /scan     -> scan right now, alert on anything new
  GET  /signals  -> the last alerts this instance sent
  GET  /         -> one-line description

The background loop scans every SCAN_INTERVAL_MINUTES (default 5) and sends a
Telegram message for each new H1 FVG fill. It never trades: no MT5, no orders.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

import providers
import runner
import store
import telegram

INTERVAL_MINUTES = int(os.environ.get("SCAN_INTERVAL_MINUTES", "5"))
STARTUP_DELAY_SECONDS = int(os.environ.get("STARTUP_DELAY_SECONDS", "20"))

_loop_state: dict = {"running": False, "last_run": None, "last_error": None, "runs": 0}


async def _loop() -> None:
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    while True:
        _loop_state["running"] = True
        try:
            result = await asyncio.to_thread(runner.scan_once, None, True)
            _loop_state["last_run"] = result["scan_at"]
            _loop_state["last_error"] = "; ".join(result["errors"]) or None
        except Exception as exc:  # noqa: BLE001
            _loop_state["last_run"] = store.now_iso()
            _loop_state["last_error"] = f"{type(exc).__name__}: {exc}"
        _loop_state["runs"] += 1
        _loop_state["running"] = False
        await asyncio.sleep(max(1, INTERVAL_MINUTES) * 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="MSNR FVG bot", lifespan=lifespan)


def _admin_ok(token: str | None) -> None:
    expected = os.environ.get("ADMIN_TOKEN", "").strip()
    if expected and (token or "").strip() != expected:
        raise HTTPException(status_code=401, detail="bad or missing X-Admin-Token")


@app.get("/")
def root() -> dict:
    return {
        "service": "MSNR FVG bot",
        "rule": "H1 FVG: mid-gap entry, 0.25 ATR stop behind the gap, 2R target",
        "scan_interval_minutes": INTERVAL_MINUTES,
        "never_trades": True,
        "endpoints": ["/health", "/scan", "/signals"],
    }


def _iso(ts: int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec="seconds")


@app.get("/health")
def health() -> JSONResponse:
    state = store.load()
    now = datetime.now(timezone.utc)
    bars = state.get("last_bars") or {}
    newest = max(bars.values()) if bars else None
    body = {
        "status": "ok",
        "time_utc": now.isoformat(timespec="seconds"),
        "provider": providers.provider_name(),
        "provider_chain": providers.provider_chain(),
        "symbols": providers.symbols(),
        "scan_interval_minutes": INTERVAL_MINUTES,
        "telegram_configured": telegram.configured(),
        "oanda_key_present": bool(os.environ.get("OANDA_API_TOKEN", "").strip()),
        "oanda_env": (os.environ.get("OANDA_ENV", "practice") or "practice").strip().lower(),
        "oanda_instruments": {s: providers.providers_oanda.resolved_instrument(s) for s in bars},
        "market_key_present": bool(os.environ.get("TWELVEDATA_API_KEY", "").strip()),
        "last_scan": state.get("last_scan"),
        "last_error": state.get("last_error"),
        "last_bars": {s: _iso(t) for s, t in bars.items()},
        "newest_bar_utc": _iso(newest),
        "newest_bar_age_seconds": int(now.timestamp() - newest) if newest else None,
        "loop": _loop_state,
        "alerts_sent": len(state.get("log", [])),
    }
    return JSONResponse(body)


@app.post("/scan")
async def scan_now(x_admin_token: str | None = Header(default=None)) -> JSONResponse:
    _admin_ok(x_admin_token)
    result = await asyncio.to_thread(runner.scan_once, None, True)
    return JSONResponse(result)


@app.get("/scan")
async def scan_now_get(x_admin_token: str | None = Header(default=None)) -> JSONResponse:
    return await scan_now(x_admin_token)


@app.get("/signals")
def signals(limit: int = 20) -> dict:
    state = store.load()
    return {"count": len(state.get("log", [])), "signals": state.get("log", [])[-max(1, min(limit, 200)) :]}
