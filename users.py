"""Bot users: who may use the bot, who is waiting, who is blocked, subscriptions.

Any private chat that sends /start is registered with status ``pending`` and
gets one short auto reply; only the owner (admin) approves or blocks it from
Telegram only (/approve, /block, /unblock, /users, /grant); there is no admin
web page. Alerts and the market digest go to approved chats whose subscription
is active only.

Subscriptions are time-boxed: /approve (or the activation button) starts a
30-day subscription and stores its end in ``until`` (epoch seconds);
/grant <id> <days> adds days on top of an active one or starts from now;
an expired subscription stops deliveries while the record stays registered
and shows as ``expired`` (derived from ``until``, never a second status field).
A record approved before subscriptions existed (no ``until``) stays active.

The list lives in ``data/users.json`` and is part of the state snapshot
(``GET /state`` and ``PAPER_STATE_GZ``), so it survives a redeploy the same way
the paper book and the strategy books do.

The owner chat (TELEGRAM_CHAT_ID, or the first chat bound with /start when that
is unset) is always admin and cannot be blocked.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import store

STATUSES = ("pending", "approved", "blocked")
GRANT_DAYS = 30
MAX_GRANT_DAYS = 3650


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


# --------------------------------------------------------------------------- subscription


def until_of(rec: dict | None) -> int | None:
    """The subscription's end (epoch seconds), or None for a legacy record."""
    until = (rec or {}).get("until")
    if until in (None, ""):
        return None
    try:
        return int(float(until))
    except (TypeError, ValueError):
        return None


def active(rec: dict | None) -> bool:
    """True while this record may receive alerts (admin is handled separately)."""
    rec = rec or {}
    if rec.get("sim"):
        return False
    if str(rec.get("status") or "") != "approved":
        return False
    until = until_of(rec)
    if until is None:
        return True
    return until > time.time()


def effective(rec: dict | None) -> str:
    """The status a record shows: pending | approved | expired | blocked."""
    rec = rec or {}
    st = str(rec.get("status") or "pending")
    if st == "approved" and not rec.get("sim") and not active(rec):
        return "expired"
    return st if st in STATUSES else "pending"


def status(chat_id) -> str | None:
    """admin | approved | expired | pending | blocked, or None for an unknown chat."""
    cid = str(chat_id or "").strip()
    if not cid:
        return None
    if is_admin(cid):
        return "admin"
    rec = get(cid)
    if not rec:
        return None
    return effective(rec)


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


def grant(chat_id, days: int = GRANT_DAYS, renew: bool = True, request_id: int = 0) -> dict | None:
    """Start or extend a subscription by *days*. Blocked/admin/sim refused.

    ``renew=True`` adds days on top of an active subscription; ``renew=False``
    only activates a pending or expired one (an already active member is left
    as is, so a replayed approval button never extends twice). ``request_id``
    (the Telegram message id of /grant) makes a redelivered command a no-op.
    """
    try:
        days = int(days)
    except (TypeError, ValueError):
        return None
    if not (1 <= days <= MAX_GRANT_DAYS):
        return None
    cid = str(chat_id or "").strip()
    if not cid.isdecimal() or is_admin(cid):
        return None
    records = all()
    rec = records.get(cid)
    if not rec or rec.get("sim") or rec.get("status") == "blocked":
        return None
    if request_id and int(request_id) <= int(rec.get("last_grant_msg") or 0):
        return rec
    if active(rec) and not renew:
        return rec
    now = int(time.time())
    current = until_of(rec) or 0
    rec["status"] = "approved"
    rec["until"] = max(now, current) + days * 86400
    rec["approved_at"] = store.now_iso()
    rec["granted_days"] = days
    if request_id:
        rec["last_grant_msg"] = int(request_id)
    records[cid] = rec
    _save(records)
    return rec


def set_status(chat_id, new_status: str) -> dict | None:
    """Approve (30 days), block or pause a registered chat; the admin is safe."""
    if new_status not in STATUSES:
        return None
    cid = str(chat_id or "").strip()
    records = all()
    rec = records.get(cid)
    if not rec:
        return None
    if is_admin(cid):
        if new_status != "approved":
            return None
        rec["status"] = "approved"
        rec["role"] = "admin"
        records[cid] = rec
        _save(records)
        return rec
    if new_status == "approved":
        return grant(cid, GRANT_DAYS, renew=False)
    if new_status == "blocked" and rec.get("status") != "blocked":
        rec["status_before_block"] = rec.get("status") or "pending"
    rec["status"] = new_status
    rec[f"{new_status}_at"] = store.now_iso()
    records[cid] = rec
    _save(records)
    return rec


MAX_LABEL = 40
MAX_NOTE = 80


def label_of(rec: dict | None) -> str:
    """The admin-given name when set, else the Telegram name."""
    rec = rec or {}
    label = " ".join(str(rec.get("label") or "").split()).strip()
    if label:
        return label
    return " ".join(str(rec.get("name") or "").split()).strip()


def set_label(chat_id, label, note=None) -> dict | None:
    """Save the admin's own name for a record (``-`` clears it).

    Works for any registered record and for the admin himself. ``note`` is an
    optional short note: None leaves the saved note as it was, an empty string
    clears it.
    """
    cid = str(chat_id or "").strip()
    if not cid:
        return None
    clean = " ".join(str(label or "").split()).strip()
    records = all()
    rec = records.get(cid)
    if rec is None:
        if not is_admin(cid):
            return None
        rec = {
            "id": cid,
            "status": "approved",
            "role": "admin",
            "first_seen": store.now_iso(),
        }
    if clean in ("-", "—"):
        rec.pop("label", None)
        rec.pop("note", None)
        rec["label_at"] = store.now_iso()
        records[cid] = rec
        _save(records)
        return rec
    if not clean:
        return None
    rec["label"] = clean[:MAX_LABEL]
    rec["label_at"] = store.now_iso()
    if note is not None:
        short = " ".join(str(note).split()).strip()[:MAX_NOTE]
        if short:
            rec["note"] = short
        else:
            rec.pop("note", None)
    records[cid] = rec
    _save(records)
    return rec


def mark_notified(chat_id) -> None:
    """Remember that the admin has been told this chat asked to join."""
    cid = str(chat_id or "").strip()
    records = all()
    rec = records.get(cid)
    if not rec:
        return
    rec["notified"] = True
    rec["notified_at"] = store.now_iso()
    records[cid] = rec
    _save(records)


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
    """Lift a block: back to the status it had before, without touching ``until``."""
    rec = get(chat_id)
    if not rec:
        return None
    if is_admin(chat_id):
        return set_status(chat_id, "approved")
    if rec.get("status") != "blocked":
        return rec
    back = rec.get("status_before_block") or "pending"
    if back not in ("approved", "pending"):
        back = "pending"
    records = all()
    rec = records.get(str(chat_id).strip())
    if not rec:
        return None
    rec["status"] = back
    rec["unblocked_at"] = store.now_iso()
    records[str(chat_id).strip()] = rec
    _save(records)
    return rec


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
    """Chats that receive alerts: the admin first, then active subscribers."""
    out: list[str] = []
    admin = admin_id()
    if admin:
        out.append(admin)
    for cid, rec in all().items():
        if cid.isdecimal() and cid not in out and active(rec):
            out.append(cid)
    return out
