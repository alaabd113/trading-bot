"""Telegram commands and inline buttons.

Only the owner's chat is served: before anything is bound, the first private
chat that writes is saved as the owner (so /start alone finishes the setup);
after that a message from any other chat is ignored without a reply. Every
handler answers with a message, and every button press is acknowledged with
answerCallbackQuery so the client's spinner clears.
"""

from __future__ import annotations

import messages
import paper
import runner
import store
import stratbooks
import telegram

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


def _private(chat: dict) -> bool:
    """A private chat; a missing type counts as private (tests, odd clients)."""
    return str(chat.get("type") or "private") == "private"


def _own_chat(chat: dict | None) -> bool:
    chat = chat or {}
    return telegram.claim_chat(chat.get("id"), _private(chat))


def _log_entry(key: str) -> dict | None:
    for entry in reversed(store.load().get("log") or []):
        if entry.get("key") == key:
            return entry
    return None


# --------------------------------------------------------------------------- actions


def action_menu() -> str:
    telegram.send(messages.welcome(), keyboard=messages.menu_keyboard())
    return "menu"


def action_scan() -> str:
    result = runner.scan_once()
    telegram.send(messages.scan_message(result))
    return "scan"


def action_market() -> str:
    rows = runner.market_snapshot()
    telegram.send(messages.market_digest(rows))
    return "market"


def action_balance() -> str:
    telegram.send(messages.balance_message(paper.stats(paper.load())))
    return "balance"


def action_trades() -> str:
    telegram.send(messages.trades_message(paper.last_trades(paper.load(), 10)))
    return "trades"


def action_strategies() -> str:
    books = [stratbooks.summary(bid, 5) for bid in stratbooks.BOOK_IDS]
    telegram.send(messages.strategies_message(books))
    return "strategies"


def action_status() -> str:
    telegram.send(messages.status_message(runner.status_snapshot()))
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


def signal_details(key: str) -> str:
    entry = _log_entry(key)
    if not entry:
        telegram.send("⚠️ هذه الإشارة غير موجودة في السجل")
        return "details_missing"
    trade = paper.by_key(paper.load(), key)
    telegram.send(messages.details_message(entry, trade))
    return "details"


def signal_dismiss(key: str, message_id: int | None = None) -> str:
    book = paper.load()
    trade = paper.by_key(book, key)
    entry = _log_entry(key) or {}
    if trade and trade.get("status") == "open":
        prices = store.load().get("last_prices") or {}
        exit_price = float(prices.get(trade["symbol"]) or trade["entry"])
        paper.close_at_market(book, trade, exit_price)
        paper.save(book)
        telegram.send(messages.close_message(trade, paper.stats(book)))
        outcome = "closed"
    else:
        state = store.load()
        ignored = set(state.get("ignored") or [])
        ignored.add(key)
        state["ignored"] = sorted(ignored)[-500:]
        store.save(state)
        blank = {"symbol": "-", "direction": "-", "entry": 0.0}
        telegram.send(messages.ignored_message(entry or blank))
        outcome = "ignored"

    if message_id:
        symbol = entry.get("symbol") or (trade or {}).get("symbol") or "-"
        direction = entry.get("direction") or (trade or {}).get("direction") or "-"
        entry_price = float(entry.get("entry") or (trade or {}).get("entry") or 0.0)
        telegram.edit(
            message_id,
            messages.dismissed_note(outcome, symbol, direction, entry_price),
            [],
        )
    return outcome


# --------------------------------------------------------------------------- dispatch


def handle_message(message: dict) -> str:
    chat = message.get("chat") or {}
    was_bound = telegram.owner_bound()
    if not _own_chat(chat):
        return "ignored_foreign_chat"
    bound_now = not was_bound and telegram.owner_bound()
    text = (message.get("text") or "").strip()
    if not text:
        return "bound_owner" if bound_now else "ignored_no_text"
    word = text.split()[0].split("@")[0].lower()
    action = COMMANDS.get(word)
    if not action:
        telegram.send(
            "🤖 اختر من الأزرار 👇", keyboard=messages.menu_keyboard()
        )
        return "bound_owner" if bound_now else "unknown"
    return ("bound_owner+" if bound_now else "") + ACTIONS[action]()


def handle_callback(callback: dict) -> str:
    chat = (callback.get("message") or {}).get("chat") or {}
    if not _own_chat(chat):
        return "ignored_foreign_chat"
    data = (callback.get("data") or "").strip()
    callback_id = callback.get("id") or ""
    message_id = (callback.get("message") or {}).get("message_id")

    if data.startswith("menu:"):
        action = data.split(":", 1)[1]
        telegram.answer_callback(callback_id, "⏳ لحظة…")
        handler = ACTIONS.get(action)
        return handler() if handler else "unknown"

    if data.startswith("sig:"):
        parts = data.split(":", 2)
        if len(parts) < 3:
            telegram.answer_callback(callback_id, "زر غير معروف")
            return "bad_button"
        mode, key = parts[1], parts[2]
        if mode == "d":
            telegram.answer_callback(callback_id, "✅ التفاصيل")
            return signal_details(key)
        if mode == "x":
            telegram.answer_callback(callback_id, "📉 تم")
            return signal_dismiss(key, message_id)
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
