"""كل كلمة يرسلها البوت: HTML قصير، أرقام لاتينية معزولة LTR.

Telegram renders ``parse_mode=HTML``: <b>, <i>, <code> only — never Markdown.
Every message is one block: a bold title with an emoji, a blank line, one fact
per line as "اسم الحقل: قيمة", a blank line, and one short italic closing line.

Bidi: Arabic is right-to-left, so a bare number or Latin token inside an Arabic
line can jump ("2R" reads as "R2", "3,704.14" loses its point). Every such token
is therefore wrapped in a left-to-right isolate, U+2066 … U+2069, inside <code>
where it stands as a value — both stop the reordering.

Numbers: Latin digits only (0-9), always a comma for thousands, always the
instrument's own decimal count (2 for gold, 3 for USD/JPY, 5 for GBP/USD), so
3,704.14 never appears as 3 704 or ٣٧٠٤.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")

FSI = "\u2066"  # left-to-right isolate
PDI = "\u2069"  # pop directional isolate

LABELS = {
    "XAUUSD": "الذهب",
    "BTCUSD": "بيتكوين",
    "USDJPY": "الدولار/ين",
    "GBPUSD": "الكيبل",
    "US100": "الناسداك",
}

CODES = {
    "XAUUSD": "XAU/USD",
    "BTCUSD": "BTC/USD",
    "USDJPY": "USD/JPY",
    "GBPUSD": "GBP/USD",
    "US100": "US100",
}

DECIMALS = {"USDJPY": 3, "GBPUSD": 5, "BTCUSD": 1, "US100": 1, "XAUUSD": 2}

TREND = {"up": "صاعد ⬆️", "down": "هابط ⬇️", "range": "عرضي ➡️"}

SIDE = {"buy": "⬆️ شراء", "sell": "⬇️ بيع"}

SPARK = "▁▂▃▅▇"

SESSIONS = (
    (0, 7, "طوكيو"),
    (7, 12, "لندن"),
    (12, 16, "لندن/نيويورك"),
    (16, 21, "نيويورك"),
    (21, 24, "سيدني"),
)


# --------------------------------------------------------------------------- bidi + numbers


def iso(text) -> str:
    """A Latin or numeric token, isolated so the Arabic line keeps its order."""
    return f"{FSI}{escape(str(text))}{PDI}"


def code(text) -> str:
    """The same token as a monospace value: LTR for Telegram, isolated too."""
    return f"<code>{iso(text)}</code>"


def number(value: float, decimals: int = 2) -> str:
    return f"{float(value):,.{decimals}f}"


def price_text(value: float, symbol: str) -> str:
    return number(value, DECIMALS.get(symbol, 2))


def price(value: float, symbol: str) -> str:
    return code(price_text(value, symbol))


def usd(value: float) -> str:
    return number(value, 2)


def signed_usd(value: float) -> str:
    value = float(value)
    return f"{'+' if value >= 0 else '-'}{number(abs(value), 2)}"


def signed(value: float, decimals: int = 2) -> str:
    value = float(value)
    return f"{'+' if value >= 0 else '-'}{abs(value):,.{decimals}f}"


def money(value: float) -> str:
    return code(f"{usd(value)} $")


def signed_money(value: float) -> str:
    return code(f"{signed_usd(value)} $")


def percent(part: int, whole: int) -> str:
    rate = (100.0 * float(part) / float(whole)) if whole else 0.0
    return f"{rate:.0f}% ({part}/{whole})"


def _ts(value) -> int | None:
    """An epoch second from an int, or from an ISO string a caller stored."""
    if value in (None, ""):
        return None
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _dt(ts) -> datetime | None:
    moment = _ts(ts)
    if moment is None:
        return None
    try:
        return datetime.fromtimestamp(moment, tz=BERLIN)
    except (ValueError, OSError, OverflowError):
        return None


def stamp(value) -> str:
    """A stored time (ISO or epoch) as "15/12 06:27" in the owner's zone."""
    moment = _dt(value)
    if moment:
        return moment.strftime("%d/%m %H:%M")
    return str(value or "—")[:24]


def when(ts) -> str:
    moment = _dt(ts)
    return moment.strftime("%d/%m %H:%M") if moment else "—"


def hhmm(ts) -> str:
    moment = _dt(ts)
    return moment.strftime("%H:%M") if moment else "—"


def session(ts) -> str:
    """The trading session a UTC hour falls in; Berlin time is shown beside it."""
    moment = _ts(ts)
    if moment is None:
        return "—"
    try:
        hour = datetime.fromtimestamp(moment, tz=timezone.utc).hour
    except (ValueError, OSError, OverflowError):
        return "—"
    for start, end, label in SESSIONS:
        if start <= hour < end:
            return label
    return "طوكيو"


