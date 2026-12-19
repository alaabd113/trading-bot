"""Render web service for the MSNR FVG bot.

Endpoints
  GET  /health   -> liveness + what the loops are doing (never a secret)
  POST /scan     -> scan right now, alert on anything new, close paper trades
  GET  /signals  -> the last alerts this instance sent
  GET  /paper    -> the paper book: balance, stats, open and closed trades
  GET  /market   -> trend, nearest support/resistance and last price now
  GET  /         -> one-line description

Background work
  * scan loop   - every SCAN_INTERVAL_MINUTES (5) it looks for H1 FVG fills,
                  opens a paper trade per signal and closes the ones that hit.
  * market loop - every MARKET_INTERVAL_MINUTES (120) it sends one short
                  market read per symbol.
  * poll loop   - long-polls Telegram for commands and button presses as soon
                  as TELEGRAM_BOT_TOKEN exists, and binds the first private
                  chat that writes as the owner (no TELEGRAM_CHAT_ID needed).

It never trades: no MT5, no broker, no orders. Paper only.
"""

from __future__ import annotations

import asyncio
import os
import urllib.parse
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from html import escape

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

import bot
import messages
import paper
import providers
import runner
import store
import stratbooks
import strategy_runner
import telegram
import users

VERSION = "2.5"
INTERVAL_MINUTES = int(os.environ.get("SCAN_INTERVAL_MINUTES", "5"))
MARKET_INTERVAL_MINUTES = int(os.environ.get("MARKET_INTERVAL_MINUTES", "120"))
STARTUP_DELAY_SECONDS = int(os.environ.get("STARTUP_DELAY_SECONDS", "20"))
STRATEGY_INTERVAL_MINUTES = int(os.environ.get("STRATEGY_INTERVAL_MINUTES", "5"))
FRESH_BOOT_HOLD_SECONDS = int(os.environ.get("FRESH_BOOT_HOLD_SECONDS", "600"))
STATE_RESTORE = store.restore_from_env()
# A deploy that comes up with neither a state file nor a snapshot in the
# environment holds the loops for a few minutes instead of alerting on a fresh
# 1,000 book; a deploy that restored a snapshot starts at once.
BOOT_HOLD_SECONDS = FRESH_BOOT_HOLD_SECONDS if STATE_RESTORE == "empty" else 0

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
    "strategy_runs": 0,
    "last_strategy": None,
    "last_strategy_error": None,
}


