"""Small JSON state so the same gap is alerted once.

On Render's free plan the disk is not persistent: after a redeploy or a spin
down, the file starts empty and a still-live gap can alert one more time.
Durable state lives outside the host (see persist.py and PAPER_STATE_GZ).
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

MAX_SEEN = 500


def data_dir() -> Path:
    path = Path(os.environ.get("DATA_DIR", "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _file() -> Path:
    return data_dir() / "state.json"


def _write_json(path: Path, payload: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load() -> dict:
    path = _file()
    if not path.exists():
        return {"seen": [], "log": [], "last_scan": None, "last_error": None}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"seen": [], "log": [], "last_scan": None, "last_error": None}
    state.setdefault("seen", [])
    state.setdefault("log", [])
    state.setdefault("last_scan", None)
    state.setdefault("last_error", None)
    return state


def save(state: dict) -> None:
    state["seen"] = state["seen"][-MAX_SEEN:]
    state["log"] = state["log"][-200:]
    _write_json(_file(), state)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- key/value
# A separate file for the two things written outside the scan (the Telegram
# update offset and the last market read), so a scan and a poll cannot
# overwrite each other's half of the state.


def _kv_file() -> Path:
    return data_dir() / "kv.json"


def kv() -> dict:
    path = _kv_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def kv_get(key: str, default=None):
    return kv().get(key, default)


def kv_set(key: str, value) -> None:
    data = kv()
    data[key] = value
    data = dict(sorted(data.items()))
    _write_json(_kv_file(), data)


# --------------------------------------------------------------------------- snapshot / restore


def snapshot() -> dict:
    """The whole runtime state as one JSON-able dict (/state, backups)."""
    import paper  # local import: paper imports store
    import portfolio
    import stratbooks
    import users

    return {
        "version": 1,
        "at": now_iso(),
        "paper": paper.load(),
        "store": load(),
        "kv": kv(),
        "users": users.all(),
        "strategies": {bid: stratbooks.load(bid) for bid in stratbooks.BOOK_IDS},
        "club": portfolio.export(),
    }


def has_local_state() -> bool:
    return _file().exists()


def apply_payload(payload: dict) -> bool:
    """Write a whole snapshot (paper, store, kv, users, books, club) to disk."""
    if not isinstance(payload, dict):
        return False
    data_dir()
    paper_payload = payload.get("paper")
    if isinstance(paper_payload, dict):
        _write_json(data_dir() / "paper.json", paper_payload)
    elif "trades" in payload and "balance" in payload:
        _write_json(data_dir() / "paper.json", payload)
    if isinstance(payload.get("store"), dict):
        _write_json(_file(), payload["store"])
    if isinstance(payload.get("kv"), dict):
        _write_json(_kv_file(), payload["kv"])
    if isinstance(payload.get("users"), dict):
        import users

        users.replace_all(payload["users"])
    strategies = payload.get("strategies")
    if isinstance(strategies, dict):
        sdir = data_dir() / "strategies"
        sdir.mkdir(parents=True, exist_ok=True)
        for bid, book in strategies.items():
            if isinstance(book, dict) and isinstance(bid, str) and "/" not in bid:
                _write_json(sdir / f"{bid}.json", book)
    club = payload.get("club")
    if isinstance(club, dict):
        import portfolio

        portfolio.restore_state(club)
    return True


def decode_env_payload() -> dict | None:
    blob = (
        os.environ.get("PAPER_STATE_GZ")
        or os.environ.get("PAPER_STATE_JSON")
        or ""
    ).strip()
    if not blob:
        return None
    try:
        if blob.startswith("{"):
            payload = json.loads(blob)
        else:
            payload = json.loads(gzip.decompress(base64.b64decode(blob)).decode("utf-8"))
    except Exception:  # noqa: BLE001 - a bad value must not stop the service
        return None
    return payload if isinstance(payload, dict) else None


def restore_from_env() -> str:
    """Rebuild state on a fresh disk from PAPER_STATE_GZ / PAPER_STATE_JSON.

    Called at startup, before any loop runs. A host without a persistent disk
    wipes data/ on every deploy; with the snapshot stored in the environment
    the bot comes back with the same balance, trades and seen signals.
    """
    if has_local_state():
        return "exists"
    # Newest snapshot in the GitHub repo first (see persist.py); it applies the
    # payload itself and returns "restored:<source>". Falls through to the
    # environment snapshot when the repo gives nothing.
    try:
        import persist

        remote = persist.restore_latest()
        if remote not in ("empty", "unavailable", "invalid"):
            return remote
    except Exception:  # noqa: BLE001 - the repo must never block boot
        pass
    blob = (
        os.environ.get("PAPER_STATE_GZ")
        or os.environ.get("PAPER_STATE_JSON")
        or ""
    ).strip()
    if not blob:
        return "empty"
    payload = decode_env_payload()
    if payload is None:
        return "invalid"
    apply_payload(payload)
    return "restored"
