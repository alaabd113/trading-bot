"""Subscriber club: one shared signal log and one virtual wallet per member.

Every signal the bot sends to subscribers gets a number (#1, #2, … shared by
all members). A member is "in" a trade only when its open card was actually
delivered to them (a receipt); only then do its results move their wallet,
so a member's book starts counting from the moment they are activated.

Each wallet starts at 1,000 USD. A trade settles once: at TP1 when TP1 is hit
(win, and a later stop does not take it back — the same rule the admin books
use), or at the exit price when it closes without TP1 (stop / be / manual /
timeout). Optional TP2/TP3 updates are informational and never change the
balance. Member cards carry only the public signal fields: no lot size, no
risk amount, no strategy book name or balance.

State lives in ``data/club.json`` and is part of ``GET /state`` and
``PAPER_STATE_GZ`` so wallets survive a redeploy.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import messages as m
import store
import telegram
import users

START = float(os.environ.get("CLUB_START_BALANCE", "1000"))


def _file() -> Path:
    return store.data_dir() / "club.json"


def fresh() -> dict:
    return {"version": 1, "created_at": store.now_iso(), "next_seq": 1, "signals": {}, "receipts": {}, "results": {}}


def load() -> dict:
    path = _file()
    if not path.exists():
        return fresh()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return fresh()
    if not isinstance(state, dict):
        return fresh()
    for key, value in fresh().items():
        state.setdefault(key, value)
    if not isinstance(state.get("signals"), dict):
        state["signals"] = {}
    if not isinstance(state.get("receipts"), dict):
        state["receipts"] = {}
    if not isinstance(state.get("results"), dict):
        state["results"] = {}
    return state


def save(state: dict) -> None:
    path = _file()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def export() -> dict:
    return load()


def restore_state(payload: dict) -> None:
    """Write a snapshot from /state back to data/club.json (redeploy restore)."""
    if not isinstance(payload, dict):
        return
    store._write_json(_file(), payload)


def ref_for(book: str, trade: dict) -> str:
    return f"{book}:{trade.get('key')}:{trade.get('id')}"


# --------------------------------------------------------------------------- signals + receipts


def record_open(book: str, trade: dict, now: float | None = None) -> dict:
    """Number a new signal once; returns its shared record."""
    state = load()
    ref = ref_for(book, trade)
    existing = state["signals"].get(ref)
    if existing:
        return existing
    seq = int(state.get("next_seq") or 1)
    entry = float(trade["entry"])
    symbol = str(trade["symbol"])
    stop = trade.get("stop")
    if stop in (None, ""):
        stop = trade.get("stop_now", entry)
    tp1 = trade.get("tp1")
    if tp1 in (None, ""):
        tp1 = trade.get("target")
    tp2 = trade.get("tp2")
    tp3 = trade.get("tp3")
    if tp3 is not None and tp2 is not None and abs(float(tp3) - float(tp2)) < 1e-12:
        tp3 = None
    sig = {
        "seq": seq,
        "ref": ref,
        "book": book,
        "symbol": symbol,
        "side": "buy" if str(trade.get("direction") or "").lower() == "buy" else "sell",
        "entry": entry,
        "stop": float(stop),
        "tp1": float(tp1) if tp1 not in (None, "") else None,
        "tp2": float(tp2) if tp2 not in (None, "") else None,
        "tp3": float(tp3) if tp3 not in (None, "") else None,
        "units": float(trade.get("units") or 0.0),
        "opened": int(now or time.time()),
        "current_stop": float(stop),
        "highest": 0,
        "ended": 0,
    }
    state["signals"][ref] = sig
    state["next_seq"] = seq + 1
    save(state)
    return sig


def give_receipt(chat_id, ref: str) -> bool:
    """Record that this member actually received the open card."""
    cid = str(chat_id or "").strip()
    if not cid:
        return False
    state = load()
    if ref not in state["signals"]:
        return False
    items = state["receipts"].setdefault(cid, [])
    if ref in items:
        return False
    items.append(ref)
    save(state)
    return True


def has_receipt(chat_id, ref: str) -> bool:
    state = load()
    return ref in (state["receipts"].get(str(chat_id or "").strip()) or [])


def receipt_members(ref: str) -> list[str]:
    state = load()
    return [cid for cid, refs in state["receipts"].items() if ref in (refs or [])]


def settle(ref: str, price: float | None, reason: str, now: float | None = None) -> dict | None:
    """Book one result for a signal, once. Returns the result or None."""
    state = load()
    sig = state["signals"].get(ref)
    if not sig or ref in state["results"] or price is None:
        return None
    sign = 1.0 if sig.get("side") == "buy" else -1.0
    move = (float(price) - float(sig["entry"])) * sign
    cents = int(round(move * float(sig.get("units") or 0.0) * 100))
    result = {
        "reason": str(reason or "close"),
        "price": float(price),
        "cents": cents,
        "settled": int(now or time.time()),
    }
    state["results"][ref] = result
    save(state)
    return result


def mark_high(ref: str, level: int) -> None:
    state = load()
    sig = state["signals"].get(ref)
    if not sig:
        return
    if int(sig.get("highest") or 0) < int(level):
        sig["highest"] = int(level)
        save(state)


def mark_ended(ref: str) -> None:
    state = load()
    sig = state["signals"].get(ref)
    if not sig or sig.get("ended"):
        return
    sig["ended"] = 1
    save(state)


def result_for(ref: str) -> dict | None:
    return (load().get("results") or {}).get(ref)


# --------------------------------------------------------------------------- wallets


def balance(chat_id) -> float:
    state = load()
    refs = state["receipts"].get(str(chat_id or "").strip()) or []
    cents = 0
    for ref in refs:
        res = state["results"].get(ref)
        if res:
            cents += int(res.get("cents") or 0)
    return round(START + cents / 100.0, 2)


def stats(chat_id) -> dict:
    state = load()
    cid = str(chat_id or "").strip()
    refs = state["receipts"].get(cid) or []
    closed: list[int] = []
    open_count = 0
    for ref in refs:
        res = state["results"].get(ref)
        if res:
            closed.append(int(res.get("cents") or 0))
        else:
            sig = state["signals"].get(ref) or {}
            if not sig.get("ended"):
                open_count += 1
    wins = len([c for c in closed if c > 0])
    total = START + sum(closed) / 100.0
    return {
        "balance": round(total, 2),
        "start_balance": START,
        "net": round(total - START, 2),
        "closed": len(closed),
        "wins": wins,
        "losses": len(closed) - wins,
        "open": open_count,
        "win_rate": round(100.0 * wins / len(closed), 1) if closed else 0.0,
    }


def history(chat_id, page: int = 0, per: int = 4) -> dict:
    """One member's received signals, newest first, a page at a time."""
    state = load()
    refs = list(state["receipts"].get(str(chat_id or "").strip()) or [])
    refs.reverse()
    page = max(0, int(page))
    total = len(refs)
    slice_refs = refs[page * per : page * per + per]
    items = []
    for ref in slice_refs:
        sig = state["signals"].get(ref)
        if not sig:
            continue
        items.append(
            {
                "key": ref,
                "signal": sig,
                "result": state["results"].get(ref),
                "kind": "close" if state["results"].get(ref) else "status",
            }
        )
    return {
        "items": items,
        "page": page,
        "per": per,
        "total": total,
        "has_prev": page > 0,
        "has_next": (page + 1) * per < total,
    }


