"""Bot users: who may use the bot, who is waiting, who is blocked.

Any private chat that sends /start is registered with status ``pending`` and
gets one short auto reply; only the owner (admin) approves or blocks it from
Telegram only (/approve, /block, /unblock, /users); there is no admin web page.
Alerts and the market digest go to approved chats only.

The list lives in ``data/users.json`` and is part of the state snapshot
(``GET /state`` and ``PAPER_STATE_GZ``), so it survives a redeploy the same way
the paper book and the strategy books do.

The owner chat (TELEGRAM_CHAT_ID, or the first chat bound with /start when that
is unset) is always admin and cannot be blocked.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import store

STATUSES = ("pending", "approved", "blocked")


def _file() -> Path:
    return store.data_dir() / "users.json"


def admin_id() -> str:
    """The owner chat: TELEGRAM_CHAT_ID when set, else the chat bound at /start."""
    env = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env:
        return env
    try:
        return str(store.kv_get("owner_chat_id") or "").strip()
    except Exception:  # noqa: BLE001 - an unreadable store is "no admin yet"
        return ""


def all() -> dict:
    """Every registered chat, keyed by its Telegram id (strings)."""
    path = _file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    users = data.get("users") if isinstance(data, dict) else None
    return users if isinstance(users, dict) else {}


def replace_all(users: dict) -> None:
    """Overwrite the whole list (used by the snapshot restore)."""
    clean: dict = {}
    for cid, rec in (users or {}).items():
        if isinstance(rec, dict):
            item = dict(rec)
            item["id"] = str(cid)
            clean[str(cid)] = item
    store._write_json(_file(), {"version": 1, "at": store.now_iso(), "users": clean})


def _save(users: dict) -> None:
    replace_all(users)


def get(chat_id) -> dict | None:
    return all().get(str(chat_id or "").strip())


def is_admin(chat_id) -> bool:
    cid = str(chat_id or "").strip()
    return bool(cid) and cid == admin_id()


def status(chat_id) -> str | None:
    """admin | approved | pending | blocked, or None for an unknown chat."""
    cid = str(chat_id or "").strip()
    if not cid:
        return None
    if is_admin(cid):
        return "admin"
    rec = get(cid)
    if not rec:
        return None
    st = str(rec.get("status") or "pending")
    return st if st in STATUSES else "pending"


def is_allowed(chat_id) -> bool:
    return status(chat_id) in ("admin", "approved")


def register(chat_id, username=None, first_name=None, last_name=None) -> dict:
    """Remember this chat (pending unless it is the admin) and return its record."""
    cid = str(chat_id or "").strip()
    users = all()
    now = store.now_iso()
    rec = dict(users.get(cid) or {})
    if not rec:
        rec = {
            "id": cid,
            "status": "pending",
            "role": "user",
            "first_seen": now,
        }
    if is_admin(cid):
        rec["status"] = "approved"
        rec["role"] = "admin"
    uname = str(username or "").strip().lstrip("@")
    if uname:
        rec["username"] = uname
    full = " ".join(p for p in (str(first_name or "").strip(), str(last_name or "").strip()) if p)
    if full:
        rec["name"] = full
    rec["last_seen"] = now
    users[cid] = rec
    _save(users)
    return rec


def set_status(chat_id, new_status: str) -> dict | None:
    """Approve or block a registered chat; the admin can never be blocked."""
    if new_status not in STATUSES:
        return None
    cid = str(chat_id or "").strip()
    users = all()
    rec = users.get(cid)
    if not rec:
        return None
    if is_admin(cid):
        if new_status != "approved":
            return None
        rec["status"] = "approved"
        rec["role"] = "admin"
        users[cid] = rec
        _save(users)
        return rec
    if new_status == "blocked" and rec.get("status") != "blocked":
        rec["status_before_block"] = rec.get("status") or "pending"
    rec["status"] = new_status
    rec[f"{new_status}_at"] = store.now_iso()
    users[cid] = rec
    _save(users)
    return rec


def set_subscription(chat_id, subscribed: bool) -> dict | None:
    """Remember whether this chat is subscribed to the required channel."""
    cid = str(chat_id or "").strip()
    users = all()
    rec = users.get(cid)
    if not rec:
        return None
    rec["subscribed"] = bool(subscribed)
    rec["subscribed_at"] = store.now_iso()
    users[cid] = rec
    _save(users)
    return rec


def unblock(chat_id) -> dict | None:
    """Lift a block: back to the status it had before (approved or pending)."""
    rec = get(chat_id)
    if not rec:
        return None
    if is_admin(chat_id):
        return set_status(chat_id, "approved")
    if rec.get("status") != "blocked":
        return rec
    back = rec.get("status_before_block") or "approved"
    if back not in ("approved", "pending"):
        back = "approved"
    return set_status(chat_id, back)


def add_sim(name: str) -> dict | None:
    """Create (or reuse) a simulated trial account that only the admin sees."""
    label = str(name or "").strip()[:40]
    if not label:
        return None
    cid = f"sim:{label}"
    records = all()
    now = store.now_iso()
    rec = dict(
        records.get(cid)
        or {
            "id": cid,
            "status": "pending",
            "role": "sim",
            "sim": True,
            "first_seen": now,
        }
    )
    rec["name"] = label
    rec["sim"] = True
    rec["role"] = "sim"
    rec.setdefault("status", "pending")
    rec["last_seen"] = now
    records[cid] = rec
    _save(records)
    return rec


def listing() -> list[dict]:
    """Every record for display, with the admin always included."""
    records = dict(all())
    admin = admin_id()
    if admin and admin not in records:
        records[admin] = {
            "id": admin,
            "status": "approved",
            "role": "admin",
            "name": "الأدمن",
            "first_seen": None,
        }
    return list(records.values())


def approved_ids() -> list[str]:
    """Every chat that receives alerts: the admin first, then approved users."""
    out: list[str] = []
    admin = admin_id()
    if admin:
        out.append(admin)
    for cid, rec in all().items():
        if rec.get("status") == "approved" and cid not in out:
            out.append(cid)
    return out