async def _scan_loop() -> None:
    await asyncio.sleep(STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    while True:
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
        try:
            rows = await asyncio.to_thread(runner.market_snapshot)
            _loop_state["market_runs"] += 1
            _loop_state["last_market"] = store.now_iso()
            _loop_state["last_market_error"] = None
            if telegram.configured():
                await asyncio.to_thread(
                    telegram.send_all, messages.market_digest(rows), messages.menu_keyboard()
                )
        except Exception as exc:  # noqa: BLE001
            _loop_state["last_market_error"] = f"{type(exc).__name__}: {exc}"


async def _strategy_loop() -> None:
    """Every STRATEGY_INTERVAL_MINUTES: close/open the strategy books on new bars."""
    await asyncio.sleep(STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    while True:
        try:
            result = await asyncio.to_thread(strategy_runner.run_once, True)
            _loop_state["last_strategy"] = result["scan_at"]
            _loop_state["last_strategy_error"] = "; ".join(result["errors"]) or None
        except Exception as exc:  # noqa: BLE001
            _loop_state["last_strategy"] = store.now_iso()
            _loop_state["last_strategy_error"] = f"{type(exc).__name__}: {exc}"
        _loop_state["strategy_runs"] += 1
        await asyncio.sleep(max(1, STRATEGY_INTERVAL_MINUTES) * 60)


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
                await asyncio.sleep(5)
                continue
            _loop_state["poll_error"] = None
            for update in updates:
                offset = max(offset, int(update.get("update_id") or 0) + 1)
                result = await asyncio.to_thread(bot.handle_update, update)
                _loop_state["poll_updates"] += 1
                _loop_state["last_command"] = {"at": store.now_iso(), "result": result}
            if updates:
                await asyncio.to_thread(store.kv_set, "tg_offset", offset)
        except Exception as exc:  # noqa: BLE001
            _loop_state["poll_error"] = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [
        asyncio.create_task(_scan_loop()),
        asyncio.create_task(_strategy_loop()),
        asyncio.create_task(_market_loop()),
        asyncio.create_task(_poll_loop()),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()


app = FastAPI(title="MSNR FVG bot", version=VERSION, lifespan=lifespan)


def _admin_ok(token: str | None) -> None:
    expected = os.environ.get("ADMIN_TOKEN", "").strip()
    if expected and (token or "").strip() != expected:
        raise HTTPException(status_code=401, detail="bad or missing X-Admin-Token")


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
            "/admin",
        ],
    }


def _users_overview() -> dict:
    records = users.listing()
    out = {"total": len(records), "approved": 0, "pending": 0, "blocked": 0}
    for rec in records:
        st = "approved" if str(rec.get("id")) == users.admin_id() else str(rec.get("status") or "pending")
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
            "startup_hold_seconds": BOOT_HOLD_SECONDS,
            "state_seed_present": bool(
                (os.environ.get("PAPER_STATE_GZ") or os.environ.get("PAPER_STATE_JSON") or "").strip()
            ),
            "admin_token_present": bool(os.environ.get("ADMIN_TOKEN", "").strip()),
            "users": _users_overview(),
            "strategies": _strategy_overview(),
        }
    )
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


# --------------------------------------------------------------------------- admin page


def _admin_token_ok(token: str | None) -> bool:
    expected = os.environ.get("ADMIN_TOKEN", "").strip()
    return bool(expected) and (token or "").strip() == expected


def _admin_html(token: str, message: str | None = None) -> str:
    admin = users.admin_id()
    records = sorted(
        users.listing(),
        key=lambda r: (
            0 if r.get("status") == "pending" else 1,
            str(r.get("first_seen") or ""),
        ),
    )
    labels = {"approved": "معتمد", "pending": "منتظر", "blocked": "موقوف"}
    rows: list[str] = []
    for rec in records:
        cid = str(rec.get("id") or "")
        is_admin = cid == admin
        st = "approved" if is_admin else str(rec.get("status") or "pending")
        uname = escape("@" + str(rec.get("username") or "")) if rec.get("username") else ""
        name = escape(str(rec.get("name") or "-"))
        seen = escape(str(rec.get("first_seen") or "-"))
        if is_admin:
            buttons = '<span class="adm">أدمن</span>'
        else:
            forms = []
            if st != "approved":
                forms.append(_admin_form(token, cid, "approve", "تفعيل", "ok"))
            if st != "blocked":
                forms.append(_admin_form(token, cid, "block", "إيقاف", "no"))
            elif st == "blocked":
                forms.append(_admin_form(token, cid, "unblock", "رفع الإيقاف", "ok"))
            buttons = " ".join(forms)
        rows.append(
            f"<tr><td><code>{escape(cid)}</code></td><td>{uname}</td>"
            f"<td>{name}</td><td class=\"{st}\">{labels.get(st, st)}</td>"
            f"<td>{seen}</td><td>{buttons}</td></tr>"
        )
    body_rows = "\n".join(rows) or (
        '<tr><td colspan="6">لا يوجد مستخدمون بعد</td></tr>'
    )
    note = f'<p class="msg">{escape(message)}</p>' if message else ""
    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>إدارة مستخدمي البوت</title>
