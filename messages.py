"""Every word the bot sends, in Arabic, as short HTML blocks.

Telegram renders ``parse_mode=HTML``: <b>, <i>, <code> only. Each message
opens with a bold title and keeps one fact per line, so it reads on a phone.
All dynamic text is escaped; all numbers come from the caller.
"""

from __future__ import annotations

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")

NAMES = {
    "XAUUSD": "الذهب XAUUSD",
    "BTCUSD": "بيتكوين BTCUSD",
    "USDJPY": "دولار/ين USDJPY",
    "GBPUSD": "كيبل GBPUSD",
    "US100": "ناسداك US100",
}

DECIMALS = {"USDJPY": 3, "GBPUSD": 5, "BTCUSD": 1, "US100": 1, "XAUUSD": 2}

TREND = {
    "up": "صاعد ⬆️",
    "down": "هابط ⬇️",
    "range": "عرضي ➡️",
}

SIDE = {"buy": "شراء 🟢", "sell": "بيع 🔴"}


def name(symbol: str) -> str:
    return escape(NAMES.get(symbol, symbol))


def price(value: float, symbol: str) -> str:
    decimals = DECIMALS.get(symbol, 2)
    return f"{value:,.{decimals}f}".replace(",", " ")


def usd(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ")


def signed_usd(value: float) -> str:
    return f"{'+' if value >= 0 else '-'}{usd(abs(value))}"


def signed(value: float, decimals: int = 2) -> str:
    return f"{'+' if value >= 0 else '-'}{abs(value):.{decimals}f}"


def when(ts: int | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(int(ts), tz=BERLIN).strftime("%d/%m %H:%M")


def hhmm(ts: int | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(int(ts), tz=BERLIN).strftime("%H:%M")


# --------------------------------------------------------------------------- keyboards


def menu_keyboard() -> list[list[dict]]:
    return [
        [
            {"text": "📊 فحص الآن", "callback_data": "menu:scan"},
            {"text": "📈 وضع السوق", "callback_data": "menu:market"},
        ],
        [
            {"text": "💰 المحفظة", "callback_data": "menu:balance"},
            {"text": "📜 آخر الصفقات", "callback_data": "menu:trades"},
        ],
        [{"text": "⚙️ الحالة", "callback_data": "menu:status"}],
    ]


def signal_keyboard(key: str) -> list[list[dict]]:
    return [
        [
            {"text": "✅ تفاصيل", "callback_data": f"sig:d:{key}"[:64]},
            {"text": "📉 إغلاق/تجاهل", "callback_data": f"sig:x:{key}"[:64]},
        ]
    ]


# --------------------------------------------------------------------------- messages


def welcome() -> str:
    return (
        "🤖 <b>بوت التداول MSNR</b>\n"
        "━━━━━━━━━━━━\n"
        "📌 نظام H1 FVG — دخول منتصف الفجوة\n"
        "🎯 هدف 2R ووقف خلف الفجوة\n"
        "💼 محفظة ورقية تبدأ من 1 000 $ (مخاطرة 1% لكل صفقة)\n"
        "⏱️ فحص كل 5 دقائق · تحليل السوق كل ساعتين\n"
        "⚠️ ورقي فقط — لا يتصل بأي وسيط"
    )


def signal_message(sig, trade: dict | None = None) -> str:
    lines = [
        f"{'🟢' if sig.direction == 'buy' else '🔴'} <b>إشارة {'شراء' if sig.direction == 'buy' else 'بيع'} — {name(sig.symbol)}</b>",
        "━━━━━━━━━━━━",
        f"💵 الدخول: <b>{price(sig.entry, sig.symbol)}</b>",
        f"🛑 الوقف: {price(sig.stop, sig.symbol)}",
        f"🎯 الهدف: {price(sig.target, sig.symbol)} <i>(2R)</i>",
        f"📐 الفجوة: {price(sig.gap_low, sig.symbol)} – {price(sig.gap_high, sig.symbol)}",
    ]
    if trade:
        lines.append(
            f"💼 ورقي: صفقة #{trade['id']} · {trade['gold_lot']:.3f} لوت ذهب مكافئ"
        )
    else:
        lines.append("💼 ورقي: لم تُفتح (صفقة مكررة)")
    lines.append(f"⏱️ {when(sig.fill_time)} برلين · H1")
    return "\n".join(lines)


def close_message(trade: dict, stats: dict | None = None) -> str:
    pnl = trade.get("pnl") or 0.0
    win = pnl > 0
    icon = "✅" if win else ("➖" if pnl == 0 else "❌")
    reason = {"target": "هدف", "stop": "وقف", "manual": "إغلاق يدوي"}.get(
        trade.get("reason") or "", "إغلاق"
    )
    lines = [
        f"{icon} <b>إغلاق صفقة ورقية — {name(trade['symbol'])}</b>",
        "━━━━━━━━━━━━",
        f"➡️ الاتجاه: {SIDE.get(trade['direction'], trade['direction'])}",
        f"💵 الدخول: {price(trade['entry'], trade['symbol'])}",
        f"🏁 الخروج: {price(trade['exit'], trade['symbol'])} <i>({reason})</i>",
        f"💰 النتيجة: <b>{signed_usd(pnl)} $</b> · {signed(trade.get('r') or 0.0)}R",
        f"🏦 الرصيد: <b>{usd(trade.get('balance_after') or 0.0)} $</b>",
    ]
    if stats:
        lines.append(
            f"📊 نسبة النجاح: {stats['win_rate']:.0f}% ({stats['wins']}/{stats['closed']})"
        )
    return "\n".join(lines)


def market_message(row: dict) -> str:
    return "\n".join(
        [
            f"📈 <b>وضع السوق — {name(row['symbol'])}</b>",
            "━━━━━━━━━━━━",
            f"➡️ الاتجاه: {TREND.get(row['trend'], row['trend'])}",
            f"💰 آخر سعر: <b>{price(row['price'], row['symbol'])}</b>",
            f"🔼 أقرب مقاومة: {price(row['resistance'], row['symbol'])}",
            f"🔽 أقرب دعم: {price(row['support'], row['symbol'])}",
            f"📏 EMA20: {price(row['ema'], row['symbol'])}",
            f"⏱️ H1 · {hhmm(row['at'])} برلين · {row['bars']} شمعة",
        ]
    )


def market_digest(rows: list[dict]) -> str:
    lines = ["📊 <b>وضع السوق الآن — H1</b>", "━━━━━━━━━━━━"]
    for row in rows:
        lines.append(
            f"{TREND.get(row['trend'], row['trend']).split()[0]} "
            f"<b>{name(row['symbol'])}</b> · {price(row['price'], row['symbol'])}\n"
            f"   دعم {price(row['support'], row['symbol'])} · مقاومة {price(row['resistance'], row['symbol'])}"
        )
    if not rows:
        lines.append("لا بيانات متاحة الآن")
    return "\n".join(lines)


def balance_message(stats: dict) -> str:
    best = stats.get("best")
    worst = stats.get("worst")
    curve = stats.get("curve") or []
    lines = [
        "💰 <b>المحفظة الورقية</b>",
        "━━━━━━━━━━━━",
        f"🏦 الرصيد: <b>{usd(stats['balance'])} $</b>",
        f"📈 صافي: {signed_usd(stats['net'])} $ من {usd(stats['start_balance'])} $",
        f"📊 الصفقات: {stats['closed']} مغلقة · {stats['open']} مفتوحة",
        f"✅ نسبة النجاح: {stats['win_rate']:.0f}% ({stats['wins']}/{stats['closed']})",
        f"⚖️ مجموع R: {signed(stats['total_r'])}R",
    ]
    if best:
        lines.append(f"🏆 أفضل صفقة: {signed_usd(best['pnl'] or 0.0)} $ ({name(best['symbol'])})")
    if worst:
        lines.append(f"🚨 أسوأ صفقة: {signed_usd(worst['pnl'] or 0.0)} $ ({name(worst['symbol'])})")
    if curve:
        lines.append("📉 المنحنى: " + " ← ".join(usd(v) for v in curve[-10:]))
    return "\n".join(lines)


def trades_message(trades: list[dict]) -> str:
    if not trades:
        return "📜 <b>آخر الصفقات</b>\n—\nلا صفقات مغلقة بعد"
    lines = ["📜 <b>آخر 10 صفقات ورقية</b>", "━━━━━━━━━━━━"]
    for t in trades:
        icon = "🟢" if (t.get("pnl") or 0) > 0 else "🔴"
        lines.append(
            f"{icon} <b>{name(t['symbol'])}</b> {t['direction'] == 'buy' and 'شراء' or 'بيع'}\n"
            f"   {price(t['entry'], t['symbol'])} → {price(t['exit'], t['symbol'])} · "
            f"{signed_usd(t.get('pnl') or 0.0)} $ · {signed(t.get('r') or 0.0)}R · "
            f"رصيد {usd(t.get('balance_after') or 0.0)} $"
        )
    return "\n".join(lines)


def details_message(sig: dict, trade: dict | None) -> str:
    symbol = sig["symbol"]
    lines = [
        f"✅ <b>تفاصيل الإشارة — {name(symbol)}</b>",
        "━━━━━━━━━━━━",
        f"➡️ الاتجاه: {SIDE.get(sig['direction'], sig['direction'])}",
        f"💵 الدخول: {price(sig['entry'], symbol)}",
        f"🛑 الوقف: {price(sig['stop'], symbol)}",
        f"🎯 الهدف: {price(sig['target'], symbol)}",
        f"📏 المخاطرة: {price(sig.get('risk') or (sig['entry'] - sig['stop']), symbol)}",
        f"📐 الفجوة: {price(sig['gap_low'], symbol)} – {price(sig['gap_high'], symbol)}",
        f"📊 ATR: {price(sig.get('atr') or 0.0, symbol)}",
        f"🕒 الفجوة: {when(sig.get('gap_time'))} · التعبئة: {when(sig.get('fill_time'))}",
    ]
    if trade:
        lines.append(
            f"💼 الصفقة #{trade['id']}: {trade['gold_lot']:.3f} لوت · "
            f"مخاطرة {usd(trade['risk_usd'])} $ · "
            f"{'مفتوحة' if trade['status'] == 'open' else 'مغلقة'}"
        )
    return "\n".join(lines)


def ignored_message(sig: dict) -> str:
    return (
        f"📉 <b>تم تجاهل الإشارة — {name(sig['symbol'])}</b>\n"
        "━━━━━━━━━━━━\n"
        f"➡️ {SIDE.get(sig['direction'], sig['direction'])} · دخول {price(sig['entry'], sig['symbol'])}"
    )


def scan_message(result: dict) -> str:
    new = result.get("new_signals") or len(result.get("signals") or [])
    closed = len(result.get("closed") or [])
    errors = result.get("errors") or []
    lines = [
        "📊 <b>نتيجة الفحص</b>",
        "━━━━━━━━━━━━",
        f"🕒 {result.get('scan_at', '-')}",
        f"🔌 المزوّد: {escape(result.get('provider', '-'))}",
        f"🆕 إشارات جديدة: {new}",
        f"🔔 صفقات مغلقة: {closed}",
    ]
    for sig in result.get("signals") or []:
        lines.append(
            f"• {name(sig['symbol'])} {SIDE.get(sig['direction'], sig['direction']).split()[0]} "
            f"{price(sig['entry'], sig['symbol'])}"
        )
    if errors:
        lines.append("⚠️ أخطاء: " + escape("; ".join(errors)[:300]))
    return "\n".join(lines)


def status_message(snapshot: dict) -> str:
    loop = snapshot.get("loop") or {}
    age = snapshot.get("newest_bar_age_seconds")
    lines = [
        "⚙️ <b>الحالة</b>",
        "━━━━━━━━━━━━",
        f"🔌 المزوّد: {escape(str(snapshot.get('provider', '-')))}",
        f"🤖 تلغرام: {'متصل ✅' if snapshot.get('telegram_configured') else 'غير مربوط ❌'}",
        f"🕒 آخر فحص: {escape(str(snapshot.get('last_scan') or '-'))}",
        f"🔁 دورات الفحص: {loop.get('scans', 0)}",
        f"📊 آخر شمعة: {'قبل ' + str(int(age) // 60) + ' دقيقة' if age else '-'}",
        f"💼 صفقات ورقية مفتوحة: {snapshot.get('paper_open', 0)}",
        f"🏦 الرصيد الورقي: {usd(snapshot.get('paper_balance') or 0.0)} $",
        f"📈 آخر تحليل سوق: {escape(str(snapshot.get('last_analysis') or '-'))}",
    ]
    error = snapshot.get("last_error")
    if error:
        lines.append("⚠️ آخر خطأ: " + escape(str(error)[:250]))
    return "\n".join(lines)
