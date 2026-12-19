"""Telegram commands, admin controls and inline buttons.

Multi-user: the owner chat (TELEGRAM_CHAT_ID, or the first private chat that
sends /start when that is unset) is admin for good. Any other private chat that
sends /start is registered as pending and gets one short auto reply; the admin
approves or blocks it with /approve, /block, /unblock or the /admin web page.
Approved chats can use every bot command; pending and blocked chats never get
alerts, and blocked chats get no reply at all. Every button press is
acknowledged with answerCallbackQuery so the client's spinner clears.
"""

from __future__ import annotations

import re
from html import escape

import messages
import paper
import runner
import store
import stratbooks
import strategy_messages
import telegram
import users

PENDING_TEXT = "طلبك عند الأدمن"

COMMANDS = {
    "/start": "menu",
    "/menu": "menu",
    "/help": "menu",
    "/scan": "scan",
    "/market": "market",
    "/balance": "balance",
    "/paper": "balance",
    "/trades": "trades",
    "/strategies": "strategies",
    "/status": "status",
}

ADMIN_COMMANDS = ("/users", "/approve", "/block", "/unblock")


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


def action_menu(chat_id=None) -> str:
    telegram.send(messages.welcome(), keyboard=messages.menu_keyboard(), chat_id=chat_id)
    return "menu"


def action_scan(chat_id=None) -> str:
    result = runner.scan_once()
    telegram.send(messages.scan_message(result), chat_id=chat_id)
    return "scan"


def action_market(chat_id=None) -> str:
    rows = runner.market_snapshot()
    telegram.send(messages.market_digest(rows), chat_id=chat_id)
    return "market"


def action_balance(chat_id=None) -> str:
    telegram.send(messages.balance_message(paper.stats(paper.load())), chat_id=chat_id)
    return "balance"


def action_trades(chat_id=None) -> str:
    telegram.send(
        messages.trades_message(paper.last_trades(paper.load(), 10)), chat_id=chat_id
    )
    return "trades"


def action_strategies(chat_id=None) -> str:
    books = [stratbooks.summary(bid, 5) for bid in stratbooks.BOOK_IDS]
    telegram.send(strategy_messages.strategies_message(books), chat_id=chat_id)
    return "strategies"


def action_status(chat_id=None) -> str:
    telegram.send(messages.status_message(runner.status_snapshot()), chat_id=chat_id)
    return "status"


ACTIONS = {
    "menu": action_menu,
    "scan": action_scan,
    "market": action_market,
    "balance": action_balance,
    "trades": action_trades,
    "strategies": action_strategies,
    "status": action_status,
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
        telegram.send(messages.close_message(trade, paper.stats(book)), chat_id=chat_id)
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


def _user_line(rec: dict) -> str:
    name = _safe(rec.get("name") or "-")
    if str(rec.get("id")) == users.admin_id():
        name += " (أدمن)"
    uname = str(rec.get("username") or "").strip()
    handle = f" {messages.iso('@' + uname)}" if uname else ""
    return f"• {name}{handle} — {messages.code(rec.get('id'))}"


def users_message() -> str:
    records = sorted(users.listing(), key=lambda r: str(r.get("first_seen") or ""))
    pending = [r for r in records if r.get("status") == "pending"]
    approved = [r for r in records if r.get("status") == "approved"]
    blocked = [r for r in records if r.get("status") == "blocked"]
    fields = [f"المنتظرون: {messages.code(len(pending))}"]
    fields += [_user_line(r) for r in pending] or ["• لا أحد"]
    fields.append(f"المعتمدون: {messages.code(len(approved))}")
    fields += [_user_line(r) for r in approved] or ["• لا أحد"]
    fields.append(f"الموقوفون: {messages.code(len(blocked))}")
    fields += [_user_line(r) for r in blocked] or ["• لا أحد"]
    return messages.block(
        "👥 <b>مستخدمو البوت</b>",
        fields,
        f"<i>للتفعيل أرسل {messages.code('/approve ID')}</i>",
    )


def handle_admin_command(word: str, args: list[str], chat_id=None) -> str:
    target = str(args[0]).strip() if args else ""
    if word == "/users":
        telegram.send(users_message(), chat_id=chat_id)
        return "admin_users"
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
        messages.block(title, [note], f"<i>{'تم' if rec else 'تحقق من الرقم'}</i>"),
        chat_id=chat_id,
    )
    return result


# --------------------------------------------------------------------------- dispatch


def _run_command(word: str, chat_id) -> str:
    action = COMMANDS.get(word)
    if not action:
        telegram.send(
            "🤖 اختر من الأزرار 👇", keyboard=messages.menu_keyboard(), chat_id=chat_id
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
        if word in ADMIN_COMMANDS:
            result = handle_admin_command(word, args, chat_id)
        else:
            result = _run_command(word, chat_id)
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
        status = rec.get("status")
        if status == "blocked":
            return "blocked_user"
        if status == "approved":
            return ACTIONS["menu"](chat_id)
        telegram.send(PENDING_TEXT, chat_id=chat_id)
        return "pending_request"

    status = users.status(chat_id)
    if status == "blocked":
        return "blocked_user"
    if status == "approved":
        return _run_command(word, chat_id)
    if status == "pending":
        telegram.send(PENDING_TEXT, chat_id=chat_id)
        return "pending_request"
    return "ignored_foreign_chat"


def handle_callback(callback: dict) -> str:
    chat = (callback.get("message") or {}).get("chat") or {}
    chat_id = _chat_id(chat)
    if not chat_id or not users.is_allowed(chat_id):
        if _own_chat(chat):
            users.register(
                chat_id, chat.get("username"), chat.get("first_name"), chat.get("last_name")
            )
        else:
            return "ignored_foreign_chat"
    data = (callback.get("data") or "").strip()
    callback_id = callback.get("id") or ""
    message_id = (callback.get("message") or {}).get("message_id")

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