def admin_feed(page: int = 0, per: int = 4) -> dict:
    """Every signal for the owner: open ones first, then the latest closed."""
    state = load()
    signals = sorted(state["signals"].values(), key=lambda s: int(s.get("seq") or 0), reverse=True)
    active = [s for s in signals if not s.get("ended") and s["ref"] not in state["results"]]
    closed = [s for s in signals if s.get("ended") or s["ref"] in state["results"]]
    records = active + closed[: max(per, 10)]
    page = max(0, int(page))
    total = len(records)
    items = []
    for sig in records[page * per : page * per + per]:
        res = state["results"].get(sig["ref"])
        items.append(
            {
                "key": sig["ref"],
                "signal": sig,
                "result": res,
                "kind": "close" if res else "status",
            }
        )
    return {
        "items": items,
        "page": page,
        "per": per,
        "total": total,
        "has_prev": page > 0,
        "has_next": (page + 1) * per < total,
    }


# --------------------------------------------------------------------------- cards


def _q(value, symbol: str) -> str:
    return m.price(float(value), symbol)


def _result_title(result: dict) -> str:
    reason = str((result or {}).get("reason") or "")
    if reason in ("tp1", "target"):
        return f"✅ <b>تحقق الهدف الأول · {m.iso('Tp1')}</b>"
    if reason == "stop":
        return "🛑 <b>إغلاق بالوقف</b>"
    if reason == "be":
        return "🛡 <b>خروج عند الدخول</b>"
    if reason == "manual":
        return "🏁 <b>إغلاق يدوي</b>"
    if reason == "timeout":
        return "⏳ <b>انتهاء المهلة</b>"
    return "🏁 <b>إغلاق</b>"


