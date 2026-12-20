"""Telegram commands, admin controls and inline buttons.

Multi-user: the owner chat (TELEGRAM_CHAT_ID, or the first private chat that
sends /start when that is unset) is admin for good. Any other private chat that
sends /start is registered as pending and gets one short auto reply; the admin
approves or blocks it with /approve, /block or /unblock in Telegram (there is no
admin web page).
Approved chats can use every bot command; pending and blocked chats never get
alerts, and blocked chats get no reply at all. Every button press is
acknowledged with answerCallbackQuery so the client's spinner clears.
"""

from __future__ import annotations

import os
import re
import time
from html import escape

import messages
import monitor
import paper
import portfolio
import runner
import store
import stratbooks
import strategy_messages
import telegram
import users

PENDING_TEXT = "⏳ طلبك وصل — بانتظار موافقة الأدمن"
MAINTENANCE_TEXT = "🛠️ البوت تحت الصيانة حاليًا — جرّب بعد قليل"

COMMANDS = {
    "/start": "menu",
    "/menu": "menu",
    "/help": "menu",
    "/scan": "scan",
    "/market": "market",
    "/سوق": "market",
    "/balance": "balance",
    "/paper": "balance",
    "/trades": "trades",
    "/strategies": "strategies",
    "/status": "status",
    "/performance": "performance",
    "/perf": "performance",
    "/wallet": "wallet",
    "/محفظتي": "wallet",
    "/signals": "signals",
    "/صفقاتي": "signals",
    "/membership": "membership",
    "/اشتراكي": "membership",
    "/sessions": "sessions",
    "/جلسة": "sessions",
}

MEMBER_COMMANDS = {
    "/start": "menu",
    "/menu": "menu",
    "/help": "menu",
    "/market": "market",
    "/سوق": "market",
    "/wallet": "wallet",
    "/محفظتي": "wallet",
    "/signals": "signals",
    "/صفقاتي": "signals",
    "/membership": "membership",
    "/اشتراكي": "membership",
    "/sessions": "sessions",
    "/جلسة": "sessions",
}

MEMBER_STATES = {
    "admin": "أدمن",
    "approved": "فعّال",
    "expired": "منتهي",
    "pending": "بانتظار الموافقة",
}

ADMIN_COMMANDS = (
    "/grant",
    "/health",
    "/users",
    "/name",
    "/اسم",
    "/approve",
    "/block",
    "/unblock",
    "/say",
    "/broadcast",
    "/maintenance",
    "/maint",
    "/require_channel",
    "/sim",
)


def maintenance_on() -> bool:
    """Whether the admin has paused alerts and scanning."""
    try:
        return bool(store.kv_get("maintenance"))
    except Exception:  # noqa: BLE001
        return False


def set_maintenance(on: bool) -> None:
    store.kv_set("maintenance", bool(on))
    if not on:
        store.kv_set("maintenance_off_at", store.now_iso())


def required_channel() -> str | None:
    """The channel users must join, or None when the option is off."""
    return telegram.required_channel()


def channel_link(channel: str) -> str:
    ch = str(channel or "").strip()
    if ch.startswith("@"):
        return f"https://t.me/{ch[1:]}"
    return ""


def subscription_message(channel: str) -> str:
    link = channel_link(channel)
    fields = [f"القناة: {messages.code(channel)}"]
    if link:
        fields.append(f"الرابط: {messages.iso(link)}")
    return messages.block(
        "📢 <b>الاشتراك مطلوب</b>",
        fields,
        f"<i>اشترك بالقناة ثم أرسل {messages.code('/start')}</i>",
    )


def _subscribed(chat_id, channel: str) -> bool:
    ok, _detail = telegram.get_chat_member(channel, chat_id)
    try:
        users.set_subscription(chat_id, ok)
    except Exception:  # noqa: BLE001
        pass
    return ok


def _broadcast_targets() -> list[str]:
    """Approved users other than the admin, filtered by the channel if required."""
    admin = users.admin_id()
    targets = [cid for cid in users.approved_ids() if str(cid) != str(admin)]
    channel = required_channel()
    if channel:
        targets = [cid for cid in targets if telegram.subscribed_to_channel(cid, channel)]
    return targets


def broadcast_text(text: str, chat_id=None) -> str:
    """Admin broadcast: send one message to every approved user and report the count."""
    admin = users.admin_id()
    body = escape(str(text or "").strip())
    if not body:
        telegram.send(
            messages.block(
                "⚠️ <b>نص البث فاضي</b>",
                [f"الاستخدام: {messages.code('/say النص')}"],
                "<i>اكتب النص بعد الأمر</i>",
            ),
            chat_id=chat_id or admin,
        )
        return "broadcast_usage"
    sent_count = 0
    for target in _broadcast_targets():
        ok, _detail = telegram.send(body, chat_id=target)
        if ok:
            sent_count += 1
    telegram.send(
        messages.block(
            "📣 <b>تم إرسال البث</b>",
            [f"المستلمون: {messages.code(sent_count)}"],
            "<i>للمستخدمين المعتمدين فقط</i>",
        ),
        chat_id=chat_id or admin,
    )
    return "broadcast"


def _private(chat: dict) -> bool:
    """A private chat; a missing type counts as private (tests, odd clients)."""
    return str(chat.get("type") or "private") == "private"


def _chat_id(chat: dict | None) -> str:
    return str((chat or {}).get("id") or "").strip()


def _own_chat(chat: dict | None) -> bool:
    chat = chat or {}
    return telegram.claim_chat(chat.get("id"), _private(chat))


def _log_entry(key: str) -> dict | None:
    for entry in reversed(store.load().get("log") or []):
        if entry.get("key") == key:
            return entry
    return None


# --------------------------------------------------------------------------- actions


def menu_keys(chat_id=None) -> list[list[dict]]:
    """The owner gets the admin menu; a subscriber gets the club menu."""
    if users.is_admin(chat_id):
        return messages.admin_menu_keyboard()
    return messages.members_keyboard()