def sparkline(values: list[float]) -> str:
    """▁▂▃▅▇ across the balance curve: five steps, low to high."""
    points = [float(v) for v in values if v is not None]
    if not points:
        return ""
    low = min(points)
    high = max(points)
    if high <= low:
        return SPARK[0] * len(points)
    out = []
    for value in points:
        step = int(round((value - low) / (high - low) * (len(SPARK) - 1)))
        out.append(SPARK[max(0, min(len(SPARK) - 1, step))])
    return "".join(out)


def name(symbol: str) -> str:
    """Arabic label plus the Latin pair, ready for an HTML line."""
    mark = code(CODES.get(symbol, symbol))
    label = LABELS.get(symbol)
    return f"{label} {mark}" if label else mark


def _env_int(key: str, default: int) -> int:
    try:
        return max(1, int(float(os.environ.get(key, "") or default)))
    except (TypeError, ValueError):
        return default


def block(title: str, fields: list[str], note: str | None = None) -> str:
    """title / blank / one field per line / blank / one short closing line."""
    text = f"{title}\n\n" + "\n".join(fields)
    if note:
        text += f"\n\n{note}"
    return text


# --------------------------------------------------------------------------- keyboards


def menu_keyboard() -> list[list[dict]]:
    """Two rows at most, every label 18 characters or fewer."""
    return [
        [
            {"text": "📊 فحص", "callback_data": "menu:scan"},
            {"text": "📈 السوق", "callback_data": "menu:market"},
            {"text": "💰 المحفظة", "callback_data": "menu:balance"},
        ],
        [
            {"text": "📜 الصفقات", "callback_data": "menu:trades"},
            {"text": "⚙️ الحالة", "callback_data": "menu:status"},
        ],
    ]


def signal_keyboard(key: str) -> list[list[dict]]:
    return [
        [
            {"text": "✅ تفاصيل", "callback_data": f"sig:d:{key}"[:64]},
            {"text": "📉 تجاهل", "callback_data": f"sig:x:{key}"[:64]},
        ]
    ]


# --------------------------------------------------------------------------- messages


def welcome() -> str:
    scan = _env_int("SCAN_INTERVAL_MINUTES", 5)
    market = _env_int("MARKET_INTERVAL_MINUTES", 120)
    market_text = "ساعتين" if market == 120 else f"{code(market)} دقيقة"
    return block(
        f"🤖 <b>بوت التداول {code('MSNR')}</b>",
        [
            f"النظام: {code('H1 FVG')} — دخول منتصف الفجوة",
            f"الهدف: {code('2R')} · الوقف خلف الفجوة",
            f"المحفظة: ورقية تبدأ من {money(1000)}",
            f"الفحص: كل {code(scan)} دقيقة · السوق كل {market_text}",
        ],
        f"<i>ورقي فقط — لا يتصل بأي وسيط</i>",
    )


def signal_message(sig, trade: dict | None = None) -> str:
    symbol = sig.symbol
    fields = [
        f"الاتجاه: {SIDE.get(sig.direction, sig.direction)}",
        f"الدخول: {price(sig.entry, symbol)}",
        f"الوقف: {price(sig.stop, symbol)}",
        f"الهدف: {price(sig.target, symbol)} · {code('2R')}",
        f"المخاطرة: {price(sig.risk, symbol)}",
        f"الجلسة/الوقت: {session(sig.fill_time)} · {code(when(sig.fill_time))} برلين",
    ]
    if trade:
        lot = code(f"{float(trade['gold_lot']):.3f}")
        note = f"<i>ورقي: صفقة {code('#' + str(trade['id']))} · {lot} لوت ذهب مكافئ</i>"
    else:
        note = "<i>ورقي: لم تُفتح — إشارة مكررة</i>"
    return block(f"🎯 <b>إشارة جديدة — {name(symbol)}</b>", fields, note)


def close_message(trade: dict, stats: dict | None = None) -> str:
    pnl = float(trade.get("pnl") or 0.0)
    if pnl > 0:
        head = "✅ ربح"
    elif pnl < 0:
        head = "🔴 خسارة"
    else:
        head = "➖ تعادل"
    reason = {"target": "هدف", "stop": "وقف", "manual": "إغلاق يدوي"}.get(
        trade.get("reason") or "", "إغلاق"
    )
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
        f"<b>{head} — {name(symbol)}</b>",
        fields,
        f"<i>{code('H1 FVG')} · ورقي فقط</i>",
    )


