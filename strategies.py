"""Signal detection ported from the gold system (backup 2026-11-26).

Five strategies, each tested in the gold-system backtests (cost 0.0001 x entry):

  * HERMES_SAC      - sweep + strong close, LIMIT at the retest   (M15)
  * FVG_FOUR_RULES  - aligned H4 gap, LIMIT at the gap midpoint   (M15 + H4)
  * ALAA_SMC_GOLD   - bullish structure + golden zone, market     (M15)
  * CRT_CISD_CLOSE  - CRT sweep + CISD close, filled at the close  (M15)
                      of the signal candle c3 (the close-candle variant)
  * ALAA_ADV        - "Alaa mutatawera": six-timeframe vote on M5,
                      CHOP filter, H1 EMA200 bias and an M1 pullback
                      trigger (M1/M5/M15/H1/H4/D1)

The rules, the gates (v31_gate + opposing-ADX filter), the risk cap
(0.00375 x entry) and the 2-decimal rounding are copied from the engine
files (qth_strategies.py, gold_alaa_advanced.py, tmp/gold-analysis/crt_close.py)
so a live signal is the same signal the tests counted. Pure Python, no numpy.
"""

from __future__ import annotations

import math

CAP_FRAC = 0.00375
COST_FRAC = 0.0001
LIMIT_FILL_BARS = 16
MAX_HOLD_BARS = 672  # 7 days on M15 (the reference timeout)
CRT_STOP_WIDEN_USD = 2.0
ALAA_STOP_WIDEN_USD = 5.0
ALAA_STOP_CAP_USD = 25.0

FAMILY_RR = {
    "SCALP_INTRADAY": 1.5,
    "STRUCTURAL_SMC": 2.0,
    "CORE_HERMES_TALARIA": 2.5,
    "MACRO_KNOCKOUT_TRAP": 3.0,
    "PROP_FIRM_CHALLENGE": 4.0,
}

STRATEGY_IDS = ("SAC", "FVG4", "SMC", "CRT_CLOSE", "ALAA_ADV")

# Alaa advanced constants (gold_alaa_advanced.py, live version 1.1)
TFS = ("1m", "5m", "15m", "1h", "4h", "1d")
DUR = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
NEED = {"1m": 700, "5m": 700, "15m": 600, "1h": 600, "4h": 600, "1d": 600}
WARMUP = 420
EPS_ATR = 0.05
SCORE_THRESHOLD = 75
SCORE_MARGIN = 15
SUMMARY_THRESHOLD = 60
SUMMARY_MARGIN = 10
CHOP_MAX = 55.0
MIN_ACTIVE_VOTES = 2
PB_LOOKBACK = 6
BODY_MIN = 0.30
LOC_MIN = 0.60
EXT_MAX = 1.25
TRIGGER_SCAN = 3


# --------------------------------------------------------------------------- candles


def enrich(candles: list[dict]) -> list[dict]:
    """The engine's candle shape from the bot's {ts, open, high, low, close}."""
    out = []
    for c in candles:
        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        rng = h - l
        body = abs(cl - o)
        ts = int(c["ts"])
        out.append(
            {
                "t": ts,
                "ts": ts,
                "o": o,
                "h": h,
                "l": l,
                "c": cl,
                "range": rng,
                "body": body,
                "body_ratio": body / rng if rng > 0 else 0.0,
                "upper_wick": h - max(o, cl),
                "lower_wick": min(o, cl) - l,
                "bull": cl > o,
                "bear": cl < o,
            }
        )
    return out


# --------------------------------------------------------------------------- indicators


def atr(cs: list[dict], p: int = 14) -> float:
    if len(cs) < 2:
        return cs[-1]["range"] if cs else 1.0
    trs = [
        max(cs[i]["h"] - cs[i]["l"], abs(cs[i]["h"] - cs[i - 1]["c"]), abs(cs[i]["l"] - cs[i - 1]["c"]))
        for i in range(1, len(cs))
    ]
    window = trs[-p:] if len(trs) >= p else trs
    return max(sum(window) / len(window), 1e-6)