def pending_message(chat_id=None) -> str:
    return messages.members_welcome(portfolio.START, pending=True, chat_id=chat_id)


def action_menu(chat_id=None) -> str:
    if users.is_admin(chat_id):
        telegram.send(messages.welcome(), keyboard=messages.admin_menu_keyboard(), chat_id=chat_id)
    else:
        telegram.send(
            messages.members_welcome(portfolio.balance(chat_id), chat_id=chat_id),
            keyboard=messages.members_keyboard(),
            chat_id=chat_id,
        )
    return "menu"


def action_scan(chat_id=None) -> str:
    result = runner.scan_once()
    telegram.send(messages.scan_message(result), chat_id=chat_id)
    return "scan"


def action_market(chat_id=None, symbol: str | None = None) -> str:
    """A pair button opens that pair's read; السوق / /market opens the H1 digest."""
    if symbol and symbol != "ALL":
        data = runner.market_read(symbol=symbol)
        telegram.send(
            messages.market_read_message(data, symbol),
            keyboard=messages.market_keyboard(),
            chat_id=chat_id,
        )
        return "market"
    data = runner.market_read()
    telegram.send(
        messages.market_read_message(data, None),
        keyboard=messages.market_keyboard(include_all=False),
        chat_id=chat_id,
    )
    return "market"


def action_balance(chat_id=None) -> str:
    telegram.send(messages.balance_message(paper.stats(paper.load())), chat_id=chat_id)
    return "balance"


def action_trades(chat_id=None) -> str:
    book = paper.load()
    keyboard = None
    if users.is_admin(chat_id):
        keyboard = messages.admin_trades_keyboard(paper.open_trades(book))
    telegram.send(
        messages.trades_message(paper.last_trades(book, 10)),
        keyboard=keyboard,
        chat_id=chat_id,
    )
    return "trades"


def action_strategies(chat_id=None) -> str:
    books = [stratbooks.summary(bid, 5) for bid in stratbooks.BOOK_IDS]
    telegram.send(strategy_messages.strategies_message(books), chat_id=chat_id)
    return "strategies"


def action_status(chat_id=None) -> str:
    telegram.send(messages.status_message(runner.status_snapshot()), chat_id=chat_id)
    return "status"


def action_wallet(chat_id=None) -> str:
    telegram.send(messages.wallet_message(portfolio.stats(chat_id)), chat_id=chat_id)
    return "wallet"


def action_membership(chat_id=None) -> str:
    rec = users.get(chat_id) or {}
    word = MEMBER_STATES.get(users.status(chat_id), "—")
    telegram.send(
        messages.membership_message(chat_id, word, users.until_of(rec)), chat_id=chat_id
    )
    return "membership"


def action_sessions(chat_id=None) -> str:
    telegram.send(messages.sessions_message(monitor.session_info()), chat_id=chat_id)
    return "sessions"


def action_signals(chat_id=None, page: int = 0) -> str:
    admin = users.is_admin(chat_id)
    data = portfolio.admin_feed(page) if admin else portfolio.history(chat_id, page)
    cards = []
    for item in data["items"]:
        sig = item["signal"]
        res = item["result"]
        if res is not None:
            cards.append(
                portfolio.public_card(
                    sig,
                    "close",
                    result=res,
                    balance_after=None if admin else portfolio.balance(chat_id),
                    settled_now=False,
                )
            )
        else:
            cards.append(portfolio.public_card(sig, "open"))
    telegram.send(
        messages.signals_list_message(cards, admin=admin),
        keyboard=messages.signals_keyboard(data["page"], data["has_prev"], data["has_next"])
        or None,
        chat_id=chat_id,
    )
    return "signals"


def performance_books() -> list[dict]:
    """The main H1 book and every strategy book, shaped for the perf screen."""
    main = paper.stats(paper.load())
    out = [
        {
            "id": "H1",
            "name": "H1 FVG",
            "balance": main["balance"],
            "closed": main["closed"],
            "open": main["open"],
            "wins": main["wins"],
            "total_r": main["total_r"],
            "curve": main["curve"][-24:],
        }
    ]
    for bid in stratbooks.BOOK_IDS:
        st = stratbooks.stats(stratbooks.load(bid))
        out.append(
            {
                "id": bid,
                "name": stratbooks.BOOKS[bid]["name"],
                "balance": st["balance"],
                "closed": st["closed"],
                "open": st["open"],
                "wins": st["wins"],
                "total_r": st["total_r"],
                "curve": st["curve"][-24:],
            }
        )
    return out


def _admin_only(chat_id=None) -> str:
    telegram.send(
        messages.block(
            "🔒 <b>خاص بالأدمن</b>",
            ["هذه الشاشة للإدارة فقط"],
            "<i>استخدم أزرارك</i>",
        ),
        chat_id=chat_id,
    )
    return "admin_only"


def performance_members() -> list[dict]:
    """Active subscribers with their admin name and club wallet, for /performance."""
    out: list[dict] = []
    admin = users.admin_id()
    for cid in users.approved_ids():
        if str(cid) == str(admin):
            continue
        rec = users.get(cid) or {}
        if rec.get("sim"):
            continue
        st = portfolio.stats(cid)
        out.append(
            {
                "id": str(cid),
                "label": users.label_of(rec) or "-",
                "balance": st["balance"],
                "closed": st["closed"],
                "wins": st["wins"],
            }
        )
    return out


def action_performance(chat_id=None) -> str:
    if not users.is_admin(chat_id):
        return _admin_only(chat_id)
    telegram.send(messages.performance_message(performance_books()), chat_id=chat_id)
    members = performance_members()
    if members:
        telegram.send(members_message(members), chat_id=chat_id)
    return "performance"


