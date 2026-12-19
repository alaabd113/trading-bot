"""Arabic Telegram messages for the five strategy books.

Same block rules as messages.py (bold title, blank line, one labelled fact per
line, blank line, italic note; HTML only; every Latin/number token isolated).
"""

from __future__ import annotations

from messages import (
    SIDE,
    close_result,
    block,
    code,
    iso,
    money,
    name,
    optional_targets,
    percent,
    price,
    price_plain,
    signal_lines,
    signal_note,
    signed,
    signed_money,
    usd,
)

# --------------------------------------------------------------------------- strategies

STRATEGY_LABELS = {
    "SAC": "هرمس ساك",
    "FVG4": "فجوة أربع قواعد",
    "SMC": "عَلاء إس إم سي",
    "CRT_CLOSE": "سي آر تي إغلاق",
    "ALAA_ADV": "علاء متطورة",
    "SIM": "حساب تجريبي",
}

CLOSE_REASONS = {
    "target": "هدف",
    "stop": "وقف",
    "be": "تعادل",
    "timeout": "مهلة زمنية",
    "manual": "إغلاق يدوي",
}

CLOSE_REASONS_EN = {
    "target": "Tp",
    "stop": "Sl",
    "be": "Be",
    "timeout": "Timeout",
    "manual": "Close",
}


def strategy_label(book_id: str) -> str:
    label = STRATEGY_LABELS.get(book_id)
    return label if label else f"<code>{iso(book_id)}</code>"


def strategy_open_message(book_id: str, trade: dict, now_price: float | None = None) -> str:
    symbol = trade["symbol"]
    lot = f"{float(trade['gold_lot']):.3f}"
    tp1 = float(trade["tp1"])
    tp2 = float(trade["tp2"])
    tp3 = float(trade.get("tp3") or tp2)
    now = float(now_price) if now_price is not None else float(trade["entry"])
    lines = signal_lines(
        trade["direction"], symbol, now, tp1, tp2, tp3, float(trade["stop"])
    )
    note = (
        f"{strategy_label(book_id)} · ورقي {iso('#' + str(trade['id']))} · "
        f"{iso(lot)} لوت"
    )
    return "\n".join(lines) + f"\n<i>{note}</i>"


def strategy_tp_message(book_id: str, trade: dict, level: int) -> str:
    """Progressive target update: Tp1 hit then Tp2 hit (same layout as the signal)."""
    symbol = trade["symbol"]
    level = 1 if int(level) <= 1 else 2
    hit_value = float(trade["tp1"] if level == 1 else trade["tp2"])
    tp1 = float(trade["tp1"])
    tp2 = float(trade["tp2"])
    tp3 = float(trade.get("tp3") or tp2)
    stop_now = float(trade.get("stop_now") or trade["stop"])
    if level == 1:
        lines = [
            f"✅ Tp1 |{symbol}| Hit ({price_plain(hit_value, symbol)})",
            f"✅ Entry : {price_plain(trade['entry'], symbol)}",
            f"✅ Tp2 : {price_plain(tp2, symbol)}",
            f"✅ Tp3 : {price_plain(tp3, symbol)}",
            f"👎 Sl : {price_plain(stop_now, symbol)}",
        ]
        tail = f"تحقق {iso('Tp1')} — الباقي: {iso('Tp2/Tp3')} والوقف"
    else:
        lines = [
            f"✅ Tp2 |{symbol}| Hit ({price_plain(hit_value, symbol)})",
            f"✅ Entry : {price_plain(trade['entry'], symbol)}",
            f"✅ Tp3 : {price_plain(tp3, symbol)}",
            f"👎 Sl : {price_plain(stop_now, symbol)}",
        ]
        tail = f"تحقق {iso('Tp2')} — الباقي: {iso('Tp3')} والوقف"
    note = f"{strategy_label(book_id)} · {tail}"
    return "\n".join(lines) + f"\n<i>{note}</i>"


def strategy_close_message(book_id: str, trade: dict, stats: dict | None = None) -> str:
    head, word, pnl_icon, result_text = close_result(trade)
    reason_key = trade.get("reason") or ""
    reason = CLOSE_REASONS_EN.get(reason_key, "Close")
    symbol = trade["symbol"]
    exit_price = float(trade.get("exit") or 0.0)
    lines = [
        f"{head} {word} |{symbol}| {reason} ({price_plain(exit_price, symbol)})",
        f"✅ Entry : {price_plain(trade['entry'], symbol)}",
        f"✅ Exit : {price_plain(exit_price, symbol)}",
        f"{pnl_icon} Pnl : {signed(trade.get('pnl') or 0.0)} $",
        f"{pnl_icon} R : {signed(trade.get('r') or 0.0)}R",
        f"✅ Balance : {usd(trade.get('balance_after') or 0.0)} $",
    ]
    note = f"{result_text} · {strategy_label(book_id)}"
    if stats:
        note += f" · نسبة النجاح: {code(percent(stats['wins'], stats['closed']))}"
    note += " · ورقي"
    return "\n".join(lines) + f"\n<i>{note}</i>"


def strategies_message(books: list[dict]) -> str:
    if not books:
        return block("🧪 <b>الاستراتيجيات — محافظ ورقية</b>", ["لا محافظ بعد"], "<i>ورقي فقط</i>")
    fields = []
    for book in books:
        label = strategy_label(book["id"])
        opened = int(book.get("open") or 0) + int(book.get("pending") or 0)
        fields.append(
            f"• {label}: {money(book['balance'])} · "
            f"{code(signed(book.get('total_r') or 0.0) + 'R')}"
        )
        fields.append(
            f"   {code(book.get('closed') or 0)} مغلقة · {code(opened)} مفتوحة"
        )
    return block(
        "🧪 <b>الاستراتيجيات — محافظ ورقية</b>",
        fields,
        f"<i>كل محفظة تبدأ من {money(1000)} · ورقي فقط</i>",
    )