def ema_last(vals: list[float], p: int) -> float:
    k = 2 / (p + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def fractal_swings(cs: list[dict], left: int = 1, right: int = 1):
    highs, lows = [], []
    n = len(cs)
    for i in range(left, n - right):
        h, l = cs[i]["h"], cs[i]["l"]
        if all(h > cs[j]["h"] for j in range(i - left, i + right + 1) if j != i):
            highs.append((i, h))
        if all(l < cs[j]["l"] for j in range(i - left, i + right + 1) if j != i):
            lows.append((i, l))
    return highs, lows


def four_point_ms(cs: list[dict]) -> str:
    highs, lows = fractal_swings(cs, 1, 1)
    pts = sorted([(i, "H", p) for i, p in highs] + [(i, "L", p) for i, p in lows])
    if len(pts) < 4:
        return "UNDEFINED"
    for end in range(len(pts), 3, -1):
        seq = pts[end - 4:end]
        kinds = [x[1] for x in seq]
        if kinds == ["L", "H", "L", "H"]:
            p1, p2, p3, p4 = seq
            if p3[2] > p1[2] and p4[2] > p2[2]:
                return "BULLISH"
        elif kinds == ["H", "L", "H", "L"]:
            p1, p2, p3, p4 = seq
            if p3[2] < p1[2] and p4[2] < p2[2]:
                return "BEARISH"
    return "CONSOLIDATION"


def detect_cisd_level(cs: list[dict], sweep_idx: int, direction: str):
    if sweep_idx < 0 or sweep_idx >= len(cs):
        return None
    run = []
    for c in reversed(cs[: sweep_idx + 1]):
        if direction == "BUY" and c["bear"]:
            run.append(c)
        elif direction == "SELL" and c["bull"]:
            run.append(c)
        else:
            break
    return run[-1]["o"] if run else None


def wilder_dmi_adx(cs: list[dict], p: int = 14) -> dict:
    n = len(cs)
    if n < p * 2 + 1:
        return {"adx": 0.0, "plus_di": 0.0, "minus_di": 0.0, "bias": "NEUTRAL_DI"}
    trs, pdm, mdm = [], [], []
    for i in range(1, n):
        curr, prev = cs[i], cs[i - 1]
        up, down = curr["h"] - prev["h"], prev["l"] - curr["l"]
        trs.append(max(curr["h"] - curr["l"], abs(curr["h"] - prev["c"]), abs(curr["l"] - prev["c"])))
        pdm.append(up if (up > down and up > 0) else 0.0)
        mdm.append(down if (down > up and down > 0) else 0.0)
    tr_s = sum(trs[:p])
    p_s = sum(pdm[:p])
    m_s = sum(mdm[:p])
    dxs = []
    p_di = m_di = 0.0
    for idx in range(p, len(trs)):
        if idx > p:
            tr_s = tr_s - tr_s / p + trs[idx]
            p_s = p_s - p_s / p + pdm[idx]
            m_s = m_s - m_s / p + mdm[idx]
        p_di = 100.0 * p_s / max(tr_s, 1e-9)
        m_di = 100.0 * m_s / max(tr_s, 1e-9)
        denom = p_di + m_di
        dxs.append(0.0 if denom <= 1e-9 else 100.0 * abs(p_di - m_di) / denom)
    adx = sum(dxs[:p]) / p
    for d in dxs[p:]:
        adx = (adx * (p - 1) + d) / p
    bias = "BULLISH_DI" if p_di > m_di else ("BEARISH_DI" if m_di > p_di else "NEUTRAL_DI")
    return {"adx": round(adx, 2), "plus_di": round(p_di, 2), "minus_di": round(m_di, 2), "bias": bias}


# --------------------------------------------------------------------------- signal helper


def _mk(sid, fam, direction, entry, sl, tp1, tp2, rr, t, reason, etype):
    """Normalised signal. direction is "buy" / "sell"."""
    entry = round(float(entry), 2)
    sl = round(float(sl), 2)
    tp1 = round(float(tp1), 2)
    tp2 = round(float(tp2), 2)
    risk = abs(entry - sl)
    return {
        "strategy": sid,
        "family": fam,
        "direction": direction,
        "entry": entry,
        "stop": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp2,
        "rr": round(float(rr), 2),
        "risk": round(risk, 2),
        "t": int(t),
        "entry_type": etype,  # "limit" | "market"
        "reason": reason,
    }


def v31_gate(sig: dict, cur_close: float, a14: float) -> bool:
    """The engine's pre-trade gate, verbatim."""
    if sig["rr"] < FAMILY_RR.get(sig["family"], 2.0):
        return False
    if abs(sig["entry"] - cur_close) / max(a14, 1e-6) > 3.0:
        return False
    if abs(sig["tp1"] - sig["entry"]) < 3.0:
        return False
    return True


def adx_blocks(sig: dict, adx: dict) -> bool:
    """An ADX >= 25 whose bias opposes the trade blocks it (as in the backtest)."""
    if not adx or adx.get("adx", 0.0) < 25.0:
        return False
    return (sig["direction"] == "buy" and adx.get("bias") == "BEARISH_DI") or (
        sig["direction"] == "sell" and adx.get("bias") == "BULLISH_DI"
    )


def risk_cap_ok(sig: dict, cap_usd: float | None = None) -> bool:
    risk = abs(float(sig["entry"]) - float(sig["stop"]))
    cap = CAP_FRAC * float(sig["entry"]) if cap_usd is None else float(cap_usd)
    return risk <= cap


# --------------------------------------------------------------------------- 1) HERMES_SAC


def eval_hermes_sac(m15: list[dict]) -> dict | None:
    if len(m15) < 6:
        return None
    c1, c2, last = m15[-3], m15[-2], m15[-1]
    if c2["l"] < c1["l"] and c2["c"] > c1["h"] and c2["body_ratio"] >= 0.45:
        if last["l"] < c2["l"]:
            return None
        cisd = detect_cisd_level(m15, len(m15) - 2, "BUY")
        cisd_ok = True if cisd is None else (last["c"] > cisd)
        target = round(max(c2["h"], c1["h"] + c2["range"] * 0.8), 2)
        stop = round(c2["l"] - 0.20, 2)
        entry = round(min(c1["h"], c2["l"] + c2["range"] * 0.28), 2)
        risk = max(entry - stop, 0.3)
        rr = round((target - entry) / risk, 2)
        if cisd_ok and rr >= 2.5:
            return _mk(
                "SAC", "CORE_HERMES_TALARIA", "buy", entry, stop, target,
                round(entry + risk * 3.5, 2), rr, c2["t"],
                f"سحب قاع {c1['l']:.1f} وإغلاق فوق {c1['h']:.1f} بجسم قوي", "limit",
            )
    if c2["h"] > c1["h"] and c2["c"] < c1["l"] and c2["body_ratio"] >= 0.45:
        if last["h"] > c2["h"]:
            return None
        cisd = detect_cisd_level(m15, len(m15) - 2, "SELL")
        cisd_ok = True if cisd is None else (last["c"] < cisd)
        target = round(min(c2["l"], c1["l"] - c2["range"] * 0.8), 2)
        stop = round(c2["h"] + 0.20, 2)
        entry = round(max(c1["l"], c2["h"] - c2["range"] * 0.28), 2)
        risk = max(stop - entry, 0.3)
        rr = round((entry - target) / risk, 2)
        if cisd_ok and rr >= 2.5:
            return _mk(
                "SAC", "CORE_HERMES_TALARIA", "sell", entry, stop, target,
                round(entry - risk * 3.5, 2), rr, c2["t"],
                f"سحب قمة {c1['h']:.1f} وإغلاق تحت {c1['l']:.1f} بجسم قوي", "limit",
            )
    return None


# --------------------------------------------------------------------------- 2) FVG_FOUR_RULES


def eval_fvg_four_rules(m15: list[dict], h4: list[dict]) -> dict | None:
    if len(m15) < 40 or len(h4) < 20:
        return None
    last = m15[-1]
    a = atr(m15)
    ms = four_point_ms(h4[-25:])
    htf_dir = "BUY" if ms == "BULLISH" else ("SELL" if ms == "BEARISH" else "NEUTRAL")
    for i in range(len(m15) - 3, max(len(m15) - 18, 2), -1):
        c1, c2, c3 = m15[i - 2], m15[i - 1], m15[i]
        if htf_dir == "BUY" and c2["bull"] and c3["l"] > c1["h"] and c2["body"] >= 0.45 * a:
            third_ok = not (c3["bear"] and c3["body"] > c2["body"] * 0.8)
            mitigated = any(m15[k]["l"] <= c1["h"] for k in range(i + 1, len(m15)))
            if third_ok and not mitigated and c1["h"] <= last["c"] <= c3["l"] * 1.001:
                entry = round((c1["h"] + c3["l"]) * 0.5, 2)
                sl = round(c1["l"] - a * 0.3, 2)
                risk = max(entry - sl, 0.5)
                return _mk(
                    "FVG4", "CORE_HERMES_TALARIA", "buy", entry, sl,
                    round(entry + risk * 2.5, 2), round(entry + risk * 4.0, 2), 2.5,
                    last["t"],
                    f"فجوة صاعدة {c1['h']:.1f}-{c3['l']:.1f} بمحاذاة H4 الصاعد", "limit",
                )
    return None


# --------------------------------------------------------------------------- 3) ALAA_SMC_GOLD


def eval_alaa_smc_gold(m15: list[dict], h4: list[dict] | None = None) -> dict | None:
    if len(m15) < 40:
        return None
    if four_point_ms(m15[-40:]) != "BULLISH":
        return None
    a = atr(m15)
    highs, lows = fractal_swings(m15[-40:], 2, 2)
    if not highs or not lows:
        return None
    sh, slp = highs[-1][1], lows[-1][1]
    wave = abs(sh - slp)
    last, prev = m15[-1], m15[-2]
    bull_eng = last["bull"] and prev["bear"] and last["c"] >= prev["o"] and last["body"] > prev["body"]
    hammer = last["lower_wick"] >= last["body"] * 1.8 and last["upper_wick"] <= last["body"] * 0.6
    if wave > a * 1.5:
        f50 = sh - wave * 0.50
        f786 = sh - wave * 0.786
        if f786 <= last["l"] <= f50 and (bull_eng or hammer):
            entry = round(last["c"], 2)
            stop = round(min(slp, f786 - a * 0.25), 2)
            risk = max(entry - stop, 0.5)
            return _mk(
                "SMC", "STRUCTURAL_SMC", "buy", entry, stop,
                round(entry + risk * 2.0, 2), round(entry + risk * 3.5, 2), 2.0,
                last["t"],
                f"هيكل صاعد + المنطقة الذهبية {f786:.1f}-{f50:.1f} مع شمعة تأكيد", "market",
            )
    return None


# --------------------------------------------------------------------------- 4) CRT_CISD (limit reference + close-candle entry)


def eval_crt_cisd_gold(m15: list[dict]) -> dict | None:
    """The engine's original CRT+CISD (LIMIT at CISD, stop widened +2$)."""
    if len(m15) < 20:
        return None
    c1, c2, c3 = m15[-3], m15[-2], m15[-1]
    sw_low, sw_high = c2["l"] < c1["l"], c2["h"] > c1["h"]
    if sw_low and sw_high:
        return None
    if sw_low and c1["l"] <= c2["c"] <= c1["h"] and c3["c"] > max(c2["o"], c2["c"]):
        cisd = round(max(c2["o"], c2["c"]), 2)
        sl = round(c2["l"] - 0.20, 2)
        risk = max(cisd - sl, 0.4)
        tp1 = round(max(c1["h"], cisd + risk * 2.0), 2)
        rr = round((tp1 - cisd) / risk, 2)
        tp2 = round(cisd + risk * 3.5, 2)
        sl = round(sl - CRT_STOP_WIDEN_USD, 2)
        return _mk("CRT_CISD_GOLD", "STRUCTURAL_SMC", "buy", cisd, sl, tp1, tp2, rr, c3["t"],
                   "سحب نطاق وإغلاق تسليم فوق CISD — دخول عند CISD", "limit")
    if sw_high and c1["l"] <= c2["c"] <= c1["h"] and c3["c"] < min(c2["o"], c2["c"]):
        cisd = round(min(c2["o"], c2["c"]), 2)
        sl = round(c2["h"] + 0.20, 2)
        risk = max(sl - cisd, 0.4)
        tp1 = round(min(c1["l"], cisd - risk * 2.0), 2)
        rr = round((cisd - tp1) / risk, 2)
        tp2 = round(cisd - risk * 3.5, 2)
        sl = round(sl + CRT_STOP_WIDEN_USD, 2)
        return _mk("CRT_CISD_GOLD", "STRUCTURAL_SMC", "sell", cisd, sl, tp1, tp2, rr, c3["t"],
                   "سحب نطاق وإغلاق تسليم تحت CISD — دخول عند CISD", "limit")
    return None


def eval_crt_cisd_close(m15: list[dict], widen: float = CRT_STOP_WIDEN_USD) -> dict | None:
    """The close-candle variant: entry = close of c3, stop widened as in the engine."""
    if len(m15) < 20:
        return None
    c1, c2, c3 = m15[-3], m15[-2], m15[-1]
    sw_low, sw_high = c2["l"] < c1["l"], c2["h"] > c1["h"]
    if sw_low and sw_high:
        return None
    if sw_low and c1["l"] <= c2["c"] <= c1["h"] and c3["c"] > max(c2["o"], c2["c"]):
        cisd = round(max(c2["o"], c2["c"]), 2)
        sl_struct = round(c2["l"] - 0.20, 2)
        risk0 = max(cisd - sl_struct, 0.4)
        tp1 = round(max(c1["h"], cisd + risk0 * 2.0), 2)
        tp2 = round(cisd + risk0 * 3.5, 2)
        sl = round(sl_struct - widen, 2)
        entry = round(c3["c"], 2)
        rr = round((tp1 - cisd) / risk0, 2)
        return _mk("CRT_CLOSE", "STRUCTURAL_SMC", "buy", entry, sl, tp1, tp2, rr, c3["t"],
                   f"CRT+CISD إغلاق: تسليم فوق {cisd:.1f} — دخول عند الإغلاق", "market")
    if sw_high and c1["l"] <= c2["c"] <= c1["h"] and c3["c"] < min(c2["o"], c2["c"]):
        cisd = round(min(c2["o"], c2["c"]), 2)
        sl_struct = round(c2["h"] + 0.20, 2)
        risk0 = max(sl_struct - cisd, 0.4)
        tp1 = round(min(c1["l"], cisd - risk0 * 2.0), 2)
        tp2 = round(cisd - risk0 * 3.5, 2)
        sl = round(sl_struct + widen, 2)
        entry = round(c3["c"], 2)
        rr = round((cisd - tp1) / risk0, 2)
        return _mk("CRT_CLOSE", "STRUCTURAL_SMC", "sell", entry, sl, tp1, tp2, rr, c3["t"],
                   f"CRT+CISD إغلاق: تسليم تحت {cisd:.1f} — دخول عند الإغلاق", "market")
    return None


# --------------------------------------------------------------------------- 5) ALAA_ADV


def sma_series(vals, n):
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema_series(vals, n):
    out = [None] * len(vals)
    if len(vals) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(vals[:n]) / n
    out[n - 1] = e
    for i in range(n, len(vals)):
        e = vals[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi_series(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains, losses = [], []
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = sum(gains) / n, sum(losses) / n

    def _rsi(ag_, al_):
        if ag_ == 0 and al_ == 0:
            return 50.0
        if al_ == 0:
            return 100.0
        if ag_ == 0:
            return 0.0
        rs = ag_ / al_
        return 100.0 - 100.0 / (1.0 + rs)

    out[n] = _rsi(ag, al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0.0)) / n
        al = (al * (n - 1) + max(-d, 0.0)) / n
        out[i] = _rsi(ag, al)
    return out


def macd_hist_series(closes):
    e12 = ema_series(closes, 12)
    e26 = ema_series(closes, 26)
    macd = [None] * len(closes)
    for i in range(len(closes)):
        if e12[i] is not None and e26[i] is not None:
            macd[i] = e12[i] - e26[i]
    valid = [i for i, v in enumerate(macd) if v is not None]
    hist = [None] * len(closes)
    if len(valid) < 9:
        return hist
    seg = [macd[i] for i in valid]
    sig = ema_series(seg, 9)
    for j, i in enumerate(valid):
        if sig[j] is not None:
            hist[i] = macd[i] - sig[j]
    return hist


def atr_series(bars, n=14):
    out = [None] * len(bars)
    trs = [None] * len(bars)
    if len(bars) <= n:
        return out, trs
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
    a = sum(trs[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(bars)):
        a = (a * (n - 1) + trs[i]) / n
        out[i] = a
    return out, trs


def chop_last(bars, trs, n=14):
    i = len(bars) - 1
    if i < n or trs is None:
        return None
    seg_tr = [trs[j] for j in range(i - n + 1, i + 1) if trs[j] is not None]
    if len(seg_tr) < n:
        return None
    hh = max(b["h"] for b in bars[i - n + 1:i + 1])
    ll = min(b["l"] for b in bars[i - n + 1:i + 1])
    if hh - ll <= 0:
        return None
    return 100.0 * math.log10(sum(seg_tr) / (hh - ll)) / math.log10(n)


def group_score(votes, side):
    active = sum(1 for v in votes if v != 0)
    if active == 0:
        return 25
    agreeing = sum(1 for v in votes if v == side)
    return math.floor(50 * agreeing / active)


def direction(scores, threshold, margin):
    buy, sell = scores[1], scores[-1]
    if buy >= threshold and buy - sell >= margin:
        return 1
    if sell >= threshold and sell - buy >= margin:
        return -1
    return 0


def frame_votes(bars):
    closes = [b["c"] for b in bars]
    sma20 = sma_series(closes, 20)
    sma50 = sma_series(closes, 50)
    ema200 = ema_series(closes, 200)
    rsi = rsi_series(closes, 14)
    hist = macd_hist_series(closes)
    atr, _trs = atr_series(bars, 14)
    i = len(bars) - 1
    vals = [sma20[i], sma50[i], ema200[i], rsi[i], hist[i], atr[i]]
    if any(v is None for v in vals):
        return None
    eps = EPS_ATR * atr[i]
    close = closes[i]
    ma_votes = []
    for ma in (sma20[i], sma50[i], ema200[i]):
        ma_votes.append(1 if close > ma + eps else (-1 if close < ma - eps else 0))
    mom = close - closes[i - 10] if i >= 10 else 0.0
    osc_votes = [
        1 if rsi[i] >= 55 else (-1 if rsi[i] <= 45 else 0),
        1 if hist[i] > 0 else (-1 if hist[i] < 0 else 0),
        1 if mom > eps else (-1 if mom < -eps else 0),
    ]
    diag = {"close": close, "atr": atr[i], "rsi": rsi[i], "hist": hist[i],
            "ema200": ema200[i], "sma20": sma20[i], "sma50": sma50[i]}
    return ma_votes, osc_votes, diag


def _trigger_at(bars, ema20, atr, i, s):
    if i < PB_LOOKBACK + 1 or ema20[i] is None or atr[i] is None:
        return False, "بيانات M1 غير كافية للمحفّز"
    touched = False
    for j in range(i - PB_LOOKBACK, i):
        if ema20[j] is None or atr[j] is None:
            continue
        if bars[j]["l"] <= ema20[j] + 0.15 * atr[j] and bars[j]["h"] >= ema20[j] - 0.15 * atr[j]:
            touched = True
    if not touched:
        return False, f"لا تراجع نحو EMA20 بآخر {PB_LOOKBACK} شموع M1"
    b, prev = bars[i], bars[i - 1]
    rng = b["h"] - b["l"]
    if rng <= 0:
        return False, "شمعة بلا نطاق"
    body = abs(b["c"] - b["o"]) / rng
    ext = abs(b["c"] - ema20[i])
    if s == 1:
        loc = (b["c"] - b["l"]) / rng
        ok = (b["c"] > ema20[i] and b["c"] > prev["h"] and b["c"] > b["o"]
              and body >= BODY_MIN and loc >= LOC_MIN and ext <= EXT_MAX * atr[i])
        return ok, (f"إغلاق M1 {b['c']:.2f} فوق EMA20 {ema20[i]:.2f} وفوق قمة السابقة "
                    f"— جسم {body:.2f} وموقع إغلاق {loc:.2f}")
    loc = (b["h"] - b["c"]) / rng
    ok = (b["c"] < ema20[i] and b["c"] < prev["l"] and b["c"] < b["o"]
          and body >= BODY_MIN and loc >= LOC_MIN and ext <= EXT_MAX * atr[i])
    return ok, (f"إغلاق M1 {b['c']:.2f} تحت EMA20 {ema20[i]:.2f} وتحت قاع السابقة "
                f"— جسم {body:.2f} وموقع إغلاق {loc:.2f}")


def _m1_trigger(bars, s):
    closes = [b["c"] for b in bars]
    ema20 = ema_series(closes, 20)
    atr, _ = atr_series(bars, 14)
    last = len(bars) - 1
    diag = "لا محفّز"
    for i in range(last, max(last - TRIGGER_SCAN, 0), -1):
        ok, diag = _trigger_at(bars, ema20, atr, i, s)
        if ok:
            return True, diag
    return False, diag


def alaa_advanced_signal(data: dict[str, list[dict]]) -> tuple[dict | None, dict]:
    """One evaluation of «Alaa mutatawera» on closed bars of six timeframes.

    ``data`` maps "1m","5m","15m","1h","4h","1d" to enriched closed bars.
    Returns (signal or None, a small diagnostic dict).
    """
    diag: dict = {"strategy": "ALAA_ADV", "note": None, "side_c": 0, "reject": ""}
    for tf in TFS:
        bars = data.get(tf) or []
        if len(bars) < WARMUP:
            diag["note"] = f"warmup {tf}: {len(bars)} < {WARMUP}"
            return None, diag

    frames = {}
    for tf in TFS:
        fv = frame_votes(data[tf])
        if fv is None:
            diag["note"] = f"indicator missing on {tf}"
            return None, diag
        ma_v, osc_v, dg = fv
        frames[tf] = {
            "ma": ma_v, "osc": osc_v, "diag": dg,
            "local": {s: group_score(ma_v, s) + group_score(osc_v, s) for s in (1, -1)},
        }

    base = frames["5m"]["local"]
    side_a = direction(base, SCORE_THRESHOLD, SCORE_MARGIN)
    summaries = {tf: direction(frames[tf]["local"], SUMMARY_THRESHOLD, SUMMARY_MARGIN) for tf in TFS}
    score_b = {}
    aligned = {}
    for s in (1, -1):
        aligned[s] = sum(1 for tf in TFS if summaries[tf] == s)
        score_b[s] = min(100, max(10, math.floor(base[s] / 2) + math.floor(50 * aligned[s] / 6)))
    side_b = direction(score_b, SCORE_THRESHOLD, SCORE_MARGIN)

    _a5, trs5 = atr_series(data["5m"], 14)
    chop5 = chop_last(data["5m"], trs5, 14)

    side_c, reject = 0, ""
    trig_diag = ""
    if side_b == 0:
        reject = "SCORE_REJECT"
    else:
        s = side_b
        ma_act = sum(1 for v in frames["5m"]["ma"] if v != 0)
        osc_act = sum(1 for v in frames["5m"]["osc"] if v != 0)
        h1_close = frames["1h"]["diag"]["close"]
        h1_ema = frames["1h"]["diag"]["ema200"]
        if min(ma_act, osc_act) < MIN_ACTIVE_VOTES:
            reject = "LOW_VOTE_COVERAGE"
        elif chop5 is None or chop5 > CHOP_MAX:
            reject = "CHOP_FILTER"
        elif (s == 1 and not h1_close > h1_ema) or (s == -1 and not h1_close < h1_ema):
            reject = "H1_BIAS"
        else:
            ok, trig_diag = _m1_trigger(data["1m"], s)
            if ok:
                side_c = s
            else:
                reject = "WAIT_TRIGGER"

    diag.update({
        "side_a": side_a, "side_b": side_b, "side_c": side_c, "reject": reject,
        "local_buy": base[1], "local_sell": base[-1],
        "scoreb_buy": score_b[1], "scoreb_sell": score_b[-1],
        "aligned_buy": aligned[1], "aligned_sell": aligned[-1],
        "chop_m5": round(chop5, 2) if chop5 is not None else None,
        "trigger": trig_diag,
    })
    if side_c == 0:
        return None, diag

    s = side_c
    m1 = data["1m"]
    atr_m5 = frames["5m"]["diag"]["atr"]
    entry = round(m1[-1]["c"], 2)
    last5 = m1[-5:]
    if s == 1:
        sl = min(b["l"] for b in last5) - 0.10 * atr_m5
        sl = min(sl, entry - 0.8 * atr_m5)
    else:
        sl = max(b["h"] for b in last5) + 0.10 * atr_m5
        sl = max(sl, entry + 0.8 * atr_m5)
    sl = round(sl, 2)
    d = abs(entry - sl)
    if d <= 0 or d > 2.0 * atr_m5:
        diag["reject"] = "STOP_INVALID"
        return None, diag
    direction_word = "buy" if s == 1 else "sell"
    tp1 = round(entry + s * 1.0 * d, 2)
    tp2 = round(entry + s * 1.8 * d, 2)
    tp3 = round(entry + s * 2.5 * d, 2)
    sl = round(sl - s * ALAA_STOP_WIDEN_USD, 2)
    m5_ts = data["5m"][-1]["t"]
    is_buy = s == 1
    reason = (f"توافق الفريمات: درجة B {score_b[s]} من 100 (محلي M5 {frames['5m']['local'][s]}) "
              f"وتوافق {aligned[s]} من 6 فريمات — CHOP على M5 {chop5:.1f} — {trig_diag}")
    sig = _mk("ALAA_ADV", "STRUCTURAL_SMC", direction_word, entry, sl, tp1, tp2, 2.5,
              m1[-1]["t"], reason, "market")
    sig["tp3"] = tp3
    sig["m5_ts"] = int(m5_ts)
    sig["rr"] = 2.5
    return sig, diag
