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

risk_buy = sig.entry - sig.stop
check(
    "Tp2 is 3R and Tp3 is 4R on a buy",
    abs(sig.tp2 - (sig.entry + 3 * risk_buy)) < 0.05
    and abs(sig.tp3 - (sig.entry + 4 * risk_buy)) < 0.05,
    f"{sig.tp2} / {sig.tp3}",
)

candles_sell = bearish_fill_series()
sell = scanner.detect("XAUUSD", "1h", candles_sell)
check("bearish gap detected once", len(sell) == 1, f"got {len(sell)}")
sig_sell = sell[0]
check("bearish direction", sig_sell.direction == "sell", sig_sell.direction)
check("sell entry is the midpoint", abs(sig_sell.entry - 198.7) < 0.05, f"entry {sig_sell.entry}")
check("sell stop above the gap", sig_sell.stop > 199.4, f"stop {sig_sell.stop}")
risk_sell = sig_sell.stop - sig_sell.entry
check(
    "Tp2 is 3R and Tp3 is 4R on a sell",
    abs(sig_sell.tp2 - (sig_sell.entry - 3 * risk_sell)) < 0.05
    and abs(sig_sell.tp3 - (sig_sell.entry - 4 * risk_sell)) < 0.05,
    f"{sig_sell.tp2} / {sig_sell.tp3}",
)

# --------------------------------------------------------------------------- paper


book = paper.fresh()
check("starts at 1 000", book["balance"] == 1000.0, f"{book['balance']}")
trade = paper.open_from_signal(book, sig)
check("trade opened", trade is not None and trade["status"] == "open")
check("closing stays on Tp1 (2R), not Tp2/Tp3", trade["target"] == sig.target, str(trade["target"]))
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
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]")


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


ARABIC_CHAR = re.compile(r"[\u0600-\u06FF]")
SIGNAL_HEADER = re.compile(r"^(✅|👎|➖) (Buy|Sell|WIN|LOSS|FLAT|Tp1|Tp2) \|[A-Z0-9]+\|")


def audit(text: str) -> list[str]:
    """Every rule the owner asked for, on one rendered message."""
    problems: list[str] = []
    lines = text.split("\n")
    signal_style = bool(SIGNAL_HEADER.match(lines[0])) if lines else False
    for line in lines:
        stack: list[str] = []
        depth = 0
        pos = 0
        check_bare = (not signal_style) or bool(ARABIC_CHAR.search(line))

        def chunk(body: str, in_code: bool) -> None:
            nonlocal depth
            for char in body:
                if char == messages.FSI:
                    depth += 1
                elif char == messages.PDI:
                    depth -= 1
                    if depth < 0:
                        problems.append("PDI without FSI")
                elif check_bare and char.isascii() and char.isalnum() and not (in_code or depth > 0):
                    problems.append(f"bare {char!r} outside an isolate")

        for match in TAG.finditer(line):
            chunk(line[pos : match.start()], "code" in stack)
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
        chunk(line[pos:], "code" in stack)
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
    if "\n\n\n" in text:
        problems.append("double blank line")
    if any(len(line) > MAX_LINE for line in lines):
        problems.append(f"line over {MAX_LINE} chars")
    if any("━━" in line for line in lines):
        problems.append("box-drawing separator")
    for line in lines:
        plain = TAG.sub("", line).replace("\ufe0f", "").replace("\u200d", "")
        for arrow in ("⬆", "⬇", "➡"):
            plain = plain.replace(arrow, "")
        marks = [i for i, ch in enumerate(plain) if EMOJI.match(ch)]
        if marks and (marks[0] != 0 or len(marks) > 1):
            problems.append("emoji is not one leading icon")
            break
    if not lines[-1].startswith("<i>") or not lines[-1].endswith("</i>"):
        problems.append("last line is not the italic note")
    if signal_style:
        if "" in lines:
            problems.append("blank line in signal layout")
        if not all(line.startswith(("✅ ", "👎 ", "➖ ")) for line in lines[:-1]):
            problems.append("signal line without its icon")
    elif "<b>" in lines[0]:
        if len(lines) < 4 or lines[1] != "":
            problems.append("no blank line after the title")
    else:
        if "" in lines:
            problems.append("blank line in notice")
        if not lines or not lines[0].strip():
            problems.append("no notice header")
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
    "every template ends with the italic note",
    all(text.split("\n")[-1].startswith("<i>") and text.split("\n")[-1].endswith("</i>")
        for text in sample.values()),
)

signal_text = sample["signal"]
sig_lines = signal_text.split("\n")
check(
    "signal header is the Buy |XAUUSD| Now (...) line",
    sig_lines[0].startswith("✅ Buy |XAUUSD| Now (") and sig_lines[0].endswith(")"),
    sig_lines[0],
)
check(
    "signal has Tp1/Tp2/Tp3/Sl lines in order",
    sig_lines[1].startswith("✅ Tp1 : ")
    and sig_lines[2].startswith("✅ Tp2 : ")
    and sig_lines[3].startswith("✅ Tp3 : ")
    and sig_lines[4].startswith("👎 Sl : "),
    signal_text,
)
check(
    "signal note says Tp2/Tp3 are extra and Tp1 is official",
    "Tp2/Tp3" in sig_lines[-1] and "Tp1" in sig_lines[-1] and "إضافي" in sig_lines[-1],
    sig_lines[-1],
)
check(
    "sell signal says Sell with the pair",
    messages.signal_message(sig_sell).split("\n")[0].startswith("✅ Sell |XAUUSD| Now ("),
    messages.signal_message(sig_sell).split("\n")[0],
)
check("signal price keeps two decimals", "101.30" in signal_text, signal_text)
check(
    "signal header uses the live price when given",
    messages.signal_message(sig, trade, now_price=102.3).split("\n")[0].endswith("(102.30)"),
    messages.signal_message(sig, trade, now_price=102.3).split("\n")[0],
)

close_text = sample["close_win"]
check(
    "win close header is WIN |XAUUSD| Tp1 (...)",
    close_text.split("\n")[0].startswith("✅ WIN |XAUUSD| Tp1 ("),
    close_text.split("\n")[0],
)
check(
    "loss close header is LOSS |XAUUSD| Sl (...)",
    sample["close_loss"].split("\n")[0].startswith("👎 LOSS |XAUUSD| Sl ("),
    sample["close_loss"].split("\n")[0],
)
close_plain = close_text.replace(messages.FSI, "").replace(messages.PDI, "")
check(
    "win close says the target was hit",
    "تحقق Tp1" in close_plain,
    close_text,
)
check(
    "loss close says the stop was hit with no target",
    "انضرب الوقف — ما تحقق ولا هدف" in sample["close_loss"],
    sample["close_loss"],
)
check(
    "close message carries entry, exit, $, R, balance and win rate",
    all(
        token in close_text
        for token in ("✅ Entry : ", "✅ Exit : ", "+19.90 $", "+1.99R", "1,019.90 $", "نسبة النجاح:")
    ),
    close_text,
)
check(
    "close fields are one per line",
    all(any(token in line for line in close_text.split("\n"))
        for token in ("Entry : ", "Exit : ", "Pnl : ", "R : ", "Balance : ")),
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
    "digest gives every symbol its own labelled block",
    sum(1 for line in digest_lines if line.startswith("السعر:")) == len(digest_rows)
    and sum(1 for line in digest_lines if line.startswith("الدعم:")) == len(digest_rows)
    and sum(1 for line in digest_lines if line.startswith("المقاومة:")) == len(digest_rows)
    and "<b>" in digest_lines[2],
    digest,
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
    sent.append({"text": text, "keyboard": keyboard, "chat_id": chat_id})
    return True, "sent"


def fake_edit(message_id, text, keyboard=None, chat_id=None):
    edits.append({"message_id": message_id, "text": text})
    return True, "edited"


telegram.send = fake_send
telegram.edit = fake_edit
telegram.answer_callback = lambda callback_id, text="": answers.append(text)
member_status: dict[str, bool] = {}


def fake_get_chat_member(chat_id, user_id):
    ok = bool(member_status.get(str(user_id)))
    return ok, ("member" if ok else "left")


telegram.get_chat_member = fake_get_chat_member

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
check("unknown command offers the menu", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "/zzz"}}) == "unknown")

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
check("a first visitor never becomes the owner", telegram.claim_chat("909090", True) is False)
check(
    "a private /start without a configured owner is only a pending request",
    bot.handle_update(
        {"message": {"chat": {"id": 909090, "type": "private"}, "text": "/start"}}
    )
    == "pending_request",
)
check("no owner chat was saved", not store.kv_get("owner_chat_id"))
check("configured stays false without an owner", telegram.configured() is False)
os.environ["TELEGRAM_CHAT_ID"] = "123456"
check(
    "the env chat id is the owner",
    telegram.owner_chat() == "123456" and telegram.owner_bound() is True,
)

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

# --------------------------------------------------------------------------- v2.9: parallel read + target-reached guard

import copy  # noqa: E402
import pathlib  # noqa: E402
import shutil  # noqa: E402

_fetch_orig = providers.fetch_candles


def _slow_fetch(symbol, interval):
    import time as _time

    _time.sleep(0.12)
    return candles if symbol == "XAUUSD" else trend_series(0.5, 80, 300.0)


providers.fetch_candles = _slow_fetch
try:
    import time as _time

    _t0 = _time.time()
    _fast_read = runner.market_read()
    _elapsed = _time.time() - _t0
finally:
    providers.fetch_candles = _fetch_orig
check(
    "market read fetches every symbol/timeframe series in parallel",
    set(_fast_read["pairs"]) == {"XAUUSD", "BTCUSD"}
    and all("1h" in (p.get("trends") or {}) for p in _fast_read["pairs"].values())
    and _elapsed < 0.5,
    f"{_elapsed:.2f}s for 6 series at 0.12s each (sequential would be 0.72s)",
)

_data_dir = store.data_dir()
_backup_dir = pathlib.Path(tempfile.mkdtemp(prefix="msnr-backup-"))
for _name in ("state.json", "paper.json", "kv.json", "users.json"):
    _src = _data_dir / _name
    if _src.exists():
        shutil.copy2(_src, _backup_dir / _name)

_reached = copy.deepcopy(candles)
_reached[-1] = dict(_reached[-1], high=104.0, close=103.9)   # close past the 2R target 103.37
_reached_sell = copy.deepcopy(candles_sell)
_reached_sell[-1] = dict(_reached_sell[-1], low=196.1, close=196.2)  # past the sell target 196.63

_orig_symbols = providers.symbols
try:
    providers.symbols = lambda: ["XAUUSD"]

    providers.fetch_candles = lambda symbol, interval: _reached
    _st = store.load()
    _st["seen"] = []
    store.save(_st)
    _trades_before = len(paper.load()["trades"])
    _guard = runner.scan_once(send=True)
    _tail = store.load()["log"][-1]
    check(
        "a buy signal whose price already reached the target is not sent or booked",
        _guard["new_signals"] == 0
        and _guard["skipped_target"] == 1
        and _guard["signals"] == []
        and len(paper.load()["trades"]) == _trades_before
        and _tail.get("alert") == "skipped_target_reached"
        and _tail.get("price_at_send") == 103.9
        and _tail.get("key") in store.load()["seen"]
        and _tail.get("paper_trade_id") is None,
        str(_tail),
    )
    _again = runner.scan_once(send=True)
    check(
        "a skipped signal is remembered and not re-reported",
        _again["new_signals"] == 0 and _again["skipped_target"] == 0,
        str({k: _again.get(k) for k in ("new_signals", "skipped_target")}),
    )

    providers.fetch_candles = lambda symbol, interval: _reached_sell
    _st = store.load()
    _st["seen"] = []
    store.save(_st)
    _guard_sell = runner.scan_once(send=True)
    check(
        "the same guard applies to a sell whose price is already past the target",
        _guard_sell["new_signals"] == 0 and _guard_sell["skipped_target"] == 1,
        str(_guard_sell.get("skipped")),
    )

    providers.fetch_candles = lambda symbol, interval: candles
    (store.data_dir() / "paper.json").unlink(missing_ok=True)
    _st = store.load()
    _st["seen"] = []
    store.save(_st)
    _open_scan = runner.scan_once(send=True)
    check(
        "a normal signal still sends and records price_at_send",
        _open_scan["new_signals"] == 1
        and _open_scan["skipped_target"] == 0
        and _open_scan["signals"][0]["price_at_send"] == 102.8
        and _open_scan["signals"][0]["alert"] == "sent"
        and _open_scan["signals"][0]["paper_trade_id"] == 1
        and _open_scan["paper"]["open"] == 1,
        json.dumps({
            "new": _open_scan.get("new_signals"),
            "skipped": _open_scan.get("skipped_target"),
            "sig": _open_scan.get("signals"),
            "open": _open_scan.get("paper", {}).get("open"),
        }),
    )
finally:
    providers.symbols = _orig_symbols
    providers.fetch_candles = _fetch_orig
    for _name in ("state.json", "paper.json", "kv.json", "users.json"):
        _bak = _backup_dir / _name
        if _bak.exists():
            shutil.copy2(_bak, _data_dir / _name)
