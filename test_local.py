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
#
# The owner's message rules, checked on every rendered template:
#   HTML only, no Markdown; a bold title, a blank line, one field per line, a
#   blank line, one italic closing line; Latin digits with a comma for
#   thousands; every number or Latin token inside a left-to-right isolate (or
#   <code>, which Telegram renders LTR); buttons of 18 characters at most, in
#   two rows at most.

import re  # noqa: E402

MAX_LINE = 110
TAG = re.compile(r"<(/?)([A-Za-z]+)>")
ALLOWED_TAGS = {"b", "i", "code"}
ARABIC_DIGITS = re.compile(r"[\u0660-\u0669\u06F0-\u06F9]")
SPACE_THOUSANDS = re.compile(r"\d \d{3}")


def sig_dict(signal, **extra) -> dict:
    data = {
        "symbol": signal.symbol,
        "direction": signal.direction,
        "entry": signal.entry,
        "stop": signal.stop,
        "target": signal.target,
        "gap_low": signal.gap_low,
        "gap_high": signal.gap_high,
        "risk": signal.risk,
        "atr": signal.atr,
        "gap_time": signal.gap_time,
        "fill_time": signal.fill_time,
        "key": signal.key,
    }
    data.update(extra)
    return data


def audit(text: str) -> list[str]:
    """Every rule the owner asked for, on one rendered message."""
    problems: list[str] = []
    stack: list[str] = []
    depth = 0
    pos = 0

    def chunk(body: str, in_code: bool) -> None:
        nonlocal depth
        for char in body:
            if char == messages.FSI:
                depth += 1
            elif char == messages.PDI:
                depth -= 1
                if depth < 0:
                    problems.append("PDI without FSI")
            elif char.isascii() and char.isalnum() and not (in_code or depth > 0):
                problems.append(f"bare {char!r} outside an isolate")

    for match in TAG.finditer(text):
        chunk(text[pos : match.start()], "code" in stack)
        pos = match.end()
        closing, tag = match.group(1), match.group(2).lower()
        if tag not in ALLOWED_TAGS:
            problems.append(f"tag <{tag}>")
        if closing:
            if not stack or stack[-1] != tag:
                problems.append(f"unbalanced </{tag}>")
            else:
                stack.pop()
        else:
            stack.append(tag)
    chunk(text[pos:], "code" in stack)

    if stack:
        problems.append(f"unclosed {stack}")
    if depth != 0:
        problems.append(f"isolate depth {depth}")
    if ARABIC_DIGITS.search(text):
        problems.append("Arabic-Indic digit")
    if "**" in text or "__" in text or "`" in text:
        problems.append("Markdown")
    if SPACE_THOUSANDS.search(text.replace("<code>", "").replace("</code>", "")):
        problems.append("space thousands separator")

    lines = text.split("\n")
    if "<b>" not in lines[0]:
        problems.append("no bold title")
    if len(lines) < 4 or lines[1] != "":
        problems.append("no blank line after the title")
    if not lines[-1].startswith("<i>") or not lines[-1].endswith("</i>"):
        problems.append("last line is not the italic note")
    if "\n\n\n" in text:
        problems.append("double blank line")
    if any(len(line) > MAX_LINE for line in lines):
        problems.append(f"line over {MAX_LINE} chars")
    if any("━━" in line for line in lines):
        problems.append("box-drawing separator")
    return problems


digest_rows = [
    dict(up, symbol="XAUUSD"),
    dict(down, symbol="BTCUSD"),
    dict(flat, symbol="USDJPY"),
]

sample = {
    "welcome": messages.welcome(),
    "signal": messages.signal_message(sig, trade),
    "signal_repeat": messages.signal_message(sig),
    "close_win": messages.close_message(result, stats),
    "close_loss": messages.close_message(closed_sell[0], paper.stats(book_sell)),
    "market": messages.market_digest(digest_rows),
    "market_one": messages.market_message(up),
    "balance": messages.balance_message(stats),
    "trades": messages.trades_message(paper.last_trades(book, 10)),
    "trades_empty": messages.trades_message([]),
    "details": messages.details_message(sig_dict(sig), trade),
    "ignored": messages.ignored_message(sig_dict(sig)),
    "dismissed": messages.dismissed_note("closed", sig.symbol, sig.direction, sig.entry),
    "scan": messages.scan_message(
        {
            "scan_at": "2026-12-15T05:27:15+00:00",
            "provider": "oanda",
            "signals": [sig_dict(sig)],
            "closed": [result],
            "errors": [],
        }
    ),
    "status": messages.status_message(
        {
            "provider": "oanda",
            "telegram_configured": True,
            "last_scan": "2026-12-15T05:27:15+00:00",
            "loop": {"scans": 7},
            "newest_bar_age_seconds": 1786,
            "paper_open": 1,
            "paper_balance": stats["balance"],
            "last_analysis": "2026-12-15T05:27:24+00:00",
            "last_error": None,
        }
    ),
}

for label, text in sample.items():
    problems = audit(text)
    check(f"template {label}: every rule holds", not problems, str(problems[:4]))

check(
    "no Arabic-Indic digits anywhere",
    not any(ARABIC_DIGITS.search(text) for text in sample.values()),
)
check(
    "every number and Latin token is isolated",
    not any("bare " in problem for text in sample.values() for problem in audit(text)),
)
check(
    "isolates are balanced in every template",
    all(text.count(messages.FSI) == text.count(messages.PDI) for text in sample.values()),
)
check(
    "every template is one block: title, gap, fields, gap, note",
    all(text.split("\n")[1] == "" and text.split("\n")[-1].startswith("<i>")
        for text in sample.values()),
)