def market_message(row: dict) -> str:
    symbol = row["symbol"]
    return block(
        f"📈 <b>وضع السوق — {name(symbol)}</b>",
        [
            f"الاتجاه: {TREND.get(row['trend'], row['trend'])}",
            f"السعر: {price(row['price'], symbol)}",
            f"الدعم: {price(row['support'], symbol)}",
            f"المقاومة: {price(row['resistance'], symbol)}",
            f"المتوسط {code('EMA20')}: {price(row['ema'], symbol)}",
        ],
        f"<i>{code('H1')} · {code(hhmm(row['at']))} برلين · {code(row['bars'])} شمعة</i>",
    )


def market_digest(rows: list[dict]) -> str:
    """Each symbol its own block: the pair, then one labelled fact per line."""
    fields: list[str] = []
    counts = {"down": 0, "up": 0, "range": 0}
    for row in rows:
        symbol = row["symbol"]
        trend = row["trend"]
        if trend in counts:
            counts[trend] += 1
        if fields:
            fields.append("")
        fields.extend(
            [
                f"<b>{name(symbol)}</b>",
                f"الاتجاه: {TREND.get(trend, trend)}",
                f"السعر: {price(row['price'], symbol)}",
                f"الدعم: {price(row['support'], symbol)}",
                f"المقاومة: {price(row['resistance'], symbol)}",
            ]
        )
    if not fields:
        fields = ["لا بيانات متاحة الآن"]
    else:
        summary = " · ".join(
            f"{code(counts[key])} {word}"
            for key, word in (("down", "هابط"), ("up", "صاعد"), ("range", "عرضي"))
            if counts[key]
        )
        if summary:
            fields.extend(["", f"الخلاصة: {summary}"])
    stamp = hhmm(rows[0]["at"]) if rows else hhmm(None)
    return block(
        f"📊 <b>وضع السوق الآن — {code('H1')}</b>",
        fields,
        f"<i>{code(stamp)} برلين · تحديث كل ساعتين</i>",
    )


def balance_message(stats: dict) -> str:
    best = stats.get("best") or {}
    worst = stats.get("worst") or {}
    curve = [float(v) for v in (stats.get("curve") or [])][-12:]
    wins = stats["wins"]
    losses = stats["losses"]
    fields = [
        f"الرصيد: {money(stats['balance'])}",
        f"الصافي: {signed_money(stats['net'])} من {money(stats['start_balance'])}",
        f"الصفقات: {code(stats['closed'])} مغلقة · {code(stats['open'])} مفتوحة",
        f"الفوز/الخسارة: {code(f'{wins} / {losses}')}",
        f"نسبة النجاح: {code(percent(stats['wins'], stats['closed']))}",
        f"مجموع {code('R')}: {code(signed(stats['total_r']) + 'R')}",
    ]
    if best:
        fields.append(
            f"أفضل صفقة: {signed_money(best.get('pnl') or 0.0)} ({name(best['symbol'])})"
        )
    if worst:
        fields.append(
            f"أسوأ صفقة: {signed_money(worst.get('pnl') or 0.0)} ({name(worst['symbol'])})"
        )
    if curve:
        fields.append(f"المنحنى: <code>{iso(sparkline(curve))}</code>")
    return block(
        "💰 <b>المحفظة الورقية</b>",
        fields,
        "<i>ورقي فقط — لا أوامر حقيقية</i>",
    )


def trades_message(trades: list[dict]) -> str:
    if not trades:
        return block("📜 <b>آخر الصفقات</b>", ["لا صفقات مغلقة بعد"], "<i>سيظهر أول إغلاق هنا</i>")
    fields = []
    for trade in trades:
        symbol = trade["symbol"]
        icon = "🟢" if (trade.get("pnl") or 0) > 0 else "🔴"
        fields.append(
            f"{icon} {name(symbol)} {SIDE.get(trade['direction'], trade['direction']).split()[-1]} — "
            f"{price(trade['entry'], symbol)} ← {price(trade['exit'], symbol)}"
        )
        fields.append(
            f"   {signed_money(trade.get('pnl') or 0.0)} · "
            f"{code(signed(trade.get('r') or 0.0) + 'R')} · "
            f"الرصيد {money(trade.get('balance_after') or 0.0)}"
        )
    return block("📜 <b>آخر الصفقات الورقية</b>", fields, "<i>الأحدث أولاً</i>")