def action_health(chat_id=None) -> str:
    if not users.is_admin(chat_id):
        return _admin_only(chat_id)
    state = monitor.loop_state()
    result = monitor.check(state)
    telegram.send(
        messages.health_message(result, state, at=store.now_iso()), chat_id=chat_id
    )
    return "health"


ACTIONS = {
    "menu": action_menu,
    "scan": action_scan,
    "market": action_market,
    "balance": action_balance,
    "trades": action_trades,
    "strategies": action_strategies,
    "status": action_status,
    "performance": action_performance,
    "wallet": action_wallet,
    "signals": action_signals,
    "membership": action_membership,
    "sessions": action_sessions,
}


def signal_details(key: str, chat_id=None) -> str:
    entry = _log_entry(key)
    if not entry:
        telegram.send("⚠️ هذه الإشارة غير موجودة في السجل", chat_id=chat_id)
        return "details_missing"
    trade = paper.by_key(paper.load(), key)
    telegram.send(messages.details_message(entry, trade), chat_id=chat_id)
    return "details"


def signal_dismiss(key: str, message_id: int | None = None, chat_id=None) -> str:
    book = paper.load()
    trade = paper.by_key(book, key)
    entry = _log_entry(key) or {}
    if trade and trade.get("status") == "open":
        prices = store.load().get("last_prices") or {}
        exit_price = float(prices.get(trade["symbol"]) or trade["entry"])
        paper.close_at_market(book, trade, exit_price)
        paper.save(book)
        portfolio.update_signal(
            "H1", trade, "close", messages.close_message(trade, paper.stats(book))
        )
        outcome = "closed"
    else:
        state = store.load()
        ignored = set(state.get("ignored") or [])
        ignored.add(key)
        state["ignored"] = sorted(ignored)[-500:]
        store.save(state)
        blank = {"symbol": "-", "direction": "-", "entry": 0.0}
        telegram.send(messages.ignored_message(entry or blank), chat_id=chat_id)
        outcome = "ignored"

    if message_id:
        symbol = entry.get("symbol") or (trade or {}).get("symbol") or "-"
        direction = entry.get("direction") or (trade or {}).get("direction") or "-"
        entry_price = float(entry.get("entry") or (trade or {}).get("entry") or 0.0)
        note = messages.dismissed_note(outcome, symbol, direction, entry_price)
        if chat_id and str(chat_id) != str(telegram.owner_chat()):
            telegram.edit(message_id, note, [], chat_id=chat_id)
        else:
            telegram.edit(message_id, note, [])
    return outcome


# --------------------------------------------------------------------------- admin


def _safe(text) -> str:
    raw = str(text)
    if re.search(r"[A-Za-z0-9]", raw):
        return messages.iso(raw)
    return escape(raw)


def _safe_text(value, limit: int = 40) -> str:
    """A person's own text: trimmed, HTML-escaped, Latin tokens isolated."""
    raw = " ".join(str(value or "").split()).strip()[:limit]
    if not raw:
        return raw
    if any(ch.isascii() and ch.isalnum() for ch in raw):
        return messages.iso(raw)
    return escape(raw)


def new_request_message(rec: dict) -> str:
    """Admin notice for a new /start: who asks, their handle and id."""
    rec = rec or {}
    cid = str(rec.get("id") or "")
    tg_name = " ".join(str(rec.get("name") or "").split())[:24]
    label = " ".join(str(rec.get("label") or "").split())[:24]
    shown = _safe_text(label or tg_name, 24) or "-"
    fields = [f"الاسم: {shown}"]
    if label and tg_name and label != tg_name:
        fields.append(f"بالتليغرام: {_safe_text(tg_name, 24)}")
    note = " ".join(str(rec.get("note") or "").split())[:60]
    if note:
        fields.append(f"ملاحظة: {_safe_text(note, 60)}")
    uname = str(rec.get("username") or "").strip().lstrip("@")
    fields.append(f"اليوزر: {messages.iso('@' + uname)}" if uname else "اليوزر: —")
    fields.append(f"الآي دي: {messages.code(cid)}")
    return messages.block(
        "👤 <b>طلب اشتراك جديد</b>",
        fields,
        f"<i>فعّله {messages.iso('30')} يوم أو احظره من الأزرار</i>",
    )


def name_prompt_message(target, current: str | None = None) -> str:
    """Ask the admin for the name of one user (after the name button)."""
    fields = [f"المستخدم: {messages.code(target)}"]
    if current:
        fields.append(f"الاسم الحالي: {_safe_text(current, 40)}")
    fields.append("أرسل الاسم الجديد في رسالة واحدة")
    fields.append(f"مع ملاحظة اختيارية: {messages.code('الاسم | ملاحظة')}")
    return messages.block(
        "✏️ <b>اسم المستخدم</b>",
        fields,
        f"<i>للإلغاء {messages.code('/cancel')}</i>",
    )


def named_message(rec: dict, cleared: bool = False) -> str:
    """Confirmation after /name or the name button."""
    rec = rec or {}
    cid = str(rec.get("id") or "")
    label = " ".join(str(rec.get("label") or "").split())
    fields = [f"المستخدم: {messages.code(cid)}"]
    if cleared or not label:
        fields.append("الاسم: رجع اسم التليغرام")
    else:
        fields.append(f"الاسم: {_safe_text(label, 40)}")
    note = " ".join(str(rec.get("note") or "").split())
    if note:
        fields.append(f"ملاحظة: {_safe_text(note, 60)}")
    return messages.block(
        "✅ <b>تم حفظ الاسم</b>",
        fields,
        "<i>يظهر بجانب المعرّف في قائمة المستخدمين</i>",
    )


def name_usage_message() -> str:
    """How to use /name."""
    return messages.block(
        "⚠️ <b>أمر الاسم</b>",
        [
            f"الاستخدام: {messages.code('/name ID الاسم')}",
            f"مع ملاحظة اختيارية: {messages.code('/name ID الاسم | ملاحظة')}",
            "أو اضغط زر الاسم في قائمة المستخدمين ثم أرسل الاسم",
        ],
        f"<i>مثال: {messages.code('/name 123456789 أبو علي')}</i>",
    )