check(
    "target_reached reads the direction right",
    runner.target_reached(sig, sig.target) is True
    and runner.target_reached(sig, sig.target - 0.01) is False
    and runner.target_reached(sig_sell, sig_sell.target - 0.01) is True
    and runner.target_reached(sig_sell, sig_sell.target + 0.01) is False,
)
_skipped_msg = messages.scan_message(
    {
        "scan_at": "2026-12-20T00:15:00+00:00",
        "provider": "oanda",
        "signals": [],
        "closed": [],
        "errors": [],
        "new_signals": 0,
        "skipped_target": 2,
    }
)
check(
    "the scan result reports signals skipped at the target",
    "أُهملت" in _skipped_msg and "2" in _skipped_msg and not audit(_skipped_msg),
    _skipped_msg,
)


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
check("health carries no token", "test-token-not-a-real-one" not in health.body.decode())
bot_payload = service.bot_state()
check("bot state reports the binding", bot_payload["owner_chat_id_bound"] is True)
check("bot state carries no chat id", "909090" not in json.dumps(bot_payload)
      and "123456" not in json.dumps(bot_payload))
check(
    "bot state carries the command timing fields",
    {"last_command_seconds", "last_update_lag_seconds", "max_update_lag_seconds"}
    <= set(bot_payload),
    str(sorted(bot_payload)),
)
check(
    "health reports the keepalive block and the loop timing fields",
    isinstance(health_body.get("keepalive"), dict)
    and {"url_set", "interval_minutes", "runs", "last", "error"}
    <= set(health_body["keepalive"])
    and {"last_command_seconds", "last_update_lag_seconds", "max_update_lag_seconds"}
    <= set(health_body.get("loop") or {}),
    str(health_body.get("keepalive")),
)
check(
    "update lag comes from the Telegram message date, not from a button press",
    service._update_lag({"message": {"date": datetime.now(timezone.utc).timestamp() - 12}})
    >= 11.0
    and service._update_lag({"callback_query": {"id": "x"}}) is None
    and service._update_lag({}) is None,
)
paper_payload = service.paper_state()
check("paper payload has the balance", paper_payload["balance"] > 0 and "open_trades" in paper_payload)
check("version is set", service.VERSION == "2.11")

# --------------------------------------------------------------------------- gold strategies

import base64  # noqa: E402
import gzip  # noqa: E402
import time  # noqa: E402

import strategies  # noqa: E402
import strategy_messages  # noqa: E402
import stratbooks  # noqa: E402
import strategy_runner  # noqa: E402

TS0 = 1797534000


def bars_from(rows, step=900, ts0=TS0):
    return [
        {"ts": int(ts0 + i * step), "open": o, "high": h, "low": l, "close": c}
        for i, (o, h, l, c) in enumerate(rows)
    ]


# --- detection rules, same scenarios as the engine

sac_rows = [(100.0, 100.6, 99.4, 100.0)] * 5 + [
    (100.0, 101.0, 99.0, 100.0),
    (99.5, 103.0, 98.5, 102.5),
    (102.0, 104.0, 100.5, 103.0),
]
sac_enriched = strategies.enrich(bars_from(sac_rows))
sac_sig = strategies.eval_hermes_sac(sac_enriched)
check("SAC detects the sweep-and-close setup", sac_sig is not None)
check("SAC entry is the retest level", sac_sig["entry"] == 99.76, str(sac_sig["entry"]))
check("SAC stop sits under the swept low", sac_sig["stop"] == 98.3, str(sac_sig["stop"]))
check("SAC target is the measured level", sac_sig["tp1"] == 104.6, str(sac_sig["tp1"]))
check("SAC is a limit order", sac_sig["entry_type"] == "limit" and sac_sig["direction"] == "buy")

crt_rows = [(100.0, 100.6, 99.4, 100.0)] * 17 + [
    (101.0, 102.0, 100.0, 101.5),
    (101.0, 101.8, 99.0, 101.0),
    (101.2, 103.0, 101.0, 102.5),
]
crt_e = strategies.enrich(bars_from(crt_rows))
crt_orig = strategies.eval_crt_cisd_gold(crt_e)
crt_close = strategies.eval_crt_cisd_close(crt_e, 2.0)
check("CRT limit reference detected", crt_orig is not None and crt_orig["entry"] == 101.0)
check("CRT close version enters at c3 close", crt_close is not None and crt_close["entry"] == 102.5)
check("CRT close stop is widened by 2$", crt_close["stop"] == 96.8, str(crt_close["stop"]))
check("CRT close targets unchanged", crt_close["tp1"] == 105.4 and crt_close["tp2"] == 108.7)

smc_rows = [(4000.0, 4005.0, 3995.0, 4000.0)] * 40
smc_rows[28] = (3990, 3995, 3970, 3985)
smc_rows[29] = (3985, 4010, 3980, 4005)
smc_rows[30] = (4005, 4020, 4000, 4010)
smc_rows[31] = (4010, 4015, 3990, 3995)
smc_rows[32] = (3995, 4000, 3980, 3990)
smc_rows[33] = (3990, 4030, 3985, 4025)
smc_rows[34] = (4025, 4050, 4020, 4040)
smc_rows[35] = (4040, 4045, 4010, 4020)
smc_rows[36] = (4020, 4030, 3990, 4000)
smc_rows[37] = (4000, 4010, 3998, 4008)
smc_rows[38] = (4008, 4010, 3999, 4002)
smc_rows[39] = (4006, 4020, 4005, 4016)
smc_e = strategies.enrich(bars_from(smc_rows))
smc_sig = strategies.eval_alaa_smc_gold(smc_e)
check("SMC detects the golden-zone engulfing", smc_sig is not None)
check("SMC enters at the close", smc_sig["entry"] == 4016.0 and smc_sig["direction"] == "buy")
check("SMC stop is the structure low", smc_sig["stop"] == 3990.0, str(smc_sig["stop"]))
check("SMC target is 2R", abs((smc_sig["tp1"] - smc_sig["entry"]) / smc_sig["risk"] - 2.0) < 0.02)

h4_rows = [(3000, 3004, 2996, 3000)] * 25
h4_rows[7] = (3000, 3006, 2980, 2990)
h4_rows[8] = (2985, 2988, 2970, 2978)
h4_rows[9] = (2980, 3010, 2976, 3005)
h4_rows[10] = (3005, 3020, 3000, 3015)
h4_rows[11] = (3015, 3030, 3010, 3025)
h4_rows[12] = (3025, 3040, 3020, 3035)
h4_rows[13] = (3035, 3038, 3005, 3010)
h4_rows[14] = (3010, 3025, 3000, 3020)
h4_rows[15] = (3020, 3025, 2995, 3000)
h4_rows[16] = (3000, 3005, 2990, 2995)
h4_rows[17] = (2995, 3035, 2992, 3030)
h4_rows[18] = (3030, 3045, 3025, 3040)
h4_rows[19] = (3040, 3055, 3035, 3050)
h4_rows[20] = (3050, 3070, 3045, 3065)
h4_rows[21] = (3065, 3068, 3035, 3040)
h4_rows[22] = (3040, 3055, 3030, 3050)
h4_rows[23] = (3050, 3052, 3020, 3025)
h4_rows[24] = (3025, 3030, 3010, 3015)
h4_e = strategies.enrich(bars_from(h4_rows, step=14400))
check("H4 structure read as bullish", strategies.four_point_ms(h4_e[-25:]) == "BULLISH")
fvg_rows = [(4000, 4002, 3998, 4000)] * 40
fvg_rows[35] = (4000, 4006, 3999, 4002)
fvg_rows[36] = (4003, 4016, 4002, 4014)
fvg_rows[37] = (4014, 4024, 4010, 4022)
fvg_rows[38] = (4022, 4023, 4015, 4018)
fvg_rows[39] = (4018, 4020, 4009, 4010)
fvg_sig = strategies.eval_fvg_four_rules(strategies.enrich(bars_from(fvg_rows)), h4_e)
check("FVG four rules detects the aligned gap", fvg_sig is not None)
check("FVG entry is the gap midpoint", fvg_sig["entry"] == 4008.0, str(fvg_sig["entry"]))
check("FVG entry is a limit", fvg_sig["entry_type"] == "limit")

gate_sig = {"family": "CORE_HERMES_TALARIA", "rr": 2.5, "entry": 4000.0, "stop": 3990.0,
            "tp1": 4025.0, "direction": "buy"}
check("gate passes a valid signal", strategies.v31_gate(gate_sig, 4001.0, 5.0))
check("gate rejects a far entry", not strategies.v31_gate(gate_sig, 4020.0, 5.0))
check("gate rejects a tp1 closer than 3$", not strategies.v31_gate({**gate_sig, "tp1": 4002.0}, 4001.0, 5.0))
check("ADX filter blocks an opposing strong trend", strategies.adx_blocks(gate_sig, {"adx": 30.0, "bias": "BEARISH_DI"}))
check("ADX filter allows the aligned trend", not strategies.adx_blocks(gate_sig, {"adx": 30.0, "bias": "BULLISH_DI"}))
check("risk cap allows 15$ at 4000", strategies.risk_cap_ok({"entry": 4000.0, "stop": 3985.0}))
check("risk cap rejects 16$ at 4000", not strategies.risk_cap_ok({"entry": 4000.0, "stop": 3984.0}))
_adv_sig, adv_diag = strategies.alaa_advanced_signal({tf: [] for tf in strategies.TFS})
check("Alaa advanced waits for warm-up", _adv_sig is None and "warmup" in (adv_diag.get("note") or ""))

# --- strategy books: limit fill, partials, cost, stop, expiry, persistence

book = stratbooks.fresh("SAC")
check("strategy book starts at 1 000", book["balance"] == 1000.0)
sig_x = dict(sac_sig, t=TS0)
sig_x["key"] = "x"
ev = stratbooks.create_signal(book, "SAC", sig_x, "XAUUSD")
check("limit signal waits as a pending order", ev is None and len(book["pending"]) == 1)
check("pending order is not an open trade yet", len(stratbooks.open_trades(book)) == 0)
check(
    "the same signal is not taken twice",
    stratbooks.create_signal(book, "SAC", sig_x, "XAUUSD") is None and len(book["pending"]) == 1,
)
fill_bar = {"ts": TS0 + 900, "open": 100.0, "high": 100.5, "low": 99.0, "close": 100.0}
ev = stratbooks.advance(book, "SAC", {"XAUUSD": [fill_bar]})
check("limit fills when a bar trades through the level", len(ev) == 1 and ev[0]["type"] == "open")
trade_x = ev[0]["trade"]
check("filled trade opens at the limit price", trade_x["entry"] == 99.76 and trade_x["status"] == "open")
check("trade risks 1% of the book", abs(trade_x["risk_usd"] - 10.0) < 0.01, str(trade_x["risk_usd"]))
tp1_bar = {"ts": TS0 + 1800, "open": 100.0, "high": 104.7, "low": 99.9, "close": 104.5}
ev = stratbooks.advance(book, "SAC", {"XAUUSD": [fill_bar, tp1_bar]})
check(
    "TP1 banks a third and moves the stop to entry",
    trade_x["hit1"] and trade_x["be_armed"] and trade_x["stop_now"] == trade_x["entry"],
)
check(
    "TP1 emits a progressive target event",
    len(ev) == 1 and ev[0]["type"] == "tp1",
    str([e["type"] for e in ev]),
)
tp2_bar = {"ts": TS0 + 2700, "open": 104.5, "high": 105.0, "low": 103.5, "close": 104.8}
ev = stratbooks.advance(book, "SAC", {"XAUUSD": [fill_bar, tp1_bar, tp2_bar]})
close_ev = [e for e in ev if e["type"] == "close"]
check(
    "TP2 emits its update then closes the rest at target",
    any(e["type"] == "tp2" for e in ev)
    and len(close_ev) == 1
    and close_ev[0]["trade"]["reason"] == "target",
    str([e["type"] for e in ev]),
)
closed_x = close_ev[0]["trade"]
r1 = abs(sac_sig["tp1"] - sac_sig["entry"]) / trade_x["risk_price"]
r2 = abs(sac_sig["tp2"] - sac_sig["entry"]) / trade_x["risk_price"]
cost_r = 0.0001 * sac_sig["entry"] / trade_x["risk_price"]
expected_r = round((r1 + 2 * r2) / 3.0 - cost_r, 2)
check(
    "partials and cost match the tested management",
    abs(closed_x["r"] - expected_r) <= 0.01,
    f"{closed_x['r']} vs {expected_r}",
)
check(
    "balance moves by the booked P&L (risk x R)",
    abs(book["balance"] - (1000 + closed_x["pnl"])) < 0.001
    and abs(closed_x["pnl"] - trade_x["risk_usd"] * closed_x["r"]) < 0.05,
    str(closed_x["pnl"]),
)

book_exp = stratbooks.fresh("SAC")
sig_exp = dict(sac_sig, t=TS0)
sig_exp["key"] = "exp"
stratbooks.create_signal(book_exp, "SAC", sig_exp, "XAUUSD")
no_fill = [
    {"ts": TS0 + 900 * (k + 1), "open": 101.0, "high": 101.5, "low": 100.5, "close": 101.0}
    for k in range(16)
]
ev = stratbooks.advance(book_exp, "SAC", {"XAUUSD": no_fill})
check(
    "unfilled limit expires after 16 bars",
    ev == [] and len(book_exp["pending"]) == 0 and len(book_exp.get("expired") or []) == 1,
)

