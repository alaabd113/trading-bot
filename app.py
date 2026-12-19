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

It never trades: no MT5, no broker, no orders. Paper only.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.responses import JSONResponse

import bot
import messages
import monitor
import paper
import providers
import runner
import store
import stratbooks
import strategy_runner
import telegram
import users

VERSION = "2.8"
INTERVAL_MINUTES = int(os.environ.get("SCAN_INTERVAL_MINUTES", "5"))
MARKET_INTERVAL_MINUTES = int(os.environ.get("MARKET_INTERVAL_MINUTES", "120"))
STARTUP_DELAY_SECONDS = int(os.environ.get("STARTUP_DELAY_SECONDS", "20"))
STRATEGY_INTERVAL_MINUTES = int(os.environ.get("STRATEGY_INTERVAL_MINUTES", "5"))
MONITOR_INTERVAL_MINUTES = monitor.interval_minutes("MONITOR_INTERVAL_MINUTES", 5)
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
    step = max(15, int(interval_minutes)) * 60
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
        except Exception as exc:  # noua: BLE001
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
        except Exception as exc:  # noua: BLE001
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
        except Exception as exc:  # noua: BLE001
            _loop_state["poll_error"] = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI)6
    monitor.bind(_loop_state, STARTUP_DELAY_SECONDS + BOOT_HOLD_SECONDS)
    tasks = [
        asyncio.create_task(_scan_loop()),
        asyncio.create_task(_strategy_loop()),
        asyncio.create_task(_market_loop()),
        asyncio.create_task(_poll_loop()),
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
        "version": VERSION,(€€€€€€€€‰ÉÕ±”ˆè€‰ ÄYèµ¥µ…À•¹ÑÉä°€À¸ÈÔQHÍÑ½À‰•¡¥¹Ñ¡”…À°€ÉHÑ…É•Ðˆ°(€€€€€€€€‰Í…¹}¥¹Ñ•ÉÙ…±}µ¥¹ÕÑ•Ìˆè%9QIY1}5%9UQL°(€€€€€€€€‰µ…É­•Ñ}¥¹Ñ•ÉÙ…±}µ¥¹ÕÑ•Ìˆè5I-Q}%9QIY1}5%9UQL°(€€€€€€€€‰Á…Á•É}ÍÑ…ÉÑ}‰…±…¹”ˆèÁ…Á•È¹MQIQ}	19°(€€€€€€€€‰¹•Ù•É}ÑÉ…‘•ÌˆèQÉÕ”°(€€€€€€€€‰•¹‘Á½¥¹ÑÌˆèl(€€€€€€€€€€€€ˆ½¡•…±Ñ ˆ°(€€€€€€€€€€€€ˆ½Í…¸ˆ°(€€€€€€€€€€€€ˆ½Í¥¹…±Ìˆ°(€€€€€€€€€€€€ˆ½Á…Á•Èˆ°(€€€€€€€€€€€€ˆ½ÍÑÉ…Ñ•¥•Ìˆ°(€€€€€€€€€€€€ˆ½ÍÑ…Ñ”ˆ°(€€€€€€€€€€€€ˆ½µ…É­•Ðˆ°(€€€€€€€€€€€€ˆ½ÁÉ•Ù¥•Üˆ°(€€€€€€€€€€€€ˆ½Í•±™Ñ•ÍÐˆ°(€€€€€€€€€€€€ˆ½É•…‘äˆ°(€€€€€€€t°(€€€ô(()‘•˜}ÕÍ•ÉÍ}½Ù•ÉÙ¥•Ü ¤€´ø‘¥Ðè(€€€É•½É‘Ì€ôÕÍ•ÉÌ¹±¥ÍÑ¥¹œ ¤(€€€½ÕÐ€ôì‰Ñ½Ñ…°ˆè±•¸¡É•½É‘Ì¤°€‰…ÁÁÉ½Ù•ˆè€À°€‰Á•¹‘¥¹œˆè€À°€‰‰±½­•ˆè€À°€‰•áÁ¥É•ˆè€Áô(€€€™½ÈÉ•Œ¥¸É•½É‘Ìè(€€€€€€€ÍÐ€ôÕÍ•ÉÌ¹ÍÑ…ÑÕÌ¡É•Œ¹•Ð ‰¥ˆ¤¤(€€€€€€€¥˜ÍÐ€ôô€‰…‘µ¥¸ˆè(€€€€€€€€€€€ÍÐ€ô€‰…ÁÁÉ½Ù•ˆ(€€€€€€€¥˜ÍÐ¥¸½ÕÐè(€€€€€€€€€€€½ÕÑmÍÑt€¬ô€Ä(€€€É•ÑÕÉ¸½ÕÐ(()‘•˜}ÍÑÉ…Ñ•å}½Ù•ÉÙ¥•Ü ¤€´ø‘¥Ðè(€€€½ÕÐè‘¥Ð€ôíô(€€€™½È‰¥¥¸ÍÑÉ…Ñ‰½½­Ì¹	==-}%Lè(€€€€€€€ÍÐ€ôÍÑÉ…Ñ‰½½­Ì¹ÍÑ…ÑÌ¡ÍÑÉ…Ñ‰½½­Ì¹±½…¡‰¥¤¤(€€€€€€€½ÕÑm‰¥‘t€ôì(€€€€€€€€€€€€‰‰…±…¹”ˆèÍÑl‰‰…±…¹”‰t°(€€€€€€€€€€€€‰±½Í•ˆèÍÑl‰±½Í•‰t°(€€€€€€€€€€€€‰½Á•¸ˆèÍÑl‰½Á•¸‰t°(€€€€€€€€€€€€‰Á•¹‘¥¹œˆèÍÑl‰Á•¹‘¥¹œ‰t°(€€€€€€€ô(€€€É•ÑÕÉ¸½ÕÐ(()…ÁÀ¹•Ð ˆ½¡•…±Ñ ˆ¤)‘•˜¡•…±Ñ  ¤€´ø)M=9I•ÍÁ½¹Í”è(€€€Í¹…ÁÍ¡½Ð€ôÉÕ¹¹•È¹ÍÑ…ÑÕÍ}Í¹…ÁÍ¡½Ð¡}±½½Á}ÍÑ…Ñ”¤(€€€ÍÑ…Ñ”€ôÍÑ½É”¹±½… ¤(€€€‰…ÉÌ€ôÍÑ…Ñ”¹•Ð ‰±…ÍÑ}‰…ÉÌˆ¤½Èíô(€€€‰½‘ä€ô‘¥Ð¡Í¹…ÁÍ¡½Ð¤(€€€‰½‘ä¹ÕÁ‘…Ñ” (€€€€€€€ì(€€€€€€€€€€€€‰ÍÑ…ÑÕÌˆè€‰½¬ˆ°(€€€€€€€€€€€€‰Ù•ÉÍ¥½¸ˆèYIM%=8°(€€€€€€€€€€€€‰Ñ¥µ•}ÕÑŒˆè‘…Ñ•Ñ¥µ”¹¹½Ü¡Ñ¥µ•é½¹”¹ÕÑŒ¤¹¥Í½™½Éµ…Ð¡Ñ¥µ•ÍÁ•Œô‰Í•½¹‘Ìˆ¤°(€€€€€€€€€€€€‰Í…¹}¥¹Ñ•ÉÙ…±}µ¥¹ÕÑ•Ìˆè%9QIY1}5%9UQL°(€€€€€€€€€€€€‰µ…É­•Ñ}¥¹Ñ•ÉÙ…±}µ¥¹ÕÑ•Ìˆè5I-Q}%9QIY1}5%9UQL°(€€€€€€€€€€€€‰Ñ•±•É…µ}Ñ½­•¹}ÁÉ•Í•¹ÐˆèÑ•±•É…´¹Ñ½­•¹}ÁÉ•Í•¹Ð ¤°(€€€€€€€€€€€€‰Ñ•±•É…µ}½¹™¥ÕÉ•ˆèÑ•±•É…´¹½¹™¥ÕÉ• ¤°(€€€€€€€€€€€€‰½Ý¹•É}¡…Ñ}¥‘}‰½Õ¹ˆèÑ•±•É…´¹½Ý¹•É}‰½Õ¹ ¤°(€€€€€€€€€€€€‰½Ý¹•É}¡…Ñ}Í½ÕÉ”ˆèÑ•±•É…´¹½Ý¹•É}Í½ÕÉ” ¤°(€€€€€€€€€€€€‰½Ý¹•É}¡…Ñ}¥ˆèÑ•±•É…´¹½Ý¹•É}¡…Ð ¤½È9½¹”°(€€€€€€€€€€€€‰½Ý¹•É}¡…Ñ}‰½Õ¹‘}Í¥¹”ˆèÑ•±•É…´¹½Ý¹•É}Í¥¹” ¤°(€€€€€€€€€€€€‰½…¹‘…}­•å}ÁÉ•Í•¹Ðˆè‰½½°¡½Ì¹•¹Ù¥É½¸¹•Ð ‰=9}A%}Q=-8ˆ°€ˆˆ¤¹ÍÑÉ¥À ¤¤°(€€€€€€€€€€€€‰½…¹‘…}•¹Øˆè€¡½Ì¹•¹Ù¥É½¸¹•Ð ‰=9}9Xˆ°€‰ÁÉ…Ñ¥”ˆ¤½È€‰ÁÉ…Ñ¥”ˆ¤¹ÍÑÉ¥À ¤¹±½Ý•È ¤°(€€€€€€€€€€€€‰½…¹‘…}¥¹ÍÑÉÕµ•¹ÑÌˆèì(€€€€€€€€€€€€€€€ÌèÁÉ½Ù¥‘•ÉÌ¹ÁÉ½Ù¥‘•ÉÍ}½…¹‘„¹É•Í½±Ù•‘}¥¹ÍÑÉÕµ•¹Ð¡Ì¤™½ÈÌ¥¸‰…ÉÌ(€€€€€€€€€€€ô°(€€€€€€€€€€€€‰µ…É­•Ñ}­•å}ÁÉ•Í•¹Ðˆè‰½½°¡½Ì¹•¹Ù¥É½¸¹•Ð ‰Q]1YQ}A%}-dˆ°€ˆˆ¤¹ÍÑÉ¥À ¤¤°(€€€€€€€€€€€€‰±…ÍÑ}‰…ÉÌˆèíÌè}¥Í¼¡Ð¤™½ÈÌ°Ð¥¸‰…ÉÌ¹¥Ñ•µÌ ¥ô°(€€€€€€€€€€€€‰¹•Ý•ÍÑ}‰…É}ÕÑŒˆè}¥Í¼¡µ…à¡‰…ÉÌ¹Ù…±Õ•Ì ¤¤¤¥˜‰…ÉÌ•±Í”9½¹”°(€€€€€€€€€€€€‰ÍÑÉ…Ñ•å}¥¹Ñ•ÉÙ…±}µ¥¹ÕÑ•ÌˆèMQIQe}%9QIY1}5%9UQL°(€€€€€€€€€€€€‰ÍÑÉ…Ñ•å}ÉÕ¹Ìˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰ÍÑÉ…Ñ•å}ÉÕ¹Ìˆ¤°(€€€€€€€€€€€€‰±…ÍÑ}ÍÑÉ…Ñ•äˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰±…ÍÑ}ÍÑÉ…Ñ•äˆ¤°(€€€€€€€€€€€€‰±…ÍÑ}ÍÑÉ…Ñ•å}•ÉÉ½Èˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰±…ÍÑ}ÍÑÉ…Ñ•å}•ÉÉ½Èˆ¤°(€€€€€€€€€€€€‰ÍÑ…Ñ•}É•ÍÑ½É”ˆèMQQ}IMQ=I°(€€€€€€€€€€€€‰ÍÑ…ÉÑÕÁ}¡½±‘}Í•½¹‘Ìˆè	==Q}!=1}M=9L°(€€€€€€€€€€€€‰µ…¥¹Ñ•¹…¹”ˆè‰½Ð¹µ…¥¹Ñ•¹…¹•}½¸ ¤°(€€€€€€€€€€€€‰É•ÅÕ¥É•‘}¡…¹¹•°ˆè‰½Ð¹É•ÅÕ¥É•‘}¡…¹¹•° ¤½È9½¹”°(€€€€€€€€€€€€‰ÍÑ…Ñ•}Í••‘}ÁÉ•Í•¹Ðˆè‰½½° (€€€€€€€€€€€€€€€€¡½Ì¹•¹Ù¥É½¸¹•Ð ‰AAI}MQQ}hˆ¤½È½Ì¹•¹Ù¥É½¸¹•Ð ‰AAI}MQQ})M=8ˆ¤½È€ˆˆ¤¹ÍÑÉ¥À ¤(€€€€€€€€€€€€¤°(€€€€€€€€€€€€‰ÕÍ•ÉÌˆè}ÕÍ•ÉÍ}½Ù•ÉÙ¥•Ü ¤°(€€€€€€€€€€€€‰ÍÑÉ…Ñ•¥•Ìˆè}ÍÑÉ…Ñ•å}½Ù•ÉÙ¥•Ü ¤°(€€€€€€€€€€€€‰µ½¹¥Ñ½É}¥¹Ñ•ÉÙ…±}µ¥¹ÕÑ•Ìˆè5=9%Q=I}%9QIY1}5%9UQL°(€€€€€€€€€€€€‰µ½¹¥Ñ½Èˆèµ½¹¥Ñ½È¹¡•¬¡}±½½Á}ÍÑ…Ñ”¤°(€€€€€€€ô(€€€€¤(€€€É•ÑÕÉ¸)M=9I•ÍÁ½¹Í”¡‰½‘ä¤(()…ÁÀ¹•Ð ˆ½É•…‘äˆ¤)‘•˜É•…‘ä ¤€´ø)M=9I•ÍÁ½¹Í”è(€€€€ˆˆ‰AÕ‰±¥ŒÉ•…‘¥¹•ÍÌÝ½Éè¹¼‰…±…¹”°¹¼½Õ¹ÑÌ°¹¼¥‘Ì°¹¼Í•É•ÑÌ¸ˆˆˆ(€€€É•ÍÕ±Ð€ôµ½¹¥Ñ½È¹¡•¬¡}±½½Á}ÍÑ…Ñ”¤(€€€‰½‘ä€ôì‰ÍÑ…ÑÕÌˆèÉ•ÍÕ±Ñl‰ÍÑ…ÑÕÌ‰t°€‰Ù•ÉÍ¥½¸ˆèYIM%=9ô(€€€ÍÑ…ÑÕÍ}½‘”€ô€ÔÀÌ¥˜É•ÍÕ±Ñl‰ÍÑ…ÑÕÌ‰t€ôô€‰ÍÑ…±”ˆ•±Í”€ÈÀÀ(€€€É•ÑÕÉ¸)M=9I•ÍÁ½¹Í”¡‰½‘ä°ÍÑ…ÑÕÍ}½‘”õÍÑ…ÑÕÍ}½‘”°¡•…‘•ÉÌõì‰…¡”µ½¹ÑÉ½°ˆè€‰¹¼µÍÑ½É”‰ô¤(()…ÁÀ¹Á½ÍÐ ˆ½Í…¸ˆ¤)…Íå¹Œ‘•˜Í…¹}¹½Ü ¤€´ø)M=9I•ÍÁ½¹Í”è(€€€É•ÍÕ±Ð€ô…Ý…¥Ð…Íå¹¥¼¹Ñ½}Ñ¡É•…¡ÉÕ¹¹•È¹Í…¹}½¹”°9½¹”°QÉÕ”¤(€€€É•ÑÕÉ¸)M=9I•ÍÁ½¹Í”¡É•ÍÕ±Ð¤(()…ÁÀ¹•Ð ˆ½Í…¸ˆ¤)…Íå¹Œ‘•˜Í…¹}¹½Ý}•Ð ¤€´ø)M=9I•ÍÁ½¹Í”è(€€€É•ÑÕÉ¸…Ý…¥ÐÍ…¹}¹½Ü ¤(()…ÁÀ¹•Ð ˆ½Í¥¹…±Ìˆ¤)‘•˜Í¥¹…±Ì¡±¥µ¥Ðè¥¹Ð€ô€ÈÀ¤€´ø‘¥Ðè(€€€ÍÑ…Ñ”€ôÍÑ½É”¹±½… ¤(€€€±½œ€ôÍÑ…Ñ”¹•Ð ‰±½œˆ¤½Èmt(€€€É•ÑÕÉ¸ì‰½Õ¹Ðˆè±•¸¡±½œ¤°€‰Í¥¹…±Ìˆè±½lµµ…à Ä°µ¥¸¡±¥µ¥Ð°€ÈÀÀ¤¤éuô(()…ÁÀ¹•Ð ˆ½Á…Á•Èˆ¤)‘•˜Á…Á•É}ÍÑ…Ñ”¡±¥µ¥Ðè¥¹Ð€ô€ÄÀ¤€´ø‘¥Ðè(€€€‰½½¬€ôÁ…Á•È¹±½… ¤(€€€ÍÑ…ÑÌ€ôÁ…Á•È¹ÍÑ…ÑÌ¡‰½½¬¤(€€€É•ÑÕÉ¸ì(€€€€€€€€‰‰…±…¹”ˆèÍÑ…ÑÍl‰‰…±…¹”‰t°(€€€€€€€€‰ÍÑ…ÉÑ}‰…±…¹”ˆèÍÑ…ÑÍl‰ÍÑ…ÉÑ}‰…±…¹”‰t°(€€€€€€€€‰¹•ÐˆèÍÑ…ÑÍl‰¹•Ð‰t°(€€€€€€€€‰±½Í•ˆèÍÑ…ÑÍl‰±½Í•‰t°(€€€€€€€€‰½Á•¸ˆèÍÑ…ÑÍl‰½Á•¸‰t°(€€€€€€€€‰Ý¥¹ÌˆèÍÑ…ÑÍl‰Ý¥¹Ì‰t°(€€€€€€€€‰±½ÍÍ•ÌˆèÍÑ…ÑÍl‰±½ÍÍ•Ì‰t°(€€€€€€€€‰Ý¥¹}É…Ñ”ˆèÍÑ…ÑÍl‰Ý¥¹}É…Ñ”‰t°(€€€€€€€€‰Ñ½Ñ…±}ÈˆèÍÑ…ÑÍl‰Ñ½Ñ…±}È‰t°(€€€€€€€€‰ÕÉÙ”ˆèÍÑ…ÑÍl‰ÕÉÙ”‰ul´ÈÀét°(€€€€€€€€‰½Á•¹}ÑÉ…‘•ÌˆèÁ…Á•È¹½Á•¹}ÑÉ…‘•Ì¡‰½½¬¤°(€€€€€€€€‰±…ÍÑ}ÑÉ…‘•ÌˆèÁ…Á•È¹±…ÍÑ}ÑÉ…‘•Ì¡‰½½¬°µ…à Ä°µ¥¸¡±¥µ¥Ð°€ÔÀ¤¤¤°(€€€€€€€€‰É•Í•Ñ}½¹}É•‘•Á±½äˆè½Ì¹•¹Ù¥É½¸¹•Ð ‰Q}%Hˆ°€‰‘…Ñ„ˆ¤€ôô€‰‘…Ñ„ˆ°(€€€ô(()…ÁÀ¹•Ð ˆ½ÍÑÉ…Ñ•¥•Ìˆ¤)‘•˜ÍÑÉ…Ñ•¥•Í}ÍÑ…Ñ”¡±¥µ¥Ðè¥¹Ð€ô€Ô¤€´ø‘¥Ðè(€€€€ˆˆ‰Ù•ÉäÍÑÉ…Ñ•ä‰½½¬è‰…±…¹”°ÍÑ…ÑÌ°½Á•¸½Á•¹‘¥¹œÑÉ…‘•Ì°±…ÍÐÑÉ…‘•Ì¸ˆˆˆ(€€€±¥´€ôµ…à Ä°µ¥¸¡±¥µ¥Ð°€ÔÀ¤¤(€€€‰½½­Ì€ômÍÑÉ…Ñ‰½½­Ì¹ÍÕµµ…Éä¡‰¥°±¥´¤™½È‰¥¥¸ÍÑÉ…Ñ‰½½­Ì¹	==-}%Mt(€€€É•ÑÕÉ¸ì(€€€€€€€€‰½Õ¹Ðˆè±•¸¡‰½½­Ì¤°(€€€€€€€€‰‰½½­Ìˆè‰½½­Ì°(€€€€€€€€‰Á…Á•É}‰…±…¹”ˆèÁ…Á•È¹ÍÑ…ÑÌ¡Á…Á•È¹±½… ¤¥l‰‰…±…¹”‰t°(€€€ô(()…ÁÀ¹•Ð ˆ½ÍÑ…Ñ”ˆ¤)‘•˜ÍÑ…Ñ•}Í¹…ÁÍ¡½Ð ¤€´ø‘¥Ðè(€€€€ˆˆ‰Q¡”™Õ±°ÉÕ¹Ñ¥µ”ÍÑ…Ñ”€¡Á…Á•È‰½½¬°…±•ÉÐÍÑ…Ñ”°­Ø°ÍÑÉ…Ñ•ä‰½½­Ì¤¸ˆˆˆ(€€€É•ÑÕÉ¸ÍÑ½É”¹Í¹…ÁÍ¡½Ð ¤(()…ÁÀ¹•Ð ˆ½µ…É­•Ðˆ¤)…Íå¹Œ‘•˜µ…É­•Ñ}¹½Ü ¤€´ø‘¥Ðè(€€€É½ÝÌ€ô…Ý…¥Ð…Íå¹¥¼¹Ñ½}Ñ¡É•…¡ÉÕ¹¹•È¹µ…É­•Ñ}Í¹…ÁÍ¡½Ð¤(€€€½ÕÐ€ôì(€€€€€€€€‰…ÐˆèÍÑ½É”¹¹½Ý}¥Í¼ ¤°(€€€€€€€€‰½Õ¹Ðˆè±•¸¡É½ÝÌ¤°(€€€€€€€€‰µ…É­•ÐˆèÉ½ÝÌ°(€€€ô(€€€¥˜¹½ÐÉ½ÝÌè(€€€€€€€½ÕÑl‰•ÉÉ½È‰t€ô€¡ÍÑ½É”¹±½… ¤¹•Ð ‰±…ÍÑ}•ÉÉ½Èˆ¤½È€‰¹¼…¹‘±•Ìˆ¤(€€€É•ÑÕÉ¸½ÕÐ(()…ÁÀ¹•Ð ˆ½‰½Ðˆ¤)‘•˜‰½Ñ}ÍÑ…Ñ” ¤€´ø‘¥Ðè(€€€€ˆˆ‰]¡…ÐÑ¡”Á½±±•È¡…ÌÍ••¸ì¹¼Ñ½­•¸°¹¼¡…Ð¥¸ˆˆˆ(€€€É•ÑÕÉ¸ì(€€€€€€€€‰Ñ•±•É…µ}½¹™¥ÕÉ•ˆèÑ•±•É…´¹½¹™¥ÕÉ• ¤°(€€€€€€€€‰½Ý¹•É}¡…Ñ}¥‘}‰½Õ¹ˆèÑ•±•É…´¹½Ý¹•É}‰½Õ¹ ¤°(€€€€€€€€‰½Ý¹•É}¡…Ñ}Í½ÕÉ”ˆèÑ•±•É…´¹½Ý¹•É}Í½ÕÉ” ¤°(€€€€€€€€‰½™™Í•ÐˆèÍÑ½É”¹­Ù}•Ð ‰Ñ}½™™Í•Ðˆ¤°(€€€€€€€€‰±…ÍÑ}½µµ…¹ˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰±…ÍÑ}½µµ…¹ˆ¤°(€€€€€€€€‰Á½±±}ÉÕ¹Ìˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰Á½±±}ÉÕ¹Ìˆ¤°(€€€€€€€€‰Á½±±}ÕÁ‘…Ñ•Ìˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰Á½±±}ÕÁ‘…Ñ•Ìˆ¤°(€€€€€€€€‰±…ÍÑ}Á½±°ˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰±…ÍÑ}Á½±°ˆ¤°(€€€€€€€€‰Á½±±}•ÉÉ½Èˆè}±½½Á}ÍÑ…Ñ”¹•Ð ‰Á½±±}•ÉÉ½Èˆ¤°(€€€ô(()…ÁÀ¹•Ð ˆ½ÁÉ•Ù¥•Üˆ¤)…Íå¹Œ‘•˜ÁÉ•Ù¥•Ü ¤€´ø)M=9I•ÍÁ½¹Í”è(€€€€ˆˆ‰Q¡”Ñ¡É•”½Ý¹•ÈÍÉ••¹Ì…ÌÑ¡•äÝ¥±°…ÉÉ¥Ù”°É•¹‘•É•™É½´±¥Ù”‘…Ñ„¸ˆˆˆ(€€€É½ÝÌ€ô…Ý…¥Ð…Íå¹¥¼¹Ñ½}Ñ¡É•…¡ÉÕ¹¹•È¹µ…É­•Ñ}Í¹…ÁÍ¡½Ð¤(€€€ÍÑ…ÑÌ€ôÁ…Á•È¹ÍÑ…ÑÌ¡Á…Á•È¹±½… ¤¤(€€€É•ÑÕÉ¸)M=9I•ÍÁ½¹Í” (€€€€€€€ì(€€€€€€€€€€€€‰Ù•ÉÍ¥½¸ˆèYIM%=8°(€€€€€€€€€€€€‰…ÐˆèÍÑ½É”¹¹½Ý}¥Í¼ ¤°(€€€€€€€€€€€€‰µ•¹Ôˆèµ•ÍÍ…•Ì¹Ý•±½µ” ¤°(€€€€€€€€€€€€‰µ…É­•Ðˆèµ•ÍÍ…•Ì¹µ…É­•Ñ}‘¥•ÍÐ¡É½ÝÌ¤°(€€€€€€€€€€€€‰‰…±…¹”ˆèµ•ÍÍ…•Ì¹‰…±…¹•}µ•ÍÍ…”¡ÍÑ…ÑÌ¤°(€€€€€€€ô(€€€€¤(()…ÁÀ¹•Ð ˆ½Í•±™Ñ•ÍÐˆ¤)…Íå¹Œ‘•˜Í•±™Ñ•ÍÐ ¤€´ø)M=9I•ÍÁ½¹Í”è(€€€€ˆˆ‰M•¹µ•¹Ô€¬µ…É­•Ð€¬Ý…±±•ÐÑ¼Ñ¡”‰½Õ¹½Ý¹•È¡…Ð…¹É•Á½ÉÐ•… É•ÍÕ±Ð¸ˆˆˆ(€€€¥˜¹½ÐÑ•±•É…´¹½¹™¥ÕÉ• ¤è(€€€€€€€É•ÑÕÉ¸)M=9I•ÍÁ½¹Í” (€€€€€€€€€€€ÍÑ…ÑÕÍ}½‘”ôÐÀä°(€€€€€€€€€€€½¹Ñ•¹Ðõì(€€€€€€€€€€€€€€€€‰½¬ˆè…±Í”°(€€€€€€€€€€€€€€€€‰Ù•ÉÍ¥½¸ˆèYIM%=8°(€€€€€€€€€€€€€€€€‰•ÉÉ½Èˆè€‰Ñ•±•É…µ}¹½Ñ}½¹™¥ÕÉ•ˆ°(€€€€€€€€€€€€€€€€‰‘•Ñ…¥°ˆè€‰¹¼Ñ½­•¸°½È¹¼½Ý¹•È¡…Ð‰½Õ¹å•Ð€¡Í•¹€½ÍÑ…ÉÐÑ¼Ñ¡”‰½Ð¤ˆ°(€€€€€€€€€€€ô°(€€€€€€€€¤(€€€É½ÝÌ€ô…Ý…¥Ð…Íå¹¥¼¹Ñ½}Ñ¡É•…¡ÉÕ¹¹•È¹µ…É­•Ñ}Í¹…ÁÍ¡½Ð¤(€€€ÍÑ…ÑÌ€ôÁ…Á•È¹ÍÑ…ÑÌ¡Á…Á•È¹±½… ¤¤(€€€ÍÉ••¹Ì€ôl(€€€€€€€€ ‰µ•¹Ôˆ°µ•ÍÍ…•Ì¹Ý•±½µ” ¤°µ•ÍÍ…•Ì¹µ•¹Õ}­•å‰½…É ¤¤°(€€€€€€€€ ‰µ…É­•Ðˆ°µ•ÍÍ…•Ì¹µ…É­•Ñ}‘¥•ÍÐ¡É½ÝÌ¤°9½¹”¤°(€€€€€€€€ ‰‰…±…¹”ˆ°µ•ÍÍ…•Ì¹‰…±…¹•}µ•ÍÍ…”¡ÍÑ…ÑÌ¤°9½¹”¤°(€€€t(€€€É•ÍÕ±ÑÌè±¥ÍÑm‘¥Ñt€ômt(€€€™½ÈÍÉ••¸°Ñ•áÐ°­•å‰½…É¥¸ÍÉ••¹Ìè(€€€€€€€½¬°‘•Ñ…¥°€ô…Ý…¥Ð…Íå¹¥¼¹Ñ½}Ñ¡É•… (€€€€€€€€€€€Ñ•±•É…´¹Í•¹°Ñ•áÐ°­•å‰½…É°Ñ•±•É…´¹½Ý¹•É}¡…Ð ¤(€€€€€€€€¤(€€€€€€€É•ÍÕ±ÑÌ¹…ÁÁ•¹ (€€€€€€€€€€€ì‰ÍÉ••¸ˆèÍÉ••¸°€‰Í•¹Ðˆè‰½½°¡½¬¤°€‰‘•Ñ…¥°ˆè‘•Ñ…¥°°€‰¡…ÉÌˆè±•¸¡Ñ•áÐ¥ô(€€€€€€€€¤(€€€‰½‘ä€ôì(€€€€€€€€‰½¬ˆè…±°¡¥Ñ•µl‰Í•¹Ð‰t™½È¥Ñ•´¥¸É•ÍÕ±ÑÌ¤°(€€€€€€€€‰Ù•ÉÍ¥½¸ˆèYIM%=8°(€€€€€€€€‰…ÐˆèÍÑ½É”¹¹½Ý}¥Í¼ ¤°(€€€€€€€€‰½Ý¹•É}¡…Ñ}Í½ÕÉ”ˆèÑ•±•É…´¹½Ý¹•É}Í½ÕÉ” ¤°(€€€€€€€€‰Í•¹ÐˆèÉ•ÍÕ±ÑÌ°(€€€ô(€€€¥˜¹½Ð‰½‘ål‰½¬‰tè(€€€€€€€‰½‘ål‰•ÉÉ½È‰t€ô¹•áÐ¡¥Ñ•µl‰‘•Ñ…¥°‰t™½È¥Ñ•´¥¸É•ÍÕ±ÑÌ¥˜¹½Ð¥Ñ•µl‰Í•¹Ð‰t¤(€€€É•ÑÕÉ¸)M=9I•ÍÁ½¹Í”¡‰½‘ä¤