def public_card(
    sig: dict,
    kind: str,
    result: dict | None = None,
    balance_after: float | None = None,
    settled_now: bool = False,
) -> str:
    """The subscriber-facing card: only public fields, never lot/risk/book name."""
    symbol = str(sig.get("symbol") or "-")
    seq = m.code("#" + str(sig.get("seq")))
    side = m.SIDE.get(str(sig.get("side") or ""), str(sig.get("side") or "-"))
    head = [
        f"الاتجاه: {side}",
        f"الأصل: {m.name(symbol)}",
        f"رقم الإشارة: {seq}",
        f"الدخول: {_q(sig['entry'], symbol)}",
    ]
    if kind == "open":
        fields = list(head)
        fields.append(f"الوقف: {_q(sig['stop'], symbol)}")
        if sig.get("tp1") is not None:
            fields.append(f"الهدف المعتمد {m.iso('Tp1')}: {_q(sig['tp1'], symbol)}")
        optional = [(n, sig.get("tp" + str(n))) for n in (2, 3) if sig.get("tp" + str(n)) is not None]
        if optional:
            fields.append("")
            fields.append("للمتابعة الاختيارية فقط")
            for level, value in optional:
                fields.append(f"{m.iso('Tp' + str(level))}: {_q(value, symbol)}")
        return m.block("📡 <b>إشارة جديدة</b>", fields, "<i>تُقفل المحاكاة عند الهدف الأول أو الخروج قبله.</i>")

    if kind in ("tp1", "tp2", "tp3"):
        level = int(kind[-1])
        title = (
            f"✅ <b>تحقق الهدف الأول · {m.iso('Tp1')}</b>"
            if level == 1
            else f"📌 <b>متابعة اختيارية · {m.iso('Tp' + str(level))}</b>"
        )
        value = sig.get("tp" + str(level))
        fields = list(head)
        fields.append(f"تحقق {m.iso('Tp' + str(level))}: {_q(value, symbol)}")
        if level == 1 and result is not None and balance_after is not None:
            cents = int(result.get("cents") or 0)
            fields += [
                "",
                f"قبل الإغلاق: {m.money(balance_after - cents / 100.0)}",
                f"أثر الإغلاق: {m.signed_money(cents / 100.0)}",
                f"رصيدك: {m.money(balance_after)}",
            ]
            note = "<i>ثُبّتت نتيجة الهدف الأول — الأهداف الإضافية لا تغيّر الرصيد.</i>"
        else:
            note = "<i>ثُبّتت نتيجة الهدف الأول سابقاً — لا إضافة جديدة للرصيد.</i>"
        return m.block(title, fields, note)

    # close / status
    title = _result_title(result or {})
    fields = list(head)
    if result is not None:
        fields.append(f"الخروج: {_q(result.get('price') or sig['entry'], symbol)}")
        if balance_after is not None:
            cents = int(result.get("cents") or 0)
            if settled_now:
                fields += [
                    "",
                    f"قبل الإغلاق: {m.money(balance_after - cents / 100.0)}",
                    f"أثر الإغلاق: {m.signed_money(cents / 100.0)}",
                ]
            fields.append(f"رصيدك: {m.money(balance_after)}")
    note = "<i>نتيجة افتراضية قبل الرسوم. المتابعة بعد الهدف الأول لا تغيّر الرصيد.</i>"
    if result is not None and not settled_now:
        note = "<i>إغلاق بعد تثبيت نتيجة الهدف الأول — لا تغيير على الرصيد.</i>"
    return m.block(title, fields, note)


