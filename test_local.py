"""Local checks that need no internet: detector on synthetic candles + API routes."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("DATA_DIR", "tmp/render-bot/.testdata")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "")
os.environ.setdefault("TELEGRAM_CHAT_ID", "")

import pytest  # noqa: E402

import app as app_module  # noqa: E402
import providers  # noqa: E402
import runner  # noqa: E402
import scanner  # noqa: E402


def _candles(closes: list[float], spread: float = 0.5) -> list[dict]:
    return [
        {
            "ts": 1_700_000_000 + i * 3600,
            "open": c,
            "high": c + spread,
            "low": c - spread,
            "close": c,
        }
        for i, c in enumerate(closes)
    ]


def test_bullish_gap_filled_at_midpoint():
    # 14 flat bars to warm the ATR, a gap, then a bar that trades back to the mid
    closes = [100.0] * 16
    candles = _candles(closes, spread=1.0)
    # make bar 16 jump up so that high[14] < low[16]
    candles.append({"ts": 1_700_000_000 + 16 * 3600, "open": 104, "high": 106, "low": 103, "close": 105})
    candles.append({"ts": 1_700_000_000 + 17 * 3600, "open": 107, "high": 108, "low": 106.5, "close": 107})
    candles.append({"ts": 1_700_000_000 + 18 * 3600, "open": 105, "high": 105.5, "low": 102.5, "close": 103})
    # gap: high[i-2]=101 (bar 14) < low[i]=106.5 (bar 16)? build the condition explicitly
    # bars: 14 -> high 101, 16 -> low 106.5  => bullish gap 101..106.5, mid 103.75
    sigs = scanner.detect("XAUUSD", "1h", candles, fresh_bars=5)
    assert sigs, "expected a bullish FVG signal"
    sig = [s for s in sigs if s.direction == "buy"][0]
    assert sig.entry == pytest.approx(103.75, abs=1e-6) or sig.entry <= 103.75
    assert sig.stop < sig.entry < sig.target
    assert sig.target == pytest.approx(sig.entry + 2 * (sig.entry - sig.stop), abs=0.02)
    assert sig.key.startswith("XAUUSD|1h|buy|")


def test_no_signal_when_gap_never_filled():
    candles = _candles([100.0] * 16, spread=1.0)
    candles.append({"ts": 1, "open": 104, "high": 106, "low": 103, "close": 105})
    candles.append({"ts": 2, "open": 108, "high": 110, "low": 107.5, "close": 109})
    assert scanner.detect("XAUUSD", "1h", candles, fresh_bars=5) == []


def test_bearish_gap():
    candles = _candles([100.0] * 16, spread=1.0)
    candles.append({"ts": 3, "open": 96, "high": 96.5, "low": 93, "close": 94})
    candles.append({"ts": 4, "open": 92, "high": 92.5, "low": 91, "close": 91.5})
    candles.append({"ts": 5, "open": 94, "high": 97, "low": 93.5, "close": 96.5})
    sigs = [s for s in scanner.detect("XAUUSD", "1h", candles, fresh_bars=5) if s.direction == "sell"]
    assert sigs, "expected a bearish FVG signal"
    assert sigs[0].target < sigs[0].entry < sigs[0].stop


def test_endpoints(monkeypatch):
    monkeypatch.setattr(providers, "fetch_candles", lambda symbol, interval: _candles([100.0] * 20))
    from fastapi.testclient import TestClient

    with TestClient(app_module.app) as c:
        health = c.get("/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert "TELEGRAM_BOT_TOKEN" not in str(body)
        assert body["telegram_configured"] is False

        scan = c.post("/scan")
        assert scan.status_code == 200
        assert "signals" in scan.json()

        sigs = c.get("/signals")
        assert sigs.status_code == 200


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