def name_not_found_message(target) -> str:
    return messages.block(
        "⚠️ <b>المستخدم غير موجود</b>",
        [f"المعرّف: {messages.code(target)}"],
        "<i>انسخ المعرّف من قائمة المستخدمين</i>",
    )


def cancelled_message() -> str:
    return messages.block(
        "✖️ <b>تم الإلغاء</b>",
        ["ما تغيّر شيء"],
        "<i>أكمل من الأزرار</i>",
    )


def members_message(members: list[dict]) -> str:
    """The /performance member card: each active subscriber by name and wallet."""
    fields: list[str] = []
    for member in members:
        label = _safe_text(member.get("label") or member.get("name") or "-", 24) or "-"
        fields.append(
            f"• {label} — {messages.money(member.get('balance') or 0.0)} · "
            f"{messages.code(member.get('closed') or 0)} مغلقة"
        )
    if not fields:
        fields = ["لا مشتركين"]
    return messages.block(
        "👥 <b>المشتركون</b>",
        fields,
        "<i>المشتركون الفعّالون فقط · خاص بالأدمن</i>",
    )


STATUS_LABEL = {
    "pending": "بانتظار الموافقة",
    "approved": "فعّال",
    "expired": "منتهي",
    "blocked": "موقوف",
    "admin": "أدمن",
}


def users_keyboard() -> list[list[dict]]:
    """The /users keyboard plus a name button on every user's row."""
    rows = messages.admin_users_keyboard(users.listing(), users.admin_id())
    out: list[list[dict]] = []
    covered: set[str] = set()
    for row in rows:
        cid = ""
        for button in row:
            data = str(button.get("callback_data") or "")
            parts = data.split(":")
            if len(parts) >= 3 and parts[1] in ("approve", "renew", "block", "unblock"):
                cid = parts[2]
                break
        if cid:
            covered.add(cid)
            row = list(row) + [
                {"text": "✏️ اسم", "callback_data": f"adm:name:{cid}"[:64]}
            ]
        out.append(row)
    admin = users.admin_id()
    if admin and admin not in covered:
        out.append([{"text": "✏️ اسم", "callback_data": f"adm:name:{admin}"[:64]}])
    return out


def _user_lines(rec: dict) -> list[str]:
    """Who and their id, their subscription state, admin name and note."""
    tg_name = " ".join(str(rec.get("name") or "").split())[:16]
    label_raw = " ".join(str(rec.get("label") or "").split())[:24]
    shown = label_raw or tg_name or "-"
    name = _safe(shown)
    cid = str(rec.get("id") or "")
    tags = []
    if cid == users.admin_id():
        tags.append("أدمن")
    elif rec.get("sim"):
        tags.append("تجريبي")
    uname = str(rec.get("username") or "").strip()[:20]
    handle = f" {messages.iso('@' + uname)}" if uname else ""
    suffix = f" ({'، '.join(tags)})" if tags else ""
    st = "admin" if cid == users.admin_id() else users.effective(rec)
    until = users.until_of(rec)
    if st == "approved" and until:
        status = f"{STATUS_LABEL[st]} حتى {messages.code(messages.stamp(until))}"
    elif st == "expired" and until:
        status = f"{STATUS_LABEL[st]} {messages.code(messages.stamp(until))}"
    else:
        status = STATUS_LABEL.get(st, "—")
    lines = [
        f"• {name}{handle}{suffix} — {messages.code(cid)}",
        f"   {status}",
    ]
    if label_raw and tg_name and label_raw != tg_name:
        lines.append(f"   تليغرام: {_safe(tg_name)}")
    note = " ".join(str(rec.get("note") or "").split())[:60]
    if note:
        lines.append(f"   ملاحظة: {_safe(note)}")
    return lines


def users_message() -> str:
    records = sorted(users.listing(), key=lambda r: str(r.get("first_seen") or ""))
    groups: dict[str, list[dict]] = {"pending": [], "approved": [], "expired": [], "blocked": []}
    for rec in records:
        cid = str(rec.get("id") or "")
        st = "approved" if cid == users.admin_id() else users.effective(rec)
        if st not in groups:
            st = "pending"
        groups[st].append(rec)
    fields: list[str] = []
    for key, title in (
        ("pending", "المنتظرون"),
        ("approved", "الفعّالون"),
        ("expired", "المنتهون"),
        ("blocked", "الموقوفون"),
    ):
        if fields:
            fields.append("")
        fields.append(f"{title}: {messages.code(len(groups[key]))}")
        if not groups[key]:
            fields.append("• لا أحد")
        for rec in groups[key]:
            fields.extend(_user_lines(rec))
    return messages.block(
        "👥 <b>مستخدمو البوت</b>",
        fields,
        f"<i>للتفعيل {messages.code('/approve ID')} أو {messages.code('/grant ID 30')}</i>",
    )