book_stop = stratbooks.fresh("SMC")
smc_t = dict(smc_sig, t=TS0)
ev = stratbooks.create_signal(book_stop, "SMC", smc_t, "XAUUSD")
check("market signal opens at once", bool(ev) and ev["type"] == "open")
stop_bar = {
    "ts": TS0 + 900,
    "open": smc_sig["entry"],
    "high": smc_sig["entry"] + 1,
    "low": smc_sig["stop"] - 1,
    "close": smc_sig["stop"] - 0.5,
}
ev = stratbooks.advance(book_stop, "SMC", {"XAUUSD": [stop_bar]})
check(
    "stop closes the trade at -1R",
    len(ev) == 1 and ev[0]["trade"]["reason"] == "stop" and abs(ev[0]["trade"]["r_gross"] + 1.0) < 1e-6,
)
check("net R is below -1 because of cost", ev[0]["trade"]["r"] < -1.0)
stratbooks.save(book_stop)
check("strategy book survives a reload", stratbooks.load("SMC")["balance"] == book_stop["balance"])

# --- state snapshot / restore from the environment

snap = {
    "version": 1,
    "paper": {
        "created_at": "2026-12-16T14:46:21+00:00",
        "start_balance": 1000.0,
        "balance": 1079.89,
        "next_id": 3,
        "trades": [{"id": 1, "key": "k", "status": "closed", "pnl": 2.0}],
        "curve": [1000.0, 1079.89],
    },
    "store": {"seen": ["k1", "k2"], "log": [{"key": "k1"}], "last_bars": {"XAUUSD": 1797534000}, "last_error": None},
    "kv": {"tg_offset": 388117127},
    "users": {"777": {"id": "777", "status": "approved", "first_seen": "2026-12-18T10:00:00+00:00"}},
    "strategies": {"SAC": {"balance": 1005.0, "trades": [], "pending": [], "curve": [1000.0, 1005.0]}},
}
blob = base64.b64encode(gzip.compress(json.dumps(snap).encode())).decode()
for path in (store.data_dir() / "paper.json", store._file(), store._kv_file(), store.data_dir() / "users.json"):
    if path.exists():
        path.unlink()
sdir = store.data_dir() / "strategies"
if sdir.exists():
    for p in sdir.iterdir():
        p.unlink()
os.environ["PAPER_STATE_GZ"] = blob
check("restore rebuilds state on a fresh disk", store.restore_from_env() == "restored")
check("restored paper balance is the old one", paper.load()["balance"] == 1079.89)
check("restored paper trade survives", len(paper.load()["trades"]) == 1)
check("restored seen keys survive", store.load()["seen"] == ["k1", "k2"])
check("restored kv survives", store.kv_get("tg_offset") == 388117127)
import users as users_mod  # noqa: E402

check(
    "restored users survive",
    (users_mod.get("777") or {}).get("status") == "approved",
    str(users_mod.get("777")),
)
check("restored strategy book survives", stratbooks.load("SAC")["balance"] == 1005.0)
check("restore is a no-op when state exists", store.restore_from_env() == "exists")
os.environ.pop("PAPER_STATE_GZ", None)

# --- strategy runner with synthetic candles (no network)

for p in sdir.iterdir():
    p.unlink()

