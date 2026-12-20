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

TREND = {"up": "صاعد", "down": "هابط", "range": "عرضي"}

SIDE = {"buy": "شراء", "sell": "بيع"}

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


def admin_menu_keyboard() -> list[list[dict]]:
    """The owner's menu: the normal buttons plus the admin-only row(s)."""
    rows = list(menu_keyboard())
    rows.append(
        [
            {"text": "👥 المستخدمون", "callback_data": "adm:users"},
            {"text": "📡 السوق", "callback_data": "adm:market"},
        ]
    )
    rows.append(
        [
            {"text": "🧪 محاكاة", "callback_data": "adm:sim"},
            {"text": "🛠️ الصيانة", "callback_data": "adm:maint"},
            {"text": "📢 بث", "callback_data": "adm:broadcast"},
        ]
    )
    rows.append(
        [
            {"text": "📈 الأداء", "callback_data": "adm:perf"},
            {"text": "🩺 الصحة", "callback_data": "adm:health"},
        ]
    )
    return rows


def signal_keyboard(key: str) -> list[list[dict]]:
    return [
        [
            {"text": "✅ تفاصيل", "callback_data": f"sig:d:{key}"[:64]},
            {"text": "📉 تجاهل", "callback_data": f"sig:x:{key}"[:64]},
        ]
    ]


def admin_signal_keyboard(key: str) -> list[list[dict]]:
    """Extra row only the admin's copy of a signal carries."""
    return [[{"text": "🔒 إغلاق", "callback_data": f"adm:close:{key}"[:64]}]]


def _still_active(rec: dict) -> bool:
    """True when a record may receive alerts right now."""
    until = rec.get("until")
    if until in (None, ""):
        return True
    try:
        return float(until) > datetime.now(timezone.utc).timestamp()
    except (TypeError, ValueError):
        return False


def admin_users_keyboard(records: list[dict], admin_id: str | None = None) -> list[list[dict]]:
    """Subscription buttons per user: activate/renew 30 days, block, unblock."""
    rows: list[list[dict]] = []
    admin = str(admin_id if admin_id is not None else (os.environ.get("TELEGRAM_CHAT_ID", "") or ""))
    for rec in records[:10]:
        cid = str(rec.get("id") or "")
        if not cid or cid == admin:
            continue
        st = str(rec.get("status") or "pending")
        if st == "approved" and not _still_active(rec):
            st = "expired"
        row: list[dict] = []
        if st == "pending":
            row.append({"text": "✅ تفعيل 30 يوم", "callback_data": f"adm:approve:{cid}"[:64]})
            row.append({"text": "⛔ إيقاف", "callback_data": f"adm:block:{cid}"[:64]})
        elif st in ("approved", "expired"):
            row.append({"text": "🔄 تجديد 30", "callback_data": f"adm:renew:{cid}"[:64]})
            row.append({"text": "⛔ إيقاف", "callback_data": f"adm:block:{cid}"[:64]})
        else:
            row.append({"text": "↩️ رفع الإيقاف", "callback_data": f"adm:unblock:{cid}"[:64]})
        if row:
            rows.append(row)
    if not rows:
        rows.append([{"text": "🔄 تحديث", "callback_data": "adm:users"}])
    return rows


def admin_trades_keyboard(trades: list[dict]) -> list[list[dict]]:
    """Close-now buttons for open paper trades (admin-only message)."""
    rows: list[list[dict]] = []
    for trade in trades[:6]:
        symbol = trade.get("symbol") or "-"
        rows.append(
            [
                {
                    "text": f"🔒 إغلاق #{trade.get('id')} {symbol}"[:18],
                    "callback_data": f"adm:closet:{trade.get('id')}"[:64],
                }
            ]
        )
    rows.append([{"text": "🔄 تحديث", "callback_data": "adm:trades"}])
    return rows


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


DIRECTION_EN = {"buy": "Buy", "sell": "Sell"}
REASON_TP = {"target": "Tp1", "stop": "Sl", "manual": "Close"}
REASON_AR = {"target": "هدف", "stop": "وقف", "manual": "إغلاق يدوي"}