def sim_messages() -> list[str]:
    """The ordered demo messages of a full trade scenario (win and stop)."""
    out: list[str] = []
    entry, stop = 3657.90, 3667.81
    risk = abs(entry - stop)
    trade = {
        "id": 9001,
        "symbol": "XAUUSD",
        "direction": "sell",
        "entry": entry,
        "stop": stop,
        "tp1": round(entry - 2 * risk, 2),
        "tp2": round(entry - 3 * risk, 2),
        "tp3": round(entry - 4 * risk, 2),
        "gold_lot": 0.03,
        "risk_usd": 10.0,
        "stop_now": stop,
        "hit1": False,
        "hit2": False,
    }
    out.append(strategy_messages.strategy_open_message("SIM", trade, now_price=entry))
    out.append(strategy_messages.strategy_tp_message("SIM", trade, 1))
    trade["hit1"] = True
    trade["hit2"] = True
    trade["stop_now"] = entry
    out.append(strategy_messages.strategy_tp_message("SIM", trade, 2))
    closed = dict(
        trade,
        exit=trade["tp3"],
        pnl=31.0,
        r=3.1,
        balance_after=1031.0,
        reason="target",
        result="win",
    )
    out.append(
        strategy_messages.strategy_close_message("SIM", closed, {"wins": 1, "closed": 1})
    )
    entry2, stop2 = 3631.04, 3626.31
    risk2 = abs(entry2 - stop2)
    trade2 = {
        "id": 9002,
        "symbol": "XAUUSD",
        "direction": "buy",
        "entry": entry2,
        "stop": stop2,
        "tp1": round(entry2 + 2 * risk2, 2),
        "tp2": round(entry2 + 3 * risk2, 2),
        "tp3": round(entry2 + 4 * risk2, 2),
        "gold_lot": 0.03,
        "risk_usd": 10.0,
        "stop_now": stop2,
        "hit1": False,
        "hit2": False,
    }
    out.append(strategy_messages.strategy_open_message("SIM", trade2, now_price=entry2))
    closed2 = dict(
        trade2,
        exit=stop2,
        pnl=-10.0,
        r=-1.0,
        balance_after=1021.0,
        reason="stop",
        result="loss",
    )
    out.append(
        strategy_messages.strategy_close_message("SIM", closed2, {"wins": 1, "closed": 2})
    )
    return out


def run_sim(label: str, chat_id=None) -> str:
    """Create a trial account and send the admin the whole scenario in order."""
    label = str(label or "").strip()
    admin_chat = chat_id or users.admin_id()
    if not label:
        telegram.send(
            messages.block(
                "⚠️ <b>ناقص اسم المحاكاة</b>",
                [f"الاستخدام: {messages.code('/sim الاسم')}"],
                "<i>يضيف حساب تجريبي ويرسل لك كل رسائله بالترتيب</i>",
            ),
            chat_id=admin_chat,
        )
        return "sim_usage"
    rec = users.add_sim(label)
    sequence = sim_messages()
    telegram.send(
        messages.block(
            "🧪 <b>محاكاة حساب تجريبي</b>",
            [
                f"الاسم: {_safe(label)}",
                f"المعرّف: {messages.code(rec['id'])}",
                f"الرسائل: {messages.code(len(sequence))}",
            ],
            "<i>هذه الرسائل بالترتيب كما يستلمها الحساب التجريبي</i>",
        ),
        chat_id=admin_chat,
    )
    for text in sequence:
        telegram.send(text, chat_id=admin_chat)
    return "sim"


_PENDING_NAMES: dict[str, tuple[str, float]] = {}
NAME_PROMPT_TTL = 600


def _pending_name(chat_id) -> str | None:
    entry = _PENDING_NAMES.get(str(chat_id))
    if not entry:
        return None
    target, at = entry
    if time.time() - at > NAME_PROMPT_TTL:
        _PENDING_NAMES.pop(str(chat_id), None)
        return None
    return target


def _split_label(text):
    """'name | note' -> (name, note or None)."""
    raw = str(text or "").strip()
    if "|" in raw:
        head, tail = raw.split("|", 1)
    else:
        head, tail = raw, None
    label = " ".join(head.split()).strip()
    note = " ".join(tail.split()).strip() if tail is not None else None
    return label, note


def _apply_name(target: str, text: str, chat_id=None) -> str:
    """Save the admin's answer to the name prompt for one user."""
    label, note = _split_label(text)
    rec = users.set_label(target, label, note)
    if not rec:
        telegram.send(name_usage_message(), chat_id=chat_id)
        return "name_usage"
    telegram.send(
        named_message(rec, cleared=label in ("-", "—")), chat_id=chat_id
    )
    return "named"


def admin_name(args: list[str], chat_id=None) -> str:
    """/name <id> <name> [| note] — the admin's own label for a user."""
    if len(args) < 2:
        telegram.send(name_usage_message(), chat_id=chat_id)
        return "name_usage"
    target = str(args[0]).strip()
    if not re.fullmatch(r"[0-9]{1,20}", target) and not target.startswith("sim:"):
        telegram.send(name_usage_message(), chat_id=chat_id)
        return "name_usage"
    label, note = _split_label(" ".join(args[1:]))
    if not label:
        telegram.send(name_usage_message(), chat_id=chat_id)
        return "name_usage"
    rec = users.set_label(target, label, note)
    if not rec:
        telegram.send(name_not_found_message(target), chat_id=chat_id)
        return "admin_not_found"
    telegram.send(
        named_message(rec, cleared=label in ("-", "—")), chat_id=chat_id
    )
    return "named"


