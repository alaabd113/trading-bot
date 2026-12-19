"""Telegram transport: HTML messages, inline keyboards, callback answers, polling.

The bot token comes from the environment only (TELEGRAM_BOT_TOKEN). The owner's
chat is TELEGRAM_CHAT_ID when that is set; otherwise the first private chat that
writes to the bot is saved as ``owner_chat_id`` in the store and used from then
on. ``send`` goes to one chat (the owner by default); ``send_all`` goes to every
approved chat from ``users`` (the owner included), which is what alerts and the
market digest use — pending and blocked chats never receive them.

The store also keeps ``owner_chat_bound_since`` (UTC ISO) next to the chat id, so
/health can show how long this instance's binding has been alive — useful
because Render's free disk drops the store on every deploy.

Nothing here reads a secret from a file, and nothing here ever logs, returns or
formats the token.
"""

from __future__ import annotations

import os
import time

import httpx

import store
import users

API = "https://api.telegram.org"
TIMEOUT = float(os.environ.get("TELEGRAM_HTTP_TIMEOUT", "20"))
OWNER_KEY = "owner_chat_id"
OWNER_SINCE_KEY = "owner_chat_bound_since"


# --------------------------------------------------------------------------- owner


def token_present() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip())


def _env_chat() -> str:
    return os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def _stored_chat() -> str:
    try:
        return str(store.kv_get(OWNER_KEY) or "").strip()
    except Exception:  # noqa: BLE001 - an unreadable store is "not bound yet"
        return ""


def owner_chat() -> str:
    """Where messages go: the env chat id wins, else the chat bound at /start."""
    return _env_chat() or _stored_chat()


def owner_source() -> str | None:
    if _env_chat():
        return "env"
    if _stored_chat():
        return "store"
    return None


def owner_bound() -> bool:
    return bool(owner_chat())


def owner_since() -> str | None:
    """When the store bound the owner chat (UTC ISO), None when it is not bound."""
    if not owner_chat():
        return None
    try:
        stamp = str(store.kv_get(OWNER_SINCE_KEY) or "").strip()
    except Exception:  # noqa: BLE001
        return None
    return stamp or None


def bind_owner(chat_id) -> bool:
    """Save this chat as the owner, once. True when it is the owner afterwards."""
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return False
    current = owner_chat()
    if current:
        return current == chat_id
    try:
        store.kv_set(OWNER_KEY, chat_id)
        store.kv_set(OWNER_SINCE_KEY, store.now_iso())
    except Exception:  # noqa: BLE001
        return False
    return owner_chat() == chat_id


def claim_chat(chat_id, private: bool = True) -> bool:
    """Whether this chat may be served.

    The bound owner always may. Before anything is bound, the first private chat
    that writes is bound and served, so /start alone is enough to set the bot up.
    """
    current = owner_chat()
    if current:
        return str(chat_id) == current
    if not private:
        return False
    return bind_owner(chat_id)


def configured() -> bool:
    """A token and an owner chat: everything a send needs."""
    return token_present() and owner_bound()


# --------------------------------------------------------------------------- api


def _token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def _scrub(text) -> str:
    """Never let the token leave this module, whatever a library puts in a message."""
    clean = str(text or "")
    token = _token()
    if token:
        clean = clean.replace(token, "***")
    return clean[:200]


def _api(method: str, payload: dict, timeout: float = TIMEOUT) -> dict:
    """One Bot API call, with one retry on a transient failure.

    Returns the API's own JSON (``ok`` tells whether it worked). A missing
    token returns ``telegram_not_configured`` instead of raising, so the scan
    loop can keep running without a bot.
    """
    token = _token()
    if not token:
        return {"ok": False, "description": "telegram_not_configured"}
    url = f"{API}/bot{token}/{method}"
    last: dict = {"ok": False, "description": "unknown"}
    for attempt in range(2):
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, json=payload)
            try:
                data = resp.json()
            except ValueError:
                data = {"ok": False, "description": f"HTTP {resp.status_code}"}
            if resp.status_code == 200 and data.get("ok"):
                return data
            last = data if isinstance(data, dict) else {"ok": False, "description": "bad payload"}
            retry_after = (last.get("parameters") or {}).get("retry_after")
            if retry_after and attempt == 0:
                time.sleep(min(float(retry_after), 10.0))
                continue
            if resp.status_code < 500 and resp.status_code != 429:
                return last
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            last = {"ok": False, "description": _scrub(f"{type(exc).__name__}: {exc}")}
    return last


