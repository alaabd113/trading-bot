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
    path = _file()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