def handle_admin_command(word: str, args: list[str], chat_id=None, request_id: int = 0) -> str:
    target = str(args[0]).strip() if args else ""
    if word == "/health":
        return action_health(chat_id)
    if word in ("/name", "/اسم"):
        return admin_name(args, chat_id)
    if word == "/grant":
        rec = None
        days = 0
        if (
            len(args) == 2
            and re.fullmatch(r"[0-9]{1,16}", str(args[0]).strip())
            and re.fullmatch(r"[0-9]{1,4}", str(args[1]).strip())
        ):
            days = int(str(args[1]).strip())
            if 1 <= days <= users.MAX_GRANT_DAYS:
                rec = users.grant(str(args[0]).strip(), days, renew=True, request_id=request_id)
        if rec:
            until = users.until_of(rec)
            telegram.send(
                messages.block(
                    "✅ <b>تم التفعيل</b>",
                    [
                        f"المستخدم: {messages.code(rec['id'])}",
                        f"ينتهي: {messages.code(messages.stamp(until))} برلين",
                    ],
                    f"<i>أضفت {messages.code(days)} يوم</i>",
                ),
                chat_id=chat_id,
            )
            return "granted"
        telegram.send(
            messages.block(
                "⚠️ <b>ما تم التفعيل</b>",
                [
                    f"الاستخدام: {messages.code('/grant ID الأيام')}",
                    "تأكد أن المستخدم مسجّل وغير محظور",
                ],
                f"<i>مثال: {messages.code('/grant 123456789 30')}</i>",
            ),
            chat_id=chat_id,
        )
        return "invalid_grant"
    if word == "/users":
        telegram.send(
            users_message(),
            keyboard=users_keyboard(),
            chat_id=chat_id,
        )
        return "admin_users"
    if word in ("/say", "/broadcast"):
        return broadcast_text(" ".join(args).strip(), chat_id)
    if word in ("/maintenance", "/maint"):
        arg = str(args[0]).strip().lower() if args else ""
        if arg in ("on", "1", "true", "تشغيل"):
            set_maintenance(True)
            telegram.send(
                messages.block(
                    "🛠️ <b>الصيانة: تشغيل</b>",
                    ["الإشارات والمسح: متوقفة", f"الرد على المراسلين: {messages.iso('تحت الصيانة')}"],
                    f"<i>للإيقاف أرسل {messages.code('/maintenance off')}</i>",
                ),
                chat_id=chat_id,
            )
            return "maintenance_on"
        if arg in ("off", "0", "false", "إيقاف", "ايقاف"):
            set_maintenance(False)
            telegram.send(
                messages.block(
                    "✅ <b>الصيانة: إيقاف</b>",
                    ["الإشارات والمسح: رجعت تعمل"],
                    "<i>البوت عاد طبيعي</i>",
                ),
                chat_id=chat_id,
            )
            return "maintenance_off"
        telegram.send(
            messages.block(
                "⚠️ <b>أمر الصيانة</b>",
                [f"الاستخدام: {messages.code('/maintenance on|off')}"],
                "<i>اكتب on أو off</i>",
            ),
            chat_id=chat_id,
        )
        return "maintenance_usage"
    if word == "/require_channel":
        arg = str(args[0]).strip() if args else ""
        if not arg:
            current = required_channel()
            fields = [
                f"الحالة: {messages.code(current) if current else 'إيقاف'}",
                f"الاستخدام: {messages.code('/require_channel @channel')} · {messages.code('/require_channel off')}",
            ]
            telegram.send(
                messages.block("📢 <b>الاشتراك الإجباري</b>", fields, "<i>اضبط القناة أو أوقفه</i>"),
                chat_id=chat_id,
            )
            return "channel_usage"
        if arg.lower() in ("off", "0", "false", "إيقاف", "ايقاف"):
            store.kv_set("required_channel", "")
            telegram.send(
                messages.block(
                    "✅ <b>الاشتراك الإجباري: إيقاف</b>",
                    ["القناة: معطّلة"],
                    "<i>لا يشترط الاشتراك بأي قناة</i>",
                ),
                chat_id=chat_id,
            )
            return "channel_off"
        store.kv_set("required_channel", arg)
        telegram.send(
            messages.block(
                "✅ <b>الاشتراك الإجباري: تشغيل</b>",
                [
                    f"القناة: {messages.code(arg)}",
                    f"الرابط: {messages.iso(channel_link(arg))}" if channel_link(arg) else "الرابط: —",
                ],
                "<i>البوت لازم يكون أدمن أو عضو بالقناة ليتحقق</i>",
            ),
            chat_id=chat_id,
        )
        return "channel_on"
    if word == "/sim":
        return run_sim(" ".join(args).strip(), chat_id)

    if not target:
        telegram.send(
            messages.block(
                "⚠️ <b>ناقص المعرّف</b>",
                [f"الاستخدام: {messages.code(word + ' ID')}"],
                "<i>أرسل الأمر مع رقم المستخدم</i>",
            ),
            chat_id=chat_id,
        )
        return "admin_usage"
    if word == "/approve":
        rec = users.set_status(target, "approved")
        result = "admin_approved" if rec else "admin_not_found"
        note = f"المستخدم: {messages.code(target)}"
        if rec and users.until_of(rec):
            note += f"\nينتهي: {messages.code(messages.stamp(users.until_of(rec)))} برلين"
        title = "✅ <b>تم التفعيل</b>" if rec else "⚠️ <b>المستخدم غير موجود</b>"
    elif word == "/block":
        if users.is_admin(target):
            rec = None
            result = "admin_protected"
            title = "⚠️ <b>الأدمن ما بينوقف</b>"
            note = f"المستخدم: {messages.code(target)}"
        else:
            rec = users.set_status(target, "blocked")
            result = "admin_blocked" if rec else "admin_not_found"
            title = "⛔️ <b>تم الإيقاف</b>" if rec else "⚠️ <b>المستخدم غير موجود</b>"
            note = f"المستخدم: {messages.code(target)}"
    else:  # /unblock
        rec = users.unblock(target)
        result = "admin_unblocked" if rec else "admin_not_found"
        title = "✅ <b>تم رفع الإيقاف</b>" if rec else "⚠️ <b>المستخدم غير موجود</b>"
        note = f"المستخدم: {messages.code(target)}"
    telegram.send(
        messages.block(title, [note], f"<i>{'تم' if rec else 'تحقق من الرقم أو الحظر'}</i>"),
        chat_id=chat_id,
    )
    return result


# --------------------------------------------------------------------------- dispatch


def _run_command(word: str, chat_id) -> str:
    if not users.is_admin(chat_id):
        action = MEMBER_COMMANDS.get(word)
        if not action:
            action_menu(chat_id)
            return "menu"
        return ACTIONS[action](chat_id)
    action = COMMANDS.get(word)
    if not action:
        telegram.send(
            "🤖 اختر من الأزرار", keyboard=menu_keys(chat_id), chat_id=chat_id
        )
        return "unknown"
    return ACTIONS[action](chat_id)