last15 = (int(time.time()) // 900) * 900 - 900
flat15 = (4000.0, 4010.0, 3990.0, 4000.0)
gold_rows = [flat15] * 147 + [
    flat15,
    (3992.0, 4040.0, 3988.0, 4038.0),
    (4030.0, 4050.0, 4005.0, 4040.0),
]
gold15 = bars_from(gold_rows, step=900, ts0=last15 - (len(gold_rows) - 1) * 900)
flat15_rows = bars_from([(100.0, 101.0, 99.0, 100.0)] * 300, step=900,
                        ts0=last15 - 299 * 900)
flat_h4 = bars_from([(4000.0, 4010.0, 3990.0, 4000.0)] * 100, step=14400,
                    ts0=int(time.time()) - 100 * 14400)
tiny = {
    "1m": bars_from([flat15] * 10, step=60, ts0=int(time.time()) - 700),
    "5m": bars_from([flat15] * 10, step=300, ts0=int(time.time()) - 3600),
    "1h": bars_from([flat15] * 10, step=3600, ts0=int(time.time()) - 40000),
    "1d": bars_from([flat15] * 10, step=86400, ts0=int(time.time()) - 900000),
}


def fake_fetch(symbol, interval, count=None):
    if interval == "15m":
        return gold15 if symbol == "XAUUSD" else flat15_rows
    if interval == "4h":
        return flat_h4
    if interval in tiny:
        return tiny[interval]
    raise RuntimeError("unexpected interval " + interval)


providers.fetch_candles = fake_fetch
res = strategy_runner.run_once(send=False)
check("strategy cycle runs all five books", set(res["books"]) == set(stratbooks.BOOK_IDS))
check("strategy cycle reports no errors", res["errors"] == [], str(res["errors"]))
sac_book = stratbooks.load("SAC")
check("SAC signal becomes a pending order in its own book", len(sac_book["pending"]) == 1)
order = sac_book["pending"][0]
check("SAC pending entry is the retest level", abs(order["entry"] - 4002.56) < 0.01, str(order["entry"]))
check("strategy book keeps its own 1 000 start", sac_book["balance"] == 1000.0)
strategy_runner.run_once(send=False)
check("same closed bar is not evaluated twice", len(stratbooks.load("SAC")["pending"]) == 1)
check("the other books stay at their start balance", stratbooks.load("FVG4")["balance"] == 1000.0)

# --- new endpoints, health and templates

check("/strategies route", "/strategies" in routes)
check("/state route", "/state" in routes)
strat_payload = service.strategies_state()
check("strategies payload lists five books", strat_payload["count"] == 5 and len(strat_payload["books"]) == 5)
state_payload = service.state_snapshot()
check(
    "state snapshot carries paper, store, kv and strategies",
    {"paper", "store", "kv", "strategies"} <= set(state_payload),
)
check("health reports the five strategy books", set(stratbooks.BOOK_IDS) <= set(health_body["strategies"]))
check("health reports the state restore result", "state_restore" in health_body)
check("strategies command", bot.handle_update(
    {"message": {"chat": {"id": 123456}, "text": "/strategies"}}) == "strategies")
check(
    "strategies command lists the books",
    "الاستراتيجيات" in sent[-1]["text"] and "هرمس ساك" in sent[-1]["text"],
)
sent.clear()
check(
    "/market opens the H1 market digest with the pair buttons (no all-pairs button)",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/market"}}) == "market"
    and sent[-1]["keyboard"] == messages.market_keyboard(include_all=False)
    and "وضع السوق الآن" in sent[-1]["text"]
    and "الخلاصة:" in sent[-1]["text"],
    sent[-1]["text"][:80] if sent else "",
)
sent.clear()
check(
    "the Arabic /سوق command works too",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/سوق"}}) == "market"
    and sent[-1]["keyboard"] == messages.market_keyboard(include_all=False)
    and "وضع السوق الآن" in sent[-1]["text"],
)
sent.clear()
check(
    "pressing a pair button opens that pair's read",
    bot.handle_update(
        {
            "callback_query": {
                "id": "mk1",
                "data": "mkt:XAUUSD",
                "message": {"message_id": 41, "chat": {"id": 123456}},
            }
        }
    )
    == "market"
    and "XAU/USD" in sent[-1]["text"]
    and sent[-1]["keyboard"] is not None,
    sent[-1]["text"][:80] if sent else "",
)
sent.clear()
check(
    "pressing the all-pairs button brings the H1 digest back",
    bot.handle_update(
        {
            "callback_query": {
                "id": "mk2",
                "data": "mkt:ALL",
                "message": {"message_id": 42, "chat": {"id": 123456}},
            }
        }
    )
    == "market"
    and "وضع السوق الآن" in sent[-1]["text"]
    and "الخلاصة:" in sent[-1]["text"]
    and sent[-1]["keyboard"] == messages.market_keyboard(include_all=False),
    sent[-1]["text"][:80] if sent else "",
)

for label, text in (
    ("strategy_open", strategy_messages.strategy_open_message("SAC", trade_x)),
    ("strategy_close", strategy_messages.strategy_close_message("SAC", closed_x, stratbooks.stats(book))),
    ("strategies_list", strategy_messages.strategies_message([stratbooks.summary("SAC")])),
):
    problems = audit(text)
    check(f"template {label}: every rule holds", not problems, str(problems[:4]))
strat_open_text = strategy_messages.strategy_open_message("SAC", trade_x)
check(
    "strategy open uses the Buy |XAUUSD| Now layout",
    strat_open_text.split("\n")[0].startswith("✅ Buy |XAUUSD| Now ("),
    strat_open_text.split("\n")[0],
)
check(
    "strategy open shows Tp1/Tp2/Tp3 and Sl",
    strat_open_text.split("\n")[1].startswith("✅ Tp1 : ")
    and strat_open_text.split("\n")[2].startswith("✅ Tp2 : ")
    and strat_open_text.split("\n")[3].startswith("✅ Tp3 : ")
    and strat_open_text.split("\n")[4].startswith("👎 Sl : "),
    strat_open_text,
)
strat_close_text = strategy_messages.strategy_close_message("SAC", closed_x, stratbooks.stats(book))
check(
    "strategy close header is WIN/LOSS |SYMBOL| reason (price)",
    strat_close_text.split("\n")[0].startswith(("✅ WIN |XAUUSD| ", "👎 LOSS |XAUUSD| ")),
    strat_close_text.split("\n")[0],
)
tp1_msg = strategy_messages.strategy_tp_message("SAC", trade_x, 1)
tp2_msg = strategy_messages.strategy_tp_message("SAC", trade_x, 2)
tp1_plain = tp1_msg.replace(messages.FSI, "").replace(messages.PDI, "")
tp2_plain = tp2_msg.replace(messages.FSI, "").replace(messages.PDI, "")
check(
    "Tp1 update follows the signal layout and says what is left",
    tp1_msg.split("\n")[0].startswith("✅ Tp1 |XAUUSD| Hit (")
    and tp1_msg.split("\n")[1].startswith("✅ Entry : ")
    and "Tp2" in tp1_msg and "Tp3" in tp1_msg and "Sl" in tp1_msg
    and "تحقق Tp1 — الباقي: Tp2/Tp3 والوقف" in tp1_plain,
    tp1_msg,
)
check(
    "Tp2 update says only Tp3 and the stop remain",
    tp2_msg.split("\n")[0].startswith("✅ Tp2 |XAUUSD| Hit (")
    and "Tp3" in tp2_msg and "تحقق Tp2 — الباقي: Tp3 والوقف" in tp2_plain,
    tp2_msg,
)
check(
    "Tp1/Tp2 updates follow the message rules",
    not audit(tp1_msg) and not audit(tp2_msg),
    str(audit(tp1_msg)[:3] + audit(tp2_msg)[:3]),
)
stop_trade = {
    "id": 77, "symbol": "XAUUSD", "direction": "buy", "entry": 4000.0, "stop": 3990.0,
    "tp1": 4020.0, "tp2": 4030.0, "tp3": 4040.0, "exit": 3990.0, "pnl": -10.0, "r": -1.0,
    "balance_after": 990.0, "reason": "stop", "gold_lot": 0.03, "hit1": False, "hit2": False,
}
stop_msg = strategy_messages.strategy_close_message("SAC", stop_trade, {"wins": 0, "closed": 1})
check(
    "stop-loss close message states the result clearly in Arabic",
    "انضرب الوقف — ما تحقق ولا هدف" in stop_msg
    and stop_msg.split("\n")[0].startswith("👎 LOSS |XAUUSD| Sl ("),
    stop_msg,
)
main_stop = messages.close_message(closed_sell[0], paper.stats(book_sell))
check(
    "main stop-loss close says the stop was hit with no target",
    "انضرب الوقف — ما تحقق ولا هدف" in main_stop,
    main_stop,
)
check(
    "target close records hit_tp1",
    closed_sell[0].get("hit_tp1") is False and result.get("hit_tp1") is True,
    str((closed_sell[0].get("hit_tp1"), result.get("hit_tp1"))),
)
_check_hits = {k: closed_sell[0].get(k) for k in ("hit_tp1", "hit_tp2", "hit_tp3", "max_fav")}
check("closed trades record hit_tp1/2/3 and max_fav", "hit_tp1" in _check_hits and "max_fav" in _check_hits)

# a strategy trade that reaches Tp1 then later stops still counts as a hit
book_hit = stratbooks.fresh("SMC")
sig_hit = dict(smc_sig, t=TS0)
ev = stratbooks.create_signal(book_hit, "SMC", sig_hit, "XAUUSD")
trade_hit = ev["trade"]
tp1_level = float(trade_hit["tp1"])
stop_level = float(trade_hit["stop"])
bar_tp = {"ts": TS0 + 900, "open": trade_hit["entry"], "high": tp1_level + 0.5,
          "low": trade_hit["entry"] - 0.5, "close": tp1_level}
ev1 = stratbooks.advance(book_hit, "SMC", {"XAUUSD": [bar_tp]})
bar_stop = {"ts": TS0 + 1800, "open": tp1_level, "high": tp1_level,
            "low": stop_level - 1, "close": stop_level - 0.5}
ev2 = stratbooks.advance(book_hit, "SMC", {"XAUUSD": [bar_tp, bar_stop]})
close_hit = [e for e in ev2 if e["type"] == "close"]
check(
    "trade that hit Tp1 then stopped records hit_tp1 and is not a loss",
    bool(close_hit)
    and trade_hit.get("hit_tp1") is True
    and (trade_hit.get("hit_tp2") is False)
    and (trade_hit.get("max_fav") or 0) >= tp1_level,
    str((trade_hit.get("hit_tp1"), trade_hit.get("max_fav"))),
)
hit_close_msg = strategy_messages.strategy_close_message("SMC", close_hit[0]["trade"], stratbooks.stats(book_hit))
hit_plain = hit_close_msg.replace(messages.FSI, "").replace(messages.PDI, "")
check(
    "hit-then-stop close message says Tp1 was hit then stopped",
    hit_close_msg.split("\n")[0].startswith("✅ WIN |XAUUSD| ")
    and "تحقق Tp1" in hit_plain and "ثم ضرب الوقف" in hit_plain,
    hit_plain,
)
# same bar touching Tp1 and the stop counts Tp1 as hit
book_same = stratbooks.fresh("SMC")
ev_s = stratbooks.create_signal(book_same, "SMC", dict(smc_sig, t=TS0 + 10), "XAUUSD")
trade_same = ev_s["trade"]
same_bar = {"ts": TS0 + 20 + 900, "open": trade_same["entry"],
            "high": float(trade_same["tp1"]) + 1, "low": float(trade_same["stop"]) - 1,
            "close": float(trade_same["stop"]) - 0.5}
stratbooks.advance(book_same, "SMC", {"XAUUSD": [same_bar]})
check(
    "same-bar target and stop still records the target hit",
    trade_same.get("hit_tp1") is True and trade_same.get("status") == "closed",
    str((trade_same.get("hit_tp1"), trade_same.get("status"))),
)
# no target before stop
book_nohit = stratbooks.fresh("SMC")
ev_n = stratbooks.create_signal(book_nohit, "SMC", dict(smc_sig, t=TS0 + 20), "XAUUSD")
trade_no = ev_n["trade"]
stop_only = {"ts": TS0 + 30 + 900, "open": trade_no["entry"], "high": trade_no["entry"] + 0.1,
             "low": float(trade_no["stop"]) - 1, "close": float(trade_no["stop"]) - 0.5}
ev_no = stratbooks.advance(book_nohit, "SMC", {"XAUUSD": [stop_only]})
no_msg = strategy_messages.strategy_close_message("SMC", trade_no, stratbooks.stats(book_nohit))
check(
    "stop before any target is recorded as a loss with no target",
    trade_no.get("hit_tp1") is False
    and "انضرب الوقف — ما تحقق ولا هدف" in no_msg
    and no_msg.split("\n")[0].startswith("👎 LOSS |XAUUSD| Sl ("),
    no_msg,
)

# --- market read (/market, /سوق) with per-pair buttons

read_data = {
    "at": "2026-12-19T08:00:00+00:00",
    "provider": "oanda",
    "pairs": {
        "XAUUSD": market.read_pair(
            "XAUUSD",
            {
                "4h": trend_series(1.2, 80, 3600.0),
                "1h": trend_series(0.6, 120, 3640.0),
                "15m": trend_series(-0.2, 120, 3650.0),
            },
        )
    },
}
pair_read = messages.market_read_message(read_data, "XAUUSD")
pair_plain = pair_read.replace(messages.FSI, "").replace(messages.PDI, "")
check(
    "pair market read has price, 4h/1h/15m trends, EMA200, S/R and scenario",
    all(t in pair_read for t in ("<b>السعر</b>", "<b>الاتجاه</b>", "EMA200", "<b>الدعم والمقاومة</b>", "<b>ميزان السيناريو</b>"))
    and "4س" in pair_plain and "1س" in pair_plain and "15د" in pair_plain
    and "%" in pair_plain,
    pair_read,
)
check(
    "pair market read carries the disclaimer and source",
    "توافق الشموع؛ ليس احتمال ربح" in pair_read
    and "ورقي فقط؛ النتائج غير مضمونة" in pair_read
    and "oanda" in pair_read,
    pair_read,
)
check(
    "pair market read passes the message rules",
    not audit(pair_read),
    str(audit(pair_read)[:4]),
)
pair_blocks = pair_read.split("\n\n")
check(
    "pair market read is separate blocks with a blank line between each",
    len(pair_blocks) == 10 and all(block.strip() for block in pair_blocks)
    and "قراءة السوق" in pair_blocks[0] and "<b>السعر</b>" in pair_blocks[1]
    and pair_blocks[-1].startswith("<i>"),
    f"{len(pair_blocks)} blocks",
)
check(
    "every section has its icon heading and the value(s) below it",
    all(
        block.split("\n")[0].startswith(tuple("💹🧭📈🎯⚖️📝⏳📡"))
        and len(block.split("\n")) >= 2
        for block in pair_blocks[1:-1]
    ),
    str([block.split("\n")[0] for block in pair_blocks[1:-1]]),
)
check(
    "market status and plan each have their own heading and one short paragraph",
    "<b>وضع السوق</b>" in pair_read and "<b>الخطة</b>" in pair_read
    and len([b for b in pair_blocks if "<b>وضع السوق</b>" in b][0].split("\n")) == 2
    and len([b for b in pair_blocks if "<b>الخطة</b>" in b][0].split("\n")) == 2,
    pair_read,
)
check(
    "scenario balance draws both bars with up and down fractions",
    pair_plain.count("▰") + pair_plain.count("▱") >= 20
    and "صعود" in pair_plain and "هبوط" in pair_plain,
    str(pair_plain.count("▰")),
)
check(
    "scenario balance is computed and sums to 100",
    read_data["pairs"]["XAUUSD"]["bullish_pct"] + read_data["pairs"]["XAUUSD"]["bearish_pct"] == 100
    and 5 <= read_data["pairs"]["XAUUSD"]["bullish_pct"] <= 95,
    str(read_data["pairs"]["XAUUSD"]["bullish_pct"]),
)
check(
    "support and resistance come from the candles",
    read_data["pairs"]["XAUUSD"]["support"] < read_data["pairs"]["XAUUSD"]["price"]
    and read_data["pairs"]["XAUUSD"]["resistance"] > read_data["pairs"]["XAUUSD"]["price"],
)
pair_prices = {
    "XAUUSD": 3657.89,
    "BTCUSD": 87250.4,
    "USDJPY": 157.234,
    "GBPUSD": 1.26543,
    "US100": 24123.5,
}
full_pairs = {
    sym: dict(read_data["pairs"]["XAUUSD"], symbol=sym, price=pair_prices[sym])
    for sym in ("US100", "GBPUSD", "USDJPY", "BTCUSD", "XAUUSD")
}
all_read = messages.market_read_message(
    {"at": "2026-12-19T08:00:00+00:00", "provider": "oanda", "pairs": full_pairs},
    None,
)
all_lines = all_read.split("\n")
digest_blocks = all_read.split("\n\n")
check(
    "all-pairs read lists every pair and passes the rules",
    all(sym in all_read for sym in ("XAU/USD", "BTC/USD", "USD/JPY", "GBP/USD", "US100"))
    and not audit(all_read),
    str(audit(all_read)[:4]),
)
check(
    "all-pairs message is the H1 digest: title, one block per pair, summary, stamp",
    digest_blocks[0].startswith("📊 <b>وضع السوق الآن — ")
    and len(digest_blocks) == 8
    and all(
        len(block.split("\n")) == 5
        and block.split("\n")[1].startswith("الاتجاه: ")
        and block.split("\n")[2].startswith("السعر: ")
        and block.split("\n")[3].startswith("الدعم: ")
        and block.split("\n")[4].startswith("المقاومة: ")
        for block in digest_blocks[1:6]
    ),
    all_read,
)
check(
    "digest summary counts the H1 trends and the footer carries the Berlin stamp",
    digest_blocks[6].startswith("الخلاصة: ") and "5" in digest_blocks[6] and "صاعد" in digest_blocks[6]
    and digest_blocks[7].startswith("<i>") and "برلين · تحديث كل ساعتين</i>" in digest_blocks[7],
    digest_blocks[6] + " | " + digest_blocks[7],
)
check(
    "digest takes its numbers from the read_pair data",
    messages.price_text(3657.89, "XAUUSD") in all_read
    and messages.price_text(24123.5, "US100") in all_read
    and messages.code(messages.price_text(read_data["pairs"]["XAUUSD"]["support"], "XAUUSD")) in all_read
    and messages.code(messages.price_text(read_data["pairs"]["XAUUSD"]["resistance"], "XAUUSD")) in all_read,
    all_read,
)
order_pos = [all_read.index(sym) for sym in ("XAU/USD", "BTC/USD", "USD/JPY", "GBP/USD", "US100")]
check(
    "all-pairs read keeps the fixed pair order",
    order_pos == sorted(order_pos),
    str(order_pos),
)
mk = messages.market_keyboard()
mk_buttons = [b for row in mk for b in row]
check(
    "market keyboard has every pair and all-pairs button",
    {b["callback_data"] for b in mk_buttons}
    == {"mkt:XAUUSD", "mkt:BTCUSD", "mkt:USDJPY", "mkt:GBPUSD", "mkt:US100", "mkt:ALL"}
    and all(len(b["text"]) <= 18 for b in mk_buttons),
    str(mk_buttons),
)
check(
    "market keyboard keeps the fixed pair order with all-pairs last",
    [b["callback_data"] for b in mk_buttons]
    == ["mkt:XAUUSD", "mkt:BTCUSD", "mkt:USDJPY", "mkt:GBPUSD", "mkt:US100", "mkt:ALL"]
    and mk_buttons[-1]["text"].startswith("🌐"),
    str([b["text"] for b in mk_buttons]),
)
check(
    "market keyboard rows hold three pairs at most",
    all(len(row) <= 3 for row in mk),
    str([len(row) for row in mk]),
)
mk_plain = messages.market_keyboard(include_all=False)
mk_plain_buttons = [b for row in mk_plain for b in row]
check(
    "the H1 digest keyboard carries the five pairs and no all-pairs button",
    [b["callback_data"] for b in mk_plain_buttons]
    == ["mkt:XAUUSD", "mkt:BTCUSD", "mkt:USDJPY", "mkt:GBPUSD", "mkt:US100"]
    and all(len(row) <= 3 for row in mk_plain),
    str(mk_plain_buttons),
)

# --------------------------------------------------------------------------- multi-user + admin

import users  # noqa: E402

users.replace_all({})
os.environ["TELEGRAM_CHAT_ID"] = "123456"
sent.clear()
edits.clear()

check(
    "stranger /start registers as pending",
    bot.handle_update(
        {
            "message": {
                "chat": {"id": 555001, "type": "private", "username": "newbie", "first_name": "New"},
                "text": "/start",
            }
        }
    )
    == "pending_request",
)
rec = users.get("555001")
check(
    "pending user saved with id, username, name and first_seen",
    rec is not None
    and rec["status"] == "pending"
    and rec.get("username") == "newbie"
    and rec.get("name") == "New"
    and bool(rec.get("first_seen")),
    str(rec),
)
check(
    "pending gets the welcome with the waiting note and the 1,000 balance",
    sent[-1]["text"] == bot.pending_message("555001")
    and "بانتظار" in sent[-1]["text"]
    and "1,000.00" in sent[-1]["text"],
)
check("the auto reply goes to the pending chat", sent[-1]["chat_id"] == "555001")
_admin_notes = [m for m in sent if m["chat_id"] == "123456"]
check(
    "the admin is told the moment a new chat sends /start: name, username, id and buttons",
    len(_admin_notes) == 1
    and "طلب اشتراك جديد" in _admin_notes[0]["text"]
    and "New" in _admin_notes[0]["text"]
    and "@newbie" in _admin_notes[0]["text"]
    and "555001" in _admin_notes[0]["text"]
    and [
        b["callback_data"] for row in (_admin_notes[0]["keyboard"] or []) for b in row
    ]
    == ["adm:approve:555001", "adm:block:555001", "adm:name:555001"]
    and not audit(_admin_notes[0]["text"]),
    str(_admin_notes[0] if _admin_notes else None),
)
sent.clear()
_repeat = bot.handle_update(
    {"message": {"chat": {"id": 555001, "type": "private"}, "text": "/start"}}
)
check(
    "a repeat /start from the same pending chat does not notify the admin again",
    _repeat == "pending_request"
    and all(m["chat_id"] != "123456" for m in sent)
    and sent[-1]["chat_id"] == "555001",
    str([m["chat_id"] for m in sent]),
)
_users_path = store.data_dir() / "users.json"
_users_bak = _users_path.read_bytes() if _users_path.exists() else None
sent.clear()
try:
    _res_nu = bot.handle_update(
        {
            "message": {
                "chat": {"id": "556777", "type": "private", "first_name": "NoUser"},
                "text": "/start",
            }
        }
    )
    _note_nu = [m for m in sent if m["chat_id"] == "123456"]
    check(
        "a new chat with no username still notifies the admin (username line is —)",
        _res_nu == "pending_request"
        and len(_note_nu) == 1
        and "NoUser" in _note_nu[0]["text"]
        and "اليوزر: —" in _note_nu[0]["text"]
        and "556777" in _note_nu[0]["text"]
        and not audit(_note_nu[0]["text"]),
        str(_note_nu[0] if _note_nu else None),
    )
finally:
    if _users_bak is not None:
        _users_path.write_bytes(_users_bak)
    elif _users_path.exists():
        _users_path.unlink()
sent.clear()
check("pending is not among alert recipients", "555001" not in users.approved_ids())
check(
    "pending command gets the same short reply",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/balance"}})
    == "pending_request",
)
check(
    "unregistered /balance is still ignored",
    bot.handle_update({"message": {"chat": {"id": 555099, "type": "private"}, "text": "/balance"}})
    == "ignored_foreign_chat",
)

check(
    "admin /users lists the pending user",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/users"}}) == "admin_users",
)
check(
    "the list shows the pending section and the id",
    "المنتظرون" in sent[-1]["text"] and "555001" in sent[-1]["text"],
    sent[-1]["text"],
)
problems = audit(sent[-1]["text"])
check("admin users template follows the message rules", not problems, str(problems[:4]))

check(
    "admin approves a user",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/approve 555001"}}) == "admin_approved",
)
check("the user is approved", users.status("555001") == "approved")
check("approved user is an alert recipient", "555001" in users.approved_ids())

sent.clear()
check(
    "approved user opens the menu",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/start"}})
    == "menu",
)
check("the menu answers the approved user in their chat", sent[-1]["chat_id"] == "555001")
_st_result = bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/status"}})
check("approved user status command opens the member menu", _st_result == "menu", str(_st_result))
check("the status answer goes to the approved user", sent[-1]["chat_id"] == "555001")

# a second pending user and a blocked one for the broadcast filter
users.register("555002", "waiter", "Wait", None)
users.set_status("555002", "pending")
users.register("555003", "blockedguy", "Blocked", None)
users.set_status("555003", "blocked")
sent.clear()
ok, detail = telegram.send_all("تنبيه")
check("broadcast reports sent", ok is True and detail == "sent")
targets = [m["chat_id"] for m in sent]
check(
    "broadcast reaches the admin and approved users only",
    set(targets) == {"123456", "555001"},
    str(targets),
)

check(
    "admin blocks a user",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/block 555001"}}) == "admin_blocked",
)
check("the user is blocked", users.status("555001") == "blocked")
sent.clear()
check(
    "blocked user gets no reply",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/start"}})
    == "blocked_user",
)
check("blocked user gets no message", len(sent) == 0)
check("blocked user is not an alert recipient", "555001" not in users.approved_ids())
check(
    "admin cannot be blocked",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/block 123456"}}) == "admin_protected",
)
check("the admin is still admin", users.status("123456") == "admin")
check(
    "admin unblocks a user",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/unblock 555001"}}) == "admin_unblocked",
)
check("unblock returns an approved user to approved", users.status("555001") == "approved")
users.set_status("555002", "blocked")
users.unblock("555002")
check("unblock returns a pending user to pending", users.status("555002") == "pending")
check(
    "approving an unknown id says so",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/approve 999999"}}) == "admin_not_found",
)
check(
    "approve without an id asks for one",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/approve"}}) == "admin_usage",
)
check(
    "an approved user cannot run admin commands",
    bot.handle_update({"message": {"chat": {"id": 555001}, "text": "/approve 555002"}}) == "menu",
)
check("the failed admin command changed nothing", users.status("555002") == "pending")

# --- admin broadcast (plain message and /say) + count

sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "تنبيه مهم"}})
check(
    "a plain admin message broadcasts to approved users",
    res == "broadcast"
    and any(m["chat_id"] == "555001" and m["text"] == "تنبيه مهم" for m in sent)
    and all(m["chat_id"] not in ("555002", "555003") for m in sent),
    str([(m["chat_id"], m["text"]) for m in sent]),
)
check(
    "broadcast confirms the recipient count to the admin",
    sent[-1]["chat_id"] == "123456" and messages.code(1) in sent[-1]["text"],
    sent[-1]["text"],
)
check(
    "the broadcast confirmation follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/say اختبار البث"}})
