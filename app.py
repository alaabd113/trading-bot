"""Render web service for the MSNR FVG bot.

Endpoints
  GET  /health   -> liveness + what the loops are doing (never a secret)
  GET  /ready    -> light public readiness: status word + version only
  POST /scan     -> scan right now, alert on anything new, close paper trades
  GET  /signals  -> the last alerts this instance sent
  GET  /paper    -> the paper book: balance, stats, open and closed trades
  GET  /market   -> trend, nearest support/resistance and last price now
  GET  /         -> one-line description

Administration lives in Telegram only (/users, /grant, /approve, /block, /unblock,
/performance, /health);
there is no admin web page or web admin token.

Background work
  * scan loop   - every SCAN_INTERVAL_MINUTES (5) it looks for H1 FVG fills,
                  opens a paper trade per signal and closes the ones that hit.
  * market loop - every MARKET_INTERVAL_MINUTES (120) it sends one short
                  market read per symbol.
  * poll loop   - long-polls Telegram for commands and button presses as soon
                  as TELEGRAM_BOT_TOKEN exists, and binds the first private
                  chat that writes as the owner (no TELEGRAM_CHAT_ID needed).
  * monitor loop- every MONITOR_INTERVAL_MINUTES (5) checks that the scan,
                  strategy and Telegram loops are alive and alerts the owner
                  chat once when one breaks and once when it recovers.
  * keepalive  - every KEEPALIVE_INTERVAL_MINUTES (10) requests the service's
                  own public URL (RENDER_EXTERNAL_URL) so a free instance
                  does not idle to sleep; /health shows its runs and last error.

It never trades: no MT5, no broker, no orders. Paper only.
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

import bot
import messages
import monitor
import paper
import persist
import providers
import runner
import store
import stratbooks
import strategy_runner
import telegram
import users

VERSION = "2.12"
INTERVAL_MINUTES = int(os.environ.get("SCAN_INTERVAL_MINUTES", "5"))
MARKET_INTERVAL_MINUTES = int(os.environ.get("MARKET_INTERVAL_MINUTES", "120"))
STARTUP_DELAY_SECONDS = int(os.environ.get("STARTUP_DELAY_SECONDS", "20"))
STRATEGY_INTERVAL_MINUTES = int(os.environ.get("STRATEGY_INTERVAL_MINUTES", "5"))
MONITOR_INTERVAL_MINUTES = monitor.interval_minutes("MONITOR_INTERVAL_MINUTES", 5)
FRESH_BOOT_HOLD_SECONDS = int(os.environ.get("FRESH_BOOT_HOLD_SECONDS", "600"))
KEEPALIVE_INTERVAL_MINUTES = max(1, int(os.environ.get("KEEPALIVE_INTERVAL_MINUTES", "10")))
KEEPALIVE_URL = (
    os.environ.get("KEEPALIVE_URL", "").strip()
    or os.environ.get("RENDER_EXTERNAL_URL", "").strip()
)
# Durable state first: the newest snapshot in the GitHub repo (or the one in
# the environment, whichever is newer), then the environment snapshot alone.
STATE_RESTORE = "empty"
try:
    STATE_RESTORE = persist.restore_latest()
except Exception as exc:  # noqa: BLE001 - the repo must never block boot
    persist.status["last_error"] = f"restore: {type(exc).__name__}: {exc}"
if STATE_RESTORE in ("empty", "unavailable", "invalid"):
    STATE_RESTORE = store.restore_from_env()
# A deploy that comes up with neither a state file nor a snapshot in the
# environment holds the loops for a few minutes instead of alerting on a fresh
# 1,000 book; a deploy that restored a snapshot starts at once.
BOOT_HOLD_SECONDS = FRESH_BOOT_HOLD_SECONDS if STATE_RESTORE == "empty" else 0
persist.prime_fingerprint()

_loop_state: dict = {
    "scan_running": False,
    "scans": 0,
    "last_run": None,
    "last_error": None,
    "market_runs": 0,
    "last_market": None,
    "last_market_error": None,
    "poll_runs": 0,
    "poll_updates": 0,
    "last_poll": None,
    "poll_error": None,
    "last_command": None,
    "last_command_seconds": None,
    "last_update_lag_seconds": None,
    "max_update_lag_seconds": None,
    "keepalive_runs": 0,
    "last_keepalive": None,
    "keepalive_error": None,
    "strategy_runs": 0,
    "last_strategy": None,
    "last_strategy_error": None,
}


async def _scan_loop() -> None:
    await asyncio.sleep(STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    while True:
        if bot.maintenance_on():
            _loop_state["scan_running"] = False
            await asyncio.sleep(max(1, INTERVAL_MINUTES) * 60)
            continue
        _loop_state["scan_running"] = True
        try:
            result = await asyncio.to_thread(runner.scan_once, None, True)
            _loop_state["last_run"] = result["scan_at"]
            _loop_state["last_error"] = "; ".join(result["errors"]) or None
        except Exception as exc:  # noqa: BLE001
            _loop_state["last_run"] = store.now_iso()
            _loop_state["last_error"] = f"{type(exc).__name__}: {exc}"
        _loop_state["scans"] += 1
        _loop_state["scan_running"] = False
        await asyncio.sleep(max(1, INTERVAL_MINUTES) * 60)


def _seconds_to_next_slot(interval_minutes: int) -> float:
    """Seconds until the next clock slot (120 -> the next even hour)."""
    now = datetime.now(timezone.utc)
    seconds_of_day = now.hour * 3600 + now.minute * 60 + now.second
    step = max(15, interval_minutes) * 60
    return max(30.0, step - (seconds_of_day % step))


async def _market_loop() -> None:
    await asyncio.sleep(STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    while True:
        await asyncio.sleep(_seconds_to_next_slot(MARKET_INTERVAL_MINUTES))
        if bot.maintenance_on():
            continue
        try:
            rows = await asyncio.to_thread(runner.market_snapshot)
            _loop_state["market_runs"] += 1
            _loop_state["last_market"] = store.now_iso()
            _loop_state["last_market_error"] = None
            if telegram.configured():
                await asyncio.to_thread(
                    telegram.send,
                    messages.market_digest(rows),
                    messages.admin_menu_keyboard(),
                    telegram.owner_chat(),
                )
        except Exception as exc:  # noqa: BLE001
            _loop_state["last_market_error"] = f"{type(exc).__name__}: {exc}"


async def _strategy_loop() -> None:
    """Every STRATEGY_INTERVAL_MINUTES: close/open the strategy books on new bars."""
    await asyncio.sleep(STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    while True:
        if bot.maintenance_on():
            await asyncio.sleep(max(1, STRATEGY_INTERVAL_MINUTES) * 60)
            continue
        try:
            result = await asyncio.to_thread(strategy_runner.run_once, True)
            _loop_state["last_strategy"] = result["scan_at"]
            _loop_state["last_strategy_error"] = "; ".join(result["errors"]) or None
        except Exception as exc:  # noqa: BLE001
            _loop_state["last_strategy"] = store.now_iso()
            _loop_state["last_strategy_error"] = f"{type(exc).__name__}: {exc}"
        _loop_state["strategy_runs"] += 1
        await asyncio.sleep(max(1, STRATEGY_INTERVAL_MINUTES) * 60)


def _update_lag(update: dict) -> float | None:
    """Seconds between a message's Telegram date and now (None for button presses)."""
    message = update.get("message") or {}
    date = message.get("date")
    if date is None:
        return None
    try:
        return round(max(0.0, time.time() - float(date)), 1)
    except (TypeError, ValueError):
        return None