def handle_message(message: dict) -> str:
    chat = message.get("chat") or {}
    chat_id = _chat_id(chat)
    if not chat_id:
        return "ignored_foreign_chat"
    text = (message.get("text") or "").strip()
    word = text.split()[0].split("@")[0].lower() if text else ""
    args = text.split()[1:] if text else []

    # --- the owner: admin for good
    was_bound = telegram.owner_bound()
    if _own_chat(chat):
        bound_now = not was_bound and telegram.owner_bound()
        if word == "/start" or word in ADMIN_COMMANDS:
            users.register(
                chat_id, chat.get("username"), chat.get("first_name"), chat.get("last_name")
            )
        if not text:
            return "bound_owner" if bound_now else "ignored_no_text"
        pending_target = _pending_name(chat_id)
        if pending_target and not text.startswith("/"):
            _PENDING_NAMES.pop(str(chat_id), None)
            result = _apply_name(pending_target, text, chat_id)
        elif word in ("/cancel", "/إلغاء"):
            had_pending = bool(pending_target)
            _PENDING_NAMES.pop(str(chat_id), None)
            telegram.send(cancelled_message(), chat_id=chat_id)
            result = "name_cancelled" if had_pending else "cancelled"
        else:
            if pending_target:
                _PENDING_NAMES.pop(str(chat_id), None)
            if word in ADMIN_COMMANDS:
                result = handle_admin_command(
                    word, args, chat_id, int(message.get("message_id") or 0)
                )
            elif word.startswith("/"):
                result = _run_command(word, chat_id)
            else:
                # a plain message from the admin is a broadcast to approved users
                result = broadcast_text(text, chat_id)
        if result == "unknown" and bound_now:
            return "bound_owner"
        return ("bound_owner+" if bound_now else "") + result

    # --- everyone else
    if not text:
        return "ignored_foreign_chat"
    if word == "/start":
        if not _private(chat):
            return "ignored_foreign_chat"
        rec = users.register(
            chat_id, chat.get("username"), chat.get("first_name"), chat.get("last_name")
        )
        status = users.status(chat_id)
        if status == "blocked":
            return "blocked_user"
        if not rec.get("notified") and status != "approved" and users.admin_id():
            ok_notice, _notice_detail = telegram.send(
                new_request_message(rec),
                keyboard=[
                    [
                        {
                            "text": "✅ تفعيل 30 يوم",
                            "callback_data": f"adm:approve:{chat_id}"[:64],
                        },
                        {"text": "⛔ حظر", "callback_data": f"adm:block:{chat_id}"[:64]},
                    ],
                    [
                        {"text": "✏️ اسم", "callback_data": f"adm:name:{chat_id}"[:64]},
                    ],
                ],
                chat_id=users.admin_id(),
            )
            if ok_notice:
                users.mark_notified(chat_id)
        if maintenance_on():
            telegram.send(MAINTENANCE_TEXT, chat_id=chat_id)
            return "maintenance"
        channel = required_channel()
        if channel and not _subscribed(chat_id, channel):
            telegram.send(subscription_message(channel), chat_id=chat_id)
            return "subscribe_required"
        if status == "expired":
            telegram.send(messages.expired_message(users.until_of(rec)), chat_id=chat_id)
            return "expired"
        if status == "approved":
            return ACTIONS["menu"](chat_id)
        telegram.send(pending_message(chat_id), chat_id=chat_id)
        return "pending_request"

    status = users.status(chat_id)
    if status == "blocked":
        return "blocked_user"
    if status is None:
        return "ignored_foreign_chat"
    if maintenance_on():
        telegram.send(MAINTENANCE_TEXT, chat_id=chat_id)
        return "maintenance"
    channel = required_channel()
    if channel and not _subscribed(chat_id, channel):
        telegram.send(subscription_message(channel), chat_id=chat_id)
        return "subscribe_required"
    if status == "approved":
        return _run_command(word, chat_id)
    if status == "expired":
        telegram.send(messages.expired_message(users.until_of(users.get(chat_id))), chat_id=chat_id)
        return "expired"
    if status == "pending":
        telegram.send(pending_message(chat_id), chat_id=chat_id)
        return "pending_request"
    return "ignored_foreign_chat"


