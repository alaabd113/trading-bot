"""Telegram delivery.

The token and chat id come from the environment only:
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. Nothing here reads them from a file
and nothing here ever logs or returns their value.
"""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

BERLIN = ZoneInfo("Europe/Berlin")
AR_NAMES = {
    "XAUUSD": "الذهب XAUUSD",
    "BTCUSD": "بيتكوين BTCUSD",
    "USDJPY": "دولار/ين USDJPY",
    "GBPUSD": "كيبل GBPUSD",
    "US100": "ناسداك US100",
}


def configured() -> bool:
    return bool(
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        and os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    )


def _fmt(value: float, symbol: str) -> str:
    """Thousands separator, decimals from the symbol."""
    decimals = {"USDJPY": 3, "GBPUSD": 5}.get(symbol, 2)
    return f"{value:,.{decimals}f}".replace(",", " ")


def format_signal(signal) -> str:
    side = "شراء 🟢" if signal.direction == "buy" else "بيع 🔴"
    when = datetime.fromtimestamp(signal.fill_time, tz=BERLIN).strftime("%d/%m %H:%M")
    return (
        f"إشارة FVG — {AR_NAMES.get(signal.symbol, signal.symbol)}\n"
        f"الاتجاه: {side}\n"
        f"الدخول: {_fmt(signal.entry, signal.symbol)}\n"
        f"الوقف: {_fmt(signal.stop, signal.symbol)}\n"
        f"الهدف: {_fmt(signal.target, signal.symbol)} (2R)\n"
        f"الفجوة: {_fmt(signal.gap_low, signal.symbol)} – {_fmt(signal.gap_high, signal.symbol)}\n"
        f"الوقت: {when} (برلين) — فريم H1"
    )


def send(text: str) -> tuple[bool, str]:
    """Send one message. Returns (sent, detail)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False, "telegram_not_configured"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    last = "unknown"
    for _ in range(2):  # one retry, per the retry-once rule
        try:
            with httpx.Client(timeout=15) as client:
                r = client.post(url, json=payload)
            if r.status_code == 200 and r.json().get("ok"):
                return True, "sent"
            last = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
    return False, last