<style>
body {{ font-family: system-ui, Tahoma, sans-serif; background: #f5f6f8; color: #1c2430; margin: 0; padding: 24px; }}
h1 {{ font-size: 22px; margin: 0 0 6px; }}
p.sub {{ color: #5b6675; margin: 0 0 18px; }}
table {{ width: 100%; border-collapse: collapse; background: #fff; border-radius: 10px; overflow: hidden; }}
th, td {{ padding: 10px 12px; border-bottom: 1px solid #e6e9ee; text-align: right; font-size: 14px; }}
th {{ background: #eef1f5; }}
code {{ direction: ltr; unicode-bidi: embed; }}
.approved {{ color: #0a7d3b; }}
.pending {{ color: #a36100; }}
.blocked {{ color: #b02525; }}
.adm {{ font-weight: 700; }}
form {{ display: inline; }}
button {{ border: 0; border-radius: 6px; padding: 6px 12px; cursor: pointer; font-size: 13px; }}
button.ok {{ background: #178a4b; color: #fff; }}
button.no {{ background: #c0392b; color: #fff; }}
.msg {{ background: #e7f5ec; border: 1px solid #b9e0c6; padding: 8px 12px; border-radius: 8px; }}
</style>
</head>
<body>
<h1>إدارة مستخدمي البوت</h1>
<p class="sub">من يرسل /start يُسجَّل منتظراً. التفعيل يفتح له البوت والإشارات، والإيقاف يمنعه.</p>
{note}
<table>
<thead><tr><th>المعرّف</th><th>المستخدم</th><th>الاسم</th><th>الحالة</th><th>أول ظهور</th><th>إجراء</th></tr></thead>
<tbody>
{body_rows}
</tbody>
</table>
</body>
</html>"""


def _admin_form(token: str, cid: str, action: str, label: str, css: str) -> str:
    return (
        f'<form method="post" action="/admin">'
        f'<input type="hidden" name="token" value="{escape(token)}">'
        f'<input type="hidden" name="id" value="{escape(cid)}">'
        f'<input type="hidden" name="action" value="{escape(action)}">'
        f'<button class="{css}" type="submit">{escape(label)}</button></form>'
    )


@app.get("/admin", response_class=HTMLResponse)
def admin_page(
    token: str | None = None, x_admin_token: str | None = Header(default=None)
) -> HTMLResponse:
    tok = token or x_admin_token or ""
    if not _admin_token_ok(tok):
        return HTMLResponse(
            "<!doctype html><html lang=\"ar\" dir=\"rtl\"><meta charset=\"utf-8\">"
            "<h1>403</h1><p>رمز الأدمن غير صحيح أو غير مضبوط.</p></html>",
            status_code=403,
        )
    return HTMLResponse(_admin_html(tok))


@app.post("/admin", response_class=HTMLResponse)
async def admin_action(
    request: Request,
    token: str | None = None,
    x_admin_token: str | None = Header(default=None),
) -> HTMLResponse:
    raw = await request.body()
    form = {
        key: values[-1]
        for key, values in urllib.parse.parse_qs(
            raw.decode("utf-8", "replace"), keep_blank_values=True
        ).items()
    }
    tok = form.get("token") or token or x_admin_token or ""
    if not _admin_token_ok(tok):
        return HTMLResponse(
            "<!doctype html><html lang=\"ar\" dir=\"rtl\"><meta charset=\"utf-8\">"
            "<h1>403</h1><p>رمز الأدمن غير صحيح أو غير مضبوط.</p></html>",
            status_code=403,
        )
    cid = str(form.get("id") or "").strip()
    action = str(form.get("action") or "").strip()
    message = "إجراء غير معروف"
    if action == "approve":
        rec = users.set_status(cid, "approved")
        message = f"تم تفعيل {cid}" if rec else "المستخدم غير موجود"
    elif action == "block":
        if users.is_admin(cid):
            message = "الأدمن ما بينوقف"
        else:
            rec = users.set_status(cid, "blocked")
            message = f"تم إيقاف {cid}" if rec else "المستخدم غير موجود"
    elif action == "unblock":
        rec = users.unblock(cid)
        message = f"تم رفع الإيقاف عن {cid}" if rec else "المستخدم غير موجود"
    return HTMLResponse(_admin_html(tok, message))