def send(text: str, keyboard: list | None = None, chat_id: str | None = None) -> tuple[bool, str]:
    """Send one HTML message with optional inline buttons. Returns (sent, detail)."""
    target = str(chat_id or owner_chat()).strip()
    if not _token() or not target:
        return False, "telegram_not_configured"
    payload: dict = {
        "chat_id": target,
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    if not users.is_admin(target):
        # subscribers' signals cannot be forwarded or saved by them
        payload["protect_content"] = True
    data = _api("sendMessage", payload)
    if data.get("ok"):
        return True, "sent"
    return False, _scrub(data.get("description") or "send_failed")


def maintenance_on() -> bool:
    """True while the admin has switched the bot's alerts/scan off."""
    try:
        return bool(store.kv_get("maintenance"))
    except Exception:  # noqa: BLE001
        return False


def required_channel() -> str | None:
    """The channel every non-admin user must join, or None when off.

    An explicit value in the state wins (an empty string means the admin
    switched it off even if CHANNEL_ID is set in the environment).
    """
    try:
        data = store.kv()
    except Exception:  # noqa: BLE001
        data = {}
    if "required_channel" in data:
        value = str(data.get("required_channel") or "").strip()
        return value or None
    env = os.environ.get("CHANNEL_ID", "").strip()
    return env or None


def get_chat_member(chat_id, user_id) -> tuple[bool, str]:
    """Whether user_id is in the channel (creator/admin/member/restricted-member)."""
    try:
        uid = int(str(user_id).strip())
    except (TypeError, ValueError):
        return False, "bad_user_id"
    data = _api("getChatMember", {"chat_id": str(chat_id), "user_id": uid})
    if not data.get("ok"):
        return False, _scrub(data.get("description") or "get_chat_member_failed")
    result = data.get("result") or {}
    status = str(result.get("status") or "").lower()
    if status in ("creator", "administrator", "member"):
        return True, status
    if status == "restricted" and result.get("is_member"):
        return True, status
    return False, status or "not_member"


def subscribed_to_channel(chat_id, channel: str | None = None) -> bool:
    """Live membership check for alerts: admin always passes, channel off too."""
    channel = channel if channel is not None else required_channel()
    if not channel:
        return True
    if users.is_admin(chat_id):
        return True
    ok, _detail = get_chat_member(channel, chat_id)
    return ok


def send_all(
    text: str, keyboard: list | None = None, admin_keyboard: list | None = None
) -> tuple[bool, str]:
    """Send one message to every approved chat (the admin included).

    Pending and blocked chats never get alerts or digests; the owner chat is
    always among the recipients. While maintenance is on nothing goes out, and
    when a channel is required only members of that channel receive alerts.
    """
    if not _token():
        return False, "telegram_not_configured"
    if maintenance_on():
        return False, "maintenance"
    targets = users.approved_ids()
    channel = required_channel()
    if channel:
        targets = [cid for cid in targets if subscribed_to_channel(cid, channel)]
    if not targets:
        return False, "telegram_not_configured"
    sent_any = False
    last = "send_failed"
    admin = users.admin_id()
    for target in targets:
        keys = keyboard
        if admin_keyboard and str(target) == str(admin):
            keys = list(keyboard or []) + list(admin_keyboard)
        ok, detail = send(text, keys, chat_id=target)
        if ok:
            sent_any = True
        else:
            last = detail
    return (True, "sent") if sent_any else (False, last)


def edit(
    message_id: int,
    text: str,
    keyboard: list | None = None,
    chat_id: str | None = None,
) -> tuple[bool, str]:
    """Replace one message's text (and buttons) in place."""
    target = str(chat_id or owner_chat()).strip()
    if not _token() or not target:
        return False, "telegram_not_configured"
    payload: dict = {
        "chat_id": target,
        "message_id": int(message_id),
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    payload["reply_markup"] = {"inline_keyboard": keyboard or []}
    data = _api("editMessageText", payload)
    if data.get("ok"):
        return True, "edited"
    return False, _scrub(data.get("description") or "edit_failed")


def answer_callback(callback_id: str, text: str = "") -> None:
    """Unblock the button's spinner. Best effort: failures are ignored."""
    payload: dict = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text[:200]
    _api("answerCallbackQuery", payload)


def get_updates(offset: int | None, timeout: int = 25) -> tuple[bool, list[dict], str | None]:
    """Long-poll for commands and button presses.

    Returns (worked, updates, error). ``worked`` is false when the poll itself
    failed, so /health can tell a quiet bot from a broken one.
    """
    payload: dict = {
        "timeout": int(timeout),
        "allowed_updates": ["message", "callback_query"],
    }
    if offset:
        payload["offset"] = int(offset)
    data = _api("getUpdates", payload, timeout=float(timeout) + 10.0)
    if not data.get("ok"):
        return False, [], _scrub(data.get("description") or "poll_failed")
    result = data.get("result")
    return True, result if isinstance(result, list) else [], None


def drop_webhook() -> tuple[bool, str]:
    """A webhook would block getUpdates; polling owns the bot here."""
    data = _api("deleteWebhook", {"drop_pending_updates": False})
    if data.get("ok"):
        return True, "dropped"
    return False, _scrub(data.get("description") or "drop_failed")