signal_text = sample["signal"]
check(
    "signal title reads إشارة جديدة with the pair",
    "إشارة جديدة" in signal_text.split("\n")[0] and "XAU/USD" in signal_text.split("\n")[0],
    signal_text.split("\n")[0],
)
check(
    "signal carries the six fields",
    all(
        label in signal_text
        for label in ("الاتجاه:", "الدخول:", "الوقف:", "الهدف:", "المخاطرة:", "الجلسة/الوقت:")
    ),
    signal_text,
)
check(
    "signal direction is an arrow",
    "⬆️ شراء" in signal_text and "⬇️ بيع" in messages.signal_message(sig_sell),
)
check("signal price keeps two decimals", "101.30" in signal_text, signal_text)

close_text = sample["close_win"]
check("close message says ربح", "ربح" in close_text, close_text)
check("close message says خسارة when it loses", "خسارة" in sample["close_loss"])
check(
    "close message carries entry, exit, $, R, balance and win rate",
    all(
        token in close_text
        for token in ("الدخول:", "الخروج:", "+19.90 $", "+1.99R", "1,019.90 $", "نسبة النجاح:")
    ),
    close_text,
)
check("money uses a comma and two decimals", "1,019.90" in close_text and "1 019" not in close_text)

balance_text = sample["balance"]
check(
    "balance carries balance, net, trades, win/loss, rate, best, worst",
    all(
        token in balance_text
        for token in (
            "الرصيد:",
            "الصافي:",
            "الصفقات:",
            "الفوز/الخسارة:",
            "نسبة النجاح:",
            "أفضل صفقة:",
            "أسوأ صفقة:",
        )
    ),
    balance_text,
)
check("balance draws the ▁▂▃▅▇ curve", any(char in balance_text for char in messages.SPARK))
check("balance message has no raw ampersand", "&" not in balance_text)

digest = sample["market"]
digest_lines = digest.split("\n")
for row in digest_rows:
    pair = messages.CODES[row["symbol"]]
    check(
        f"digest keeps {row['symbol']} on one line",
        sum(1 for line in digest_lines if pair in line) == 1,
        digest,
    )
check("digest shows all three trend words", all(word in digest for word in ("صاعد", "هابط", "عرضي")))
check(
    "digest shows price, support and resistance per line",
    digest_lines[2].count("دعم") == 1 and digest_lines[2].count("مقاومة") == 1,
    digest_lines[2],
)
check("market message renders", "وضع السوق" in sample["market_one"] and "H1" in sample["market_one"])
check("scan message renders", "نتيجة الفحص" in sample["scan"] and "إشارات جديدة:" in sample["scan"])
check("status message renders", "الحالة" in sample["status"] and "تلغرام:" in sample["status"])

for name, keyboard in (
    ("menu", messages.menu_keyboard()),
    ("signal", messages.signal_keyboard(sig.key)),
):
    check(f"{name} buttons: two rows at most", len(keyboard) <= 2, str(len(keyboard)))
    check(
        f"{name} buttons: labels 18 characters at most",
        all(len(button["text"]) <= 18 for row in keyboard for button in row),
        str([button["text"] for row in keyboard for button in row]),
    )
    check(
        f"{name} buttons: callback data fits 64 bytes",
        all(len(button["callback_data"].encode()) <= 64 for row in keyboard for button in row),
    )
check(
    "the buttons carry the signal key",
    messages.signal_keyboard(sig.key)[0][0]["callback_data"].startswith("sig:d:")
    and messages.signal_keyboard(sig.key)[0][1]["callback_data"].startswith("sig:x:"),
)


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
    return sig_dict(signal)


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
check("no chat id: no bound-since stamp", telegram.owner_since() is None)
check("the first private /start binds the owner", bot.handle_update(
    {"message": {"chat": {"id": 909090, "type": "private"}, "text": "/start"}}) == "bound_owner+menu")
check("the owner chat is saved", str(store.kv_get("owner_chat_id")) == "909090")
check("the bind time is stamped", str(store.kv_get("owner_chat_bound_since") or "").endswith("+00:00"),
      str(store.kv_get("owner_chat_bound_since")))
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
check("/preview route", "/preview" in routes)
check("/selftest route", "/selftest" in routes)
health = service.health()
health_body = json.loads(health.body)
check("health is ok", health_body["status"] == "ok")
check(
    "health reports the telegram binding",
    {"telegram_configured", "telegram_token_present", "owner_chat_id_bound",
     "owner_chat_source"} <= set(health_body),
    str(sorted(health_body)),
)
check(
    "health shows the owner chat id as it is",
    health_body["owner_chat_id"] == "123456",
    str(health_body.get("owner_chat_id")),
)
check(
    "health shows when that chat was bound",
    isinstance(health_body["owner_chat_bound_since"], str)
    and health_body["owner_chat_bound_since"].endswith("+00:00"),
    str(health_body.get("owner_chat_bound_since")),
)
check("health carries no token", "test-token-not-a-real-one" not in health.body.decode())
bot_payload = service.bot_state()
check("bot state reports the binding", bot_payload["owner_chat_id_bound"] is True)
check("bot state carries no chat id", "909090" not in json.dumps(bot_payload)
      and "123456" not in json.dumps(bot_payload))
paper_payload = service.paper_state()
check("paper payload has the balance", paper_payload["balance"] > 0 and "open_trades" in paper_payload)
check("version is set", service.VERSION == "2.3")

print(f"\n{PASSED} checks passed")