def price_plain(value: float, symbol: str) -> str:
    """A price as plain text (no <code>), for the LTR signal lines."""
    return escape(price_text(value, symbol))


def optional_targets(symbol: str, direction: str, entry: float, stop: float) -> tuple[float, float]:
    """Tp2 = 3R and Tp3 = 4R from the same risk distance as Tp1 (2R)."""
    risk = abs(float(entry) - float(stop))
    sign = 1.0 if str(direction).lower() == "buy" else -1.0
    decimals = DECIMALS.get(symbol, 2)
    return (
        round(float(entry) + sign * 3.0 * risk, decimals),
        round(float(entry) + sign * 4.0 * risk, decimals),
    )


def signal_lines(direction: str, symbol: str, now_price: float, tp1: float, tp2: float, tp3: float, stop: float) -> list[str]:
    """The five core lines of a signal, exactly in the owner's layout."""
    side = DIRECTION_EN.get(str(direction).lower(), str(direction))
    sym = escape(str(symbol))
    return [
        f"✅ {side} |{sym}| Now ({price_plain(now_price, symbol)})",
        f"✅ Tp1 : {price_plain(tp1, symbol)}",
        f"✅ Tp2 : {price_plain(tp2, symbol)}",
        f"✅ Tp3 : {price_plain(tp3, symbol)}",
        f"👎 Sl : {price_plain(stop, symbol)}",
    ]


def signal_note(tp1_note: bool = True) -> str:
    if tp1_note:
        return f"{iso('Tp2/Tp3')} إضافي — {iso('Tp1')} هو الرسمي"
    return f"{iso('Tp1')} هدف واحد · {iso('Sl')} وقف"