def _keepalive_ping() -> tuple[bool, str]:
    url = KEEPALIVE_URL.rstrip("/") + "/health"
    try:
        with httpx.Client(timeout=15) as client:
            response = client.get(url)
        return response.status_code == 200, f"HTTP {response.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


async def _keepalive_loop() -> None:
    """Request the service's own public URL so a free instance does not idle to sleep."""
    if not KEEPALIVE_URL:
        return
    await asyncio.sleep(60)
    while True:
        try:
            ok, detail = await asyncio.to_thread(_keepalive_ping)
            _loop_state["keepalive_runs"] += 1
            _loop_state["last_keepalive"] = store.now_iso()
            _loop_state["keepalive_error"] = None if ok else detail
        except Exception as exc:  # noqa: BLE001
            _loop_state["keepalive_error"] = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(KEEPALIVE_INTERVAL_MINUTES * 60)


async def _poll_loop() -> None:
    """Long-poll whenever a token exists; the owner chat binds itself on /start."""
    if not telegram.token_present():
        return
    await asyncio.to_thread(telegram.drop_webhook)
    offset = int(store.kv_get("tg_offset") or 0)
    while True:
        try:
            worked, updates, error = await asyncio.to_thread(
                telegram.get_updates, offset, 25
            )
            _loop_state["poll_runs"] += 1
            _loop_state["last_poll"] = store.now_iso()
            if not worked:
                _loop_state["poll_error"] = error
                await asyncio.sleep(2)
                continue
            _loop_state["poll_error"] = None
            for update in updates:
                offset = max(offset, int(update.get("update_id") or 0) + 1)
                lag = _update_lag(update)
                started = time.time()
                result = await asyncio.to_thread(bot.handle_update, update)
                _loop_state["poll_updates"] += 1
                _loop_state["last_command_seconds"] = round(time.time() - started, 2)
                if lag is not None:
                    _loop_state["last_update_lag_seconds"] = lag
                    previous = _loop_state.get("max_update_lag_seconds")
                    _loop_state["max_update_lag_seconds"] = (
                        lag if previous is None else max(float(previous), lag)
                    )
                _loop_state["last_command"] = {"at": store.now_iso(), "result": result}
            if updates:
                await asyncio.to_thread(store.kv_set, "tg_offset", offset)
        except Exception as exc:  # noqa: BLE001
            _loop_state["poll_error"] = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(2)


