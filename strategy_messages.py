"""Arabic Telegram messages for the five strategy books.

Same block rules as messages.py (bold title, blank line, one labelled fact per
line, blank line, italic note; HTML only; every Latin/number token isolated).
"""

from __future__ import annotations

from messages import SIDE, block, code, iso, money, name, percent, price, signed, signed_money

# --------------------------------------------------------------------------- strategies

STRATEGY_LABELS = {
    "SAC": "هرمس ساك",
    "FVG4": "فجوة أربع قواعد",
    "SMC": "عَلاء إس إم سي",
    "CRT_CLOSE": "سي آر تي إغلاق",
    "ALAA_ADV": "علاء متطورة",
}

CLOSE_REASONS = {
    "target": "هدف",
    "stop": "وقف",
    "be": "تعادل",
    "timeout": "مهلة زمنية",
    "manual": "إغلاق يدوي",
}


def strategy_label(book_id: str) -> str:
    label = STRATEGY_LABELS.get(book_id)
    return label if label else f"<code>{iso(book_id)}</code>"


def strategy_open_message(book_id: str, trade: dict) -> str:
    symbol = trade["symbol"]
    lot = f"{float(trade['gold_lot']):.3f}"
    fields = [
        f"الاتجاه: {SIDE.get(trade['direction'], trade['direction'])}",
        f"الدخول: {price(trade['entry'], symbol)}",
        f"الوقف: {price(trade['stop'], symbol)}",
        f"الهدف الأول: {price(trade['tp1'], symbol)}",
        f"الهدف الثاني: {price(trade['tp2'], symbol)}",
        f"المخاطرة: {money(trade['risk_usd'])}",
        f"الصفقة: {code('#' + str(trade['id']))} · {code(lot)} لوت ذهب مكافئ",
    ]
    return block(
        f"🎯 <b>فتح صفقة — {strategy_label(book_id)} · {name(symbol)}</b>",
        fields,
        f"<i>ورقي فقط · {code(book_id)}</i>",
    )


def strategy_close_message(book_id: str, trade: dict, stats: dict | None = None) -> str:
    pnl = float(trade.get("pnl") or 0.0)
    if pnl > 0:
        head = "✅ ربح"
    elif pnl < 0:
        head = "🔴 خسارة"
    else:
        head = "➖ تعادل"
    reason = CLOSE_REASONS.get(trade.get("reason") or "", "إغلاق")
    symbol = trade["symbol"]
    fields = [
        f"الاتجاه: {SIDE.get(trade['direction'], trade['direction'])}",
        f"الدخول: {price(trade['entry'], symbol)}",
        f"الخروج: {price(trade['exit'], symbol)} · {reason}",
        f"الربح: {signed_money(pnl)}",
        f"المضاعف: {code(signed(trade.get('r') or 0.0) + 'R')}",
        f"الرصيد: {money(trade.get('balance_after') or 0.0)}",
    ]
    if stats:
        fields.append(f"نسبة النجاح: {code(percent(stats['wins'], stats['closed']))}")
    return block(
        f"<b>{head} — {strategy_label(book_id)} · {name(symbol)}</b>",
        fields,
        f"<i>ورقي فقط · {code(book_id)}</i>",
    )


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
