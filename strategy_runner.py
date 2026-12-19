"""Run the gold-system strategies on closed candles and drive their paper books.

Every cycle (STRATEGY_INTERVAL_MINUTES, default 5):
  1. Fetch closed candles from the configured provider (OANDA first):
     XAUUSD M1/M5/M15/H1/H4/D1, BTCUSD and US100 M15/H4.
  2. Advance pending orders and open trades of every strategy book on the
     closed bars that appeared since the last pass.
  3. On a new closed bar, run the strategy's detection with the same gates
     the backtest used (v31_gate, opposing-ADX filter, 0.00375 x entry cap)
     and take the signal into the book (one position per strategy and symbol).
  4. Send one short Telegram message per opened / closed trade.

It never trades: paper only, no broker, no MT5.
"""

from __future__ import annotations

import os
import threading
import time

import portfolio
import providers
import strategies
import store
import stratbooks
import strategy_messages
import telegram

INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}

# symbol -> [(interval, count)]
PLAN: dict[str, list[tuple[str, int]]] = {
    "XAUUSD": [("1m", 700), ("5m", 700), ("15m", 600), ("1h", 600), ("4h", 600), ("1d", 600)],
    "BTCUSD": [("15m", 300), ("4h", 200)],
    "US100": [("15m", 300), ("4h", 200)],
}

_RUN_LOCK = threading.Lock()


def _closed(rows: list[dict], interval: str, now_ts: int) -> list[dict]:
    seconds = INTERVAL_SECONDS.get(interval, 60)
    return [r for r in rows if int(r["ts"]) + seconds <= now_ts + 5]


def fetch_all(now_ts: int) -> tuple[dict, list[str]]:
    """All closed candles the strategies need: candles[symbol][interval]."""
    candles: dict[str, dict[str, list[dict]]] = {}
    errors: list[str] = []
    for symbol, plan in PLAN.items():
        candles[symbol] = {}
        for interval, count in plan:
            try:
                rows = providers.fetch_candles(symbol, interval, count)
                candles[symbol][interval] = _closed(rows, interval, now_ts)
            except Exception as exc:  # noqa: BLE001 - one series must not stop the rest
                errors.append(f"{symbol} {interval}: {type(exc).__name__}: {exc}")
                candles[symbol][interval] = []
    return candles, errors


def _window(candles: dict, symbol: str, interval: str, n: int) -> list[dict]:
    rows = (candles.get(symbol) or {}).get(interval) or []
    return strategies.enrich(rows[-n:])


def _fresh(sig: dict, seconds: int, now_ts: int) -> bool:
    """A signal is only taken while its bar closed recently (not a stale replay)."""
    age = now_ts - (int(sig["t"]) + seconds)
    return age <= max(2 * seconds, 600)


def _qth_gates(sig: dict, window: list[dict]) -> bool:
    cur_close = window[-1]["c"]
    a14 = strategies.atr(window)
    if not strategies.v31_gate(sig, cur_close, a14):
        return False
    if strategies.adx_blocks(sig, strategies.wilder_dmi_adx(window)):
        return False
    if not strategies.risk_cap_ok(sig):
        return False
    return True


