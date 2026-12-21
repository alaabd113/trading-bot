"""Durable state outside Render's ephemeral disk (GitHub repo, public or private).

Why: the free Render service wipes data/ on every restart, so the bot came back
from the static PAPER_STATE_GZ snapshot stored in the environment — every
approval, subscription and trade made after that snapshot was lost, users went
back to pending and old gaps were alerted a second time.

How it works:
  * restore_latest() runs at startup, before the loops: it reads the newest
    snapshot from the repo (backup/state-live.json.gz, else backup/state.json)
    and from the environment, and applies whichever is newer.
  * push_loop() (in app.py) runs every STATE_PUSH_SECONDS (10): when the
    meaningful state changed it writes the gzipped snapshot back to the repo
    through the GitHub contents API. Without a token it does nothing and
    /health says so.
  * Reading a public repo needs no token; writing needs GITHUB_STATE_TOKEN
    (or GITHUB_TOKEN) with contents: read/write on the repo.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import urllib.parse

import httpx

import store

REPO = (os.environ.get("STATE_REPO", "alaabd113/trading-bot") or "").strip().strip("/")
BRANCH = (os.environ.get("STATE_BRANCH", "main") or "main").strip()
LIVE_PATH = (os.environ.get("STATE_LIVE_PATH", "backup/state-live.json.gz") or "").strip().strip("/")
SEED_PATH = (os.environ.get("STATE_SEED_PATH", "backup/state.json") or "").strip().strip("/")
PUSH_SECONDS = max(5, int(os.environ.get("STATE_PUSH_SECONDS", "10") or "10"))
TIMEOUT = 15.0


def token() -> str:
    return (
        os.environ.get("GITHUB_STATE_TOKEN")
        or os.environ.get("GITHUB_TOKEN")
        or os.environ.get("GH_TOKEN")
        or ""
    ).strip()


status: dict = {
    "repo": REPO,
    "branch": BRANCH,
    "live_path": LIVE_PATH,
    "enabled": bool(token()),
    "restore": None,
    "restore_at": None,
    "pushes": 0,
    "last_push": None,
    "last_error": None,
    "last_sha": None,
}


def _raw_url(path: str) -> str:
    return f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{urllib.parse.quote(path)}"


def _api_url(path: str) -> str:
    return f"https://api.github.com/repos/{REPO}/contents/{urllib.parse.quote(path)}"


def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": "msnr-fvg-bot"}
    t = token()
    if t:
        h["Authorization"] = f"Bearer {t}"
    return h


def _parse_blob(path: str, body: bytes) -> dict | None:
    try:
        if path.endswith(".gz"):
            text = gzip.decompress(body).decode("utf-8")
        else:
            text = body.decode("utf-8")
        payload = json.loads(text)
    except Exception:  # noqa: BLE001 - corrupt remote file must not stop boot
        return None
    return payload if isinstance(payload, dict) else None


def _fetch_raw(path: str) -> dict | None:
    try:
        r = httpx.get(_raw_url(path), headers=_headers(), timeout=TIMEOUT, follow_redirects=True)
        if r.status_code != 200:
            return None
        return _parse_blob(path, r.content)
    except Exception:  # noqa: BLE001
        return None


def latest_remote() -> tuple[dict | None, str | None]:
    """Newest snapshot in the repo: the live file first, the daily backup second."""
    best: tuple[dict | None, str | None] = (None, None)
    for path in (LIVE_PATH, SEED_PATH):
        if not path:
            continue
        payload = _fetch_raw(path)
        if not payload:
            continue
        if best[0] is None or str(payload.get("at") or "") > str(best[0].get("at") or ""):
            best = (payload, path)
        if path == LIVE_PATH and payload:
            break
    return best


def _at(payload: dict | None) -> str:
    return str((payload or {}).get("at") or "")


def restore_latest() -> str:
    """Startup restore: the newest of repo snapshot and environment snapshot."""
    if store.has_local_state():
        status["restore"] = "exists"
        return "exists"
    env_payload = store.decode_env_payload()
    remote, path = latest_remote()
    chosen, source = env_payload, "env"
    if remote and _at(remote) >= _at(env_payload):
        chosen, source = remote, path or "github"
    if not chosen:
        status["restore"] = "empty"
        return "empty"
    store.apply_payload(chosen)
    status["restore"] = source
    status["restore_at"] = _at(chosen)
    return f"restored:{source}" if source != "env" else "restored"


# --------------------------------------------------------------------------- push


def fingerprint(snap: dict) -> str:
    """What must survive a restart; ignores volatile fields (kv, scan clock)."""
    paper = snap.get("paper") or {}
    trades = paper.get("trades") or []
    core = {
        "paper": {
            "balance": paper.get("balance"),
            "next_id": paper.get("next_id"),
            "trades": [
                [t.get("id"), t.get("status"), t.get("exit"), t.get("pnl"), t.get("closed_at")]
                for t in trades
            ],
        },
        "users": {
            k: [v.get("status"), v.get("until"), v.get("name"), v.get("blocked")]
            for k, v in sorted((snap.get("users") or {}).items())
        },
        "seen": len((snap.get("store") or {}).get("seen") or []),
        "log": len((snap.get("store") or {}).get("log") or []),
        "strategies": {
            bid: {
                "balance": (book or {}).get("balance"),
                "trades": len((book or {}).get("trades") or []),
                "pending": len((book or {}).get("pending") or []),
            }
            for bid, book in sorted((snap.get("strategies") or {}).items())
        },
        "club": snap.get("club"),
    }
    blob = json.dumps(core, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


_last_fp: str | None = None


def prime_fingerprint() -> None:
    """After a restore: the remote already holds this state, do not push it back."""
    global _last_fp
    try:
        _last_fp = fingerprint(store.snapshot())
    except Exception:  # noqa: BLE001
        _last_fp = None


def _put_live(blob_gz: bytes, message: str) -> str:
    """Create or update LIVE_PATH on the branch; returns the new sha."""
    url = _api_url(LIVE_PATH)
    content = base64.b64encode(blob_gz).decode("ascii")
    sha = None
    try:
        r = httpx.get(url, headers=_headers(), params={"ref": BRANCH}, timeout=TIMEOUT)
        if r.status_code == 200:
            sha = (r.json() or {}).get("sha")
    except Exception:  # noqa: BLE001
        sha = None
    for _attempt in range(2):
        body = {"message": message, "content": content, "branch": BRANCH}
        if sha:
            body["sha"] = sha
        r = httpx.put(url, headers=_headers(), json=body, timeout=TIMEOUT)
        if r.status_code in (200, 201):
            return (r.json().get("content") or {}).get("sha") or ""
        if r.status_code == 409 and not sha:
            continue
        raise RuntimeError(f"put {r.status_code}: {r.text[:200]}")
    raise RuntimeError("put failed")


def push_if_changed(force: bool = False) -> bool:
    """Write the current snapshot to the repo when it meaningfully changed."""
    global _last_fp
    if not token():
        return False
    snap = store.snapshot()
    fp = fingerprint(snap)
    if not force and fp == _last_fp:
        return False
    blob = gzip.compress(json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    try:
        sha = _put_live(blob, f"state {snap.get('at')}")
    except Exception as exc:  # noqa: BLE001
        status["last_error"] = f"{type(exc).__name__}: {exc}"
        return False
    status["pushes"] += 1
    status["last_push"] = snap.get("at")
    status["last_sha"] = sha
    status["last_error"] = None
    _last_fp = fp
    return True