check(
    "/say broadcasts the given text to approved users",
    res == "broadcast"
    and any(m["chat_id"] == "555001" and m["text"] == "اختبار البث" for m in sent)
    and sent[-1]["chat_id"] == "123456",
    str([(m["chat_id"], m["text"]) for m in sent]),
)
check(
    "/say without text asks for it",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/say"}}) == "broadcast_usage",
)
check(
    "broadcast escapes HTML from the admin text",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "a < b"}}) == "broadcast"
    and any(m["chat_id"] == "555001" and m["text"] == "a &lt; b" for m in sent),
)

# --- maintenance mode

check("maintenance starts off", bot.maintenance_on() is False)
check(
    "/maintenance on switches maintenance on",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/maintenance on"}})
    == "maintenance_on"
    and bot.maintenance_on() is True,
)
sent.clear()
check(
    "an approved user messaging during maintenance gets the notice",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/balance"}})
    == "maintenance",
)
check(
    "maintenance notice text is the owner's wording",
    sent and sent[-1]["text"] == bot.MAINTENANCE_TEXT and "الصيانة" in sent[-1]["text"],
    str(sent[-1] if sent else None),
)
sent.clear()
ok_m, detail_m = telegram.send_all("إشارة")
check(
    "alerts are blocked during maintenance",
    ok_m is False and detail_m == "maintenance" and not sent,
    f"{ok_m} {detail_m} {len(sent)}",
)
maint_scan = runner.scan_once(send=True)
check(
    "scan is skipped during maintenance",
    maint_scan.get("skipped") == "maintenance"
    and maint_scan["new_signals"] == 0
    and maint_scan["signals"] == [],
    str(maint_scan.get("skipped")),
)
maint_strat = strategy_runner.run_once(send=True)
check(
    "strategy scan is skipped during maintenance",
    maint_strat.get("skipped") == "maintenance" and maint_strat["books"] == {},
    str(maint_strat.get("skipped")),
)
sent.clear()
check(
    "new /start during maintenance gets the notice",
    bot.handle_update({"message": {"chat": {"id": 555002, "type": "private"}, "text": "/start"}})
    == "maintenance"
    and sent[-1]["text"] == bot.MAINTENANCE_TEXT,
)
answers.clear()
check(
    "a button press during maintenance is answered with the notice",
    bot.handle_update(
        {
            "callback_query": {
                "id": "cbm",
                "data": "menu:balance",
                "message": {"message_id": 21, "chat": {"id": 555001}},
            }
        }
    )
    == "maintenance",
)
check("the maintenance notice reached the callback answer", "الصيانة" in (answers[-1] if answers else ""))
health_m = json.loads(service.health().body)
check("health reports maintenance on", health_m.get("maintenance") is True)
check(
    "/maint off switches maintenance off",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/maint off"}})
    == "maintenance_off"
    and bot.maintenance_on() is False,
)
check(
    "unknown maintenance argument shows usage",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/maintenance maybe"}})
    == "maintenance_usage",
)

# --- required channel (subscription gate), off by default

check("required channel starts off", bot.required_channel() is None)
check(
    "/require_channel sets the channel",
    bot.handle_update(
        {"message": {"chat": {"id": 123456}, "text": "/require_channel @my_channel"}}
    )
    == "channel_on"
    and bot.required_channel() == "@my_channel",
)
sent.clear()
member_status["555001"] = False
res = bot.handle_update(
    {"message": {"chat": {"id": 555001, "type": "private"}, "text": "/start"}}
)
check(
    "an unsubscribed approved user is asked to join the channel",
    res == "subscribe_required"
    and "@my_channel" in sent[-1]["text"]
    and "الاشتراك" in sent[-1]["text"],
    sent[-1]["text"],
)
check(
    "the subscription message follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
sent.clear()
ok_c, detail_c = telegram.send_all("إشارة")
targets_c = [m["chat_id"] for m in sent]
check(
    "alerts skip users who did not join the channel",
    targets_c == ["123456"],
    str(targets_c),
)
check(
    "an unsubscribed user's command is answered with the subscribe prompt",
    bot.handle_update(
        {"message": {"chat": {"id": 555001, "type": "private"}, "text": "/balance"}}
    )
    == "subscribe_required",
)
check("the user record notes the failed subscription check", (users.get("555001") or {}).get("subscribed") is False)
member_status["555001"] = True
sent.clear()
check(
    "a subscribed approved user gets the menu",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/start"}})
    == "menu",
)
check("the user record notes the subscription", (users.get("555001") or {}).get("subscribed") is True)
sent.clear()
ok_c2, detail_c2 = telegram.send_all("إشارة")
check(
    "alerts reach the subscribed user again",
    "555001" in [m["chat_id"] for m in sent] and "123456" in [m["chat_id"] for m in sent],
    str([m["chat_id"] for m in sent]),
)
check(
    "/require_channel off disables the gate",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/require_channel off"}})
    == "channel_off"
    and bot.required_channel() is None,
)
kv_now = store.kv()
kv_now.pop("required_channel", None)
store._write_json(store._kv_file(), kv_now)
os.environ["CHANNEL_ID"] = "@env_channel"
check(
    "CHANNEL_ID from the environment is used when the state has no setting",
    bot.required_channel() == "@env_channel",
)
os.environ.pop("CHANNEL_ID", None)
check("channel gate is off again after cleanup", bot.required_channel() is None)
check(
    "health reports the channel state",
    "required_channel" in json.loads(service.health().body),
)

# --- admin-only inline keyboards and simulated accounts

sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/users"}})
check(
    "/users carries admin-only approve/block buttons",
    res == "admin_users"
    and sent[-1]["keyboard"] is not None
    and any(
        str(button.get("callback_data", "")).startswith("adm:approve:")
        for row in sent[-1]["keyboard"] for button in row
    ),
    str(sent[-1].get("keyboard")),
)
sent.clear()
check(
    "a non-admin cannot run /users or see its keyboard",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/users"}})
    == "menu"
    and not any(
        str(b.get("callback_data", "")).startswith("adm:")
        for m in sent for row in (m.get("keyboard") or []) for b in row
    ),
    str(sent),
)
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "adm1",
            "data": "adm:block:555002",
            "message": {"message_id": 31, "chat": {"id": 555001}},
        }
    }
)
check(
    "a non-admin pressing an admin callback is refused",
    res == "admin_only" and users.status("555002") == "pending",
    f"{res} {users.status('555002')}",
)
answers.clear()
check(
    "an admin callback approves a user",
    bot.handle_update(
        {
            "callback_query": {
                "id": "adm2",
                "data": "adm:approve:555002",
                "message": {"message_id": 32, "chat": {"id": 123456}},
            }
        }
    )
    == "admin_approved"
    and users.status("555002") == "approved",
)
check("the admin callback is acknowledged", answers[-1] == "تم")
users.set_status("555002", "pending")
sent.clear()
_tr_res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/trades"}})
check(
    "/trades adds admin-only close buttons only for the admin",
    _tr_res == "trades"
    and sent[-1]["keyboard"] is not None
    and any(row for row in sent[-1]["keyboard"]),
)
sent.clear()
bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/trades"}})
check(
    "a non-admin /trades carries no admin keyboard",
    sent
    and not any(
        str(b.get("callback_data", "")).startswith("adm:")
        for row in (sent[-1].get("keyboard") or [])
        for b in row
    ),
    str(sent[-1].get("keyboard") if sent else None),
)
sent.clear()
ok_k, detail_k = telegram.send_all(
    "إشارة", keyboard=messages.signal_keyboard("k1"), admin_keyboard=messages.admin_signal_keyboard("k1")
)
admin_msg = next(m for m in sent if m["chat_id"] == "123456")
user_msg = next(m for m in sent if m["chat_id"] == "555001")
check(
    "the admin-only signal row reaches the admin and not the user",
    any(
        str(b.get("callback_data", "")).startswith("adm:close:")
        for row in admin_msg["keyboard"] for b in row
    )
    and not any(
        str(b.get("callback_data", "")).startswith("adm:")
        for row in (user_msg["keyboard"] or []) for b in row
    ),
    f"{admin_msg['keyboard']} | {user_msg['keyboard']}",
)
sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/sim trader1"}})
check("/sim creates a pending simulated account", res == "sim" and (users.get("sim:trader1") or {}).get("sim") is True)
check(
    "the simulated account stays pending and is not an alert recipient",
    users.status("sim:trader1") == "pending" and "sim:trader1" not in users.approved_ids(),
)
sim_texts = [m["text"] for m in sent if m["chat_id"] == "123456"]
sim_plain = [t.replace(messages.FSI, "").replace(messages.PDI, "") for t in sim_texts]
check(
    "/sim sends the intro then the full scenario to the admin in order",
    len(sim_texts) == 7
    and "محاكاة" in sim_texts[0]
    and sim_texts[1].startswith("✅ Sell |XAUUSD| Now (")
    and "تحقق Tp1 — الباقي: Tp2/Tp3 والوقف" in sim_plain[2]
    and "تحقق Tp2 — الباقي: Tp3 والوقف" in sim_plain[3]
    and sim_texts[4].startswith("✅ WIN |XAUUSD| Tp ")
    and sim_texts[5].startswith("✅ Buy |XAUUSD| Now (")
    and sim_texts[6].startswith("👎 LOSS |XAUUSD| Sl (")
    and "انضرب الوقف — ما تحقق ولا هدف" in sim_plain[6],
    str([t.split("\n")[0] for t in sim_texts]),
)
check(
    "every simulated message follows the message rules",
    all(not audit(t) for t in sim_texts[1:]),
    str([audit(t)[:2] for t in sim_texts[1:] if audit(t)]),
)
check(
    "the simulated user shows in /users as a trial account",
    any(r.get("sim") and r.get("id") == "sim:trader1" for r in users.listing()),
)