def _candidates(book_id: str, candles: dict, now_ts: int, cache: dict | None = None) -> list[tuple[str, dict]]:
    """Fresh, gated signals for one book on this cycle."""
    out: list[tuple[str, dict]] = []
    if book_id == "SAC":
        seconds = 900
        for symbol in stratbooks.BOOKS["SAC"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            if len(m15) < 40:
                continue
            sig = strategies.eval_hermes_sac(m15)
            if sig and _fresh(sig, seconds, now_ts) and _qth_gates(sig, m15):
                out.append((symbol, sig))
    elif book_id == "FVG4":
        seconds = 900
        for symbol in stratbooks.BOOKS["FVG4"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            h4 = _window(candles, symbol, "4h", 100)
            if len(m15) < 40 or len(h4) < 20:
                continue
            sig = strategies.eval_fvg_four_rules(m15, h4)
            if sig and _fresh(sig, seconds, now_ts) and _qth_gates(sig, m15):
                out.append((symbol, sig))
    elif book_id == "SMC":
        seconds = 900
        for symbol in stratbooks.BOOKS["SMC"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            if len(m15) < 40:
                continue
            sig = strategies.eval_alaa_smc_gold(m15)
            if sig and _fresh(sig, seconds, now_ts) and _qth_gates(sig, m15):
                out.append((symbol, sig))
    elif book_id == "CRT_CLOSE":
        seconds = 900
        for symbol in stratbooks.BOOKS["CRT_CLOSE"]["symbols"]:
            m15 = _window(candles, symbol, "15m", 150)
            if len(m15) < 20:
                continue
            orig = strategies.eval_crt_cisd_gold(m15)
            if not orig or not _fresh(orig, seconds, now_ts) or not _qth_gates(orig, m15):
                continue
            sig = strategies.eval_crt_cisd_close(m15, strategies.CRT_STOP_WIDEN_USD)
            if not sig:
                continue
            dead = (sig["direction"] == "buy" and sig["entry"] >= sig["tp1"]) or (
                sig["direction"] == "sell" and sig["entry"] <= sig["tp1"]
            )
            if dead:
                continue
            if strategies.risk_cap_ok(sig):
                out.append((symbol, sig))
    elif book_id == "ALAA_ADV":
        data = {}
        for tf in strategies.TFS:
            data[tf] = _window(candles, "XAUUSD", tf, strategies.NEED[tf])
        if cache is not None and "alaa" in cache:
            sig, _diag = cache["alaa"]
        else:
            sig, _diag = strategies.alaa_advanced_signal(data)
            if cache is not None:
                cache["alaa"] = (sig, _diag)
          if sig and _fresh(sig, 60, now_ts) and strategies.rZ\Ú×ØØ\ÛÚÊÚYÊN‚ˆÝ]˜\[™

–UUTÑ‹ÚYÊJBˆ™]\›ˆÝ]‚‚™YˆÛ™]×Ø˜\Š›ÛÚÎˆXÝ›ÛÚ×ÚYˆÝ‹Þ[X›ÛˆÝ‹Ø[™\ÎˆXÝ
HOˆ›ÛÛ‚ˆˆˆ•YHÚ[ˆH›ÛÚÉÜÈÝÛˆ[\˜[\ÈHÛÜÙY˜\ˆ]\È›ÝÙY[ˆY]ˆˆˆ‚ˆ[\˜[HÝ˜]›ÛÚÜË“ÓÒÔÖØ›ÛÚ×ÚYVÈš[\˜[—Bˆ›ÝÜÈH
Ø[™\Ë™Ù]
Þ[X›Û
HÜˆßJK™Ù]
[\˜[
HÜˆ×BˆYˆ›Ý›ÝÜÎ‚ˆ™]\›ˆ˜[ÙBˆ\ÝÝÈH[
›ÝÜÖËLWVÈÈ—JBˆÙY[ˆH
›ÛÚË™Ù]
›\ÝØ˜\œÈŠHÜˆßJK™Ù]
Þ[X›Û
Bˆ™]\›ˆÙY[ˆOH\ÝÝÂ‚‚™YˆÛX\š×Ø˜\Š›ÛÚÎˆXÝ›ÛÚ×ÚYˆÝ‹Þ[X›ÛˆÝ‹Ø[™\ÎˆXÝ
HOˆ›Û™N‚ˆ[\˜[HÝ˜]›ÛÚÜË“ÓÒÔÖØ›ÛÚ×ÚYVÈš[\˜[—Bˆ›ÝÜÈH
Ø[™\Ë™Ù]
Þ[X›Û
HÜˆßJK™Ù]
[\˜[
HÜˆ×BˆYˆ›ÝÜÎ‚ˆ›ÛÚËœÙ]Y˜][
›\ÝØ˜\œÈ‹ßJVÜÞ[X›ÛHH[
›ÝÜÖËLWVÈÈ—JB‚‚™Yˆ[—ÛÛ˜ÙJÙ[™ˆ›ÛÛHYJHOˆXÝ‚ˆÚ]Ô•S—ÓÐÒÎ‚ˆYˆÝÜ™KšÝ—ÙÙ]
›XZ[[˜[˜ÙHŠN‚ˆ™]\›ˆÂˆœØØ[—Ø]ŽˆÝÜ™K››Ý×Ú\ÛÊ
Kˆ˜›ÛÚÜÈŽˆßKˆ™\œ›ÜœÈŽˆ×KˆœÚÚ\YŽˆ›XZ[[˜[˜ÙH‹ˆBˆ›Ý×ÝÈH[
[YK[YJ
JBˆÝ]ˆXÝHÈœØØ[—Ø]ŽˆÝÜ™K››Ý×Ú\ÛÊ
K˜›ÛÚÜÈŽˆßK™\œ›ÜœÈŽˆ×_BˆØ[™\Ë\œ›ÜœÈH™]ÚØ[
›Ý×ÝÊBˆÝ]È™\œ›ÜœÈ—HH\œ›ÜœÂˆØXÚNˆXÝHßBˆ›Üˆ›ÛÚ×ÚY[ˆÝ˜]›ÛÚÜË“ÓÒ×ÒQÎ‚ˆÙ™ÈHÝ˜]›ÛÚÜË“ÓÒÔÖØ›ÛÚ×ÚYBˆ›ÛÚÈHÝ˜]›ÛÚÜË›ØY
›ÛÚ×ÚY
Bˆ›ÛÚ×Ù\œ›ÜœÈH×Bˆ]™[Îˆ\ÝÙXÝHH×B‚ˆžWÜÞ[X›ÛHÂˆÎˆ
Ø[™\Ë™Ù]
ÊHÜˆßJK™Ù]
Ù™ÖÈš[\˜[—JHÜˆ×H›ÜˆÈ[ˆÙ™ÖÈœÞ[X›ÛÈ—BˆBˆ]™[Ë™^[™
Ý˜]›ÛÚÜË˜Y˜[˜ÙJ›ÛÚË›ÛÚ×ÚYžWÜÞ[X›Û
JB‚ˆZÙHH×Bˆ›ÜˆÞ[X›Û[ˆÙ™ÖÈœÞ[X›ÛÈ—N‚ˆ›ÝÜÈH
Ø[™\Ë™Ù]
Þ[X›Û
HÜˆßJK™Ù]
Ù™ÖÈš[\˜[—JHÜˆ×BˆYˆ›Ý›ÝÜÎ‚ˆÛÛ[YBˆYˆ›ÛÚ×ÚYOHSPWÐQˆˆ[™›ÝÛ™]×Ø˜\Š›ÛÚË›ÛÚ×ÚYÞ[X›ÛØ[™\ÊN‚ˆÛÛ[YBˆZÙK˜\[™
Þ[X›Û
BˆYˆZÙN‚ˆ›ÜˆÞ[X›ÛÚYÈ[ˆØØ[™Y]\Ê›ÛÚ×ÚYØ[™\Ë›Ý×ÝËØXÚJN‚ˆYˆÞ[X›Û›Ý[ˆZÙN‚ˆÛÛ[YBˆ]ˆHÝ˜]›ÛÚÜË˜Ü™X]WÜÚYÛ˜[
›ÛÚË›ÛÚ×ÚYÚYËÞ[X›Û
BˆYˆ]Ž‚ˆ]™[Ë˜\[™
]ŠBˆ›ÜˆÞ[X›Û[ˆÙ™ÖÈœÞ[X›ÛÈ—N‚ˆÛX\š×Ø˜\Š›ÛÚË›ÛÚ×ÚYÞ[X›ÛØ[™\ÊB‚ˆÜ[™YHˆÛÜÙYHˆ›Üˆ]ˆ[ˆ]™[Î‚ˆ˜YHH]–È˜YH—BˆYˆ]–È\H—HOH›Ü[ˆŽ‚ˆÜ[™Y
ÏHBˆ›ÝÜ×Û›ÝÈH
ˆ
Ø[™\Ë™Ù]
˜YVÈœÞ[X›Û—JHÜˆßJK™Ù]
Ù™ÖÈš[\˜[—JHÜˆ×Bˆ
Bˆ›Ý×ÜšXÙHH›Ø]
›ÝÜ×Û›ÝÖËLWVÈ˜ÛÜÙH—JHYˆ›ÝÜ×Û›ÝÈ[ÙH›Ø]
˜YVÈ™[žH—JBˆÚË]Z[HÜ›Û[Ë›Ü[—ÜÚYÛ˜[
ˆ›ÛÚ×ÚYˆ˜YKˆÝ˜]YÞWÛY\ÜØYÙ\ËœÝ˜]YÞWÛÜ[—ÛY\ÜØYÙJˆ›ÛÚ×ÚY˜YK›Ý×ÜšXÙO[›Ý×ÜšXÙBˆ
KˆÙ[™\Ù[™ˆ
Bˆ˜YVÈ˜[\ÛÜ[ˆ—HH]Z[ˆ[Yˆ]–È\H—H[ˆ
H‹ˆŠN‚ˆ]™[HHYˆ]–È\H—HOHHˆ[ÙH‚ˆÚË]Z[HÜ›Û[Ë\]WÜÚYÛ˜[
ˆ›ÛÚ×ÚYˆ˜YKˆˆÛ]™[H‹ˆÝ˜]YÞWÛY\ÜØYÙ\ËœÝ˜]YÞWÝÛY\ÜØYÙJ›ÛÚ×ÚY˜YK]™[
KˆÙ[™\Ù[™ˆ
Bˆ˜YVÙˆ˜[\ÝÛ]™[H—HH]Z[ˆ[Yˆ]–È\H—HOH˜ÛÜÙHŽ‚ˆÛÜÙY
ÏHBˆÝ[[X\žHHÝ˜]›ÛÚÜËœÝ]Ê›ÛÚÊBˆÚË]Z[HÜ›Û[Ë\]WÜÚYÛ˜[
ˆ›ÛÚ×ÚYˆ˜YKˆ˜ÛÜÙH‹ˆÝ˜]YÞWÛY\ÜØYÙ\ËœÝ˜]YÞWØÛÜÙWÛY\ÜØYÙJ›ÛÚ×ÚY˜YKÝ[[X\žJKˆÙ[™\Ù[™ˆ
Bˆ˜YVÈ˜[\ØÛÜÙH—HH]Z[‚ˆ›ÛÚÖÈ›\ÝÜØØ[ˆ—HHÝ]ÈœØØ[—Ø]—Bˆ›ÛÚ×Ù\œ›ÜœË™^[™
\œ›ÜœÊBˆYˆ›ÛÚ×ÚYOHSPWÐQˆŽ‚ˆ]HHÂˆŽˆÝÚ[™ÝÊØ[™\Ë–UUTÑ‹‹Ý˜]YÚY\Ë“‘QQÝ—JBˆ›Üˆˆ[ˆÝ˜]YÚY\Ë•”ÂˆBˆYˆ˜[XHˆ[ˆØXÚN‚ˆÜÚYËXYÈHØXÚVÈ˜[XH—Bˆ[ÙN‚ˆÜÚYËXYÈHÝ˜]YÚY\Ë˜[XWØY˜[˜ÙYÜÚYÛ˜[
]JBˆØXÚVÈ˜[XH—HH
ÜÚYËXYÊBˆ›ÛÚÖÈ™XYÈ—HHXYÂˆ›ÛÚÖÈ›\ÝÙ\œ›Üˆ—HHŽÈ‹š›Ú[Š›ÛÚ×Ù\œ›ÜœÊHÜˆ›Û™BˆÝ˜]›ÛÚÜËœØ]™J›ÛÚÊBˆÝ]È˜›ÛÚÜÈ—VØ›ÛÚ×ÚYHHÂˆ˜˜[[˜ÙHŽˆ›Ø]
›ÛÚÖÈ˜˜[[˜ÙH—JKˆ›Ü[ˆŽˆ[ŠÝ˜]›ÛÚÜË›Ü[—Ý˜Y\Ê›ÛÚÊJKˆœ[™[™ÈŽˆ[ŠÝ˜]›ÛÚÜËœ[™[™×ÛÜ™\œÊ›ÛÚÊJKˆ›Ü[™YŽˆÜ[™Yˆ˜ÛÜÙYŽˆÛÜÙYˆ™\œ›ÜˆŽˆ›ÛÚÖÈ›\ÝÙ\œ›Üˆ—KˆBˆ™]\›ˆÝ]