async def _state_push_loop() -> None:
    """Write the snapshot to the GitHub repo whenever the state changes."""
    if not persist.token():
        return
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            await asyncio.to_thread(persist.push_if_changed)
        except Exception as exc:  # noqa: BLE001
            persist.status["last_error"] = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(persist.PUSH_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    monitor.bind(_loop_state, STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    tasks = [
        asyncio.create_task(_scan_loop()),
        asyncio.create_task(_strategy_loop()),
        asyncio.create_task(_market_loop()),
        asyncio.create_task(_poll_loop()),
        asyncio.create_task(_keepalive_loop()),
        asyncio.create_task(_state_push_loop()),
        asyncio.create_task(monitor.loop()),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()


app = FastAPI(title="MSNR FVG bot", version=VERSION, lifespan=lifespan)


def _iso(ts: int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec="seconds")


@app.get("/")
def root() -> dict:
    return {
        "service": "MSNR FVG bot",
        "version": VERSION,
        "rule": "H1 FVG: mid-gap entry, 0.25 ATR stop behind the gap, 2R target",
        "scan_interval_minutes": INTERVAL_MINUTES,
        "market_interval_minutes": MARKET_INTERVAL_MINUTES,
        "paper_start_balance": paper.START_BALANCE,
        "never_trades": True,
        "endpoints": [
            "/health",
            "/scan",
            "/signals",
            "/paper",
            "/strategies",
            "/state",
            "/market",
            "/preview",
            "/selftest",
            "/ready",
        ],
    }


def _users_overview() -> dict:
    records = users.listing()
    out = {"total": len(records), "approved": 0, "pending": 0, "blocked": 0, "expired": 0}
    for rec in records:
        st = users.status(rec.get("id"))
        if st == "admin":
            st = "approved"
        if st in out:
            out[st] += 1
    return out


def _strategy_overview() -> dict:
    out: dict = {}
    for bid in stratbooks.BOOK_IDS:
        st = stratbooks.stats(stratbooks.load(bid))
        out[bid] = {
            "balance": st["balance"],
            "closed": st["closed"],
            "open": st["open"],
            "pending": st["pending"],
        }
    return out


@app.get("/health")
def health() -> JSONResponse:
    snapshot = runner.status_snapshot(_loop_state)
    state = store.load()
    bars = state.get("last_bars") or {}
    strategy_dup_blocked = sum(
        int(stratbooks.load(bid).get("duplicate_sends_blocked") or 0)
        for bid in stratbooks.BOOK_IDS
    )
    body = dict(snapshot)
    body.update(
        {
            "status": "ok",
            "version": VERSION,
            "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "scan_interval_minutes": INTERVAL_MINUTES,
            "market_interval_minutes": MARKET_INTERVAL_MINUTES,
            "telegram_token_present": telegram.token_present(),
            "telegram_configured": telegram.configured(),
            "owner_chat_id_bound": telegram.owner_bound(),
            "owner_chat_source": telegram.owner_source(),
            "owner_chat_id": telegram.owner_chat() or None,
            "owner_chat_bound_since": telegram.owner_since(),
            "oanda_key_present": bool(os.environ.get("OANDA_API_TOKEN", "").strip()),
            "oanda_env": (os.environ.get("OANDA_ENV", "practice") or "practice").strip().lower(),
            "oanda_instruments": {
                s: providers.providers_oanda.resolved_instrument(s) for s in bars
            },
            "market_key_present": bool(os.environ.get("TWELVEDATA_API_KEY", "").strip()),
            "last_bars": {s: _iso(t) for s, t in bars.items()},
            "newest_bar_utc": _iso(max(bars.values())) if bars else None,
            "strategy_interval_minutes": STRATEGY_INTERVAL_MINUTES,
            "strategy_runs": _loop_state.get("strategy_runs"),
            "last_strategy": _loop_state.get("last_strategy"),
            "last_strategy_error": _loop_state.get("last_strategy_error"),
            "state_restore": STATE_RESTORE,
            "state_persist": {
                "repo": persist.REPO,
                "enabled": persist.status.get("enabled"),
                "restore": persist.status.get("restore"),
                "restore_at": persist.status.get("restore_at"),
                "pushes": persist.status.get("pushes"),
                "last_push": persist.status.get("last_push"),
                "last_error": persist.status.get("last_error"),
            },
            "startup_hold_seconds": BOOT_HOLD_SECONDS,
            "maintenance": bot.maintenance_on(),
            "required_channel": bot.required_channel() or None,
            "state_seed_present": bool(
                (os.environ.get("PAPER_STATE_GZ") or os.environ.get("PAPER_STATE_JSON") or "").strip()
            ),
            "duplicate_sends_blocked": int(snapshot.get("duplicate_sends_blocked") or 0)
            + strategy_dup_blocked,
            "duplicate_sends_blocked_h1": int(snapshot.get("duplicate_sends_blocked") or 0),
            "duplicate_sends_blocked_strategies": strategy_dup_blocked,
            "users": _users_overview(),
            "strategies": _strategy_overview(),
            "monitor_interval_minutes": MONITOR_INTERVAL_MINUTES,
            "monitor": monitor.check(_loop_state),
            "keepalive": {
                "url_set": bool(KEEPALIVE_URL),
                "interval_minutes": KEEPALIVE_INTERVAL_MINUTES,
                "runs": _loop_state.get("keepalive_runs"),
                "last": _loop_state.get("last_keepalive"),
                "error": _loop_state.get("keepalive_error"),
            },
        }
    )
    return JSONResponse(body)


@app.get("/ready")
def ready() -> JSONResponse:
    """Public readiness word: no balance, no counts, no ids, no secrets."""
    result = monitor.check(_loop_state)
    body = {"status": result["status"], "version": VERSION}
    status_code = 503 if result["status"] == "stale" else 200
    return JSONResponse(body, status_code=status_code, headers={"Cache-Control": "no-store"})


@app.post("/scan")
async def scan_now() -> JSONResponse:
    result = await asyncio.to_thread(runner.scan_once, None, True)
    return JSONResponse(result)


@app.get("/scan")
async def scan_now_get() -> JSONResponse:
    return await scan_now()


@app.get("/signals")
def signals(limit: int = 20) -> dict:
    state = store.load()
    log = state.get("log") or []
    return {"count": len(log), "signals": log[-max(1, min(limit, 200)):]}


@app.get("/paper")
def paper_state(limit: int = 10) -> dict:
    book = paper.load()
    stats = paper.stats(book)
    return {
        "balance": stats["balance"],
        "start_balance": stats["start_balance"],
        "net": stats["net"],
        "closed": stats["closed"],
        "open": stats["open"],
        "wins": stats["wins"],
        "losses": stats["losses"],
        "win_rate": stats["win_rate"],
        "total_r": stats["total_r"],
        "curve": stats["curve"][-20:],
        "open_trades": paper.open_trades(book),
        "last_trades": paper.last_trades(book, max(1, min(limit, 50))),
        "reset_on_redeploy": os.environ.get("DATA_DIR", "data") == "data",
    }


@app.get("/strategies")
def strategies_state(limit: int = 5) -> dict:
    """Every strategy book: balance, stats, open/pending trades, last trades."""
    lim = max(1, min(limit, 50))
    books = [stratbooks.summary(bid, lim) for bid in stratbooks.BOOK_IDS]
    return {
        "count": len(books),
        "books": books,
        "paper_balance": paper.stats(paper.load())["balance"],
    }


@app.get("/state")
def state_snapshot() -> dict:
    """The full runtime state (paper book, alert state, kv, strategy books)."""
    return store.snapshot()


@app.get("/market")
async def market_now() -> dict:
    rows = await asyncio.to_thread(runner.market_snapshot)
    out = {
        "at": store.now_iso(),
        "count": len(rows),
        "market": rows,
    }
    if not rows:
        out["error"] = (store.load().get("last_error") or "no candles")
    return out


@app.get("/bot")
def bot_state() -> dict:
    """What the poller has seen; no token, no chat id."""
    return {
        "telegram_configured": telegram.configured(),
        "owner_chat_id_bound": telegram.owner_bound(),
        "owner_chat_source": telegram.owner_source(),
        "offset": store.kv_get("tg_offset"),
        "last_command": _loop_state.get("last_command"),
        "last_command_seconds": _loop_state.get("last_command_seconds"),
        "last_update_lag_seconds": _loop_state.get("last_update_lag_seconds"),
        "max_update_lag_seconds": _loop_state.get("max_update_lag_seconds"),
        "poll_runs": _loop_state.get("poll_runs"),
        "poll_updates": _loop_state.get("poll_updates"),
        "last_poll": _loop_state.get("last_poll"),
        "poll_error": _loop_state.get("poll_error"),
    }


@app.get("/preview")
async def preview() -> JSONResponse:
    """The three owner screens as they will arrive, rendered from live data."""
    rows = await asyncio.to_thread(runner.market_snapshot)
    stats = paper.stats(paper.load())
    return JSONResponse(
        {
            "version": VERSION,
            "at": store.now_iso(),
            "menu": messages.welcome(),
            "market": messages.market_digest(rows),
            "balance": messages.balance_message(stats),
        }
    )


@app.get("/selftest")
async def selftest() -> JSONResponse:
    """Send menu + market + wallet to the bound owner chat and report each result."""
    if not telegram.configured():
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "version": VERSION,
                "error": "telegram_not_configured",
                "detail": "no token, or no owner chat bound yet (send /start to the bot)",
            },
        )
    rows = await asyncio.to_thread(runner.market_snapshot)
    stats = paper.stats(paper.load())
    screens = [
        ("menu", messages.welcome(), messages.menu_keyboard()),
        ("market", messages.market_digest(rows), None),
        ("balance", messages.balance_message(stats), None),
    ]
    results: list[dict] = []
    for screen, text, keyboard in screens:
        ok, detail = await asyncio.to_thread(
            telegram.send, text, keyboard, telegram.owner_chat()
        )
        results.append(
            {"screen": screen, "sent": bool(ok), "detail": detail, "chars": len(text)}
        )
    body = {
        "ok": all(item["sent"] for item in results),
        "version": VERSION,
        "at": store.now_iso(),
        "owner_chat_source": telegram.owner_source(),
        "sent": results,
    }
    if not body["ok"]:
        body["error"] = next(item["detail"] for item in results if not item["sent"])
    return JSONResponse(body)
