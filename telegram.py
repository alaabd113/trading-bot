"""Telegram transport: HTML messages, inline keyboards, callback answers, polling.

The token and chat id come from the environment only: TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID. Nothing here reads them from a file, and nothing here ever
logs, returns or formats their value.
"""

from __future__ import annotations

import os
import time

import httpx

API = "https://api.telegram.org"
TIMEOUT = float(os.environ.get("TELEGRAM_HTTP_TIMEOUT", "20"))


def configured() -> bool:
    return bool(
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        and os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    )


def _token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def _chat_id() -> str:
    return os.environ.get("TELEGRAM_CHAT_ID", "").strip()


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
            last = {"ok": False, "description": f"{type(exc).__name__}: {exc}"}
    return last


def send(text: str, keyboard: list | None = None, chat_id: str | None = None) -> tuple[bool, str]:
    """Send one HTML message with optional inline buttons. Returns (sent, detail)."""
    target = chat_id or _chat_id()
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
    data = _api("sendMessage", payload)
    if data.get("ok"):
        return True, "sent"
    return False, str(data.get("description") or "send_failed")[:200]


def edit(message_id: int, text: str, keyboard: list | None = None) -> tuple[bool, str]:
    """Replace one message's text (and buttons) in place."""
    payload: dict = {
        "chat_id": _chat_id(),
        "message_id": int(message_id),
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    payload["reply_markup"] = {"inline_keyboard": keyboard or []}
    data = _api("editMessageText", payload)
    if data.get("ok"):
        return True, "edited"
    return False, str(data.get("description") or "edit_failed")[:200]


def answer_callback(callback_id: str, text: str = "") -> None:
    """Unblock the button's spinner. Best effort: failures are ignored."""
    payload: dict = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text[:200]
    _api("answerCallbackQuery", payload)


def get_updates(offset: int | None, timeout: int = 25) -> list[dict]:
    """Long-poll for commands and button presses."""
    payload: dict = {
        "timeout": int(timeout),
        "allowed_updates": ["message", "callback_query"],
    }
    if offset:
        payload["offset"] = int(offset)
    data = _api("getUpdates", payload, timeout=float(timeout) + 10.0)
    if not data.get("ok"):
        return []
    result = data.get("result")
    return result if isinstance(result, list) else []


def drop_webhook() -> tuple[bool, str]:
    """A webhook would block getUpdates; polling owns the bot here."""
    data = _api("deleteWebhook", {"drop_pending_updates": False})
    if data.get("ok"):
        return True, "dropped"
    return False, str(data.get("description") or "drop_failed")[:200]
