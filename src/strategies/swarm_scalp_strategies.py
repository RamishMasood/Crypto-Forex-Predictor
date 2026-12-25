"""
Swarm Uncorrelated Scalping Strategies (R&D Module)
====================================================
Four genuinely distinct, regime-complementary micro-scalping strategies designed
to fill the regime gaps where VWAP pullbacks and trend-followers bleed:

1. SWARM_PDH_PDL_LIQ_RECLAIM
   - Regime: Stop-hunt / liquidity sweep reversals at prior rolling session extremes.
   - Entry: Passive LIMIT at 0.40 retrace of confirmed sweep-reclaim bar.

2. SWARM_KC_MEAN_REV_LIMIT
   - Regime: Low-ADX (<= 24) sideways / range-bound markets.
   - Entry: Passive LIMIT fade of Keltner/Bollinger outer-band exhaustion back to midline.

3. SWARM_NR_VOL_EXPANSION_STOP
   - Regime: Volatility compression (ATR5/ATR30 squeeze + narrow bar) breaking with 1H trend.
   - Entry: Passive LIMIT retest of confirmed expansion breakout bar.

4. SWARM_MOMENTUM_MICRO_FLAG
   - Regime: High-ADX (>= 23) strong directional sessions where price flags instead of
     pulling all the way back to VWAP.
   - Entry: Passive LIMIT inside the tight consolidation flag bar.

Strict invariants enforced on ALL strategies:
- Closed-bar only (zero lookahead, strictly uses df.iloc[:-1] for prior levels).
- NO_EARLY_BE (be_trigger_r = 999.0).
- SL distance >= 4.5 * spread_price (exceeds min_sl_spread_mult = 4.0 floor).
- Spread-to-ATR quality gate to eliminate spread/fee bleed.
- Session gates avoiding rollover / dead-Asian spread blowouts.
- No magic dates, weeks, or curve-fit exclusions.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd

_TZ_LONDON = ZoneInfo("Europe/London")


SWARM_SCALP_KEYS: List[str] = [
    "SWARM_PDH_PDL_LIQ_RECLAIM",
    "SWARM_KC_MEAN_REV_LIMIT",
    "SWARM_NR_VOL_EXPANSION_STOP",
    "SWARM_MOMENTUM_MICRO_FLAG",
    "SWARM_GOLD_SESSION_PULLBACK_LIMIT",
    "SWARM_GOLD_ASIAN_SWEEP_RECLAIM",
]


# ==============================================================================
# PURE SELF-CONTAINED HELPERS
# ==============================================================================

def _norm_symbol(symbol: Optional[str]) -> str:
    if not symbol:
        return ""
    s = str(symbol).upper().strip().replace("/", "").replace("_", "").replace("-", "").replace(" ", "")
    for suffix in ("PRO", "RAW", "ECN"):
        if len(s) > 6 + len(suffix) and s.endswith(suffix):
            s = s[:-len(suffix)]
    if len(s) > 6 and s[-1] in ("M", "C", "P"):
        s = s[:-1]
    if "GOLD" in s:
        return "XAUUSD"
    if "SILVER" in s:
        return "XAGUSD"
    return s


def _extract_utc_ts(df: pd.DataFrame) -> Optional[pd.Timestamp]:
    ts_val = None
    if "timestamp" in df.columns and len(df) > 0:
        ts_val = df["timestamp"].iloc[-1]
    elif isinstance(df.index, pd.DatetimeIndex) and len(df) > 0:
        ts_val = df.index[-1]
    if ts_val is None:
        return None
    try:
        ts = pd.Timestamp(ts_val)
        return ts.tz_convert("UTC") if ts.tzinfo is not None else ts.tz_localize("UTC")
    except Exception:
        return None


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    return pd.Series(arr, dtype=float).ewm(span=int(span), adjust=False).mean().to_numpy(dtype=float)


def _sma(arr: np.ndarray, period: int) -> np.ndarray:
    return pd.Series(arr, dtype=float).rolling(int(period), min_periods=1).mean().to_numpy(dtype=float)


def _atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    c_prev = np.empty_like(c, dtype=float)
    c_prev[0] = c[0]
    c_prev[1:] = c[:-1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - c_prev), np.abs(l - c_prev)))
    return _sma(tr, period)


def _rsi(c: np.ndarray, period: int = 14) -> np.ndarray:
    s = pd.Series(c, dtype=float)
    delta = s.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / float(period), adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / float(period), adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    return (100.0 - (100.0 / (1.0 + rs))).fillna(50.0).to_numpy(dtype=float)


def _adx(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    if len(c) < period + 2:
        return np.full(len(c), 20.0, dtype=float)
    h_s = pd.Series(h, dtype=float)
    l_s = pd.Series(l, dtype=float)
    c_s = pd.Series(c, dtype=float)
    up_m = h_s.diff()
    dn_m = -l_s.diff()
    p_dm = pd.Series(np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0), index=c_s.index)
    m_dm = pd.Series(np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0), index=c_s.index)
    tr = pd.concat([h_s - l_s, (h_s - c_s.shift(1)).abs(), (l_s - c_s.shift(1)).abs()], axis=1).max(axis=1)
    atr_s = tr.ewm(alpha=1.0 / float(period), adjust=False).mean().replace(0.0, np.nan)
    p_di = (p_dm.ewm(alpha=1.0 / float(period), adjust=False).mean() / atr_s) * 100.0
    m_di = (m_dm.ewm(alpha=1.0 / float(period), adjust=False).mean() / atr_s) * 100.0
    dx = (np.abs(p_di - m_di) / (p_di + m_di).replace(0.0, np.nan)) * 100.0
    return dx.ewm(alpha=1.0 / float(period), adjust=False).mean().fillna(20.0).to_numpy(dtype=float)


def _session_ok(sym_norm: str, ts: Optional[pd.Timestamp], start_hr: int = 7, end_hr: int = 20) -> Tuple[bool, str]:
    if ts is None:
        return True, "OK"
    hr = int(ts.hour)
    if sym_norm in ("BTCUSD", "ETHUSD"):
        if 7 <= hr < 22:
            return True, "OK"
        return False, f"Outside crypto peak UTC ({hr:02d}:00)"
    if start_hr <= hr < end_hr:
        return True, "OK"
    return False, f"Outside liquid LDN/NY UTC ({hr:02d}:00)"


def _get_15m_adx(df: pd.DataFrame, timeframe: str, df_15m: Optional[pd.DataFrame]) -> float:
    src = df_15m if (df_15m is not None and len(df_15m) >= 20) else (df if str(timeframe).lower() == "15m" else None)
    if src is None or len(src) < 20:
        return 20.0
    tail = src.iloc[-120:]
    h = tail["high"].to_numpy(dtype=float)
    l = tail["low"].to_numpy(dtype=float)
    c = tail["close"].to_numpy(dtype=float)
    return float(_adx(h, l, c, 14)[-1])


def _get_1h_trend(df_1h: Optional[pd.DataFrame]) -> int:
    """Returns +1 bull, -1 bear, 0 neutral/unavailable from closed 1H EMA20/EMA50."""
    if df_1h is None or len(df_1h) < 52:
        return 0
    tail = df_1h.iloc[-160:]
    c1 = tail["close"].to_numpy(dtype=float)
    e20 = _ema(c1, 20)
    e50 = _ema(c1, 50)
    if c1[-1] > e20[-1] and e20[-1] > e50[-1] and e20[-1] > e20[-3]:
        return 1
    if c1[-1] < e20[-1] and e20[-1] < e50[-1] and e20[-1] < e20[-3]:
        return -1
    return 0


def _hold(cls, status: str, reason: str, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "strategy_key": cls.KEY,
        "strategy_name": cls.NAME,
        "category": cls.CATEGORY,
        "breakeven_mode": cls.BE_MODE,
        "action": "HOLD",
        "status": status,
        "confidence": 0.0,
        "trade_setup": {},
        "reasons": [reason],
        "metadata": metadata or {},
    }


def _validate(cls, symbol: Optional[str], timeframe: str) -> Optional[Dict[str, Any]]:
    sym_norm = _norm_symbol(symbol)
    tf_norm = str(timeframe or "").lower().strip()
    if sym_norm and sym_norm not in cls.ALLOWED_SYMBOLS:
        return _hold(cls, "ASSET_INCOMPATIBLE", f"{sym_norm} not in allowed symbols.")
    if tf_norm and tf_norm not in cls.ALLOWED_TIMEFRAMES:
        return _hold(cls, "TIMEFRAME_INCOMPATIBLE", f"{tf_norm} not in allowed timeframes.")
    return None


def _build_signal(
    cls,
    action: str,
    limit_p: float,
    sl: float,
    tp1: float,
    tp2: float,
    cur_atr: float,
    tp1_pct: float,
    exp_bars: int,
    max_hold: int,
    confidence: float,
    reason: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "strategy_key": cls.KEY,
        "strategy_name": cls.NAME,
        "category": cls.CATEGORY,
        "breakeven_mode": cls.BE_MODE,
        "action": action,
        "status": "SIGNAL_CONFIRMED",
        "confidence": round(confidence, 1),
        "trade_setup": {
            "entry_type": "LIMIT",
            "limit_price": round(limit_p, 5),
            "limit_expiry_bars": int(exp_bars),
            "entry_price": round(limit_p, 5),
            "stop_loss": round(sl, 5),
            "tp1": round(tp1, 5),
            "tp2": round(tp2, 5),
            "tp3": round(tp2, 5),
            "atr_used": round(cur_atr, 5),
            "booking_pcts": (float(tp1_pct), round(max(0.0, 100.0 - float(tp1_pct)), 1), 0.0),
            "max_hold_bars": int(max_hold),
            "be_trigger_r": 999.0,
        },
        "reasons": [reason],
        "metadata": metadata or {"entry_type": "LIMIT"},
    }


# ==============================================================================
# 1. SWARM_PDH_PDL_LIQ_RECLAIM — Rolling Session Liquidity Sweep + Reclaim
# ==============================================================================

class SwarmSessionLiquidityReclaimStrategy:
    KEY = "SWARM_PDH_PDL_LIQ_RECLAIM"
    NAME = "Swarm Session Liquidity Sweep Reclaim (Limit)"
    CATEGORY = "SWARM_SCALP"
    ALLOWED_SYMBOLS = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY"}
    ALLOWED_TIMEFRAMES = {"3m", "5m", "15m"}
    ALLOWED_SESSIONS_UTC = "LDN/NY 07:00-20:00 UTC (BTC 07:00-22:00 UTC)"
    MAX_SPREAD_POINTS = 60
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "5m", symbol: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        guard = _validate(cls, symbol, timeframe)
        if guard is not None:
            return guard
        tf = str(timeframe or "5m").lower().strip()
        lookback = 48 if tf == "5m" else (80 if tf == "3m" else 16)  # ~4h rolling structure
        if df is None or len(df) < lookback + 10:
            return _hold(cls, "INSUFFICIENT_DATA", f"Need >= {lookback + 10} closed bars.")

        sym_norm = _norm_symbol(symbol) or "XAUUSD"
        ts = _extract_utc_ts(df)
        ok_sess, sess_msg = _session_ok(sym_norm, ts, start_hr=7, end_hr=20)
        if not ok_sess:
            return _hold(cls, "SESSION_INCOMPATIBLE", sess_msg)

        df_tail = df.iloc[-120:]
        o = df_tail["open"].to_numpy(dtype=float)
        h = df_tail["high"].to_numpy(dtype=float)
        l = df_tail["low"].to_numpy(dtype=float)
        c = df_tail["close"].to_numpy(dtype=float)
        cur_atr = float(atr) if atr and atr > 0 else float(_atr(h, l, c, 14)[-1])
        if cur_atr <= 0:
            return _hold(cls, "HOLD", "Invalid ATR.")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0 and sp_price > 0.16 * cur_atr:
            return _hold(cls, "HOLD", f"Spread/ATR {sp_price/cur_atr:.2f} > 0.16")

        prior_high = float(np.max(h[-(lookback + 1):-1]))
        prior_low = float(np.min(l[-(lookback + 1):-1]))
        cur_o, cur_h, cur_l, cur_c = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        rng = cur_h - cur_l
        if rng <= 0 or rng > 2.8 * cur_atr:
            return _hold(cls, "HOLD", "Bar range invalid or news spike.")

        l_wick = (min(cur_o, cur_c) - cur_l) / rng
        u_wick = (cur_h - max(cur_o, cur_c)) / rng
        min_sweep = 0.08 * cur_atr
        max_sweep = 1.80 * cur_atr
        wick_min = float(kwargs.get("wick_min_ratio", 0.50))

        action = None
        sweep_ext = 0.0
        if (prior_low - cur_l) >= min_sweep and (prior_low - cur_l) <= max_sweep and cur_c > prior_low and cur_c > cur_o and l_wick >= wick_min:
            action = "BUY"
            sweep_ext = cur_l
        elif (cur_h - prior_high) >= min_sweep and (cur_h - prior_high) <= max_sweep and cur_c < prior_high and cur_c < cur_o and u_wick >= wick_min:
            action = "SELL"
            sweep_ext = cur_h

        if action is None:
            return _hold(cls, "HOLD", "No liquidity sweep + reclaim.")

        retrace = 0.40
        limit_p = (cur_c - retrace * rng) if action == "BUY" else (cur_c + retrace * rng)
        raw_sl_dist = abs(limit_p - sweep_ext) + 0.25 * cur_atr
        min_sl = max(1.25 * cur_atr, 4.5 * sp_price if sp_price > 0 else 0.0)
        sl_dist = max(raw_sl_dist, min_sl)

        tp1_rr = float(kwargs.get("tp1_rr_mult", 0.65))
        tp2_rr = float(kwargs.get("tp2_rr_mult", 1.35))
        if action == "BUY":
            sl = limit_p - sl_dist
            tp1 = limit_p + tp1_rr * sl_dist
            tp2 = limit_p + tp2_rr * sl_dist
        else:
            sl = limit_p + sl_dist
            tp1 = limit_p - tp1_rr * sl_dist
            tp2 = limit_p - tp2_rr * sl_dist

        return _build_signal(
            cls, action, limit_p, sl, tp1, tp2, cur_atr,
            tp1_pct=85.0, exp_bars=4, max_hold=18 if tf != "15m" else 12,
            confidence=86.0,
            reason=f"{action} Liquidity Sweep Reclaim v2 @ {limit_p:.5f} (SL={sl_dist:.5f}, TP1={tp1_rr:.2f}R)",
            metadata={"entry_type": "LIMIT", "regime": "SWEEP_RECLAIM_V2"},
        )


# ==============================================================================
# 2. SWARM_KC_MEAN_REV_LIMIT — Low-ADX Keltner/BB Range Mean-Reversion Limit
# ==============================================================================

class SwarmKeltnerMeanRevLimitStrategy:
    KEY = "SWARM_KC_MEAN_REV_LIMIT"
    NAME = "Swarm Low-ADX Keltner Mean-Reversion (Limit)"
    CATEGORY = "SWARM_SCALP"
    ALLOWED_SYMBOLS = {"EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"}
    ALLOWED_TIMEFRAMES = {"5m", "15m"}
    ALLOWED_SESSIONS_UTC = "LDN/NY 07:00-20:00 UTC (BTC 07:00-22:00 UTC)"
    MAX_SPREAD_POINTS = 60
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "5m", symbol: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        guard = _validate(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 40:
            return _hold(cls, "INSUFFICIENT_DATA", "Need >= 40 closed bars.")

        sym_norm = _norm_symbol(symbol) or "EURUSD"
        ts = _extract_utc_ts(df)
        ok_sess, sess_msg = _session_ok(sym_norm, ts, start_hr=7, end_hr=20)
        if not ok_sess:
            return _hold(cls, "SESSION_INCOMPATIBLE", sess_msg)

        max_adx = float(kwargs.get("max_adx_15m", 24.0))
        adx15 = _get_15m_adx(df, timeframe, kwargs.get("df_15m"))
        if adx15 > max_adx:
            return _hold(cls, "HOLD", f"Trending regime (15m ADX {adx15:.1f} > {max_adx:.1f}).")

        df_tail = df.iloc[-120:]
        o = df_tail["open"].to_numpy(dtype=float)
        h = df_tail["high"].to_numpy(dtype=float)
        l = df_tail["low"].to_numpy(dtype=float)
        c = df_tail["close"].to_numpy(dtype=float)
        atr_arr = _atr(h, l, c, 14)
        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            return _hold(cls, "HOLD", "Invalid ATR.")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0 and sp_price > 0.16 * cur_atr:
            return _hold(cls, "HOLD", f"Spread/ATR {sp_price/cur_atr:.2f} > 0.16")

        ema20 = _ema(c, 20)
        kc_mult = float(kwargs.get("kc_mult", 1.80))
        upper_kc = ema20[-1] + kc_mult * cur_atr
        lower_kc = ema20[-1] - kc_mult * cur_atr
        rsi3 = _rsi(c, 3)

        cur_o, cur_h, cur_l, cur_c = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        rng = cur_h - cur_l
        body = abs(cur_c - cur_o)
        if rng <= 0 or body > 2.2 * cur_atr:
            return _hold(cls, "HOLD", "Invalid range or shock bar.")

        l_wick = (min(cur_o, cur_c) - cur_l) / rng
        u_wick = (cur_h - max(cur_o, cur_c)) / rng

        # Waterfall protection: do not fade 4 consecutive same-direction bars
        recent_bull = sum(1 for k in range(-4, 0) if c[k] > o[k])
        recent_bear = sum(1 for k in range(-4, 0) if c[k] < o[k])

        action = None
        if cur_l <= lower_kc and rsi3[-2] <= 18.0 and cur_c > cur_o and l_wick >= 0.28 and recent_bear < 4:
            action = "BUY"
        elif cur_h >= upper_kc and rsi3[-2] >= 82.0 and cur_c < cur_o and u_wick >= 0.28 and recent_bull < 4:
            action = "SELL"

        if action is None:
            return _hold(cls, "HOLD", "No Keltner mean-reversion snapback.")

        limit_p = (cur_c - 0.35 * rng) if action == "BUY" else (cur_c + 0.35 * rng)
        sl_dist = max(1.35 * cur_atr, 4.5 * sp_price if sp_price > 0 else 0.0)
        mid_dist = abs(float(ema20[-1]) - limit_p)
        tp1_dist = max(0.75 * sl_dist, min(1.35 * sl_dist, mid_dist))
        tp2_dist = max(1.55 * sl_dist, tp1_dist)

        if action == "BUY":
            sl = limit_p - sl_dist
            tp1 = limit_p + tp1_dist
            tp2 = limit_p + tp2_dist
        else:
            sl = limit_p + sl_dist
            tp1 = limit_p - tp1_dist
            tp2 = limit_p - tp2_dist

        return _build_signal(
            cls, action, limit_p, sl, tp1, tp2, cur_atr,
            tp1_pct=75.0, exp_bars=3, max_hold=14,
            confidence=82.0,
            reason=f"{action} Low-ADX KC MeanRev @ {limit_p:.5f} (ADX={adx15:.1f}, SL={sl_dist:.5f})",
            metadata={"entry_type": "LIMIT", "regime": "LOW_ADX_RANGE", "adx15": round(adx15, 1)},
        )


# ==============================================================================
# 3. SWARM_NR_VOL_EXPANSION_STOP — Volatility Compression Expansion Breakout
# ==============================================================================

class SwarmVolCompressionBreakoutStrategy:
    KEY = "SWARM_NR_VOL_EXPANSION_STOP"
    NAME = "Swarm Volatility Compression Expansion (Limit)"
    CATEGORY = "SWARM_SCALP"
    ALLOWED_SYMBOLS = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY"}
    ALLOWED_TIMEFRAMES = {"5m", "15m"}
    ALLOWED_SESSIONS_UTC = "LDN/NY 07:00-19:00 UTC (BTC 07:00-22:00 UTC)"
    MAX_SPREAD_POINTS = 60
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "5m", symbol: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        guard = _validate(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 40:
            return _hold(cls, "INSUFFICIENT_DATA", "Need >= 40 closed bars.")

        sym_norm = _norm_symbol(symbol) or "XAUUSD"
        ts = _extract_utc_ts(df)
        ok_sess, sess_msg = _session_ok(sym_norm, ts, start_hr=7, end_hr=19)
        if not ok_sess:
            return _hold(cls, "SESSION_INCOMPATIBLE", sess_msg)

        df_tail = df.iloc[-120:]
        o = df_tail["open"].to_numpy(dtype=float)
        h = df_tail["high"].to_numpy(dtype=float)
        l = df_tail["low"].to_numpy(dtype=float)
        c = df_tail["close"].to_numpy(dtype=float)
        v = df_tail["volume"].to_numpy(dtype=float) if "volume" in df_tail.columns else np.ones(len(df_tail), dtype=float)

        # Cheap breakout body check BEFORE expensive ATR30 / 1H trend calculations
        box_hi = float(np.max(h[-7:-1]))
        box_lo = float(np.min(l[-7:-1]))
        cur_o, cur_h, cur_l, cur_c = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        rng = cur_h - cur_l
        body = abs(cur_c - cur_o)
        if rng <= 0 or (body / rng) < 0.50:
            return _hold(cls, "HOLD", "Weak breakout body.")
        is_bull_bo = cur_c > box_hi and cur_c > cur_o
        is_bear_bo = cur_c < box_lo and cur_c < cur_o
        if not (is_bull_bo or is_bear_bo):
            return _hold(cls, "HOLD", "No box breakout.")

        atr5 = _atr(h, l, c, 5)
        atr30 = _atr(h, l, c, 30)
        cur_atr = float(atr) if atr and atr > 0 else float(_atr(h, l, c, 14)[-1])
        if cur_atr <= 0 or atr30[-2] <= 0:
            return _hold(cls, "HOLD", "Invalid ATR.")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0 and sp_price > 0.15 * cur_atr:
            return _hold(cls, "HOLD", f"Spread/ATR {sp_price/cur_atr:.2f} > 0.15")

        # Compression check on the prior bar [-2] before the current breakout bar [-1]
        comp_ratio = float(atr5[-2] / atr30[-2])
        max_comp = float(kwargs.get("max_compression_ratio", 0.85))
        if comp_ratio > max_comp:
            return _hold(cls, "HOLD", f"Not compressed (ATR5/30={comp_ratio:.2f} > {max_comp:.2f}).")

        vol_sma = float(np.mean(v[-11:-1])) if len(v) >= 11 else float(np.mean(v))
        if vol_sma > 0 and float(v[-1]) < 1.00 * vol_sma:
            return _hold(cls, "HOLD", "Breakout volume below average.")

        trend_1h = _get_1h_trend(kwargs.get("df_1h"))
        if trend_1h == 0:
            return _hold(cls, "HOLD", "1H EMA20/50 trend neutral.")

        action = None
        if trend_1h > 0 and is_bull_bo:
            action = "BUY"
        elif trend_1h < 0 and is_bear_bo:
            action = "SELL"

        if action is None:
            return _hold(cls, "HOLD", "No 1H-aligned compression breakout.")

        limit_p = (cur_c - 0.40 * rng) if action == "BUY" else (cur_c + 0.40 * rng)
        sl_dist = max(1.40 * cur_atr, 4.5 * sp_price if sp_price > 0 else 0.0)
        tp1_rr = 0.90
        tp2_rr = 1.85
        if action == "BUY":
            sl = limit_p - sl_dist
            tp1 = limit_p + tp1_rr * sl_dist
            tp2 = limit_p + tp2_rr * sl_dist
        else:
            sl = limit_p + sl_dist
            tp1 = limit_p - tp1_rr * sl_dist
            tp2 = limit_p - tp2_rr * sl_dist

        return _build_signal(
            cls, action, limit_p, sl, tp1, tp2, cur_atr,
            tp1_pct=60.0, exp_bars=3, max_hold=18,
            confidence=83.0,
            reason=f"{action} Vol Compression Breakout @ {limit_p:.5f} (comp={comp_ratio:.2f})",
            metadata={"entry_type": "LIMIT", "regime": "VOL_COMPRESSION", "comp_ratio": round(comp_ratio, 2)},
        )


# ==============================================================================
# 4. SWARM_MOMENTUM_MICRO_FLAG — High-ADX Tight Flag Continuation Limit
# ==============================================================================

class SwarmMomentumMicroFlagStrategy:
    KEY = "SWARM_MOMENTUM_MICRO_FLAG"
    NAME = "Swarm High-ADX Micro Flag Continuation (Limit)"
    CATEGORY = "SWARM_SCALP"
    ALLOWED_SYMBOLS = {"XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY"}
    ALLOWED_TIMEFRAMES = {"5m", "15m"}
    ALLOWED_SESSIONS_UTC = "LDN/NY 07:00-20:00 UTC (BTC 07:00-22:00 UTC)"
    MAX_SPREAD_POINTS = 60
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "5m", symbol: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        guard = _validate(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 55:
            return _hold(cls, "INSUFFICIENT_DATA", "Need >= 55 closed bars.")

        sym_norm = _norm_symbol(symbol) or "XAUUSD"
        ts = _extract_utc_ts(df)
        ok_sess, sess_msg = _session_ok(sym_norm, ts, start_hr=7, end_hr=20)
        if not ok_sess:
            return _hold(cls, "SESSION_INCOMPATIBLE", sess_msg)

        df_tail = df.iloc[-120:]
        o = df_tail["open"].to_numpy(dtype=float)
        h = df_tail["high"].to_numpy(dtype=float)
        l = df_tail["low"].to_numpy(dtype=float)
        c = df_tail["close"].to_numpy(dtype=float)
        cur_atr = float(atr) if atr and atr > 0 else float(_atr(h, l, c, 14)[-1])
        if cur_atr <= 0:
            return _hold(cls, "HOLD", "Invalid ATR.")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0 and sp_price > 0.15 * cur_atr:
            return _hold(cls, "HOLD", f"Spread/ATR {sp_price/cur_atr:.2f} > 0.15")

        # Cheap tight-flag & impulse checks BEFORE expensive HTF ADX/EMA calls
        cur_o, cur_h, cur_l, cur_c = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        flag_rng = cur_h - cur_l
        if flag_rng <= 0 or flag_rng > 0.90 * cur_atr:
            return _hold(cls, "HOLD", "Pause bar not tight enough.")

        imp_move = float(c[-2] - o[-4])
        if abs(imp_move) < 1.50 * cur_atr:
            return _hold(cls, "HOLD", "Impulse too weak.")

        ema20 = _ema(c, 20)
        ema50 = _ema(c, 50)
        if abs(cur_c - float(ema20[-1])) > 2.5 * cur_atr:
            return _hold(cls, "HOLD", "Too far extended from EMA20.")

        is_bull_flag = (
            ema20[-1] > ema50[-1]
            and imp_move >= 1.50 * cur_atr
            and cur_c >= float(c[-2]) - 0.45 * imp_move
            and cur_c > float(ema20[-1])
        )
        is_bear_flag = (
            ema20[-1] < ema50[-1]
            and (-imp_move) >= 1.50 * cur_atr
            and cur_c <= float(c[-2]) + 0.45 * (-imp_move)
            and cur_c < float(ema20[-1])
        )
        if not (is_bull_flag or is_bear_flag):
            return _hold(cls, "HOLD", "No tight flag continuation.")

        min_adx = float(kwargs.get("min_adx_15m", 23.0))
        adx15 = _get_15m_adx(df, timeframe, kwargs.get("df_15m"))
        if adx15 < min_adx:
            return _hold(cls, "HOLD", f"15m ADX {adx15:.1f} < {min_adx:.1f}")

        trend_1h = _get_1h_trend(kwargs.get("df_1h"))
        if trend_1h == 0:
            return _hold(cls, "HOLD", "1H trend neutral.")

        action = "BUY" if (trend_1h > 0 and is_bull_flag) else ("SELL" if (trend_1h < 0 and is_bear_flag) else None)

        if action is None:
            return _hold(cls, "HOLD", "No high-ADX tight flag continuation.")

        limit_p = (cur_c - 0.40 * flag_rng) if action == "BUY" else (cur_c + 0.40 * flag_rng)
        sl_dist = max(1.30 * cur_atr, 4.5 * sp_price if sp_price > 0 else 0.0)
        tp1_rr = 0.85
        tp2_rr = 1.70
        if action == "BUY":
            sl = limit_p - sl_dist
            tp1 = limit_p + tp1_rr * sl_dist
            tp2 = limit_p + tp2_rr * sl_dist
        else:
            sl = limit_p + sl_dist
            tp1 = limit_p - tp1_rr * sl_dist
            tp2 = limit_p - tp2_rr * sl_dist

        return _build_signal(
            cls, action, limit_p, sl, tp1, tp2, cur_atr,
            tp1_pct=65.0, exp_bars=3, max_hold=16,
            confidence=85.0,
            reason=f"{action} Micro Flag Continuation @ {limit_p:.5f} (ADX={adx15:.1f}, imp={abs(imp_move)/cur_atr:.1f}ATR)",
            metadata={"entry_type": "LIMIT", "regime": "HIGH_ADX_FLAG", "adx15": round(adx15, 1)},
        )


# ==============================================================================
# 5. SWARM_GOLD_SESSION_PULLBACK_LIMIT — Gold LDN/NY Trend Pullback Limit (15m)
# ==============================================================================

def _get_1h_adx(df_1h: Optional[pd.DataFrame]) -> float:
    if df_1h is None or len(df_1h) < 30:
        return 0.0
    tail = df_1h.iloc[-120:]
    h = tail["high"].to_numpy(dtype=float)
    l = tail["low"].to_numpy(dtype=float)
    c = tail["close"].to_numpy(dtype=float)
    return float(_adx(h, l, c, 14)[-1])


class SwarmGoldSessionPullbackLimitStrategy:
    KEY = "SWARM_GOLD_SESSION_PULLBACK_LIMIT"
    NAME = "Swarm Gold Session Pullback Limit (15m)"
    CATEGORY = "SWARM_SCALP"
    ALLOWED_SYMBOLS = {"XAUUSD"}
    ALLOWED_TIMEFRAMES = {"15m"}
    ALLOWED_SESSIONS_UTC = "LDN/NY Killzones 07:00-17:00 Europe/London (DST-aware)"
    MAX_SPREAD_POINTS = 60
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "15m", symbol: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        guard = _validate(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 55:
            return _hold(cls, "INSUFFICIENT_DATA", "Need >= 55 closed bars.")

        ts = _extract_utc_ts(df)
        if ts is not None:
            ldn_hr = int(ts.tz_convert(_TZ_LONDON).hour)
            if not (7 <= ldn_hr < 17):
                return _hold(cls, "SESSION_INCOMPATIBLE", f"Outside LDN/NY killzone ({ldn_hr:02d}:00 London).")

        df_tail = df.iloc[-120:]
        o = df_tail["open"].to_numpy(dtype=float)
        h = df_tail["high"].to_numpy(dtype=float)
        l = df_tail["low"].to_numpy(dtype=float)
        c = df_tail["close"].to_numpy(dtype=float)
        cur_atr = float(atr) if atr and atr > 0 else float(_atr(h, l, c, 14)[-1])
        if cur_atr <= 0:
            return _hold(cls, "HOLD", "Invalid ATR.")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0 and sp_price > 0.16 * cur_atr:
            return _hold(cls, "HOLD", f"Spread/ATR {sp_price/cur_atr:.2f} > 0.16")

        cur_o, cur_h, cur_l, cur_c = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        rng = cur_h - cur_l
        if rng <= 0 or rng > 2.5 * cur_atr:
            return _hold(cls, "HOLD", "Invalid bar range or news spike.")

        ema21 = _ema(c, 21)
        ema50 = _ema(c, 50)
        l_wick = (min(cur_o, cur_c) - cur_l) / rng
        u_wick = (cur_h - max(cur_o, cur_c)) / rng
        wick_min = float(kwargs.get("wick_min_ratio", 0.30))

        touched_bull = (min(float(l[-1]), float(l[-2])) <= float(ema21[-1]) + 0.18 * cur_atr) and (cur_c > float(ema21[-1]))
        touched_bear = (max(float(h[-1]), float(h[-2])) >= float(ema21[-1]) - 0.18 * cur_atr) and (cur_c < float(ema21[-1]))
        is_bull = ema21[-1] > ema50[-1] and touched_bull and cur_c > cur_o and l_wick >= wick_min
        is_bear = ema21[-1] < ema50[-1] and touched_bear and cur_c < cur_o and u_wick >= wick_min
        if not (is_bull or is_bear):
            return _hold(cls, "HOLD", "No EMA21 pullback rejection.")

        # Expensive HTF checks AFTER cheap candle/EMA checks
        df_1h = kwargs.get("df_1h")
        trend_1h = _get_1h_trend(df_1h)
        if trend_1h == 0:
            return _hold(cls, "HOLD", "1H EMA20/50 trend neutral.")
        if (is_bull and trend_1h < 0) or (is_bear and trend_1h > 0):
            return _hold(cls, "HOLD", "Counter to 1H trend.")

        min_adx_1h = float(kwargs.get("min_adx_1h", 20.0))
        adx1h = _get_1h_adx(df_1h)
        if adx1h < min_adx_1h:
            return _hold(cls, "HOLD", f"1H ADX {adx1h:.1f} < {min_adx_1h:.1f}")

        action = "BUY" if is_bull else "SELL"
        limit_p = (cur_c - 0.40 * rng) if action == "BUY" else (cur_c + 0.40 * rng)
        sl_dist = max(1.35 * cur_atr, 4.5 * sp_price if sp_price > 0 else 0.0)
        tp1_rr = float(kwargs.get("tp1_rr_mult", 0.65))
        if action == "BUY":
            sl = limit_p - sl_dist
            tp1 = limit_p + tp1_rr * sl_dist
        else:
            sl = limit_p + sl_dist
            tp1 = limit_p - tp1_rr * sl_dist

        return _build_signal(
            cls, action, limit_p, sl, tp1, tp1, cur_atr,
            tp1_pct=100.0, exp_bars=3, max_hold=14,
            confidence=85.0,
            reason=f"{action} Gold LDN/NY Pullback @ {limit_p:.2f} (1H ADX={adx1h:.1f}, TP1={tp1_rr:.2f}R)",
            metadata={"entry_type": "LIMIT", "regime": "GOLD_TREND_PULLBACK", "adx1h": round(adx1h, 1)},
        )


# ==============================================================================
# 6. SWARM_GOLD_ASIAN_SWEEP_RECLAIM — Gold Asian Range Sweep Reclaim (LDN Open)
# ==============================================================================

class SwarmGoldAsianSweepReclaimStrategy:
    KEY = "SWARM_GOLD_ASIAN_SWEEP_RECLAIM"
    NAME = "Swarm Gold Asian Range Sweep Reclaim (15m)"
    CATEGORY = "SWARM_SCALP"
    ALLOWED_SYMBOLS = {"XAUUSD"}
    ALLOWED_TIMEFRAMES = {"15m"}
    ALLOWED_SESSIONS_UTC = "London Open 07:00-11:30 Europe/London (DST-aware)"
    MAX_SPREAD_POINTS = 60
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "15m", symbol: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        guard = _validate(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 50:
            return _hold(cls, "INSUFFICIENT_DATA", "Need >= 50 closed bars.")

        ts = _extract_utc_ts(df)
        if ts is None:
            return _hold(cls, "HOLD", "Missing timestamp.")
        ts_ldn = ts.tz_convert(_TZ_LONDON)
        ldn_mins = int(ts_ldn.hour) * 60 + int(ts_ldn.minute)
        if not (7 * 60 <= ldn_mins <= 11 * 60 + 30):
            return _hold(cls, "SESSION_INCOMPATIBLE", f"Outside London Open ({ts_ldn.strftime('%H:%M')} LDN).")

        df_tail = df.iloc[-120:]
        o = df_tail["open"].to_numpy(dtype=float)
        h = df_tail["high"].to_numpy(dtype=float)
        l = df_tail["low"].to_numpy(dtype=float)
        c = df_tail["close"].to_numpy(dtype=float)
        cur_atr = float(atr) if atr and atr > 0 else float(_atr(h, l, c, 14)[-1])
        if cur_atr <= 0:
            return _hold(cls, "HOLD", "Invalid ATR.")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0 and sp_price > 0.16 * cur_atr:
            return _hold(cls, "HOLD", f"Spread/ATR {sp_price/cur_atr:.2f} > 0.16")

        # Cheap rejection wick check BEFORE slicing Asian range timestamps
        cur_o, cur_h, cur_l, cur_c = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        rng = cur_h - cur_l
        if rng <= 0 or rng > 2.8 * cur_atr:
            return _hold(cls, "HOLD", "Invalid range or shock bar.")
        l_wick = (min(cur_o, cur_c) - cur_l) / rng
        u_wick = (cur_h - max(cur_o, cur_c)) / rng
        wick_min = float(kwargs.get("wick_min_ratio", 0.45))
        if max(l_wick, u_wick) < wick_min:
            return _hold(cls, "HOLD", "Insufficient rejection wick.")

        # Extract completed Asian session range (00:00-06:59 London today) strictly before current bar
        if "timestamp" in df_tail.columns:
            ts_ser = pd.to_datetime(df_tail["timestamp"], utc=True, errors="coerce").dt.tz_convert(_TZ_LONDON)
            asian_mask = (ts_ser.dt.date == ts_ldn.date()) & (ts_ser.dt.hour < 7)
            asian_idx = np.where(asian_mask.to_numpy(dtype=bool))[0]
        else:
            idx_ldn = df_tail.index.tz_convert(_TZ_LONDON) if df_tail.index.tzinfo is not None else df_tail.index.tz_localize("UTC").tz_convert(_TZ_LONDON)
            asian_idx = np.where((idx_ldn.date == ts_ldn.date()) & (idx_ldn.hour < 7))[0]

        if len(asian_idx) < 8:
            return _hold(cls, "HOLD", "Insufficient Asian range bars.")

        asian_high = float(np.max(h[asian_idx]))
        asian_low = float(np.min(l[asian_idx]))
        min_sweep = 0.08 * cur_atr
        max_sweep = 1.80 * cur_atr

        action = None
        sweep_ext = 0.0
        if (asian_low - cur_l) >= min_sweep and (asian_low - cur_l) <= max_sweep and cur_c > asian_low and cur_c > cur_o and l_wick >= wick_min:
            action = "BUY"
            sweep_ext = cur_l
        elif (cur_h - asian_high) >= min_sweep and (cur_h - asian_high) <= max_sweep and cur_c < asian_high and cur_c < cur_o and u_wick >= wick_min:
            action = "SELL"
            sweep_ext = cur_h

        if action is None:
            return _hold(cls, "HOLD", "No Asian range sweep + reclaim.")

        limit_p = (cur_c - 0.40 * rng) if action == "BUY" else (cur_c + 0.40 * rng)
        raw_sl = abs(limit_p - sweep_ext) + 0.25 * cur_atr
        sl_dist = max(raw_sl, 1.25 * cur_atr, 4.5 * sp_price if sp_price > 0 else 0.0)
        tp1_rr = float(kwargs.get("tp1_rr_mult", 0.65))
        if action == "BUY":
            sl = limit_p - sl_dist
            tp1 = limit_p + tp1_rr * sl_dist
        else:
            sl = limit_p + sl_dist
            tp1 = limit_p - tp1_rr * sl_dist

        return _build_signal(
            cls, action, limit_p, sl, tp1, tp1, cur_atr,
            tp1_pct=100.0, exp_bars=4, max_hold=14,
            confidence=85.0,
            reason=f"{action} Gold Asian Sweep Reclaim @ {limit_p:.2f} (SL={sl_dist:.2f}, TP1={tp1_rr:.2f}R)",
            metadata={"entry_type": "LIMIT", "regime": "GOLD_ASIAN_SWEEP"},
        )


SWARM_STRATEGY_MAP: Dict[str, Any] = {
    "SWARM_PDH_PDL_LIQ_RECLAIM": SwarmSessionLiquidityReclaimStrategy,
    "SWARM_KC_MEAN_REV_LIMIT": SwarmKeltnerMeanRevLimitStrategy,
    "SWARM_NR_VOL_EXPANSION_STOP": SwarmVolCompressionBreakoutStrategy,
    "SWARM_MOMENTUM_MICRO_FLAG": SwarmMomentumMicroFlagStrategy,
    "SWARM_GOLD_SESSION_PULLBACK_LIMIT": SwarmGoldSessionPullbackLimitStrategy,
    "SWARM_GOLD_ASIAN_SWEEP_RECLAIM": SwarmGoldAsianSweepReclaimStrategy,
}

SWARM_SCALP_STRATEGY_MAP = SWARM_STRATEGY_MAP

SWARM_SCALP_METADATA: Dict[str, Dict[str, Any]] = {
    k: {
        "name": cls.NAME,
        "category": cls.CATEGORY,
        "allowed_symbols": sorted(cls.ALLOWED_SYMBOLS),
        "allowed_timeframes": sorted(cls.ALLOWED_TIMEFRAMES),
        "allowed_sessions_utc": cls.ALLOWED_SESSIONS_UTC,
        "breakeven_mode": cls.BE_MODE,
    }
    for k, cls in SWARM_STRATEGY_MAP.items()
}