def _val(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def signal_message(sig, trade: dict | None = None, now_price: float | None = None) -> str:
    symbol = _val(sig, "symbol")
    direction = _val(sig, "direction")
    entry = float(_val(sig, "entry"))
    stop = float(_val(sig, "stop"))
    tp1 = _val(sig, "target")
    if tp1 is None:
        tp1 = _val(sig, "tp1")
    tp1 = float(tp1)
    tp2 = _val(sig, "tp2")
    tp3 = _val(sig, "tp3")
    calc2, calc3 = optional_targets(symbol, direction, entry, stop)
    tp2 = float(tp2) if tp2 else calc2
    tp3 = float(tp3) if tp3 else calc3
    now = float(now_price) if now_price is not None else entry
    lines = signal_lines(direction, symbol, now, tp1, tp2, tp3, stop)
    note = signal_note()
    if trade:
        note += f" · ورقي {iso('#' + str(trade['id']))}"
    else:
        note += f" · إشارة مكررة"
    return "\n".join(lines) + f"\n<i>{note}</i>"


def target_hits(trade: dict) -> tuple[bool, bool, bool]:
    """hit_tp1/2/3 from the record; older trades fall back to their reason/flags."""
    h1 = trade.get("hit_tp1")
    if h1 is None:
        h1 = bool(trade.get("hit1")) or trade.get("reason") == "target"
    h2 = trade.get("hit_tp2")
    if h2 is None:
        h2 = bool(trade.get("hit2"))
    h3 = bool(trade.get("hit_tp3"))
    return bool(h1), bool(h2), bool(h3)


def hit_labels(h1: bool, h2: bool, h3: bool) -> str:
    parts = [iso(label) for label, flag in (("Tp1", h1), ("Tp2", h2), ("Tp3", h3)) if flag]
    return " و".join(parts)


def close_result(trade: dict) -> tuple[str, str, str, str]:
    """(head icon, WIN/LOSS/FLAT, pnl icon, Arabic result sentence)."""
    pnl = float(trade.get("pnl") or 0.0)
    reason = str(trade.get("reason") or "")
    h1, h2, h3 = target_hits(trade)
    any_hit = h1 or h2 or h3
    labels = hit_labels(h1, h2, h3)
    if reason in ("stop", "be"):
        if any_hit:
            tail = "ثم ضرب الوقف" if reason == "stop" else "ثم ضرب الوقف عند الدخول"
            result = f"✅ تحقق {labels} {tail}"
        elif reason == "stop":
            result = "👎 انضرب الوقف — ما تحقق ولا هدف"
        else:
            result = "➖ خرجت عند الدخول — ما تحقق ولا هدف"
    elif reason == "target":
        result = f"✅ تحقق {labels}" if any_hit else "✅ ربح على الهدف"
    elif reason == "timeout":
        result = f"✅ تحقق {labels} · إغلاق على المهلة" if any_hit else "إغلاق على المهلة — ما تحقق ولا هدف"
    elif reason == "manual":
        result = f"✅ تحقق {labels} · إغلاق يدوي" if any_hit else "إغلاق يدوي — ما تحقق ولا هدف"
    else:
        result = f"✅ تحقق {labels}" if any_hit else "إغلاق بلا هدف"
    if any_hit:
        head, word, p_icon = "✅", "WIN", "✅"
    elif pnl < 0 or reason == "stop":
        head, word, p_icon = "👎", "LOSS", "👎"
    elif pnl > 0:
        head, word, p_icon = "✅", "WIN", "✅"
    else:
        head, word, p_icon = "➖", "FLAT", "➖"
    return head, word, p_icon, result


def notice(head: str, lines: list[str] | None = None, note: str | None = None) -> str:
    """One unified compact layout: header line, icon lines, optional italic note."""
    text = head
    for line in lines or []:
        text += "\n" + line
    if note:
        text += f"\n<i>{note}</i>"
    return text


def close_message(trade: dict, stats: dict | None = None) -> str:
    head, word, pnl_icon, result_text = close_result(trade)
    reason_key = trade.get("reason") or ""
    reason = REASON_TP.get(reason_key) or ("Close" if reason_key else "Close")
    symbol = trade["symbol"]
    exit_price = float(trade.get("exit") or 0.0)
    lines = [
        f"{head} {word} |{escape(str(symbol))}| {reason} ({price_plain(exit_price, symbol)})",
        f"✅ Entry : {price_plain(trade['entry'], symbol)}",
        f"✅ Exit : {price_plain(exit_price, symbol)}",
        f"{pnl_icon} Pnl : {signed_usd(trade.get('pnl') or 0.0)} $",
        f"{pnl_icon} R : {signed(trade.get('r') or 0.0)}R",
        f"✅ Balance : {usd(trade.get('balance_after') or 0.0)} $",
    ]
    note = result_text
    if stats:
        note += f" · نسبة النجاح: {code(percent(stats['wins'], stats['closed']))}"
    note += f" · {code('H1 FVG')}"
    return "\n".join(lines) + f"\n<i>{note}</i>"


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
        symbol = str(trade.get("symbol") or "-")
        icon = "🟢" if (trade.get("pnl") or 0) > 0 else "🔴"
        side_word = SIDE.get(trade.get("direction") or "", str(trade.get("direction") or "-"))
        side_word = side_word.split()[-1] if side_word.split() else "-"
        fields.append(
            f"{icon} {name(symbol)} {side_word} — "
            f"{price(trade.get('entry') or 0.0, symbol)} ← {price(trade.get('exit') or 0.0, symbol)}"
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
    skipped = int(result.get("skipped_target") or 0)
    fields = [
        f"الوقت: {code(stamp(result.get('scan_at')))} برلين",
        f"المزوّد: {code(result.get('provider') or '—')}",
        f"إشارات جديدة: {code(new)}",
        f"صفقات مغلقة: {code(closed)}",
    ]
    if skipped:
        fields.append(f"أُهملت (السعر عند الهدف): {code(skipped)}")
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
        f"تلغرام: {'متصل' if snapshot.get('telegram_configured') else 'غير مربوط'}",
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


# --------------------------------------------------------------------------- market read

READ_TF_AR = {"4h": "4س", "1h": "1س", "15m": "15د"}
READ_TREND = {"up": "صاعد", "down": "هابط", "range": "عرضي", None: "—"}

PAIR_ORDER = ("XAUUSD", "BTCUSD", "USDJPY", "GBPUSD", "US100")


def pct_bar(value: int) -> str:
    filled = max(0, min(10, int(round(float(value) / 10.0))))
    return "▰" * filled + "▱" * (10 - filled)


def market_keyboard(include_all: bool = True) -> list[list[dict]]:
    """Pairs in the fixed order, three per row, then the all-pairs button."""
    rows: list[list[dict]] = []
    for i in range(0, len(PAIR_ORDER), 3):
        rows.append(
            [
                {"text": sym, "callback_data": f"mkt:{sym}"}
                for sym in PAIR_ORDER[i : i + 3]
            ]
        )
    if include_all:
        rows.append([{"text": "🌐 كل الأزواج", "callback_data": "mkt:ALL"}])
    return rows


def _read_trends_line(pair: dict) -> str:
    """One timeframe per line, short label on the left, no emoji."""
    out = []
    for tf in ("4h", "1h", "15m"):
        label = READ_TF_AR[tf]
        word = READ_TREND.get((pair.get("trends") or {}).get(tf), "—")
        out.append(f"{iso(label)}: {word}")
    return "\n".join(out)


def _pct(value) -> str:
    return format(float(value or 0), ".1f") + "%"


def _market_state(pair: dict) -> tuple[str, str]:
    """A short status paragraph and the waiting plan, from the pair's own numbers."""
    above = bool(pair.get("above_ema200"))
    pos = float(pair.get("range_pos") or 0.5)
    side = (
        f"السعر فوق {code('EMA200')}"
        if above
        else f"السعر تحت {code('EMA200')}"
    )
    if pos >= 0.75:
        state = f"{side}، وقريب من المقاومة. شراء القمة دون تصحيح قد يحمل مخاطرة ارتداد."
        advice = f"انتظر إغلاق {iso('15د')} فوق المقاومة أو ارتداداً من الدعم."
    elif pos <= 0.25:
        state = f"{side}، وقريب من الدعم. البيع عند القاع دون تأكيد قد يحمل مخاطرة ارتداد."
        advice = f"انتظر شمعة تأكيد صاعدة على {iso('15د')} قبل الدخول."
    else:
        state = f"{side}، والسعر وسط النطاق بين الدعم والمقاومة. لا حسم للاتجاه بعد."
        advice = f"انتظر تأكيد الاتجاه على {iso('15د')}."
    return state, advice


DISCLAIMER = "<i>توافق الشموع؛ ليس احتمال ربح · ورقي فقط؛ النتائج غير مضمونة</i>"


def pair_market_blocks(p: dict, provider: str, stamp_text: str) -> list[str]:
    """One pair's read as separate blocks: icon heading, then the value below."""
    symbol = p["symbol"]
    bull = p.get("bullish_pct") or 0
    bear = p.get("bearish_pct")
    if bear is None:
        bear = 100 - float(bull)
    state, advice = _market_state(p)
    dist = float(p.get("ema200_dist_pct") or 0.0)
    sign = "+" if dist >= 0 else ""
    ema_state = "فوق المتوسط" if p.get("above_ema200") else "تحت المتوسط"
    return [
        f"📊 <b>قراءة السوق — {name(symbol)}</b>",
        f"💹 <b>السعر</b>\n{price(p['price'], symbol)}",
        f"🧭 <b>الاتجاه</b>\n{_read_trends_line(p)}",
        f"📈 <b>{code('EMA200')}</b>\n{ema_state} ({iso(sign + format(dist, '.2f') + '%')})",
        (
            f"🎯 <b>الدعم والمقاومة</b>\n"
            f"الدعم: {price(p['support'], symbol)}\n"
            f"المقاومة: {price(p['resistance'], symbol)}"
        ),
        (
            f"⚖️ <b>ميزان السيناريو</b>\n"
            f"صعود {iso(pct_bar(bull))} {iso(_pct(bull))}\n"
            f"هبوط {iso(pct_bar(bear))} {iso(_pct(bear))}"
        ),
        f"📝 <b>وضع السوق</b>\n{state}",
        f"⏳ <b>الخطة</b>\n{advice}",
        f"📡 <b>المصدر</b>\n{code(provider)} · {code(stamp_text)} برلين",
    ]


READ_TREND_ARROW = {
    "up": "صاعد ⬆️",
    "down": "هابط ⬇️",
    "range": "عرضي ➡️",
    None: "—",
}


def _read_trends_inline(pair: dict) -> str:
    """The legacy one-line trend: "4س هابط ⬇️ · 1س عرضي ➡️ · 15د هابط ⬇️"."""
    parts = []
    for tf in ("4h", "1h", "15m"):
        label = READ_TF_AR[tf]
        word = READ_TREND_ARROW.get((pair.get("trends") or {}).get(tf), "—")
        parts.append(f"{iso(label)} {word}")
    return " · ".join(parts)


def all_pairs_blocks(pairs: dict, provider: str, stamp_text: str) -> list[str]:
    """The legacy all-pairs lines: one line per pair, in the fixed order."""
    lines = []
    for sym in PAIR_ORDER:
        p = pairs.get(sym)
        if not p:
            continue
        lines.append(
            f"✅ {code(sym)} : {code(price_text(p['price'], sym))} · "
            f"{_read_trends_inline(p)} · صاعد {iso(str(p['bullish_pct']) + '%')}"
        )
    if not lines:
        lines = ["⚠️ لا بيانات متاحة الآن"]
    lines.append(f"✅ المصدر : {code(provider)} · {code(stamp_text)} برلين")
    return lines


def market_digest_from_read(data: dict) -> str:
    """The H1 digest rebuilt from a market_read() result (the same read_pair data).

    One block per pair in the fixed order: the pair, then a labelled line for
    the 1h trend, price, nearest support and nearest resistance, then the H1
    summary counts and the Berlin stamp in the closing line.
    """
    pairs = data.get("pairs") or {}
    rows: list[dict] = []
    for symbol in PAIR_ORDER:
        p = pairs.get(symbol)
        if not p:
            continue
        trends = p.get("trends") or {}
        trend = trends.get("1h") or trends.get("15m") or trends.get("4h") or "range"
        rows.append(
            {
                "symbol": symbol,
                "trend": trend,
                "price": p.get("price"),
                "support": p.get("support"),
                "resistance": p.get("resistance"),
                "at": p.get("at") or data.get("at"),
            }
        )
    return market_digest(rows)


def market_read_message(data: dict, pair: str | None = None) -> str:
    provider = data.get("provider") or "—"
    stamp_text = hhmm(data.get("at"))
    pairs = data.get("pairs") or {}
    if pair and pair in pairs:
        blocks = pair_market_blocks(pairs[pair], provider, stamp_text)
        return "\n\n".join(blocks) + f"\n\n{DISCLAIMER}"
    return market_digest_from_read(data)


# --------------------------------------------------------------------------- subscription, performance, monitoring


def expired_message(until=None) -> str:
    """Answer to a registered chat whose subscription has ended."""
    fields = []
    if until:
        fields.append(f"انتهى: {code(stamp(until))} برلين")
    fields.append("التجديد من الأدمن")
    return block(
        "🔒 <b>انتهى الاشتراك</b>",
        fields,
        "<i>ما عاد يوصلك إشارات قبل التجديد</i>",
    )


STATUS_WORD = {
    "ok": "طبيعي",
    "stale": "متأخر",
    "degraded": "فيه أخطاء",
    "starting": "يبدأ",
    "maintenance": "صيانة",
}

MONITOR_FIELDS = {
    "last_run": "فحص المسح",
    "last_strategy": "الاستراتيجيات",
    "last_poll": "اتصال تلغرام",
}

MONITOR_ERRORS = {
    "last_error": "خطأ المسح",
    "last_strategy_error": "خطأ الاستراتيجيات",
    "poll_error": "خطأ تلغرام",
}


def _error_lines(state: dict, result: dict) -> list[str]:
    lines = []
    for key in result.get("errors") or []:
        raw = " ".join(str(state.get(key) or "").split())[:60]
        lines.append(f"{MONITOR_ERRORS.get(key, 'خطأ')}: {code(raw or '—')}")
    return lines


def monitor_alert(result: dict, state: dict | None = None, recovered: bool = False, at=None) -> str:
    """The owner alert: one when a loop breaks, one when it is back."""
    state = state or {}
    fields = [f"الحالة: {code(result.get('status') or '—')}"]
    if not recovered:
        late = [MONITOR_FIELDS.get(k, k) for k in result.get("missing") or []]
        if late:
            fields.append("متأخر: " + " · ".join(late))
        fields.extend(_error_lines(state, result))
    if at:
        fields.append(f"الوقت: {code(stamp(at))} برلين")
    if recovered:
        return block("✅ <b>البوت رجع طبيعي</b>", fields, "<i>تنبيه تلقائي — كل الحلقات شغالة</i>")
    return block("🩺 <b>تعطل جزء من البوت</b>", fields, "<i>تنبيه تلقائي — رح يوصلك لما ترجع</i>")


def health_message(result: dict, state: dict | None = None, at=None) -> str:
    """Admin-only engine health screen."""
    state = state or {}
    word = STATUS_WORD.get(result.get("status") or "", "—")
    fields = [f"المحرك: {word}"]
    for field, label in MONITOR_FIELDS.items():
        value = state.get(field)
        fields.append(f"{label}: {code(stamp(value)) if value else '—'}")
    late = [MONITOR_FIELDS.get(k, k) for k in result.get("missing") or []]
    if late:
        fields.append("متأخر: " + " · ".join(late))
    error_lines = _error_lines(state, result)
    fields.extend(error_lines or ["الأخطاء: لا شيء"])
    if at:
        fields.append(f"الوقت: {code(stamp(at))} برلين")
    return block("🩺 <b>صحة البوت</b>", fields, f"<i>خاص بالأدمن · فحص كل {iso('5')} دقائق</i>")


def performance_message(books: list[dict]) -> str:
    """Admin-only performance: balance, trades, win rate, total R, 24-point curve."""
    fields: list[str] = []
    for book in books:
        raw_name = str(book.get("name") or book.get("id") or "-")
        if any(ch.isascii() and ch.isalnum() for ch in raw_name):
            name_text = iso(raw_name)
        else:
            name_text = escape(raw_name)
        if fields:
            fields.append("")
        fields.append(f"🔹 <b>{name_text}</b> {code(book.get('id') or '')}")
        fields.append(f"الرصيد: {money(book.get('balance') or 0.0)}")
        fields.append(
            f"الصفقات: {code(book.get('closed') or 0)} مغلقة · {code(book.get('open') or 0)} مفتوحة"
        )
        fields.append(
            f"نسبة الربح: {code(percent(book.get('wins') or 0, book.get('closed') or 0))}"
        )
        fields.append(f"مجموع {code('R')}: {code(signed(book.get('total_r') or 0.0) + 'R')}")
        curve = [float(v) for v in (book.get("curve") or [])][-24:]
        curve_text = f"<code>{iso(sparkline(curve))}</code>" if len(curve) > 1 else "—"
        fields.append(f"المنحنى: {curve_text}")
    if not fields:
        fields = ["لا محافظ"]
    return block("📈 <b>أداء المحافظ</b>", fields, f"<i>آخر {iso('24')} رصيداً لكل محفظة · خاص بالأدمن</i>")


# --------------------------------------------------------------------------- subscriber club


def members_keyboard() -> list[list[dict]]:
    """The subscriber menu: market, my signals, my wallet, membership, sessions."""
    return [
        [
            {"text": "📊 السوق", "callback_data": "menu:market"},
            {"text": "📡 صفقاتي", "callback_data": "menu:signals"},
        ],
        [
            {"text": "💰 محفظتي", "callback_data": "menu:wallet"},
            {"text": "🔑 اشتراكي", "callback_data": "menu:membership"},
        ],
        [{"text": "🗓 جلسة الذهب", "callback_data": "menu:sessions"}],
    ]


def members_welcome(balance: float, pending: bool = False, chat_id=None) -> str:
    """Welcome / pending reply for a subscriber, with their starting balance."""
    fields = [
        f"رصيدك الافتراضي: {money(balance)}",
        f"رأس المال عند البداية: {money(1000)}",
        "",
        "📡 تابع إشارات الدخول والوقف من «صفقاتي»",
        f"🎯 تُحسب النتيجة عند الهدف الأول {iso('Tp1')} فقط",
        "الأهداف الإضافية اختيارية ولا تغيّر رصيدك",
        "",
        "📒 بعد الإغلاق تشوف الحركة والأثر بالدولار",
    ]
    if pending:
        fields += ["", "⏳ طلبك بانتظار موافقة الإدارة"]
        if chat_id:
            fields.append(f"رقمك: {code(chat_id)}")
    return block(
        "👋 <b>أهلاً فيك في بوت الإشارات</b>",
        fields,
        "<i>محاكاة تعليمية. لا إيداع ولا سحب ولا ربح مضمون.</i>",
    )


def membership_message(chat_id, state_word: str, until=None) -> str:
    fields = [f"الرقم: {code(chat_id)}", f"الحالة: {state_word}"]
    if until:
        fields.append(f"الانتهاء: {code(stamp(until))} برلين")
    return block("🔑 <b>اشتراكك</b>", fields, "<i>للتجديد راسل الأدمن</i>")


def expired_message(until=None) -> str:
    """Answer to a registered chat whose subscription has ended."""
    fields = []
    if until:
        fields.append(f"انتهى: {code(stamp(until))} برلين")
    fields.append("التجديد من الأدمن")
    return block(
        "🔒 <b>انتهى الاشتراك</b>",
        fields,
        "<i>ما عاد يوصلك إشارات قبل التجديد</i>",
    )


def wallet_message(stats: dict) -> str:
    fields = [
        f"رصيدك: {money(stats['balance'])}",
        f"نتيجتك: {signed_money(stats['net'])}",
        f"الصفقات المحسومة: {code(stats['closed'])}",
        f"الفوز/الخسارة: {code(str(stats['wins']) + ' / ' + str(stats['losses']))}",
        f"نسبة النجاح: {code(percent(stats['wins'], stats['closed']))}",
        f"المفتوحة: {code(stats['open'])}",
    ]
    return block(
        "📒 <b>محفظتي الافتراضية</b>",
        fields,
        f"<i>البداية {money(1000)} — تُحسب النتيجة عند الهدف الأول {iso('Tp1')} مرة واحدة.</i>",
    )


def signals_keyboard(page: int, has_prev: bool, has_next: bool) -> list[list[dict]]:
    row = []
    if has_prev:
        row.append({"text": "السابق", "callback_data": f"feed:{max(0, page - 1)}"})
    if has_next:
        row.append({"text": "التالي", "callback_data": f"feed:{page + 1}"})
    return [row] if row else []


def signals_list_message(cards: list[str], admin: bool = False) -> str:
    """A page of member cards (or the owner's feed), each card already complete."""
    title = "📡 <b>المفتوحة وآخر الإغلاقات</b>" if admin else "📡 <b>صفقاتي</b>"
    if not cards:
        return block(title, ["لا توجد إشارات بعد"], "<i>تظهر هنا الإشارات التي وصلتك</i>")
    return title + "\n\n" + "\n\n".join(cards)


def sessions_message(info: dict) -> str:
    fields = [
        f"الوقت: {code(info.get('now_local') or '—')} برلين",
        f"السوق: {info.get('state_word') or '—'}",
    ]
    if info.get("reopen_local"):
        fields.append(f"العودة المتوقعة: {code(info['reopen_local'])} برلين")
    for label in ("طوكيو", "لندن", "نيويورك"):
        fields.append(f"{label}: {code((info.get('clocks') or {}).get(label, '—'))}")
    return block(
        "🗓 <b>جلسة الذهب</b>",
        fields,
        "<i>توقيت استرشادي وفق جدول OANDA. قد تختلف العطل وساعات الوسيط.</i>",
    )