snap_now = service.state_snapshot()
check("state snapshot carries the users", "users" in snap_now and "555001" in snap_now["users"])

health_after = json.loads(service.health().body)
check(
    "health reports the user counts",
    health_after["users"]["approved"] >= 2 and health_after["users"]["pending"] >= 1,
    str(health_after.get("users")),
)
check("/admin is not a route", "/admin" not in routes)

# --- no admin web page: Telegram commands only

from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(service.app)
os.environ["ADMIN_TOKEN"] = "admin-test-token-123"
resp = client.get("/admin")
check("GET /admin is gone (404)", resp.status_code == 404, str(resp.status_code))
resp = client.get("/admin", params={"token": "admin-test-token-123"})
check("GET /admin with a token is still 404", resp.status_code == 404, str(resp.status_code))
resp = client.post(
    "/admin", data={"token": "admin-test-token-123", "id": "555002", "action": "approve"}
)
check("POST /admin is gone (404)", resp.status_code == 404, str(resp.status_code))
check("POST /admin changed nothing", users.status("555002") == "pending")
root_payload = json.loads(client.get("/").text)
check("root endpoint list has no /admin", "/admin" not in root_payload["endpoints"])
health_no_admin = json.loads(service.health().body)
check("health exposes no admin web token", "admin_token_present" not in health_no_admin)
check(
    "no admin web routes remain",
    not any("/admin" in path for path in routes),
    str(sorted(routes)),
)
resp = client.post("/scan")
check("/scan still works without a web token", resp.status_code == 200, str(resp.status_code))
os.environ.pop("ADMIN_TOKEN", None)

# --- v2.7: admin buttons in the menu (no typed commands needed)

admin_kb = messages.admin_menu_keyboard()
admin_buttons = [b for row in admin_kb for b in row]
admin_cb = {b["callback_data"] for b in admin_buttons}
check(
    "admin menu carries the five admin buttons",
    {"adm:users", "adm:market", "adm:sim", "adm:maint", "adm:broadcast"} <= admin_cb,
    str(sorted(admin_cb)),
)
check(
    "admin menu keeps the normal buttons too",
    {"menu:scan", "menu:market", "menu:balance", "menu:trades", "menu:status"} <= admin_cb,
)
check(
    "admin menu buttons: 18 characters and 64 bytes at most",
    all(len(b["text"]) <= 18 for b in admin_buttons)
    and all(len(b["callback_data"].encode()) <= 64 for b in admin_buttons),
    str([b["text"] for b in admin_buttons]),
)
check(
    "the plain menu carries no admin buttons",
    not any(b["callback_data"].startswith("adm:") for row in messages.menu_keyboard() for b in row),
)

sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/start"}})
check(
    "the admin's menu shows the admin buttons",
    res == "menu"
    and sent
    and any(b["callback_data"] == "adm:users" for row in (sent[-1]["keyboard"] or []) for b in row),
    str(sent[-1].get("keyboard") if sent else None),
)
sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/start"}})
check(
    "an approved non-admin menu has no admin buttons",
    res == "menu"
    and sent
    and not any(
        b["callback_data"].startswith("adm:")
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    ),
    str(sent[-1].get("keyboard") if sent else None),
)
sent.clear()
res = bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/nope"}})
check(
    "an unknown command answers with the admin menu",
    res == "unknown"
    and sent
    and any(
        b["callback_data"] == "adm:maint"
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    ),
    f"{res} {sent[-1].get('keyboard') if sent else None}",
)

_orig_market_read = runner.market_read
_full_read = {"at": "2026-12-19T08:00:00+00:00", "provider": "oanda", "pairs": full_pairs}
runner.market_read = lambda symbols=None, symbol=None: (
    {"at": _full_read["at"], "provider": "oanda", "pairs": {symbol: full_pairs[symbol]}}
    if symbol and symbol in full_pairs
    else _full_read
)
try:
    answers.clear()
    sent.clear()
    res = bot.handle_update(
        {
            "callback_query": {
                "id": "an1",
                "data": "adm:market",
                "message": {"message_id": 41, "chat": {"id": 123456}},
            }
        }
    )
    check(
        "admin market button opens the H1 digest with the pair buttons",
        res == "market"
        and sent
        and sent[-1]["keyboard"] == messages.market_keyboard(include_all=False)
        and "وضع السوق الآن" in sent[-1]["text"]
        and "الخلاصة:" in sent[-1]["text"],
        f"{res} {sent[-1].get('text', '')[:60] if sent else None}",
    )
    answers.clear()
    sent.clear()
    res = bot.handle_update(
        {
            "callback_query": {
                "id": "an2",
                "data": "mkt:XAUUSD",
                "message": {"message_id": 42, "chat": {"id": 555001}},
            }
        }
    )
    check(
        "a pair button opens that pair's read with the same keyboard",
        res == "market"
        and sent
        and "<b>السعر</b>" in sent[-1]["text"]
        and sent[-1]["keyboard"] == messages.market_keyboard(),
        f"{res} {sent[-1].get('text', '')[:40] if sent else None}",
    )
finally:
    runner.market_read = _orig_market_read

answers.clear()
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "an3",
            "data": "adm:users",
            "message": {"message_id": 43, "chat": {"id": 123456}},
        }
    }
)
check(
    "admin users button opens the users screen with its buttons",
    res == "admin_users"
    and sent
    and any(
        str(b.get("callback_data", "")).startswith("adm:approve:")
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    ),
    str(sent[-1].get("keyboard") if sent else None),
)

answers.clear()
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "an4",
            "data": "adm:sim",
            "message": {"message_id": 44, "chat": {"id": 123456}},
        }
    }
)
check(
    "admin sim button runs /sim and sends the full scenario in order",
    res == "sim"
    and len(sent) == 7
    and "محاكاة" in sent[0]["text"]
    and sent[1]["text"].startswith("✅ Sell |XAUUSD| Now ("),
    f"{res} {len(sent)}",
)

answers.clear()
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "an5",
            "data": "adm:maint",
            "message": {"message_id": 45, "chat": {"id": 123456}},
        }
    }
)
check(
    "admin maintenance button turns maintenance on",
    res == "maintenance_on" and bot.maintenance_on() is True,
    f"{res} {bot.maintenance_on()}",
)
answers.clear()
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "an6",
            "data": "adm:maint",
            "message": {"message_id": 46, "chat": {"id": 123456}},
        }
    }
)
check(
    "admin maintenance button pressed again turns it off",
    res == "maintenance_off" and bot.maintenance_on() is False,
    f"{res} {bot.maintenance_on()}",
)

answers.clear()
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "an7",
            "data": "adm:broadcast",
            "message": {"message_id": 47, "chat": {"id": 123456}},
        }
    }
)
check(
    "admin broadcast button explains how to send the message",
    res == "broadcast_help"
    and sent
    and "أرسل الرسالة" in sent[-1]["text"]
    and not audit(sent[-1]["text"]),
    str(sent[-1]["text"] if sent else None),
)

answers.clear()
sent.clear()
res = bot.handle_update(
    {
        "callback_query": {
            "id": "an8",
            "data": "adm:market",
            "message": {"message_id": 48, "chat": {"id": 555001}},
        }
    }
)
check(
    "a non-admin pressing the admin market button is refused",
    res == "admin_only" and not sent,
    f"{res} {len(sent)}",
)

# --------------------------------------------------------------------------- v2.8: subscriptions, performance, monitoring

import monitor  # noqa: E402

# --- subscription by duration
sent.clear()
users.register("777001", "sub_user", "Sub", "One")
check("fresh user is pending", users.status("777001") == "pending")
check(
    "admin /approve starts a 30-day subscription",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/approve 777001"}})
    == "admin_approved"
    and users.status("777001") == "approved",
)
_rec = users.get("777001")
_until = users.until_of(_rec) or 0
check(
    "/approve sets until about 30 days ahead",
    abs(_until - (time.time() + 30 * 86400)) < 120,
    str(_until - int(time.time())),
)
check("subscription status is approved and active", "777001" in users.approved_ids())
_approved_text = sent[-1]["text"]
check(
    "approval reply shows the expiry date",
    "ينتهي:" in _approved_text and "برلين" in _approved_text,
    _approved_text,
)
check(
    "approval reply follows the message rules",
    not audit(_approved_text),
    str(audit(_approved_text)[:3]),
)

