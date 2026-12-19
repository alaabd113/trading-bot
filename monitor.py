"""Self-monitoring: are the scan, strategy and Telegram loops alive?

Every MONITOR_INTERVAL_MINUTES (5) the loop reads the in-memory loop state:

  ok          every loop ran within its limit and no error is recorded
  degraded    loops run but an error was recorded on the last pass
  stale       a loop did not run within its limit (or never started)
  starting    the service just booted and the first pass is not done yet
  maintenance the admin paused the bot on purpose (no alerts)

The owner chat (TELEGRAM_CHAT_ID) gets one message when the status turns
stale/degraded and one when it recovers to ok; the same set of failing checks
is never re-sent, and a different set (an escalation) is. After maintenance is
switched off the loops get one full interval before staleness counts.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import messages
import store
import telegram

POLL_LIMIT_SECONDS = 150
PROBLEM = ("stale", "degraded")

NY = ZoneInfo("America/New_York")
LOCAL = ZoneInfo("Europe/Berlin")

START = time.time()
_LOOPS: dict = {}
_DELAY = 0.0


def interval_minutes(key: str, default: int) -> int:
    try:
        return max(1, int(float(os.environ.get(key, "") or default)))
    except (TypeError, ValueError):
        return default


def _scan_limit() -> int:
    return interval_minutes("SCAN_INTERVAL_MINUTES", 5) * 60 + 240


def _strategy_limit() -> int:
    return interval_minutes("STRATEGY_INTERVAL_MINUTES", 5) * 60 + 420


def bind(state: dict, delay: float = 0.0) -> None:
    """Point the monitor at the live loop-state dict (called once at startup)."""
    global _LOOPS, _DELAY
    _LOOPS = state
    _DELAY = float(delay)


def loop_state() -> dict:
    return _LOOPS


def _epoch(value) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _grace_base() -> float | None:
    """When maintenance was last switched off, so the first pass is not stale."""
    try:
        return _epoch(store.kv_get("maintenance_off_at"))
    except Exception:  # noqa: BLE001
        return None


def check(
    state: dict | None = None,
    now: float | None = None,
    started: float | None = None,
    delay: float | None = None,
    maintenance: bool | None = None,
) -> dict:
    """One read-only look at the loop state. No network, no writes."""
    state = _LOOPS if state is None else state
    now = time.time() if now is None else float(now)
    started = START if started is None else float(started)
    delay = _DELAY if delay is None else float(delay)
    if maintenance is None:
        try:
            maintenance = bool(store.kv_get("maintenance"))
        except Exception:  # noqa: BLE001
            maintenance = False
    if maintenance:
        return {"status": "maintenance", "missing": [], "errors": []}
    token = telegram.token_present()
    grace = _grace_base()
    missing: list[str] = []
    for field, limit in (
        ("last_run", _scan_limit()),
        ("last_strategy", _strategy_limit()),
        ("last_poll", POLL_LIMIT_SECONDS),
    ):
        if field == "last_poll" and not token:
            continue
        stamp = _epoch(state.get(field))
        reference = stamp if stamp is not None else started + delay
        if grace is not None and reference < grace:
            reference = grace
        if now - reference > limit:
            missing.append(field)
    errors: list[str] = []
    for key in ("last_error", "last_strategy_error", "poll_error"):
        if key == "poll_error" and not token:
            continue
        if state.get(key):
            errors.append(key)
    if missing:
        status = "stale"
    elif errors:
        status = "degraded"
    elif _epoch(state.get("last_run")) is not None and _epoch(state.get("last_strategy")) is not None:
        status = "ok"
    else:
        status = "starting"
    return {"status": status, "missing": missing, "errors": errors}


def _signature(result: dict) -> str:
    return "|".join(sorted(result.get("missing") or []) + sorted(result.get("errors") or []))


def tick(
    state: dict | None = None,
    now: float | None = None,
    started: float | None = None,
    delay: float | None = None,
    maintenance: bool | None = None,
) -> dict:
    """Check, alert the owner on a change, remember the state. Never raises."""
    state = _LOOPS if state is None else state
    moment = time.time() if now is None else float(now)
    result = check(state, now=moment, started=started, delay=delay, maintenance=maintenance)
    status = result["status"]
    signature = _signature(result)
    try:
        prev = store.kv_get("monitor_status")
    except Exception:  # noqa: BLE001
        prev = None
    prev = str(prev) if prev else None
    try:
        prev_sig = str(store.kv_get("monitor_signature") or "")
    except Exception:  # noqa: BLE001
        prev_sig = ""
    alert = None
    if status in PROBLEM:
        if prev not in PROBLEM or signature != prev_sig:
            alert = "down"
    elif status == "ok" and prev in PROBLEM:
        alert = "back"
    sent = None
    owner = telegram.owner_chat()
    if alert and telegram.token_present() and owner:
        at = datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds")
        text = messages.monitor_alert(result, state, recovered=(alert == "back"), at=at)
        ok, detail = telegram.send(text, chat_id=owner)
        sent = detail if ok else f"failed: {detail}"
    try:
        store.kv_set("monitor_status", status)
        store.kv_set("monitor_signature", signature)
        store.kv_set(
            "monitor_checked_at",
            datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds"),
        )
    except Exception:  # noqa: BLE001 - never let monitoring break a loop
        pass
    return {
        "status": status,
        "missing": result["missing"],
        "errors": result["errors"],
        "alert": alert,
        "sent": sent,
    }


def interval_seconds() -> int:
    return interval_minutes("MONITOR_INTERVAL_MINUTES", 5) * 60


async def loop() -> None:
    """The 5-minute check; the first look waits for the loops to come up."""
    await asyncio.sleep(max(0.0, _DELAY) + 30)
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001 - monitoring must never stop the bot
            pass
        await asyncio.sleep(interval_seconds())


# --------------------------------------------------------------------------- gold session calendar

GOLD_STATES = {"open": "مفتوح", "break": "استراحة يومية", "weekend": "عطلة أسبوعية"}


def calendar(now: datetime | None = None) -> tuple[str, datetime | None]:
    """Gold session state in New York time: open / break / weekend + reopen (Berlin)."""
    local = (now or datetime.now(timezone.utc)).astimezone(NY)
    wd = local.weekday()
    close = local.replace(hour=16, minute=59, second=0, microsecond=0)
    reopen = local.replace(hour=18, minute=5, second=0, microsecond=0)
    if wd == 5 or (wd == 4 and local >= close) or (wd == 6 and local < reopen):
        state = "weekend"
        reopen += timedelta(days=6 - wd)
    elif close <= local < reopen:
        state = "break"
    else:
        state = "open"
        reopen = None
    return state, reopen.astimezone(LOCAL) if reopen else None


def session_info(now: datetime | None = None) -> dict:
    """Everything the /sessions screen shows, computed for one moment."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    state, reopen = calendar(moment)
    clocks = {}
    for label, zone in (("طوكيو", "Asia/Tokyo"), ("لندن", "Europe/London"), ("نيويورك", "America/New_York")):
        clocks[label] = moment.astimezone(ZoneInfo(zone)).strftime("%H:%M")
    return {
        "state": state,
        "state_word": GOLD_STATES.get(state, state),
        "now_local": moment.astimezone(LOCAL).strftime("%d/%m %H:%M"),
        "reopen_local": reopen.strftime("%d/%m %H:%M") if reopen else None,
        "clocks": clocks,
    }
