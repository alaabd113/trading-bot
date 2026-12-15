"""Offline checks: synthetic candles, the paper book, the market read, the bot.

No network, no Telegram, no broker. Run it with ``python test_local.py``; it
prints one line per check and exits non-zero on the first failure.

The synthetic series are built by hand so each case is exactly known:
a bullish H1 gap that fills and runs to its 2R target, a bearish H1 gap that
fills and stops out, and a same-bar stop-and-target bar (stop must win).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone

DATA = tempfile.mkdtemp(prefix="msnr-test-")
os.environ["DATA_DIR"] = DATA
os.environ["TELEGRAM_BOT_TOKEN"] = "test-token-not-a-real-one"
os.environ["TELEGRAM_CHAT_ID"] = "123456"
os.environ["USE_LAST_CLOSED_BAR"] = "0"

import market  # noqa: E402
import messages  # noqa: E402
import paper  # noqa: E402
import scanner  # noqa: E402
import store  # noqa: E402
import telegram  # noqa: E402

PASSED = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if not condition:
        print(f"FAIL  {name}  {detail}")
        sys.exit(1)
    PASSED += 1
    print(f"ok    {name}{('  ' + detail) if detail else ''}")


def series(rows: list[tuple[float, float, float, float]], start_hour: int = 0) -> list[dict]:
    base = datetime(2026, 12, 15, tzinfo=timezone.utc).timestamp()
    return [
        {
            "ts": int(base + (start_hour + i) * 3600),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
        }
        for i, (o, h, l, c) in enumerate(rows)
    ]


FLAT = [(100.0, 100.6, 99.4, 100.0)]


def bullish_fill_series() -> list[dict]:
    rows = FLAT * 29                                  # 0..28
    rows += [(100.0, 100.6, 99.4, 100.0)]             # 29 gap anchor (i-2)
    rows += [(100.2, 102.5, 100.1, 102.3)]            # 30 push up
    rows += [(102.3, 103.2, 102.0, 103.0)]            # 31 gap bar (low 102.0 > 100.6)
    rows += [(103.0, 103.1, 101.0, 101.2)]            # 32 fill back into the gap
    rows += [(101.2, 103.0, 101.1, 102.8)]            # 33 last bar
    return series(rows)


def bearish_fill_series() -> list[dict]:
    rows = [(200.0, 200.6, 199.4, 200.0)] * 29
    rows += [(200.0, 200.6, 199.4, 200.0)]            # 29 anchor (low 199.4)
    rows += [(199.8, 199.9, 197.5, 197.7)]            # 30 push down
    rows += [(197.7, 198.0, 196.8, 197.0)]            # 31 gap bar (high 198.0 < 199.4)
    rows += [(197.0, 199.0, 196.9, 198.8)]            # 32 fill up into the gap
    rows += [(198.8, 198.9, 197.6, 197.9)]            # 33 last bar
    return series(rows)


def trend_series(step: float, n: int = 60, base: float = 100.0) -> list[dict]:
    rows = []
    price = base
    for i in range(n):
        o = price
        c = price + step
        h = max(o, c) + 0.3
        l = min(o, c) - 0.3
        rows.append((o, h, l, c))
        price = c
    return series(rows)


# --------------------------------------------------------------------------- scanner


candles = bullish_fill_series()
signals = scanner.detect("XAUUSD", "1h", candles)
check("bullish gap detected once", len(signals) == 1, f"got {len(signals)}")
sig = signals[0]
check("bullish direction", sig.direction == "buy", sig.direction)
check("entry is the gap midpoint", abs(sig.entry - 101.3) < 0.05, f"entry {sig.entry}")
check("stop behind the gap low", sig.stop < 100.6, f"stop {sig.stop}")
check("target above entry", sig.target > sig.entry, f"target {sig.target}")
check(
    "target is 2R",
    abs((sig.target - sig.entry) / (sig.entry - sig.stop) - 2.0) < 0.02,
    f"{(sig.target - sig.entry) / (sig.entry - sig.stop):.3f}R",
)

candles_sell = bearish_fill_series()
sell = scanner.detect("XAUUSD", "1h", candles_sell)
check("bearish gap detected once", len(sell) == 1, f"got {len(sell)}")
sig_sell = sell[0]
check("bearish direction", sig_sell.direction == "sell", sig_sell.direction)
check("sell entry is the midpoint", abs(sig_sell.entry - 198.7) < 0.05, f"entry {sig_sell.entry}")
check("sell stop above the gap", sig_sell.stop > 199.4, f"stop {sig_sell.stop}")

# --------------------------------------------------------------------------- paper


book = paper.fresh()
check("starts at 1 000", book["balance"] == 1000.0, f"{book['balance']}")
trade = paper.open_from_signal(book, sig)
check("trade opened", trade is not None and trade["status"] == "open")
check("risks 1% of the balance", abs(trade["risk_usd"] - 10.0) < 0.001, f"{trade['risk_usd']}")
check("gold-equivalent lot is reported", trade["gold_lot"] > 0, f"{trade['gold_lot']:.3f} lot")
check("same signal never opens twice", paper.open_from_signal(book, sig) is None)

# no exit yet on the bars that made the signal
check("trade stays open while nothing is touched", paper.evaluate(book, {"XAUUSD": candles}) == [])

# a later bar runs to the target
later = candles + series([(102.8, 110.0, 102.7, 109.0)], start_hour=len(candles))
closed = paper.evaluate(book, {"XAUUSD": later})
check("target closes the trade", len(closed) == 1, f"got {len(closed)}")
result = closed[0]
check("win recorded", result["result"] == "win", result["result"])
check("reason is the target", result["reason"] == "target", result["reason"])
check("2R booked", abs(result["r"] - 2.0) < 0.05, f"{result['r']}R")
check("balance 1 020", abs(book["balance"] - 1020.0) < 0.5, f"{book['balance']}")
check("balance_after matches", result["balance_after"] == book["balance"])
check("P&L equals 2x risk", abs(result["pnl"] - 20.0) < 0.2, f"{result['pnl']}")

# a stop-out on the sell side
book_sell = paper.fresh()
sell_trade = paper.open_from_signal(book_sell, sig_sell)
later_sell = candles_sell + series([(197.9, 201.0, 197.8, 200.5)], start_hour=len(candles_sell))
closed_sell = paper.evaluate(book_sell, {"XAUUSD": later_sell})
check("sell stopped", len(closed_sell) == 1 and closed_sell[0]["reason"] == "stop")
check("stop books -1R", abs(closed_sell[0]["r"] + 1.0) < 0.05, f"{closed_sell[0]['r']}R")
check("balance 990", abs(book_sell["balance"] - 990.0) < 0.5, f"{book_sell['balance']}")

# stop wins when one bar touches both
book_both = paper.fresh()
both = paper.open_from_signal(book_both, sig)
wide = candles + series([(102.8, 110.0, 95.0, 109.0)], start_hour=len(candles))
both_closed = paper.evaluate(book_both, {"XAUUSD": wide})
check("stop wins a both-touched bar", both_closed[0]["reason"] == "stop", both_closed[0]["reason"])

# dismiss button closes at the last price
book_manual = paper.fresh()
manual = paper.open_from_signal(book_manual, sig)
paper.close_at_market(book_manual, manual, 102.3)
check("manual close books the move", manual["reason"] == "manual" and manual["pnl"] > 0)

# stats and persistence
stats = paper.stats(book)
check("stats: one win, 100%", stats["closed"] == 1 and stats["win_rate"] == 100.0, json.dumps({
    "closed": stats["closed"], "win_rate": stats["win_rate"]}))
check("stats: curve grows", stats["curve"][-1] == book["balance"])
paper.save(book)
reloaded = paper.load()
check("state survives a reload", reloaded["balance"] == book["balance"])
check("trade persisted", len(reloaded["trades"]) == 1)

# --------------------------------------------------------------------------- market


up = market.analyse("XAUUSD", trend_series(1.2))
check("uptrend read as up", up["trend"] == "up", up["trend"])
down = market.analyse("XAUUSD", trend_series(-1.2))
check("downtrend read as down", down["trend"] == "down", down["trend"])
flat = market.analyse("XAUUSD", series(FLAT * 40))
check("range read as range", flat["trend"] == "range", flat["trend"])
check("support below price", up["support"] < up["price"], f"{up['support']} < {up['price']}")
check("resistance above price", up["resistance"] > up["price"], f"{up['resistance']} > {up['price']}")
check("EMA sits between the levels", up["support"] <= up["ema"] <= up["resistance"])

# --------------------------------------------------------------------------- messages


signal_text = messages.signal_message(sig, trade)
check("signal message is HTML", "<b>" in signal_text and "إشارة شراء" in signal_text)
check("signal message names the pair", "XAUUSD" in signal_text)
check("signal message has both buttons' data", messages.signal_keyboard(sig.key)[0][0]["callback_data"].startswith("sig:d:"))
check(
    "callback data fits Telegram's 64 bytes",
    all(len(b["callback_data"].encode()) <= 64 for row in messages.signal_keyboard(sig.key) for b in row),
)
close_text = messages.close_message(result, stats)
check("close message carries entry, exit, $ and R", all(
    token in close_text for token in ("الدخول", "الخروج", "+19.90 $", "+1.99R", "1 019.90")
), close_text)
balance_text = messages.balance_message(stats)
check("balance message carries the book", "المحفظة الورقية" in balance_text and "1 019.90" in balance_text, balance_text)
digest = messages.market_digest([up, down, flat])
check("digest carries all three reads", digest.count("دعم") == 3 and "عرضي" in digest)
check("market message renders", "وضع السوق" in messages.market_message(up) and "H1" in messages.market_message(up))
check("balance message escapes nothing broken", "<b>" in balance_text and "&" not in balance_text)

# --------------------------------------------------------------------------- bot


sent: list[dict] = []
edits: list[dict] = []
answers: list[str] = []


def fake_send(text, keyboard=None, chat_id=None):
    sent.append({"text": text, "keyboard": keyboard})
    return True, "sent"


def fake_edit(message_id, text, keyboard=None):
    edits.append({"message_id": message_id, "text": text})
    return True, "edited"


telegram.send = fake_send
telegram.edit = fake_edit
telegram.answer_callback = lambda callback_id, text="": answers.append(text)

import bot  # noqa: E402  (patched telegram is what it uses)



def log_entry(signal) -> dict:
    return {"key": signal.key, "symbol": signal.symbol, "direction": signal.direction,
            "entry": signal.entry, "stop": signal.stop, "target": signal.target,
            "gap_low": signal.gap_low, "gap_high": signal.gap_high,
            "risk": signal.risk, "atr": signal.atr,
            "gap_time": signal.gap_time, "fill_time": signal.fill_time}


import dataclasses

sig2 = dataclasses.replace(sig, key=sig.key + "-b")
state = store.load()
state["log"].extend([log_entry(sig), log_entry(sig2)])
state["last_prices"] = {"XAUUSD": 102.3}
store.save(state)
book2 = paper.load()
check("a fresh signal opens on the saved book", paper.open_from_signal(book2, sig2) is not None)
paper.save(book2)

check("menu command answers with buttons", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "/menu"}}) == "menu" and sent[-1]["keyboard"] is not None)
check("a foreign chat is ignored", bot.handle_update(
    {"message": {"chat": {"id": 999}, "text": "/balance"}}) == "ignored_foreign_chat")
check("balance command", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "/balance@msnr_bot"}}) == "balance")
check("trades command", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "/trades"}}) == "trades")
check("status command", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "/status"}}) == "status")
check("unknown text offers the menu", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "مرحبا"}}) == "unknown")

check("details button", bot.handle_update(
    {"callback_query": {"id": "cb1", "data": f"sig:d:{sig.key}",
                        "message": {"message_id": 11, "chat": {"id": 123456}}}}) == "details")
check("buttons are acknowledged", answers[-1] == "✅ التفاصيل")
check("dismiss button closes the paper trade", bot.handle_update(
    {"callback_query": {"id": "cb2", "data": f"sig:x:{sig2.key}",
                        "message": {"message_id": 12, "chat": {"id": 123456}}}}) == "closed")
check("the alert message is edited after the dismiss", edits[-1]["message_id"] == 12)
check("balance moved after the manual close", paper.stats(paper.load())["closed"] == 2)

# --------------------------------------------------------------------------- owner binding


os.environ.pop("TELEGRAM_CHAT_ID", None)
store._write_json(store._kv_file(), {})
check("no chat id: not configured yet", telegram.configured() is False)
check("no chat id: the token alone still polls", telegram.token_present() is True)
check("no chat id: no owner source", telegram.owner_source() is None)
check("the first private /start binds the owner", bot.handle_update(
    {"message": {"chat": {"id": 909090, "type": "private"}, "text": "/start"}}) == "bound_owner+menu")
check("the owner chat is saved", str(store.kv_get("owner_chat_id")) == "909090")
check("configured once bound", telegram.configured() is True)
check("a second chat is ignored after binding", bot.handle_update(
    {"message": {"chat": {"id": 123456, "type": "private"}, "text": "/balance"}}) == "ignored_foreign_chat")
os.environ["TELEGRAM_CHAT_ID"] = "123456"
check("the env chat id still wins over the stored one", telegram.owner_chat() == "123456")

# --------------------------------------------------------------------------- end to end


import providers  # noqa: E402
import runner  # noqa: E402

providers.symbols = lambda: ["XAUUSD", "BTCUSD"]
providers.fetch_candles = lambda symbol, interval: (
    candles if symbol == "XAUUSD" else trend_series(0.5, 80, 300.0)
)
providers.provider_name = lambda: "test"

paper_file = store.data_dir() / "paper.json"
if paper_file.exists():
    paper_file.unlink()          # a clean book for the end-to-end pass
pass_result = runner.scan_once(send=True)
check("scan reports the provider it used", pass_result["provider"] == "test")
check("scan opens a paper trade per new signal", pass_result["paper"]["open"] >= 1,
      json.dumps({"open": pass_result["paper"]["open"]}))
check("scan writes the last price", (store.load().get("last_prices") or {}).get("XAUUSD", 0) > 0)
check("scan keeps the seen keys", any(s["key"] == sig.key for s in [{"key": k} for k in store.load()["seen"]]))
check("second pass does not re-alert the same gap", runner.scan_once(send=True)["new_signals"] == 0)
market_rows = runner.market_snapshot()
check("market snapshot covers both symbols", len(market_rows) == 2, str([r["symbol"] for r in market_rows]))
check("market snapshot is recorded", (store.kv_get("last_analysis") or {}).get("at") is not None)

# --------------------------------------------------------------------------- app

import app as service  # noqa: E402

routes = {route.path for route in service.app.routes}
check("/health route", "/health" in routes)
check("/scan route", "/scan" in routes)
check("/signals route", "/signals" in routes)
check("/paper route", "/paper" in routes)
check("/market route", "/market" in routes)
health = service.health()
health_body = json.loads(health.body)
check("health is ok", health_body["status"] == "ok")
check(
    "health reports the telegram binding",
    {"telegram_configured", "telegram_token_present", "owner_chat_id_bound",
     "owner_chat_source"} <= set(health_body),
    str(sorted(health_body)),
)
check("health carries no token", "test-token-not-a-real-one" not in health.body.decode())
bot_payload = service.bot_state()
check("bot state reports the binding", bot_payload["owner_chat_id_bound"] is True)
check("bot state carries no chat id", "909090" not in json.dumps(bot_payload)
      and "123456" not in json.dumps(bot_payload))
paper_payload = service.paper_state()
check("paper payload has the balance", paper_payload["balance"] > 0 and "open_trades" in paper_payload)
check("version is set", service.VERSION == "2.1")

print(f"\n{PASSED} checks passed")