# --------------------------------------------------------------------------- delivery


def _member_targets() -> list[str]:
    """Active subscriber chats (admin excluded) allowed to receive right now."""
    if not telegram.token_present() or telegram.maintenance_on():
        return []
    admin = users.admin_id()
    targets = [cid for cid in users.approved_ids() if str(cid) != str(admin)]
    channel = telegram.required_channel()
    if channel:
        targets = [cid for cid in targets if telegram.subscribed_to_channel(cid, channel)]
    return targets


def _send_admin(admin_text: str, keyboard=None, admin_extra=None) -> tuple[bool, str]:
    admin = users.admin_id()
    if not admin:
        return False, "no_admin"
    keys = keyboard
    if admin_extra:
        keys = list(keyboard or []) + list(admin_extra)
    return telegram.send(admin_text, keys, chat_id=admin)


def open_signal(book: str, trade: dict, admin_text: str, keyboard=None, admin_extra=None, send: bool = True) -> tuple[bool, str]:
    """Number the signal, send the admin copy, then the members' open cards.

    A member gets a receipt only when the open card was actually sent to them.
    """
    if not send:
        return False, "not_sent_dry_run"
    if telegram.maintenance_on() or not telegram.token_present():
        return False, "maintenance" if telegram.maintenance_on() else "telegram_not_configured"
    sig = record_open(book, trade)
    ref = sig["ref"]
    ok_admin, detail = _send_admin(admin_text, keyboard, admin_extra)
    sent_member = False
    card = public_card(sig, "open")
    for cid in _member_targets():
        ok, member_detail = telegram.send(card, chat_id=cid)
        if ok:
            give_receipt(cid, ref)
            sent_member = True
        else:
            detail = member_detail
    return (True, "sent") if (ok_admin or sent_member) else (False, detail)


def update_signal(book: str, trade: dict, kind: str, admin_text: str, keyboard=None, admin_extra=None, send: bool = True) -> tuple[bool, str]:
    """Send an update (tp1/tp2/tp3/close) to the admin and to members in the trade."""
    if not send:
        return False, "not_sent_dry_run"
    if telegram.maintenance_on() or not telegram.token_present():
        return False, "maintenance" if telegram.maintenance_on() else "telegram_not_configured"
    ref = ref_for(book, trade)
    state = load()
    sig = state["signals"].get(ref)
    result = None
    settled_now = False
    if sig is not None:
        if kind == "tp1":
            mark_high(ref, 1)
            if result_for(ref) is None and sig.get("tp1") is not None:
                result = settle(ref, sig["tp1"], "tp1")
                settled_now = result is not None
        elif kind == "tp2":
            mark_high(ref, 2)
            if result_for(ref) is None and sig.get("tp1") is not None:
                result = settle(ref, sig["tp1"], "tp1")
                settled_now = result is not None
        elif kind == "tp3":
            mark_high(ref, 3)
        elif kind == "close":
            mark_ended(ref)
            result = result_for(ref)
            if result is None:
                hit1 = bool(trade.get("hit1") or trade.get("hit_tp1")) or trade.get("reason") == "target"
                if hit1 and sig.get("tp1") is not None:
                    result = settle(ref, sig["tp1"], "tp1")
                else:
                    result = settle(ref, trade.get("exit"), trade.get("reason") or "close")
                settled_now = result is not None
        result = result or result_for(ref)
    ok_admin, detail = _send_admin(admin_text, keyboard, admin_extra)
    sent_member = False
    if sig is not None:
        members = receipt_members(ref)
        for cid in members:
            if not users.is_allowed(cid):
                continue
            if kind == "close":
                card = public_card(
                    sig, "close", result=result, balance_after=balance(cid), settled_now=settled_now
                )
            elif kind in ("tp1", "tp2", "tp3"):
                card = public_card(sig, kind, result=result, balance_after=balance(cid))
            else:
                continue
            ok, member_detail = telegram.send(card, chat_id=cid)
            if ok:
                sent_member = True
            else:
                detail = member_detail
    return (True, "sent") if (ok_admin or sent_member) else (False, detail)
