"""Small JSON state so the same gap is alerted once.

On Render's free plan the disk is not persistent: after a redeploy or a spin
down, the file starts empty and a still-live gap can alert one more time.
Attach a paid disk and point DATA_DIR at it if that matters.
"""

from __future__ import annotations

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