def handle_callback(callback: dict) -> str:
    chat = (callback.get("message") or {}).get("chat") or {}
    chat_id = _chat_id(chat)
    callback_id = callback.get("id") or ""
    if not chat_id or not users.is_allowed(chat_id):
        if chat_id and users.status(chat_id) == "expired":
            telegram.answer_callback(callback_id, "انتهى الاشتراك")
            telegram.send(
                messages.expired_message(users.until_of(users.get(chat_id))), chat_id=chat_id
            )
            return "expired"
        if _own_chat(chat):
            users.register(
                chat_id, chat.get("username"), chat.get("first_name"), chat.get("last_name")
            )
        else:
            return "ignored_foreign_chat"
    data = (callback.get("data") or "").strip()
    message_id = (callback.get("message") or {}).get("message_id")
    if maintenance_on() and not users.is_admin(chat_id):
        telegram.answer_callback(callback_id, MAINTENANCE_TEXT)
        return "maintenance"

    if not users.is_admin(chat_id):
        allowed = (
            data.startswith("mkt:")
            or data.startswith("feed:")
            or data
            in (
                "menu:menu",
                "menu:market",
                "menu:signals",
                "menu:wallet",
                "menu:membership",
                "menu:sessions",
            )
        )
        if not allowed:
            telegram.answer_callback(callback_id, "هذا الزر غير متاح")
            return "admin_only"

    if data.startswith("feed:"):
        page = data.split(":", 1)[1].strip()
        if not page.isdigit():
            telegram.answer_callback(callback_id, "زر غير معروف")
            return "bad_button"
        telegram.answer_callback(callback_id, "⏳ لحظة…")
        return action_signals(chat_id, int(page))

    if data.startswith("adm:"):
        if not users.is_admin(chat_id):
            telegram.answer_callback(callback_id, "أدمن فقط")
            return "admin_only"
        parts = data.split(":", 2)
        action = parts[1] if len(parts) > 1 else ""
        arg = parts[2] if len(parts) > 2 else ""
        if action in ("approve", "block", "unblock", "renew"):
            rec = None
            result = "admin_not_found"
            if action == "approve":
                rec = users.set_status(arg, "approved")
                result = "admin_approved" if rec else "admin_not_found"
            elif action == "renew":
                rec = users.grant(arg, users.GRANT_DAYS, renew=True)
                result = "admin_renewed" if rec else "admin_not_found"
            elif action == "block":
                if users.is_admin(arg):
                    result = "admin_protected"
                else:
                    rec = users.set_status(arg, "blocked")
                    result = "admin_blocked" if rec else "admin_not_found"
            else:
                rec = users.unblock(arg)
                result = "admin_unblocked" if rec else "admin_not_found"
            telegram.answer_callback(callback_id, "تم" if rec else "ما تغير")
            telegram.send(
                users_message(),
                keyboard=users_keyboard(),
                chat_id=chat_id,
            )
            return result
        if action == "close":
            telegram.answer_callback(callback_id, "🔒 إغلاق")
            return signal_dismiss(arg, message_id, chat_id)
        if action == "closet":
            try:
                tid = int(arg)
            except (TypeError, ValueError):
                telegram.answer_callback(callback_id, "رقم غير صحيح")
                return "admin_not_found"
            book = paper.load()
            target_trade = next(
                (t for t in paper.open_trades(book) if int(t.get("id") or 0) == tid), None
            )
            if not target_trade:
                telegram.answer_callback(callback_id, "ما في صفقة مفتوحة")
                return "admin_not_found"
            prices = store.load().get("last_prices") or {}
            exit_price = float(prices.get(target_trade["symbol"]) or target_trade["entry"])
            paper.close_at_market(book, target_trade, exit_price)
            paper.save(book)
            telegram.answer_callback(callback_id, "تم الإغلاق")
            portfolio.update_signal(
                "H1", target_trade, "close", messages.close_message(target_trade, paper.stats(book))
            )
            action_trades(chat_id)
            return "admin_closed"
        if action == "name":
            target = arg.strip()
            rec = users.get(target)
            if not rec and not users.is_admin(target):
                telegram.answer_callback(callback_id, "غير موجود")
                return "admin_not_found"
            _PENDING_NAMES[str(chat_id)] = (target, time.time())
            telegram.answer_callback(callback_id, "✏️ اكتب الاسم")
            current = users.label_of(rec) if rec else ""
            telegram.send(
                name_prompt_message(target, current or None),
                chat_id=chat_id,
            )
            return "admin_name_prompt"
        if action == "users":
            telegram.answer_callback(callback_id, "👥")
            telegram.send(
                users_message(),
                keyboard=users_keyboard(),
                chat_id=chat_id,
            )
            return "admin_users"
        if action == "trades":
            telegram.answer_callback(callback_id, "🔄")
            return action_trades(chat_id)
        if action == "market":
            telegram.answer_callback(callback_id, "📡")
            return action_market(chat_id)
        if action == "sim":
            telegram.answer_callback(callback_id, "🧪")
            return run_sim("تجربة", chat_id)
        if action == "maint":
            telegram.answer_callback(callback_id, "🛠️")
            return handle_admin_command(
                "/maintenance", ["off" if maintenance_on() else "on"], chat_id
            )
        if action == "perf":
            telegram.answer_callback(callback_id, "📈")
            return action_performance(chat_id)
        if action == "health":
            telegram.answer_callback(callback_id, "🩺")
            return action_health(chat_id)
        if action == "broadcast":
            telegram.answer_callback(callback_id, "📢")
            recipients = len(_broadcast_targets())
            telegram.send(
                messages.block(
                    "📢 <b>البث للمعتمدين</b>",
                    [
                        "أرسل الرسالة هنا كما هي وبتنشر لكل المعتمدين",
                        f"أو استخدم {messages.code('/say النص')}",
                        f"المستلمون: {messages.code(recipients)}",
                    ],
                    "<i>المنتظرون والموقوفون لا يستلمون</i>",
                ),
                chat_id=chat_id,
            )
            return "broadcast_help"
        telegram.answer_callback(callback_id, "زر غير معروف")
        return "bad_button"

    if data.startswith("mkt:"):
        sym = data.split(":", 1)[1].strip()
        telegram.answer_callback(callback_id, "📊")
        return action_market(chat_id, sym if sym else "ALL")
    if data.startswith("menu:"):
        action = data.split(":", 1)[1]
        telegram.answer_callback(callback_id, "⏳ لحظة…")
        handler = ACTIONS.get(action)
        return handler(chat_id) if handler else "unknown"

    if data.startswith("sig:"):
        parts = data.split(":", 2)
        if len(parts) < 3:
            telegram.answer_callback(callback_id, "زر غير معروف")
            return "bad_button"
        mode, key = parts[1], parts[2]
        if mode == "d":
            telegram.answer_callback(callback_id, "✅ التفاصيل")
            return signal_details(key, chat_id)
        if mode == "x":
            telegram.answer_callback(callback_id, "📉 تم")
            return signal_dismiss(key, message_id, chat_id)
    telegram.answer_callback(callback_id, "")
    return "unknown"


def handle_update(update: dict) -> str:
    if not isinstance(update, dict):
        return "ignored"
    if update.get("callback_query"):
        try:
            return handle_callback(update["callback_query"])
        except Exception as exc:  # noqa: BLE001
            return f"error: {type(exc).__name__}: {exc}"
    if update.get("message"):
        try:
            return handle_message(update["message"])
        except Exception as exc:  # noqa: BLE001
            return f"error: {type(exc).__name__}: {exc}"
    return "ignored"