_until_before = users.until_of(users.get("777001"))
sent.clear()
check(
    "/grant ID days extends the subscription",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/grant 777001 5"}})
    == "granted"
    and abs((users.until_of(users.get("777001")) - _until_before) - 5 * 86400) <= 2,
    str((users.until_of(users.get("777001")) or 0) - (_until_before or 0)),
)
check(
    "/grant reply shows the expiry and follows the message rules",
    "ينتهي:" in sent[-1]["text"] and not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
check(
    "/grant with zero days is refused",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/grant 777001 0"}})
    == "invalid_grant",
)
check(
    "/grant without args shows usage and is refused",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/grant"}})
    == "invalid_grant",
)
check(
    "/grant on an unknown user is refused",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/grant 888888 30"}})
    == "invalid_grant",
)
check(
    "/grant failure reply follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)

# expired subscription: still registered, no deliveries, told on touch
_records = users.all()
_records["777001"]["until"] = int(time.time()) - 60
users.replace_all(_records)
check("past until shows the user as expired", users.status("777001") == "expired")
check("expired user is still registered", users.get("777001") is not None)
check("expired user is not an alert recipient", "777001" not in users.approved_ids())
sent.clear()
ok_e, _detail_e = telegram.send_all("إشارة")
check(
    "alerts stop for an expired user",
    ok_e
    and "777001" not in [m["chat_id"] for m in sent]
    and "123456" in [m["chat_id"] for m in sent],
    str([m["chat_id"] for m in sent]),
)
sent.clear()
check(
    "expired user messaging /start gets the expiry notice",
    bot.handle_update({"message": {"chat": {"id": 777001, "type": "private"}, "text": "/start"}})
    == "expired",
)
_exp_text = sent[-1]["text"] if sent else ""
check(
    "the expiry notice reaches the user and says the subscription ended",
    bool(sent) and sent[-1]["chat_id"] == "777001" and "انتهى الاشتراك" in _exp_text,
    _exp_text,
)
check(
    "the expiry notice follows the message rules",
    not audit(_exp_text),
    str(audit(_exp_text)[:3]),
)
sent.clear()
check(
    "expired user command gets the expiry notice",
    bot.handle_update({"message": {"chat": {"id": 777001, "type": "private"}, "text": "/balance"}})
    == "expired",
)
sent.clear()
answers.clear()
check(
    "expired user button press is answered with expiry",
    bot.handle_update(
        {
            "callback_query": {
                "id": "exp1",
                "data": "menu:balance",
                "message": {"message_id": 51, "chat": {"id": 777001}},
            }
        }
    )
    == "expired",
)
check(
    "expired callback answer mentions the subscription",
    bool(answers) and "انتهى الاشتراك" in answers[-1],
    str(answers[-1] if answers else None),
)

sent.clear()
check(
    "admin /users shows the expired section and status",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/users"}}) == "admin_users"
    and "المنتهون" in sent[-1]["text"]
    and "منتهي" in sent[-1]["text"],
    sent[-1]["text"][:200],
)
check(
    "the users screen follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
_users_kb = sent[-1]["keyboard"] or []
check(
    "/users offers a renew button for the expired user",
    any(b.get("callback_data") == "adm:renew:777001" for row in _users_kb for b in row),
    str(_users_kb),
)
check(
    "/users buttons: 18 characters and 64 bytes at most",
    all(len(b["text"]) <= 18 for row in _users_kb for b in row)
    and all(len(b["callback_data"].encode()) <= 64 for row in _users_kb for b in row),
    str([b["text"] for row in _users_kb for b in row]),
)
answers.clear()
sent.clear()
check(
    "the renew button reactivates the expired user for 30 days",
    bot.handle_update(
        {
            "callback_query": {
                "id": "ren1",
                "data": "adm:renew:777001",
                "message": {"message_id": 52, "chat": {"id": 123456}},
            }
        }
    )
    == "admin_renewed"
    and users.status("777001") == "approved"
    and (users.until_of(users.get("777001")) or 0) > time.time() + 29 * 86400,
    str(users.status("777001")),
)
check("the renew callback is acknowledged", answers[-1] == "تم")

# the activation button gives 30 days to a pending user
users.register("777002", "new_sub", "New", "Two")
sent.clear()
answers.clear()
check(
    "the activation button grants a pending user 30 days",
    bot.handle_update(
        {
            "callback_query": {
                "id": "act1",
                "data": "adm:approve:777002",
                "message": {"message_id": 53, "chat": {"id": 123456}},
            }
        }
    )
    == "admin_approved"
    and users.status("777002") == "approved"
    and abs(users.until_of(users.get("777002")) - (time.time() + 30 * 86400)) < 120,
)
check(
    "the users screen after activation offers renew, not approve",
    bool(sent)
    and any(
        b.get("callback_data") == "adm:renew:777002"
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    )
    and not any(
        b.get("callback_data") == "adm:approve:777002"
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    ),
)

# blocking and unblocking never changes the subscription end
_until_keep = users.until_of(users.get("777002"))
users.set_status("777002", "blocked")
check("blocked user is not an alert recipient", "777002" not in users.approved_ids())
check(
    "/grant refuses a blocked user",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/grant 777002 30"}})
    == "invalid_grant",
)
users.unblock("777002")
check(
    "unblock restores the same subscription end",
    users.status("777002") == "approved"
    and users.until_of(users.get("777002")) == _until_keep,
)

# legacy approved record without until stays active (migration)
users.register("777003", "legacy", "Old", "User")
_records = users.all()
_records["777003"]["status"] = "approved"
_records["777003"].pop("until", None)
users.replace_all(_records)
check(
    "a pre-subscription approved record stays active",
    users.status("777003") == "approved" and "777003" in users.approved_ids(),
)

# --- /performance (admin only)
sent.clear()
check(
    "admin /performance renders the books",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/performance"}})
    == "performance"
    and sent[-1]["chat_id"] == "123456"
    and any("أداء المحافظ" in m["text"] for m in sent),
)
_perf = next(m["text"] for m in sent if "أداء المحافظ" in m["text"])
check(
    "performance shows balance, trades, win rate, total R and curve",
    all(
        token in _perf
        for token in ("أداء المحافظ", "الرصيد:", "الصفقات:", "نسبة الربح:", "مجموع", "المنحنى:")
    ),
    _perf[:300],
)
check(
    "performance covers the H1 book and all five strategies",
    all(bid in _perf for bid in ("H1", "SAC", "FVG4", "SMC", "CRT_CLOSE", "ALAA_ADV")),
    _perf[:300],
)
check(
    "performance message follows the message rules",
    not audit(_perf),
    str(audit(_perf)[:3]),
)
sent.clear()
check(
    "/perf is the same screen",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/perf"}})
    == "performance"
    and any("أداء المحافظ" in m["text"] for m in sent),
)
sent.clear()
check(
    "a non-admin /performance is refused with no data",
    bot.handle_update({"message": {"chat": {"id": 555001, "type": "private"}, "text": "/performance"}})
    == "menu"
    and sent[-1]["chat_id"] == "555001"
    and "الرصيد:" not in sent[-1]["text"],
    sent[-1]["text"],
)
check(
    "the admin-only refusal follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
_admin_kb2 = messages.admin_menu_keyboard()
_kb2_cb = {b["callback_data"] for row in _admin_kb2 for b in row}
check(
    "admin menu carries the performance and health buttons",
    {"adm:perf", "adm:health"} <= _kb2_cb,
)
check(
    "the new admin buttons fit the limits",
    all(len(b["text"]) <= 18 for row in _admin_kb2 for b in row)
    and all(len(b["callback_data"].encode()) <= 64 for row in _admin_kb2 for b in row),
)
sent.clear()
answers.clear()
check(
    "the performance button opens the performance screen",
    bot.handle_update(
        {
            "callback_query": {
                "id": "pf1",
                "data": "adm:perf",
                "message": {"message_id": 54, "chat": {"id": 123456}},
            }
        }
    )
    == "performance"
    and any("أداء المحافظ" in m["text"] for m in sent),
)
answers.clear()
sent.clear()
check(
    "a non-admin pressing the performance button is refused",
    bot.handle_update(
        {
            "callback_query": {
                "id": "pf2",
                "data": "adm:perf",
                "message": {"message_id": 55, "chat": {"id": 555001}},
            }
        }
    )
    == "admin_only"
    and all("أداء المحافظ" not in m["text"] for m in sent),
)

# --- monitoring: check states, one alert down, one alert back, /ready
_kv_clean = store.kv()
_kv_clean.pop("maintenance_off_at", None)
store._write_json(store._kv_file(), _kv_clean)
_now = time.time()
_good_state = {
    "last_run": datetime.fromtimestamp(_now - 60, timezone.utc).isoformat(),
    "last_strategy": datetime.fromtimestamp(_now - 60, timezone.utc).isoformat(),
    "last_poll": datetime.fromtimestamp(_now - 30, timezone.utc).isoformat(),
    "last_error": None,
    "last_strategy_error": None,
    "poll_error": None,
}
check(
    "monitor: healthy loops read ok",
    monitor.check(_good_state, now=_now, started=_now - 600, delay=20, maintenance=False)["status"]
    == "ok",
)
_stale_state = dict(_good_state)
_stale_state["last_run"] = datetime.fromtimestamp(_now - 7200, timezone.utc).isoformat()
_r_stale = monitor.check(_stale_state, now=_now, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: an old scan timestamp reads stale with the field named",
    _r_stale["status"] == "stale" and "last_run" in _r_stale["missing"],
    str(_r_stale),
)
_deg_state = dict(_good_state)
_deg_state["last_strategy_error"] = "XAUUSD 1m: provider timeout"
_r_deg = monitor.check(_deg_state, now=_now, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: a recorded error reads degraded",
    _r_deg["status"] == "degraded" and "last_strategy_error" in _r_deg["errors"],
    str(_r_deg),
)
check(
    "monitor: a fresh boot is still starting",
    monitor.check({}, now=_now, started=_now, delay=20, maintenance=False)["status"] == "starting",
)
check(
    "monitor: maintenance reads maintenance not stale",
    monitor.check(_stale_state, now=_now, started=_now - 600, delay=20, maintenance=True)["status"]
    == "maintenance",
)
_old_poll = dict(_good_state)
_old_poll["last_poll"] = datetime.fromtimestamp(_now - 600, timezone.utc).isoformat()
_r_poll = monitor.check(_old_poll, now=_now, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: a silent telegram poller reads stale",
    _r_poll["status"] == "stale" and "last_poll" in _r_poll["missing"],
    str(_r_poll),
)

store.kv_set("monitor_status", "ok")
store.kv_set("monitor_signature", "")
sent.clear()
_tick1 = monitor.tick(_stale_state, now=_now, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: first stale check alerts the owner once",
    _tick1["alert"] == "down"
    and bool(sent)
    and sent[-1]["chat_id"] == "123456"
    and "تعطل" in sent[-1]["text"],
    str(_tick1),
)
check(
    "the monitor down alert follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
def _shifted(base: dict, moment: float, **overrides) -> dict:
    shifted = dict(base)
    for key in ("last_run", "last_strategy"):
        if key in shifted and shifted[key]:
            shifted[key] = datetime.fromtimestamp(moment - 60, timezone.utc).isoformat()
    shifted["last_poll"] = datetime.fromtimestamp(moment - 30, timezone.utc).isoformat()
    shifted.update(overrides)
    return shifted


sent.clear()
_tick2 = monitor.tick(_stale_state, now=_now + 60, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: the same problem is not re-sent",
    _tick2["alert"] is None and not sent,
    str(_tick2),
)
sent.clear()
_good2 = _shifted(_good_state, _now + 120)
_tick3 = monitor.tick(_good2, now=_now + 120, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: recovery alerts the owner",
    _tick3["alert"] == "back" and bool(sent) and "رجع" in sent[-1]["text"],
    str(_tick3),
)
check(
    "the monitor recovery alert follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
sent.clear()
_good3 = _shifted(_good_state, _now + 180)
_tick4 = monitor.tick(_good3, now=_now + 180, started=_now - 600, delay=20, maintenance=False)
check("monitor: steady ok sends nothing", _tick4["alert"] is None and not sent)
sent.clear()
_deg2 = _shifted(_deg_state, _now + 240, last_strategy_error="XAUUSD 1m: provider timeout")
_tick5 = monitor.tick(_deg2, now=_now + 240, started=_now - 600, delay=20, maintenance=False)
check(
    "monitor: a new failing set alerts again",
    _tick5["alert"] == "down" and bool(sent) and "خطأ الاستراتيجيات" in sent[-1]["text"],
    str(_tick5),
)

# the admin health screen reflects the same check
sent.clear()
answers.clear()
_loop_backup = dict(service._loop_state)
try:
    service._loop_state.update(_good_state)
    monitor.bind(service._loop_state, 0.0)
    check(
        "the admin health screen opens from the button",
        bot.handle_update(
            {
                "callback_query": {
                    "id": "hl1",
                    "data": "adm:health",
                    "message": {"message_id": 56, "chat": {"id": 123456}},
                }
            }
        )
        == "health"
        and "صحة البوت" in sent[-1]["text"]
        and "طبيعي" in sent[-1]["text"],
        sent[-1]["text"],
    )
    check(
        "the health screen follows the message rules",
        not audit(sent[-1]["text"]),
        str(audit(sent[-1]["text"])[:3]),
    )
    sent.clear()
    check(
        "admin /health command returns the health screen",
        bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/health"}}) == "health"
        and "صحة البوت" in sent[-1]["text"],
    )
finally:
    monitor.bind({}, 0.0)
    service._loop_state.clear()
    service._loop_state.update(_loop_backup)

# /ready: light public word, no numbers, 503 only when stale
client2 = TestClient(service.app)
_loop_backup = dict(service._loop_state)
try:
    service._loop_state.update(
        {
            "last_run": datetime.fromtimestamp(time.time() - 60, timezone.utc).isoformat(),
            "last_strategy": datetime.fromtimestamp(time.time() - 60, timezone.utc).isoformat(),
            "last_poll": datetime.fromtimestamp(time.time() - 10, timezone.utc).isoformat(),
            "last_error": None,
            "last_strategy_error": None,
            "poll_error": None,
        }
    )
    _ready_ok = client2.get("/ready")
    _ready_body = _ready_ok.json()
    check(
        "/ready answers ok with only a status word and version",
        _ready_ok.status_code == 200
        and set(_ready_body.keys()) == {"status", "version"}
        and _ready_body["status"] == "ok"
        and _ready_body["version"] == "2.11",
        str(_ready_body),
    )
    service._loop_state["last_run"] = datetime.fromtimestamp(
        time.time() - 7200, timezone.utc
    ).isoformat()
    _ready_stale = client2.get("/ready")
    check(
        "/ready returns 503 when the scan loop is stale",
        _ready_stale.status_code == 503 and _ready_stale.json().get("status") == "stale",
        str(_ready_stale.status_code) + " " + str(_ready_stale.text),
    )
finally:
    service._loop_state.clear()
    service._loop_state.update(_loop_backup)

health_ready = json.loads(service.health().body)
check(
    "health reports the monitor block and version 2.11",
    health_ready.get("version") == "2.11"
    and isinstance(health_ready.get("monitor"), dict)
    and "status" in health_ready["monitor"],
    str(health_ready.get("monitor")),
)
check("/ready is listed in the root endpoints", "/ready" in routes)


# --------------------------------------------------------------------------- v2.10: request notice + admin names

users.replace_all({})
os.environ["TELEGRAM_CHAT_ID"] = "123456"
bot._PENDING_NAMES.clear()
sent.clear()
answers.clear()

# every new chat notifies the admin once, at registration time
_res_new2 = bot.handle_update(
    {
        "message": {
            "chat": {"id": 881001, "type": "private", "username": "second_one", "first_name": "Second"},
            "text": "/start",
        }
    }
)
_notes2 = [m for m in sent if m["chat_id"] == "123456"]
check(
    "a second new chat also notifies the admin at /start",
    _res_new2 == "pending_request"
    and len(_notes2) == 1
    and "881001" in _notes2[0]["text"]
    and "Second" in _notes2[0]["text"]
    and "@second_one" in _notes2[0]["text"]
    and any(
        b.get("callback_data") == "adm:name:881001"
        for row in (_notes2[0]["keyboard"] or [])
        for b in row
    ),
    str(_notes2),
)
check(
    "the admin request notice follows the message rules",
    not audit(_notes2[0]["text"]),
    str(audit(_notes2[0]["text"])[:3]),
)

# a pending record saved before the notice existed (like 6052361312) gets one on its next /start
_rec_legacy = users.all()
_rec_legacy["881002"] = {
    "id": "881002",
    "status": "pending",
    "role": "user",
    "first_seen": "2026-12-19T00:00:00+00:00",
    "name": "Old Pending",
}
users.replace_all(_rec_legacy)
sent.clear()
_res_leg = bot.handle_update(
    {"message": {"chat": {"id": 881002, "type": "private"}, "text": "/start"}}
)
_notes_leg = [m for m in sent if m["chat_id"] == "123456"]
check(
    "a pending record with no notice yet gets one on its next /start",
    _res_leg == "pending_request"
    and len(_notes_leg) == 1
    and "Old Pending" in _notes_leg[0]["text"],
    str(_notes_leg),
)
sent.clear()
bot.handle_update({"message": {"chat": {"id": 881002, "type": "private"}, "text": "/start"}})
check(
    "and not again after that",
    all(m["chat_id"] != "123456" for m in sent),
    str([m["chat_id"] for m in sent]),
)

# /name <id> <name> [| note]
sent.clear()
check(
    "/name saves a label and optional note for a user",
    bot.handle_update(
        {"message": {"chat": {"id": 123456}, "text": "/name 881001 أبو علي | صاحب القناة"}}
    )
    == "named"
    and (users.get("881001") or {}).get("label") == "أبو علي"
    and (users.get("881001") or {}).get("note") == "صاحب القناة"
    and "تم حفظ الاسم" in sent[-1]["text"],
    str(users.get("881001")),
)
check(
    "the /name confirmation follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)

sent.clear()
check(
    "/users shows the saved name, note, handle and id",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/users"}}) == "admin_users"
    and "أبو علي" in sent[-1]["text"]
    and "ملاحظة: صاحب القناة" in sent[-1]["text"]
    and "@second_one" in sent[-1]["text"]
    and "881001" in sent[-1]["text"],
    sent[-1]["text"],
)
check(
    "the users screen follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
check(
    "the users keyboard has a name button for every user",
    any(
        b.get("callback_data") == "adm:name:881001"
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    )
    and any(
        b.get("callback_data") == "adm:name:881002"
        for row in (sent[-1]["keyboard"] or [])
        for b in row
    ),
    str(sent[-1].get("keyboard")),
)

# the name button asks for the name, the next admin message saves it
answers.clear()
sent.clear()
_res_prompt = bot.handle_update(
    {
        "callback_query": {
            "id": "nm1",
            "data": "adm:name:881002",
            "message": {"message_id": 61, "chat": {"id": 123456}},
        }
    }
)
check(
    "the name button opens a prompt for that user",
    _res_prompt == "admin_name_prompt"
    and "اسم المستخدم" in sent[-1]["text"]
    and "881002" in sent[-1]["text"],
    str(sent[-1]["text"]) if sent else "",
)
check(
    "the name prompt follows the message rules",
    not audit(sent[-1]["text"]),
    str(audit(sent[-1]["text"])[:3]),
)
sent.clear()
check(
    "the next admin message saves that name instead of broadcasting",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "عمّو"}}) == "named"
    and (users.get("881002") or {}).get("label") == "عمّو"
    and "تم حفظ الاسم" in sent[-1]["text"],
    str(users.get("881002")),
)

# cancel clears the prompt without changing anything
sent.clear()
bot.handle_update(
    {
        "callback_query": {
            "id": "nm2",
            "data": "adm:name:881002",
            "message": {"message_id": 62, "chat": {"id": 123456}},
        }
    }
)
check(
    "the name prompt can be cancelled",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/cancel"}})
    == "name_cancelled"
    and (users.get("881002") or {}).get("label") == "عمّو",
)
sent.clear()
check(
    "a plain admin message broadcasts again after the prompt",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "رسالة عامة"}}) == "broadcast",
)

# the admin can name himself; a dash clears a name
sent.clear()
check(
    "the admin can name himself",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/name 123456 عبد العزيز"}})
    == "named"
    and (users.get("123456") or {}).get("label") == "عبد العزيز",
    str(users.get("123456")),
)
sent.clear()
check(
    "a dash clears a saved name",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/name 881002 -"}}) == "named"
    and not (users.get("881002") or {}).get("label"),
    str(users.get("881002")),
)
sent.clear()
check(
    "/name with no name shows the usage",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/name 881002"}})
    == "name_usage"
    and "أمر الاسم" in sent[-1]["text"],
)
check(
    "/name for an unknown id says so",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/name 999888777 أبو فلان"}})
    == "admin_not_found"
    and "المستخدم غير موجود" in sent[-1]["text"],
)
sent.clear()
check(
    "a non-admin cannot use /name",
    bot.handle_update(
        {"message": {"chat": {"id": 881001, "type": "private"}, "text": "/name 881002 Hacked"}}
    )
    == "pending_request"
    and (users.get("881002") or {}).get("label") in (None, ""),
    str(users.get("881002")),
)

# /performance and /state carry the admin name
users.set_status("881001", "approved")
sent.clear()
check(
    "/performance lists active subscribers with their saved names",
    bot.handle_update({"message": {"chat": {"id": 123456}, "text": "/performance"}})
    == "performance"
    and any("أداء المحافظ" in m["text"] for m in sent)
    and any("المشتركون" in m["text"] and "أبو علي" in m["text"] for m in sent),
    sent[-1]["text"][-400:],
)
check(
    "the performance screen with members follows the message rules",
    all(not audit(m["text"]) for m in sent if m["chat_id"] == "123456"),
    str([audit(m["text"])[:3] for m in sent if audit(m["text"])]),
)
_snap = store.snapshot()
check(
    "/state carries the saved admin name",
    ((_snap.get("users") or {}).get("123456") or {}).get("label") == "عبد العزيز",
    str((_snap.get("users") or {}).get("123456")),
)
bot._PENDING_NAMES.clear()

# --------------------------------------------------------------------------- v2.11: duplicate-send guard

_prev_data_dir = os.environ.get("DATA_DIR")
_dup_dir = tempfile.mkdtemp(prefix="msnr-dup-")
os.environ["DATA_DIR"] = _dup_dir
os.environ["TELEGRAM_CHAT_ID"] = "123456"
telegram.send = fake_send
sent.clear()

_orig_symbols_dup = providers.symbols
_orig_fetch_dup = providers.fetch_candles
providers.symbols = lambda: ["XAUUSD"]
providers.fetch_candles = lambda symbol, interval: candles

_first_dup = runner.scan_once(send=True)
check(
    "v2.11 baseline: a fresh H1 signal opens one trade and is sent once",
    _first_dup["new_signals"] == 1
    and _first_dup["paper"]["open"] == 1
    and len(sent) >= 1
    and _first_dup["duplicate_sends_blocked"] == 0,
    json.dumps({"new": _first_dup.get("new_signals"), "sent": len(sent)}),
)
_dup_key = _first_dup["signals"][0]["key"]
_dup_trade_id = _first_dup["signals"][0]["paper_trade_id"]

# seen lost, trade still in the paper book
_dup_state = store.load()
_dup_state["seen"] = []
store.save(_dup_state)
sent.clear()
_lost_seen = runner.scan_once(send=True)
check(
    "v2.11 seen lost with the trade in the book: no second send",
    _lost_seen["new_signals"] == 0
    and len(sent) == 0
    and _lost_seen["duplicate_sends_blocked"] == 1
    and _lost_seen["duplicates_blocked"][0]["alert"] == "skipped_duplicate_trade"
    and _lost_seen["duplicates_blocked"][0]["paper_trade_id"] == _dup_trade_id
    and _dup_key in store.load()["seen"]
    and store.load()["duplicate_sends_blocked"] == 1
    and len(paper.load()["trades"]) == 1,
    json.dumps({"sent": len(sent), "dups": _lost_seen.get("duplicates_blocked")}),
)

# disk wipe + restore from PAPER_STATE_GZ that has the trade but not the seen key
_dup_snapshot = store.snapshot()
_dup_snapshot["store"]["seen"] = []
_dup_blob = base64.b64encode(gzip.compress(json.dumps(_dup_snapshot).encode())).decode()
for _p in (
    store.data_dir() / "paper.json",
    store._file(),
    store._kv_file(),
    store.data_dir() / "users.json",
    store.data_dir() / "club.json",
):
    _p.unlink(missing_ok=True)
_sdir_dup = store.data_dir() / "strategies"
if _sdir_dup.exists():
    for _p in _sdir_dup.iterdir():
        _p.unlink()
os.environ["PAPER_STATE_GZ"] = _dup_blob
check(
    "v2.11 restore brings back the trade without the seen key",
    store.restore_from_env() == "restored"
    and paper.by_key(paper.load(), _dup_key) is not None
    and _dup_key not in store.load()["seen"],
)
sent.clear()
_restored_scan = runner.scan_once(send=True)
check(
    "v2.11 after restore without seen: the existing trade blocks the duplicate send",
    _restored_scan["new_signals"] == 0
    and len(sent) == 0
    and len(paper.load()["trades"]) == 1
    and _dup_key in store.load()["seen"]
    and store.load()["duplicate_sends_blocked"] == 2
    and _restored_scan["duplicate_sends_blocked_total"] == 2,
    json.dumps({"sent": len(sent), "signal": _restored_scan.get("signals")}),
)
os.environ.pop("PAPER_STATE_GZ", None)

# a closed trade is guarded the same way (any status)
_dup_book = paper.load()
for _t in _dup_book["trades"]:
    _t["status"] = "closed"
paper.save(_dup_book)
_dup_state = store.load()
_dup_state["seen"] = []
store.save(_dup_state)
sent.clear()
_closed_scan = runner.scan_once(send=True)
check(
    "v2.11 the guard also covers a trade that is already closed",
    _closed_scan["new_signals"] == 0
    and len(sent) == 0
    and _closed_scan["duplicates_blocked"][0]["existing_status"] == "closed",
    json.dumps(_closed_scan.get("duplicates_blocked")),
)

# strategy books: an event already announced is never sent again
_dup_strat = stratbooks.fresh("SAC")
_sac_sig_dup = {
    "strategy": "SAC",
    "direction": "buy",
    "entry": 4000.0,
    "stop": 3990.0,
    "tp1": 4020.0,
    "tp2": 4030.0,
    "tp3": 4040.0,
    "t": 1797607500,
}
_ev_dup = stratbooks.create_signal(_dup_strat, "SAC", _sac_sig_dup, "XAUUSD")
_dup_trade = _ev_dup["trade"]
_sac_candles = {
    "XAUUSD": {"15m": [{"ts": 1797607500, "open": 4000, "high": 4001, "low": 3999, "close": 4000}]}
}
sent.clear()
_ann1 = strategy_runner.announce_events(_dup_strat, "SAC", [_ev_dup], _sac_candles, send=True)
check(
    "v2.11 strategy book: an open event is sent once and recorded",
    _ann1["opened"] == 1
    and _ann1["blocked"] == 0
    and len(sent) >= 1
    and _dup_trade["alert_open"] == "sent"
    and strategy_runner.event_key(_ev_dup) in _dup_strat["notified"],
    json.dumps(_ann1),
)
sent.clear()
_ann2 = strategy_runner.announce_events(_dup_strat, "SAC", [_ev_dup], _sac_candles, send=True)
check(
    "v2.11 strategy book: the same event is blocked the second time",
    _ann2["opened"] == 0
    and _ann2["blocked"] == 1
    and len(sent) == 0
    and _dup_strat["duplicate_sends_blocked"] == 1,
    json.dumps(_ann2),
)
_dup_strat["notified"] = []
sent.clear()
_ann3 = strategy_runner.announce_events(_dup_strat, "SAC", [_ev_dup], _sac_candles, send=True)
check(
    "v2.11 strategy book: the trade's own sent marker blocks a repeat too",
    _ann3["blocked"] == 1 and len(sent) == 0,
    json.dumps(_ann3),
)
_ev_close = {"type": "close", "book": "SAC", "trade": _dup_trade}
sent.clear()
_ann4 = strategy_runner.announce_events(_dup_strat, "SAC", [_ev_close], _sac_candles, send=True)
check(
    "v2.11 strategy book: a close event is sent once",
    _ann4["closed"] == 1
    and _ann4["blocked"] == 0
    and len(sent) >= 1
    and _dup_trade["alert_close"] == "sent",
    json.dumps(_ann4),
)
sent.clear()
_ann5 = strategy_runner.announce_events(_dup_strat, "SAC", [_ev_close], _sac_candles, send=True)
check(
    "v2.11 strategy book: the same close event is blocked the second time",
    _ann5["closed"] == 0 and _ann5["blocked"] == 1 and len(sent) == 0,
    json.dumps(_ann5),
)
stratbooks.save(_dup_strat)
check(
    "v2.11 strategy book keeps its notified ledger across a save/load",
    strategy_runner.event_key(_ev_close) in stratbooks.load("SAC")["notified"]
    and stratbooks.load("SAC")["duplicate_sends_blocked"] == 3,
)

_dup_health = json.loads(service.health().body)
check(
    "v2.11 /health reports duplicate_sends_blocked (H1 + strategies)",
    _dup_health.get("duplicate_sends_blocked_h1") == 3
    and _dup_health.get("duplicate_sends_blocked_strategies") == 3
    and _dup_health.get("duplicate_sends_blocked") == 6,
    json.dumps({
        "h1": _dup_health.get("duplicate_sends_blocked_h1"),
        "strategies": _dup_health.get("duplicate_sends_blocked_strategies"),
        "total": _dup_health.get("duplicate_sends_blocked"),
    }),
)

providers.symbols = _orig_symbols_dup
providers.fetch_candles = _orig_fetch_dup
if _prev_data_dir is None:
    os.environ.pop("DATA_DIR", None)
else:
    os.environ["DATA_DIR"] = _prev_data_dir
sent.clear()

print(f"\n{PASSED} checks passed")