def details_message(sig: dict, trade: dict | None) -> str:
    symbol = sig["symbol"]
    gap = code(
        f"{price_text(sig['gap_low'], symbol)} – {price_text(sig['gap_high'], symbol)}"
    )
    fields = [
        f"الاتجاه: {SIDE.get(sig['direction'], sig['direction'])}",
        f"الدخول: {price(sig['entry'], symbol)}",
        f"الوقف: {price(sig['stop'], symbol)}",
        f"الهدف: {price(sig['target'], symbol)}",
        f"المخاطرة: {price(sig.get('risk') or (sig['entry'] - sig['stop']), symbol)}",
        f"الفجوة: {gap}",
        f"{code('ATR')}: {price(sig.get('atr') or 0.0, symbol)}",
        f"الفجوة/التعبئة: {code(when(sig.get('gap_time')))} ← {code(when(sig.get('fill_time')))}",
    ]
    if trade:
        lot = format(float(trade["gold_lot"]), ".3f")
        status = "مفتوحة" if trade["status"] == "open" else "مغلقة"
        fields.append(
            f"الصفقة: {code('#' + str(trade['id']))} · {code(lot)} لوت · "
            f"مخاطرة {money(trade['risk_usd'])} · {status}"
        )
    return block(
        f"✅ <b>تفاصيل الإشارة — {name(symbol)}</b>",
        fields,
        f"<i>{code('H1 FVG')} · ورقي فقط</i>",
    )


def ignored_message(sig: dict) -> str:
    symbol = sig["symbol"]
    return block(
        f"📉 <b>تم تجاهل الإشارة — {name(symbol)}</b>",
        [
            f"الاتجاه: {SIDE.get(sig['direction'], sig['direction'])}",
            f"الدخول: {price(sig['entry'], symbol)}",
        ],
        "<i>لن تُفتح صفقة ورقية لهذه الإشارة</i>",
    )


def dismissed_note(outcome: str, symbol: str, direction: str, entry: float) -> str:
    """The one-line edit that marks an alert as handled."""
    head = "تم إغلاق الصفقة" if outcome == "closed" else "تم تجاهل الإشارة"
    return block(
        f"📉 <b>{head} — {name(symbol)}</b>",
        [
            f"الاتجاه: {SIDE.get(direction, direction)}",
            f"الدخول: {price(entry, symbol)}",
        ],
        f"<i>{'أُغلقت بسعر السوق' if outcome == 'closed' else 'بلا صفقة'}</i>",
    )


def scan_message(result: dict) -> str:
    new = result.get("new_signals")
    if new is None:
        new = len(result.get("signals") or [])
    closed = len(result.get("closed") or [])
    errors = result.get("errors") or []
    fields = [
        f"الوقت: {code(stamp(result.get('scan_at')))} برلين",
        f"المزوّد: {code(result.get('provider') or '—')}",
        f"إشارات جديدة: {code(new)}",
        f"صفقات مغلقة: {code(closed)}",
    ]
    for sig in result.get("signals") or []:
        symbol = sig["symbol"]
        fields.append(
            f"• {name(symbol)} — {SIDE.get(sig['direction'], sig['direction'])} — "
            f"{price(sig['entry'], symbol)}"
        )
    if errors:
        fields.append(f"الأخطاء: {code('; '.join(errors)[:180])}")
    return block(
        "📊 <b>نتيجة الفحص</b>",
        fields,
        f"<i>{code('H1 FVG')} · {code('2R')} · ورقي فقط</i>",
    )


def status_message(snapshot: dict) -> str:
    loop = snapshot.get("loop") or {}
    age = snapshot.get("newest_bar_age_seconds")
    age_text = f"{code(int(age) // 60)} دقيقة" if age else "—"
    fields = [
        f"المزوّد: {code(snapshot.get('provider') or '—')}",
        f"تلغرام: {'متصل ✅' if snapshot.get('telegram_configured') else 'غير مربوط ❌'}",
        f"آخر فحص: {code(stamp(snapshot.get('last_scan')))} برلين",
        f"دورات الفحص: {code(loop.get('scans', 0))}",
        f"عمر آخر شمعة: {age_text}",
        f"صفقات مفتوحة: {code(snapshot.get('paper_open', 0))}",
        f"الرصيد الورقي: {money(snapshot.get('paper_balance') or 0.0)}",
        f"آخر تحليل سوق: {code(stamp(snapshot.get('last_analysis')))} برلين",
    ]
    error = snapshot.get("last_error")
    note = f"<i>آخر خطأ: {code(str(error)[:180])}</i>" if error else "<i>لا أخطاء مسجلة</i>"
    return block("⚙️ <b>الحالة</b>", fields, note)
