"""
High-Frequency Micro-Timeframe Autonomous Scalping Strategies (3m / 5m / 1m)
=============================================================================
Dedicated suite of 6 ultra-fast, high-win-rate micro-timeframe strategies:
1. Apex_VWAP_Micro_Pullback (XAUUSD, BTCUSD, ETHUSD | 3m, 5m, gated 1m)
2. Gold_Liquidity_Sweep_FVG_Sniper (XAUUSD | 3m, 5m)
3. Crypto_Volatility_Squeeze_Ignition (BTCUSD, ETHUSD | 5m)
4. Forex_MeanReversion_BandSnap (EURUSD, GBPUSD, USDJPY | 3m, 5m)
5. Session_Micro_ORB_Breakout (XAUUSD, EURUSD, GBPUSD, BTCUSD | 1m, 5m)
6. Velocity_EMA_Ribbon_Scalper (XAUUSD, BTCUSD, ETHUSD, EURUSD | 5m)

All strategies strictly enforce:
- Closed-candle execution (no lookahead / no repainting)
- Normalized Allowed Symbols, Allowed Timeframes, UTC Sessions
- Price/Percentage Dynamic Spread Guard & TP-to-Spread Volatility Gate
- 65% TP1 / 35% TP2 Target Volume Allocation (100% BB_Middle for BandSnap)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
try:
    from scipy.signal import lfilter as _sp_lfilter, lfilter_zi as _sp_lfilter_zi
except Exception:
    _sp_lfilter = None
    _sp_lfilter_zi = None

_TZ_LONDON = ZoneInfo("Europe/London")
_TZ_NY = ZoneInfo("America/New_York")


# ==============================================================================
# SYMBOL, SPREAD & VOLATILITY QUALITY GATES
# ==============================================================================

MICRO_SCALP_SUITE_6_KEYS = [
    "APEX_VWAP_MICRO_PULLBACK",
    "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER",
    "CRYPTO_VOLATILITY_SQUEEZE_IGNITION",
    "FOREX_MEANREVERSION_BANDSNAP",
    "SESSION_MICRO_ORB_BREAKOUT",
    "VELOCITY_EMA_RIBBON_SCALPER",
]

QUANT_1M_HIGH_WR_KEYS = [
    "QUANT_1M_VWAP_ZSCORE_SNAPBACK",
    "CONNORS_1M_MICRO_DIP_SNIPER",
]

MOMENTUM_1M_SNIPER_KEYS = [
    "GOLD_1M_IMPULSE_PULLBACK_SNIPER",
    "QUANT_1M_SQUEEZE_EXPLOSION",
]

BOOK_1M_SCALPER_KEYS = [
    "BOOK_1M_PATS_H2L2_SCALPER",
    "BOOK_1M_TURTLE_SOUP_SWEEP",
]

MICRO_SCALP_KEYS = MICRO_SCALP_SUITE_6_KEYS + QUANT_1M_HIGH_WR_KEYS + MOMENTUM_1M_SNIPER_KEYS + BOOK_1M_SCALPER_KEYS

MICRO_SCALP_ELITE_KEYS = [
    "SESSION_MICRO_ORB_BREAKOUT",
]

DUAL_ENGINE_LIVE_KEYS = [
    "SESSION_MICRO_ORB_BREAKOUT",
    "QUANT_1M_SQUEEZE_EXPLOSION",
]


def normalize_micro_symbol(symbol: Optional[str]) -> str:
    """Normalizes broker/UI symbol strings (e.g. 'XAU/USD', 'XAUUSDm', 'XAUUSDc') to canonical uppercase form."""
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
    if s in ("USTECM", "USTECC", "NAS100M", "US100M"):
        return "USTEC"
    if s in ("US30M", "US30C"):
        return "US30"
    return s


def check_micro_spread_limit(
    symbol: str,
    spread_points: Optional[float] = None,
    spread_price: Optional[float] = None,
    current_price: float = 0.0,
    point: Optional[float] = None,
) -> Tuple[bool, str]:
    """
    Enforces Global Dynamic Spread Guard using price/percentage units:
    - XAUUSD (Gold): Skip if spread > $0.40
    - EURUSD / GBPUSD: Skip if spread > 0.00020 (2.0 pips)
    - USDJPY: Skip if spread > 0.020 (2.0 pips)
    - BTCUSD / ETHUSD (Crypto): Skip if spread > 0.08% of current price
    """
    norm = normalize_micro_symbol(symbol)

    eff_spread = float(spread_price) if (spread_price is not None and float(spread_price) > 0) else None
    if eff_spread is None and spread_points is not None and float(spread_points) > 0:
        if point is not None and float(point) > 0:
            eff_spread = float(spread_points) * float(point)
        elif norm == "XAUUSD":
            eff_spread = float(spread_points) * 0.01
        elif norm == "USDJPY":
            eff_spread = float(spread_points) * 0.001
        elif norm in ("EURUSD", "GBPUSD"):
            eff_spread = float(spread_points) * 0.00001

    if norm in ("BTCUSD", "ETHUSD"):
        if eff_spread is not None and current_price > 0:
            pct = eff_spread / float(current_price)
            if pct > 0.0008:
                return False, f"Skipped: Spread {pct * 100:.3f}% > 0.080% ({norm})"
        return True, "OK"

    if norm == "XAUUSD":
        if eff_spread is not None and eff_spread > 0.40:
            return False, f"Skipped: Spread ${eff_spread:.2f} > $0.40 ({norm})"
        return True, "OK"

    if norm in ("EURUSD", "GBPUSD"):
        if eff_spread is not None and eff_spread > 0.00020:
            return False, f"Skipped: Spread {eff_spread:.5f} > 0.00020 ({norm})"
        return True, "OK"

    if norm == "USDJPY":
        if eff_spread is not None and eff_spread > 0.020:
            return False, f"Skipped: Spread {eff_spread:.3f} > 0.020 ({norm})"
        return True, "OK"

    return True, "OK"


def check_micro_volatility_and_tp_gate(
    atr: float,
    tp1_dist: float,
    spread_price: float,
) -> Tuple[bool, str]:
    """
    Mandatory TP-to-Spread & Volatility Quality Gate (Stops Fee Bleed):
    - Require ATR(14) >= 3.5 * spread_price
    - Require TP1_Distance >= 5.0 * spread_price
    """
    if spread_price is None or spread_price <= 0:
        return True, "OK"
    sp = float(spread_price)
    if atr < 3.5 * sp:
        return False, f"Skipped: Low Volatility (ATR {atr:.5f} < 3.5x Spread {3.5 * sp:.5f})"
    if tp1_dist < 5.0 * sp:
        return False, f"Skipped: TP1 Too Tight ({tp1_dist:.5f} < 5.0x Spread {5.0 * sp:.5f})"
    return True, "OK"


def check_spread_resistant_1m_gate(
    symbol: str,
    sl_distance: float,
    spread_price: float,
    current_price: float = 0.0,
) -> Tuple[bool, str]:
    """
    Global Spread-Resistant 1m Guardrail:
    - Hard Spread Caps: XAUUSD <= $0.35, BTCUSD <= 0.05% of current_price
    - Hard Spread-to-SL Floor: sl_distance >= 5.0 * spread_price
    """
    norm = normalize_micro_symbol(symbol)
    sp = float(spread_price) if spread_price is not None else 0.0
    if sp > 0:
        if norm == "XAUUSD" and sp > 0.35:
            return False, f"Skipped: 1m Spread ${sp:.2f} > $0.35 ({norm})"
        if norm == "BTCUSD" and current_price > 0 and (sp / float(current_price)) > 0.0005:
            return False, f"Skipped: 1m Spread {(sp / float(current_price)) * 100:.3f}% > 0.050% ({norm})"
        if sl_distance < 5.0 * sp:
            return False, f"Skipped: SL {sl_distance:.4f} < 5.0x Spread {5.0 * sp:.4f}"
    return True, "OK"


def check_micro_1m_spread_and_vol_gate(
    symbol: str,
    atr: float,
    tp_dist: float,
    spread_price: float,
    current_price: float = 0.0,
) -> Tuple[bool, str]:
    """
    Mandatory 1m Spread-to-Volatility Gate for Experimental 1m High-WR Strategies:
    - Spread Caps: XAUUSD <= $0.35, EURUSD/GBPUSD <= 0.00018, BTCUSD <= 0.06% of price
    - Volatility Gate: 1m_ATR(14) >= 3.0 * spread_price AND TP_Distance >= 4.0 * spread_price
    """
    norm = normalize_micro_symbol(symbol)
    sp = float(spread_price) if spread_price is not None else 0.0
    if sp > 0:
        if norm == "XAUUSD" and sp > 0.35:
            return False, f"Skipped: 1m Spread ${sp:.2f} > $0.35 ({norm})"
        if norm in ("EURUSD", "GBPUSD") and sp > 0.00018:
            return False, f"Skipped: 1m Spread {sp:.5f} > 0.00018 ({norm})"
        if norm == "BTCUSD" and current_price > 0 and (sp / float(current_price)) > 0.0006:
            return False, f"Skipped: 1m Spread {(sp / float(current_price)) * 100:.3f}% > 0.060% ({norm})"
        if atr < 3.0 * sp:
            return False, f"Skipped: 1m Low ATR ({atr:.5f} < 3.0x Spread {3.0 * sp:.5f})"
        if tp_dist < 4.0 * sp:
            return False, f"Skipped: 1m TP Too Tight ({tp_dist:.5f} < 4.0x Spread {4.0 * sp:.5f})"
    return True, "OK"


def check_spread_resistant_1m_gate(
    symbol: str,
    sl_distance: float,
    spread_price: float,
    current_price: float = 0.0,
) -> Tuple[bool, str]:
    """
    Global Spread-Resistant 1m Guardrail:
    - Hard Spread Caps: XAUUSD <= $0.35, BTCUSD <= 0.05% of current_price
    - Hard Spread-to-SL Floor: sl_distance >= 5.0 * spread_price
    """
    norm = normalize_micro_symbol(symbol)
    sp = float(spread_price) if spread_price is not None else 0.0
    if sp > 0:
        if norm == "XAUUSD" and sp > 0.35:
            return False, f"Skipped: 1m Spread ${sp:.2f} > $0.35 ({norm})"
        if norm == "BTCUSD" and current_price > 0 and (sp / float(current_price)) > 0.0005:
            return False, f"Skipped: 1m Spread {(sp / float(current_price)) * 100:.3f}% > 0.050% ({norm})"
        if sl_distance < 5.0 * sp:
            return False, f"Skipped: SL {sl_distance:.4f} < 5.0x Spread {5.0 * sp:.4f}"
    return True, "OK"


# ==============================================================================
# VECTORIZED INDICATOR HELPERS
# ==============================================================================

def _extract_utc_timestamp(df: pd.DataFrame) -> Optional[pd.Timestamp]:
    """Extracts the UTC timestamp of the last closed candle in df."""
    ts_val = None
    if "timestamp" in df.columns and len(df) > 0:
        ts_val = df["timestamp"].iloc[-1]
    elif isinstance(df.index, pd.DatetimeIndex) and len(df) > 0:
        ts_val = df.index[-1]
    if ts_val is None:
        return None
    try:
        ts = pd.Timestamp(ts_val)
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC")
        else:
            ts = ts.tz_localize("UTC")
        return ts
    except Exception:
        return None


def _get_utc_series(df: pd.DataFrame) -> Optional[pd.Series]:
    """Returns a UTC DatetimeIndex/Series aligned to df rows, or None."""
    try:
        if "timestamp" in df.columns:
            return pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        if isinstance(df.index, pd.DatetimeIndex):
            idx = df.index.tz_convert("UTC") if df.index.tzinfo is not None else df.index.tz_localize("UTC")
            return pd.Series(idx, index=df.index)
    except Exception:
        pass
    return None


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    a = np.asarray(arr, dtype=float)
    n = len(a)
    if n == 0:
        return a
    if _sp_lfilter is not None and not np.isnan(a).any():
        alpha = 2.0 / (float(span) + 1.0)
        b = np.array([alpha], dtype=float)
        denom = np.array([1.0, -(1.0 - alpha)], dtype=float)
        zi = _sp_lfilter_zi(b, denom) * a[0]
        out, _ = _sp_lfilter(b, denom, a, zi=zi)
        return out
    return pd.Series(a, dtype=float).ewm(span=span, adjust=False).mean().to_numpy(dtype=float)


def _sma(arr: np.ndarray, period: int) -> np.ndarray:
    a = np.asarray(arr, dtype=float)
    n = len(a)
    if n == 0:
        return a
    if not np.isnan(a).any() and period >= 1:
        p = int(period)
        cs = np.cumsum(a, dtype=float)
        out = np.empty(n, dtype=float)
        if p >= n:
            out[:] = cs / np.arange(1, n + 1, dtype=float)
        else:
            out[:p] = cs[:p] / np.arange(1, p + 1, dtype=float)
            out[p:] = (cs[p:] - cs[:-p]) / float(p)
        return out
    return pd.Series(a, dtype=float).rolling(period, min_periods=1).mean().to_numpy(dtype=float)


def _atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    c_prev = np.empty_like(c, dtype=float)
    c_prev[0] = c[0]
    c_prev[1:] = c[:-1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - c_prev), np.abs(l - c_prev)))
    return _sma(tr, period)


def _rsi(c: np.ndarray, period: int = 14) -> np.ndarray:
    s = pd.Series(c, dtype=float)
    delta = s.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0).to_numpy(dtype=float)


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
    atr_s = tr.ewm(alpha=1.0 / period, adjust=False).mean().replace(0.0, np.nan)
    p_di = (p_dm.ewm(alpha=1.0 / period, adjust=False).mean() / atr_s) * 100.0
    m_di = (m_dm.ewm(alpha=1.0 / period, adjust=False).mean() / atr_s) * 100.0
    dx = (np.abs(p_di - m_di) / (p_di + m_di).replace(0.0, np.nan)) * 100.0
    adx_s = dx.ewm(alpha=1.0 / period, adjust=False).mean()
    return adx_s.fillna(20.0).to_numpy(dtype=float)


def _vwap(df: pd.DataFrame) -> np.ndarray:
    """Computes intraday session-resetting VWAP (resetting at 00:00 UTC)."""
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)
    v = np.where(v > 0, v, 1.0)
    tp = (h + l + c) / 3.0

    ts_ser = _get_utc_series(df)
    if ts_ser is not None and not ts_ser.isna().all():
        dates = ts_ser.dt.date
        tmp = pd.DataFrame({"tpv": tp * v, "v": v, "d": dates.values})
        cum_tpv = tmp.groupby("d")["tpv"].cumsum().to_numpy(dtype=float)
        cum_v = tmp.groupby("d")["v"].cumsum().to_numpy(dtype=float)
        return np.where(cum_v > 0, cum_tpv / cum_v, tp)

    cum_tpv = np.cumsum(tp * v)
    cum_v = np.cumsum(v)
    return np.where(cum_v > 0, cum_tpv / cum_v, tp)


def _macd(c: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    ema_fast = _ema(c, fast)
    ema_slow = _ema(c, slow)
    macd_line = ema_fast - ema_slow
    sig_line = _ema(macd_line, signal)
    hist = macd_line - sig_line
    return macd_line, sig_line, hist


def _resample_tf(df: pd.DataFrame, target_rule: str, timeframe: str, df_override: Optional[pd.DataFrame] = None) -> Optional[pd.DataFrame]:
    """Returns resampled OHLCV DataFrame (e.g. '5min', '15min') from kwargs or LTF data."""
    if df_override is not None and len(df_override) >= 15:
        return df_override
    tf_norm = str(timeframe).lower().strip()
    if (target_rule == "5min" and tf_norm == "5m") or (target_rule == "15min" and tf_norm == "15m"):
        return df
    ts_ser = _get_utc_series(df)
    if ts_ser is None or ts_ser.isna().all():
        return None
    try:
        tmp = df[["open", "high", "low", "close"]].copy()
        tmp["volume"] = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else 1.0
        tmp.index = pd.DatetimeIndex(ts_ser)
        res = tmp.resample(target_rule).agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
        }).dropna(subset=["close"])
        return res
    except Exception:
        return None


def _resample_5m(df: pd.DataFrame, timeframe: str, df_5m: Optional[pd.DataFrame] = None) -> Optional[pd.DataFrame]:
    return _resample_tf(df, "5min", timeframe, df_5m)


def _base_hold(cls, status: str, reason: str, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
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


def _validate_asset_and_tf(cls, symbol: Optional[str], timeframe: str) -> Optional[Dict[str, Any]]:
    tf_norm = str(timeframe or "").lower().strip()
    if tf_norm not in cls.ALLOWED_TIMEFRAMES:
        return _base_hold(
            cls,
            "TIMEFRAME_INCOMPATIBLE",
            f"{cls.KEY} only operates on timeframes {sorted(cls.ALLOWED_TIMEFRAMES)} (got {tf_norm}).",
        )
    if symbol:
        sym_norm = normalize_micro_symbol(symbol)
        if sym_norm not in cls.ALLOWED_SYMBOLS:
            return _base_hold(
                cls,
                "ASSET_INCOMPATIBLE",
                f"{cls.KEY} restricted to {sorted(cls.ALLOWED_SYMBOLS)} (got {sym_norm}).",
            )
    return None


def _in_utc_window(ts: pd.Timestamp, windows: List[Tuple[Tuple[int, int], Tuple[int, int]]]) -> bool:
    cur_mins = ts.hour * 60 + ts.minute
    for (sh, sm), (eh, em) in windows:
        if (sh * 60 + sm) <= cur_mins < (eh * 60 + em):
            return True
    return False


# ==============================================================================
# STRATEGY 1: Apex_VWAP_Micro_Pullback
# ==============================================================================

class ApexVWAPMicroPullbackStrategy:
    KEY = "APEX_VWAP_MICRO_PULLBACK"
    NAME = "⚡ Apex VWAP Micro Pullback (5m)"
    CATEGORY = "Micro-Scalp 1m-5m"
    BE_MODE = "MICRO_SCALP_BE"
    ALLOWED_SYMBOLS = {"XAUUSD", "EURUSD", "GBPUSD"}
    ALLOWED_TIMEFRAMES = {"5m"}
    ALLOWED_SESSIONS_UTC = "London Prime (07:30-10:30 UTC) & NY Prime (13:00-16:30 UTC)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.40", "EURUSD": "0.00020", "GBPUSD": "0.00020"}

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "5m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 55:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 55 closed candles for Apex VWAP Micro Pullback.")

        tf_norm = str(timeframe or "").lower().strip()
        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        if ts is not None:
            if not _in_utc_window(ts, [((7, 30), (10, 30)), ((13, 0), (16, 30))]):
                return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside London/NY Prime (07:30-10:30 / 13:00-16:30 UTC), current {ts.strftime('%H:%M UTC')}.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)

        atr_arr = _atr(h, l, c, 14)
        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.001, 1e-5)

        # 5m HTF EMA(50) alignment (df itself is 5m)
        htf_close = float(c[-1])
        htf_ema50 = float(_ema(c, 50)[-1])

        # 15m HTF EMA(50) trend filter (BUY only if 15m Close > 15m EMA50; SELL only if <)
        df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
        if df_15m is not None and len(df_15m) >= 50:
            c15 = df_15m["close"].to_numpy(dtype=float)
            htf15_close = float(c15[-1])
            htf15_ema50 = float(_ema(c15, 50)[-1])
        else:
            htf15_span = min(len(c), 150)
            htf15_close = float(c[-1])
            htf15_ema50 = float(_ema(c, htf15_span)[-1])

        vwap_arr = _vwap(df)
        ema9 = _ema(c, 9)
        ema21 = _ema(c, 21)
        rsi_arr = _rsi(c, 14)
        adx_arr = _adx(h, l, c, 14)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_high = float(h[-1])
        cur_low = float(l[-1])
        cur_range = cur_high - cur_low
        prev_low = float(l[-2])
        prev_high = float(h[-2])
        cur_vwap = float(vwap_arr[-1])
        cur_ema9 = float(ema9[-1])
        prev_ema9 = float(ema9[-2])
        cur_ema21 = float(ema21[-1])
        cur_rsi = float(rsi_arr[-1])
        cur_adx = float(adx_arr[-1])

        # Strong trigger candle body >= 50% of total candle range
        strong_body = (cur_range > 0) and (abs(cur_close - cur_open) >= 0.50 * cur_range)

        buy_ok = (
            htf_close > htf_ema50
            and htf15_close > htf15_ema50
            and cur_adx >= 25.0
            and cur_close > cur_vwap
            and cur_ema9 > cur_ema21
            and prev_low <= prev_ema9
            and cur_close > cur_ema9
            and cur_close > cur_open
            and strong_body
            and (50.0 <= cur_rsi <= 68.0)
        )

        sell_ok = (
            htf_close < htf_ema50
            and htf15_close < htf15_ema50
            and cur_adx >= 25.0
            and cur_close < cur_vwap
            and cur_ema9 < cur_ema21
            and prev_high >= prev_ema9
            and cur_close < cur_ema9
            and cur_close < cur_open
            and strong_body
            and (32.0 <= cur_rsi <= 50.0)
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for Apex VWAP 5m Prime Pullback alignment.")

        action = "BUY" if buy_ok else "SELL"
        sl_dist = 1.5 * cur_atr
        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + 1.5 * sl_dist
            tp2 = cur_close + 2.5 * sl_dist
            tp3 = tp2
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - 1.5 * sl_dist
            tp2 = cur_close - 2.5 * sl_dist
            tp3 = tp2

        conf = min(95.0, 81.0 + max(0.0, (cur_adx - 25.0) * 0.6))
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": round(conf, 1),
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp3, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (60.0, 40.0, 0.0),
            },
            "reasons": [
                f"{action} Apex VWAP Micro Pullback ({tf_norm}): 15m EMA50 aligned, ADX={cur_adx:.1f}, RSI={cur_rsi:.1f}"
            ],
            "metadata": {"adx": round(cur_adx, 2), "rsi": round(cur_rsi, 2), "vwap": round(cur_vwap, 5)},
        }


# ==============================================================================
# STRATEGY 2: Gold_Liquidity_Sweep_FVG_Sniper
# ==============================================================================

class GoldLiquiditySweepFVGSniperStrategy:
    KEY = "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER"
    NAME = "🥇 Gold Liquidity Sweep & FVG Sniper (3m/5m)"
    CATEGORY = "Micro-Scalp 1m-5m"
    BE_MODE = "MICRO_SCALP_BE"
    ALLOWED_SYMBOLS = {"XAUUSD"}
    ALLOWED_TIMEFRAMES = {"3m", "5m"}
    ALLOWED_SESSIONS_UTC = "London Open (07:00-11:30 UTC) & NY Open (12:30-17:30 UTC)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.40"}

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "3m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 20:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 20 closed candles for Gold Liquidity Sweep FVG Sniper.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        if ts is not None:
            if not _in_utc_window(ts, [((7, 0), (11, 30)), ((12, 30), (17, 30))]):
                return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside Gold Killzones (07:00-11:30 / 12:30-17:30 UTC), current {ts.strftime('%H:%M UTC')}.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        atr_arr = _atr(h, l, c, 14)

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.001, 0.01)

        n = len(c)
        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_low = float(l[-1])
        cur_high = float(h[-1])

        # Relaxed swing lookback from 15 to 10 bars
        buy_setup = None
        for s in range(max(10, n - 5), n - 1):
            lowest_10 = float(np.min(l[s - 10:s]))
            if l[s] < lowest_10 and c[s] > lowest_10:
                sweep_low = float(l[s])
                for k in range(s + 1, min(n, s + 4)):
                    if k >= 2 and l[k] > h[k - 2]:
                        micro_swing_high = float(np.max(h[max(0, s - 4):k]))
                        if c[k] > micro_swing_high and c[k] > o[k]:
                            fvg_top = float(l[k])
                            fvg_bot = float(h[k - 2])
                            if (k == n - 1) or (cur_low <= fvg_top and cur_close >= fvg_bot and cur_close > cur_open):
                                buy_setup = (sweep_low, fvg_bot, fvg_top)
                                break
                if buy_setup:
                    break

        sell_setup = None
        if buy_setup is None:
            for s in range(max(10, n - 5), n - 1):
                highest_10 = float(np.max(h[s - 10:s]))
                if h[s] > highest_10 and c[s] < highest_10:
                    sweep_high = float(h[s])
                    for k in range(s + 1, min(n, s + 4)):
                        if k >= 2 and h[k] < l[k - 2]:
                            micro_swing_low = float(np.min(l[max(0, s - 4):k]))
                            if c[k] < micro_swing_low and c[k] < o[k]:
                                fvg_top = float(l[k - 2])
                                fvg_bot = float(h[k])
                                if (k == n - 1) or (cur_high >= fvg_bot and cur_close <= fvg_top and cur_close < cur_open):
                                    sell_setup = (sweep_high, fvg_bot, fvg_top)
                                    break
                    if sell_setup:
                        break

        if buy_setup is None and sell_setup is None:
            return _base_hold(cls, "HOLD", "Waiting for Gold 10-bar Liquidity Sweep + MSS + FVG.")

        if buy_setup is not None:
            sweep_low, fvg_bot, fvg_top = buy_setup
            sl = sweep_low - (0.3 * cur_atr)
            sl_dist = max(cur_close - sl, 0.3 * cur_atr)
            sl = cur_close - sl_dist
            tp1 = cur_close + 1.5 * sl_dist
            tp2 = cur_close + 2.2 * sl_dist
            tp3 = cur_close + 3.0 * sl_dist
            action = "BUY"
            reason = f"BUY Gold Sweep+FVG: Swept {sweep_low:.2f}, FVG [{fvg_bot:.2f}-{fvg_top:.2f}]"
        else:
            sweep_high, fvg_bot, fvg_top = sell_setup
            sl = sweep_high + (0.3 * cur_atr)
            sl_dist = max(sl - cur_close, 0.3 * cur_atr)
            sl = cur_close + sl_dist
            tp1 = cur_close - 1.5 * sl_dist
            tp2 = cur_close - 2.2 * sl_dist
            tp3 = cur_close - 3.0 * sl_dist
            action = "SELL"
            reason = f"SELL Gold Sweep+FVG: Swept {sweep_high:.2f}, FVG [{fvg_bot:.2f}-{fvg_top:.2f}]"

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.5,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp3, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (65.0, 35.0, 0.0),
            },
            "reasons": [reason],
            "metadata": {"fvg_zone": (round(fvg_bot, 2), round(fvg_top, 2))},
        }


# ==============================================================================
# STRATEGY 3: Crypto_Volatility_Squeeze_Ignition
# ==============================================================================

class CryptoVolatilitySqueezeIgnitionStrategy:
    KEY = "CRYPTO_VOLATILITY_SQUEEZE_IGNITION"
    NAME = "🔥 Crypto Volatility Squeeze Ignition (5m)"
    CATEGORY = "Micro-Scalp 1m-5m"
    BE_MODE = "MICRO_SCALP_BE"
    ALLOWED_SYMBOLS = {"BTCUSD", "ETHUSD"}
    ALLOWED_TIMEFRAMES = {"5m"}
    ALLOWED_SESSIONS_UTC = "24/7 (Crypto Always-On)"
    MAX_SPREAD_POINTS = {"BTCUSD": "0.08%", "ETHUSD": "0.08%"}

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "5m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 55:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 55 closed candles for Crypto Volatility Squeeze Ignition.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)

        c_ser = pd.Series(c, dtype=float)
        bb_mid = c_ser.rolling(20, min_periods=20).mean().to_numpy(dtype=float)
        bb_std = c_ser.rolling(20, min_periods=20).std(ddof=0).to_numpy(dtype=float)
        bb_upper = bb_mid + 2.0 * bb_std
        bb_lower = bb_mid - 2.0 * bb_std

        atr_arr = _atr(h, l, c, 14)
        kc_mid = _ema(c, 20)
        kc_atr = _atr(h, l, c, 20)
        kc_upper = kc_mid + 1.5 * kc_atr
        kc_lower = kc_mid - 1.5 * kc_atr

        ema50 = _ema(c, 50)
        vol_sma = _sma(v, 20)

        squeeze_mask = (bb_upper < kc_upper) & (bb_lower > kc_lower)
        squeeze_count = int(np.sum(squeeze_mask[-6:-1]))
        if squeeze_count < 3:
            return _base_hold(cls, "HOLD", f"No BB/KC squeeze ({squeeze_count}/5 bars inside Keltner).")

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_high = float(h[-1])
        cur_low = float(l[-1])
        cur_range = cur_high - cur_low
        if cur_range <= 0:
            return _base_hold(cls, "HOLD", "Zero-range candle.")

        if v[-1] <= 1.6 * vol_sma[-1]:
            return _base_hold(cls, "HOLD", f"Volume {v[-1]:.0f} <= 1.6x SMA20 ({1.6 * vol_sma[-1]:.0f}).")

        bull_body = (cur_close - cur_open) >= 0.60 * cur_range
        bear_body = (cur_open - cur_close) >= 0.60 * cur_range

        buy_ok = (cur_close > bb_upper[-1]) and (cur_close > ema50[-1]) and bull_body
        sell_ok = (cur_close < bb_lower[-1]) and (cur_close < ema50[-1]) and bear_body

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Squeeze active; awaiting strong-body BB breakout + EMA50 alignment.")

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(cur_close * 0.002, 1e-5)

        action = "BUY" if buy_ok else "SELL"
        sl_dist = 1.5 * cur_atr
        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + 1.5 * sl_dist
            tp2 = cur_close + 2.2 * sl_dist
            tp3 = cur_close + 3.0 * sl_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - 1.5 * sl_dist
            tp2 = cur_close - 2.2 * sl_dist
            tp3 = cur_close - 3.0 * sl_dist

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.0,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp3, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (65.0, 35.0, 0.0),
                "trailing_stop": True,
            },
            "reasons": [
                f"{action} Crypto Squeeze Ignition (5m): {squeeze_count}/5 squeeze bars, Vol {v[-1]/max(vol_sma[-1],1e-9):.2f}x"
            ],
            "metadata": {"squeeze_bars": squeeze_count},
        }


# ==============================================================================
# STRATEGY 4: Forex_MeanReversion_BandSnap
# ==============================================================================

class ForexMeanReversionBandSnapStrategy:
    KEY = "FOREX_MEANREVERSION_BANDSNAP"
    NAME = "🎯 Forex MeanReversion BandSnap (3m/5m)"
    CATEGORY = "Micro-Scalp 1m-5m"
    BE_MODE = "NO_BE_CHOKE"
    ALLOWED_SYMBOLS = {"EURUSD", "GBPUSD", "USDJPY"}
    ALLOWED_TIMEFRAMES = {"3m", "5m"}
    ALLOWED_SESSIONS_UTC = "Asian (00:00-06:30 UTC), Mid-Day (10:30-12:30 UTC), or any session with 5m ADX < 18"
    MAX_SPREAD_POINTS = {"EURUSD": "0.00020", "GBPUSD": "0.00020", "USDJPY": "0.020"}

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "3m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 30:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 30 closed candles for Forex MeanReversion BandSnap.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)

        # Strict ranging gate: 5m ADX(14) < 18
        df_5m = _resample_5m(df, timeframe, kwargs.get("df_5m"))
        if df_5m is not None and len(df_5m) >= 16:
            adx_5m = float(_adx(
                df_5m["high"].to_numpy(dtype=float),
                df_5m["low"].to_numpy(dtype=float),
                df_5m["close"].to_numpy(dtype=float),
                14,
            )[-1])
        else:
            adx_5m = float(_adx(h, l, c, 14)[-1])

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        in_range_window = True if ts is None else _in_utc_window(ts, [((0, 0), (6, 30)), ((10, 30), (12, 30))])
        if not in_range_window and adx_5m >= 18.0:
            return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside range windows and 5m ADX={adx_5m:.1f} >= 18.")

        if adx_5m >= 18.0:
            return _base_hold(cls, "HOLD", f"Market trending (5m ADX={adx_5m:.1f} >= 18); MeanReversion BandSnap paused.")

        c_ser = pd.Series(c, dtype=float)
        bb_mid = c_ser.rolling(20, min_periods=20).mean().to_numpy(dtype=float)
        bb_std = c_ser.rolling(20, min_periods=20).std(ddof=0).to_numpy(dtype=float)
        bb_upper = bb_mid + 2.0 * bb_std
        bb_lower = bb_mid - 2.0 * bb_std

        rsi_arr = _rsi(c, 14)
        atr_arr = _atr(h, l, c, 14)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        prev_close = float(c[-2])
        cur_rsi = float(rsi_arr[-1])
        prev_rsi = float(rsi_arr[-2])

        buy_ok = (
            prev_close < bb_lower[-2]
            and cur_close > bb_lower[-1]
            and cur_close > cur_open
            and (cur_rsi < 25.0 or prev_rsi < 25.0)
        )
        sell_ok = (
            prev_close > bb_upper[-2]
            and cur_close < bb_upper[-1]
            and cur_close < cur_open
            and (cur_rsi > 75.0 or prev_rsi > 75.0)
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for BB snap-back + extreme RSI (<25 / >75).")

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(cur_close * 0.0005, 1e-5)

        action = "BUY" if buy_ok else "SELL"
        mid_p = float(bb_mid[-1])

        if action == "BUY":
            sl = cur_close - 1.8 * cur_atr
            tp1 = mid_p if mid_p > cur_close else (cur_close + 1.2 * cur_atr)
            tp2 = tp1
            tp3 = tp1
        else:
            sl = cur_close + 1.8 * cur_atr
            tp1 = mid_p if mid_p < cur_close else (cur_close - 1.2 * cur_atr)
            tp2 = tp1
            tp3 = tp1

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 85.5,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp3, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
            },
            "reasons": [
                f"{action} BandSnap MeanReversion: 5m ADX={adx_5m:.1f}, RSI={cur_rsi:.1f}, 100% TP at BB_Mid={mid_p:.5f}"
            ],
            "metadata": {"adx_5m": round(adx_5m, 2), "rsi": round(cur_rsi, 2)},
        }


# ==============================================================================
# STRATEGY 5: Session_Micro_ORB_Breakout
# ==============================================================================

class SessionMicroORBBreakoutStrategy:
    KEY = "SESSION_MICRO_ORB_BREAKOUT"
    NAME = "⏰ Session Micro ORB Breakout (5m)"
    CATEGORY = "Micro-Scalp 1m-5m"
    BE_MODE = "MICRO_SCALP_BE"
    ALLOWED_SYMBOLS = {"XAUUSD", "GBPUSD", "EURUSD"}
    ALLOWED_TIMEFRAMES = {"5m"}
    ALLOWED_SESSIONS_UTC = "DST-Aware: London Open (07:05-08:30 Europe/London) & NY Open (07:35-09:30 America/New_York)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.40", "GBPUSD": "0.00020", "EURUSD": "0.00020"}

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 25:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 25 closed candles for Session Micro ORB Breakout.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        if ts is None:
            return _base_hold(cls, "SESSION_INCOMPATIBLE", "Timestamps required to compute London/NY Opening Range Box.")

        ts_ldn = ts.astimezone(_TZ_LONDON)
        ts_ny = ts.astimezone(_TZ_NY)
        ldn_min = ts_ldn.hour * 60 + ts_ldn.minute
        ny_min = ts_ny.hour * 60 + ts_ny.minute

        in_london = (7 * 60 + 5) <= ldn_min < (8 * 60 + 30)
        in_ny = (7 * 60 + 35) <= ny_min < (9 * 60 + 30)
        if not in_london and not in_ny:
            return _base_hold(
                cls,
                "SESSION_INCOMPATIBLE",
                f"Outside DST-aware ORB Windows (07:05-08:30 LDN / 07:35-09:30 NY), current {ts.strftime('%H:%M UTC')} (LDN {ts_ldn.strftime('%H:%M')}, NY {ts_ny.strftime('%H:%M')}).",
            )

        # U3a 1H Volatility Regime Gate: 1H ATR(14) >= 0.90 * SMA(1H ATR(14), 50)
        vol_regime_enabled = bool(kwargs.get("orb_vol_regime_enabled", True))
        vol_regime_mult = float(kwargs.get("orb_vol_regime_mult", 0.90))
        if vol_regime_enabled and vol_regime_mult > 0:
            atr1h_val, sma50_1h_val = None, None
            if "htf_1h_atr14" in df.columns and "htf_1h_atr_sma50" in df.columns:
                a_v = float(df["htf_1h_atr14"].iloc[-1])
                s_v = float(df["htf_1h_atr_sma50"].iloc[-1])
                if np.isfinite(a_v) and np.isfinite(s_v) and s_v > 0:
                    atr1h_val, sma50_1h_val = a_v, s_v
            else:
                df_1h_in = kwargs.get("df_1h")
                if df_1h_in is not None and len(df_1h_in) >= 15:
                    h1 = df_1h_in["high"].to_numpy(dtype=float)
                    l1 = df_1h_in["low"].to_numpy(dtype=float)
                    c1 = df_1h_in["close"].to_numpy(dtype=float)
                    a1_arr = _atr(h1, l1, c1, 14)
                    s1_arr = pd.Series(a1_arr).rolling(50, min_periods=1).mean().to_numpy(dtype=float)
                    if float(s1_arr[-1]) > 0:
                        atr1h_val, sma50_1h_val = float(a1_arr[-1]), float(s1_arr[-1])
                elif "timestamp" in df.columns and len(df) >= 180:
                    try:
                        ts_s = _get_utc_series(df)
                        if ts_s is not None:
                            tmp_1h = df.copy()
                            tmp_1h["_ts"] = ts_s
                            r1h = tmp_1h.set_index("_ts").sort_index().resample("1h", label="right", closed="right").agg({
                                "high": "max", "low": "min", "close": "last"
                            }).dropna()
                            if len(r1h) >= 15:
                                h1 = r1h["high"].to_numpy(dtype=float)
                                l1 = r1h["low"].to_numpy(dtype=float)
                                c1 = r1h["close"].to_numpy(dtype=float)
                                a1_arr = _atr(h1, l1, c1, 14)
                                s1_arr = pd.Series(a1_arr).rolling(50, min_periods=1).mean().to_numpy(dtype=float)
                                if float(s1_arr[-1]) > 0:
                                    atr1h_val, sma50_1h_val = float(a1_arr[-1]), float(s1_arr[-1])
                    except Exception:
                        pass

            if atr1h_val is not None and sma50_1h_val is not None and atr1h_val < vol_regime_mult * sma50_1h_val:
                return _base_hold(
                    cls,
                    "HOLD",
                    f"Skipped: 1H Volatility Regime Below {vol_regime_mult:.2f}x SMA50 ({atr1h_val:.2f} < {vol_regime_mult * sma50_1h_val:.2f})",
                    metadata={"reject_stage": "VOL_REGIME", "atr1h": round(atr1h_val, 4), "sma50_1h": round(sma50_1h_val, 4)},
                )

        session_tag = "LDN" if in_london else "NY"
        target_tz = _TZ_LONDON if in_london else _TZ_NY
        cur_local_date = (ts_ldn if in_london else ts_ny).date()
        box_start_min = (7 * 60) if in_london else (7 * 60 + 30)
        box_end_min = box_start_min + 5

        orb_high = None
        orb_low = None
        orb_box_override = kwargs.get("orb_box")
        if isinstance(orb_box_override, dict) and orb_box_override.get("high") and orb_box_override.get("low"):
            orb_high = float(orb_box_override["high"])
            orb_low = float(orb_box_override["low"])
        else:
            ts_ser = _get_utc_series(df)
            if ts_ser is not None:
                ts_local = ts_ser.dt.tz_convert(target_tz)
                mins = ts_local.dt.hour * 60 + ts_local.dt.minute
                box_mask = (ts_local.dt.date == cur_local_date) & (mins >= box_start_min) & (mins < box_end_min)
                if box_mask.any():
                    orb_high = float(df.loc[box_mask, "high"].max())
                    orb_low = float(df.loc[box_mask, "low"].min())

        if orb_high is None or orb_low is None or orb_high <= orb_low:
            return _base_hold(cls, "HOLD", f"Waiting for {session_tag} opening 5-min range candle.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)

        vwap_arr = _vwap(df)
        vol_sma = _sma(v, 20)
        atr_arr = _atr(h, l, c, 14)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_high = float(h[-1])
        cur_low = float(l[-1])
        cur_range = cur_high - cur_low
        if cur_range <= 0:
            return _base_hold(cls, "HOLD", "Zero-range candle.")

        if v[-1] <= 1.4 * vol_sma[-1]:
            return _base_hold(cls, "HOLD", f"ORB Volume {v[-1]:.0f} <= 1.4x SMA20 ({1.4 * vol_sma[-1]:.0f}).")

        bull_body = (cur_close - cur_open) >= 0.55 * cur_range
        bear_body = (cur_open - cur_close) >= 0.55 * cur_range

        buy_ok = (cur_close > orb_high) and (cur_close > float(vwap_arr[-1])) and bull_body
        sell_ok = (cur_close < orb_low) and (cur_close < float(vwap_arr[-1])) and bear_body

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", f"Price inside or unconfirmed vs {session_tag} ORB [{orb_low:.5f}-{orb_high:.5f}].")

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(cur_close * 0.001, 1e-5)

        action = "BUY" if buy_ok else "SELL"
        orb_mid = (orb_high + orb_low) / 2.0
        mid_dist = abs(cur_close - orb_mid)
        sl_dist = min(mid_dist if mid_dist > 0 else 1.5 * cur_atr, 1.5 * cur_atr)
        sl_dist = max(sl_dist, 0.35 * cur_atr)

        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + 1.5 * sl_dist
            tp2 = cur_close + 2.5 * sl_dist
            tp3 = tp2
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - 1.5 * sl_dist
            tp2 = cur_close - 2.5 * sl_dist
            tp3 = tp2

        orb_session_id = f"{ts.date().isoformat()}_{session_tag}_{action}"
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.5,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp3, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (60.0, 40.0, 0.0),
                "orb_session_id": orb_session_id,
            },
            "reasons": [
                f"{action} {session_tag} Micro ORB Breakout: Close {cur_close:.5f} vs Box [{orb_low:.5f}-{orb_high:.5f}], VWAP={vwap_arr[-1]:.5f}"
            ],
            "metadata": {"orb_session_id": orb_session_id, "orb_high": orb_high, "orb_low": orb_low},
        }


# ==============================================================================
# STRATEGY 6: Velocity_EMA_Ribbon_Scalper
# ==============================================================================

class VelocityEMARibbonScalperStrategy:
    KEY = "VELOCITY_EMA_RIBBON_SCALPER"
    NAME = "🚀 Velocity EMA Ribbon Scalper (5m)"
    CATEGORY = "Micro-Scalp 1m-5m"
    BE_MODE = "MICRO_SCALP_BE"
    ALLOWED_SYMBOLS = {"XAUUSD", "EURUSD", "GBPUSD"}
    ALLOWED_TIMEFRAMES = {"5m"}
    ALLOWED_SESSIONS_UTC = "London Prime (07:30-10:30 UTC) & NY Prime (13:00-16:30 UTC)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.40", "EURUSD": "0.00020", "GBPUSD": "0.00020"}

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "5m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 60:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 60 closed candles for Velocity EMA Ribbon Scalper.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        if ts is not None:
            if not _in_utc_window(ts, [((7, 30), (10, 30)), ((13, 0), (16, 30))]):
                return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside London/NY Prime (07:30-10:30 / 13:00-16:30 UTC), current {ts.strftime('%H:%M UTC')}.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)

        adx_arr = _adx(h, l, c, 14)
        cur_adx = float(adx_arr[-1])
        if cur_adx <= 25.0:
            return _base_hold(cls, "HOLD", f"5m ADX(14)={cur_adx:.1f} <= 25.0; Velocity Ribbon paused in low momentum.")

        vwap_arr = _vwap(df)
        cur_vwap = float(vwap_arr[-1])

        ema8 = _ema(c, 8)
        ema13 = _ema(c, 13)
        ema21 = _ema(c, 21)
        ema55 = _ema(c, 55)
        _, _, macd_hist = _macd(c, 12, 26, 9)
        atr_arr = _atr(h, l, c, 14)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_low = float(l[-1])
        cur_high = float(h[-1])
        e8, e13, e21, e55 = float(ema8[-1]), float(ema13[-1]), float(ema21[-1]), float(ema55[-1])

        buy_ok = (
            (e8 > e13 > e21 > e55)
            and (cur_close > cur_vwap)
            and (macd_hist[-1] > 0)
            and (macd_hist[-1] > macd_hist[-2])
            and (cur_low <= e8)
            and (cur_low > e21)
            and (cur_close > e8)
            and (cur_close > cur_open)
        )
        sell_ok = (
            (e8 < e13 < e21 < e55)
            and (cur_close < cur_vwap)
            and (macd_hist[-1] < 0)
            and (macd_hist[-1] < macd_hist[-2])
            and (cur_high >= e8)
            and (cur_high < e21)
            and (cur_close < e8)
            and (cur_close < cur_open)
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for 5m EMA(8/13/21/55) + VWAP + ADX>25 + MACD + EMA8 dip.")

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(cur_close * 0.001, 1e-5)

        action = "BUY" if buy_ok else "SELL"
        if action == "BUY":
            sl = e21 - 0.5 * cur_atr
            sl_dist = max(cur_close - sl, 0.5 * cur_atr)
            sl = cur_close - sl_dist
            tp1 = cur_close + 1.5 * sl_dist
            tp2 = cur_close + 2.5 * sl_dist
            tp3 = tp2
        else:
            sl = e21 + 0.5 * cur_atr
            sl_dist = max(sl - cur_close, 0.5 * cur_atr)
            sl = cur_close + sl_dist
            tp1 = cur_close - 1.5 * sl_dist
            tp2 = cur_close - 2.5 * sl_dist
            tp3 = tp2

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.0,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp3, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (60.0, 40.0, 0.0),
            },
            "reasons": [
                f"{action} Velocity EMA Ribbon (5m): ADX={cur_adx:.1f}, VWAP={cur_vwap:.2f}, MACD Hist={macd_hist[-1]:.5f}"
            ],
            "metadata": {"adx": round(cur_adx, 2), "ema8": round(e8, 5), "ema21": round(e21, 5)},
        }


# ==============================================================================
# STRATEGY 7 (1m High-WR Lab): QUANT_1M_VWAP_ZSCORE_SNAPBACK
# ==============================================================================

class Quant1MVWAPZScoreSnapbackStrategy:
    KEY = "QUANT_1M_VWAP_ZSCORE_SNAPBACK"
    NAME = "🧪 Quant 1m VWAP Z-Score Snapback (Exp)"
    CATEGORY = "1m High-WR Lab (Exp)"
    BE_MODE = "NO_BE_CHOKE"
    ALLOWED_SYMBOLS = {"XAUUSD", "EURUSD", "GBPUSD"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = "London & NY Active Hours (07:00-20:00 UTC)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.35", "EURUSD": "0.00018", "GBPUSD": "0.00018"}
    MAX_HOLD_BARS = 15

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 35:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 35 closed 1m candles for Quant 1m VWAP Z-Score Snapback.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        if ts is not None and not _in_utc_window(ts, [((7, 0), (20, 0))]):
            return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside 07:00-20:00 UTC active hours, current {ts.strftime('%H:%M UTC')}.")

        # HTF 15m ADX(14) < 22 regime gate (non-trending / balance market)
        df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
        if df_15m is not None and len(df_15m) >= 16:
            adx_15m = float(_adx(
                df_15m["high"].to_numpy(dtype=float),
                df_15m["low"].to_numpy(dtype=float),
                df_15m["close"].to_numpy(dtype=float),
                14,
            )[-1])
        else:
            adx_15m = float(_adx(
                df["high"].to_numpy(dtype=float),
                df["low"].to_numpy(dtype=float),
                df["close"].to_numpy(dtype=float),
                14,
            )[-1])

        if adx_15m >= 22.0:
            return _base_hold(cls, "HOLD", f"15m ADX={adx_15m:.1f} >= 22.0 (trending regime); Z-Score Snapback paused.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)

        vwap_arr = _vwap(df)
        vwap_diff = c - vwap_arr
        std_20 = pd.Series(vwap_diff, dtype=float).rolling(20, min_periods=10).std(ddof=0).replace(0.0, np.nan).to_numpy(dtype=float)
        z_score = np.where(np.isnan(std_20) | (std_20 <= 1e-9), 0.0, vwap_diff / std_20)
        rsi2 = _rsi(c, 2)
        atr_arr = _atr(h, l, c, 14)

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.0005, 1e-5)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_vwap = float(vwap_arr[-1])
        prev_low = float(l[-2])
        prev_high = float(h[-2])
        sp_price = float(kwargs.get("spread_price") or 0.0)

        buy_ok = (
            (z_score[-2] <= -2.2 or z_score[-1] <= -2.2)
            and (rsi2[-2] <= 15.0)
            and (cur_close > cur_open)
            and (cur_close > prev_low)
            and ((cur_vwap - cur_close) >= (4.0 * sp_price if sp_price > 0 else 0.0))
        )
        sell_ok = (
            (z_score[-2] >= 2.2 or z_score[-1] >= 2.2)
            and (rsi2[-2] >= 85.0)
            and (cur_close < cur_open)
            and (cur_close < prev_high)
            and ((cur_close - cur_vwap) >= (4.0 * sp_price if sp_price > 0 else 0.0))
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for 1m VWAP Z-Score extreme (±2.2) + RSI(2) + snap candle.")

        action = "BUY" if buy_ok else "SELL"
        dist_vwap = abs(cur_vwap - cur_close)
        tp_dist = max(1.1 * cur_atr, min(dist_vwap, 1.5 * cur_atr))
        sl_dist = 2.0 * cur_atr

        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + tp_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - tp_dist

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 86.0,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": cls.MAX_HOLD_BARS,
                "no_be_choke": True,
            },
            "reasons": [
                f"{action} Quant 1m VWAP Z-Score Snapback: 15m ADX={adx_15m:.1f}, Z={z_score[-2]:.2f}, RSI2={rsi2[-2]:.1f}"
            ],
            "metadata": {"adx_15m": round(adx_15m, 2), "z_prev": round(float(z_score[-2]), 2), "rsi2_prev": round(float(rsi2[-2]), 1)},
        }


# ==============================================================================
# STRATEGY 8 (1m High-WR Lab): CONNORS_1M_MICRO_DIP_SNIPER
# ==============================================================================

class Connors1MMicroDipSniperStrategy:
    KEY = "CONNORS_1M_MICRO_DIP_SNIPER"
    NAME = "🧪 Connors 1m Micro Dip Sniper (Exp)"
    CATEGORY = "1m High-WR Lab (Exp)"
    BE_MODE = "NO_BE_CHOKE"
    ALLOWED_SYMBOLS = {"XAUUSD", "EURUSD", "GBPUSD", "BTCUSD"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = {
        "XAUUSD": "07:00-20:00 UTC",
        "EURUSD": "07:00-20:00 UTC",
        "GBPUSD": "07:00-20:00 UTC",
        "BTCUSD": "24/7 (Volume > 1.2x SMA20)",
    }
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.35", "EURUSD": "0.00018", "GBPUSD": "0.00018", "BTCUSD": "0.06%"}
    MAX_HOLD_BARS = 12

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 35:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 35 closed 1m candles for Connors 1m Micro Dip Sniper.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "XAUUSD"
        is_crypto = sym_norm == "BTCUSD"
        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        if not is_crypto and ts is not None:
            if not _in_utc_window(ts, [((7, 0), (20, 0))]):
                return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside 07:00-20:00 UTC active hours, current {ts.strftime('%H:%M UTC')}.")

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)

        if is_crypto:
            vol_sma = _sma(v, 20)
            if v[-1] <= 1.2 * vol_sma[-1]:
                return _base_hold(cls, "HOLD", f"BTCUSD volume ({v[-1]:.0f}) <= 1.2x SMA20.")

        # HTF 15m EMA(50)
        df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
        if df_15m is not None and len(df_15m) >= 50:
            c15 = df_15m["close"].to_numpy(dtype=float)
            c15_last, ema50_15m = float(c15[-1]), float(_ema(c15, 50)[-1])
        else:
            c15_last, ema50_15m = float(c[-1]), float(_ema(c, min(len(c), 750))[-1])

        # MTF 5m EMA(21) & ADX(14)
        df_5m = _resample_5m(df, timeframe, kwargs.get("df_5m"))
        if df_5m is not None and len(df_5m) >= 21:
            c5 = df_5m["close"].to_numpy(dtype=float)
            h5 = df_5m["high"].to_numpy(dtype=float)
            l5 = df_5m["low"].to_numpy(dtype=float)
            c5_last, ema21_5m = float(c5[-1]), float(_ema(c5, 21)[-1])
            adx_5m = float(_adx(h5, l5, c5, 14)[-1])
        else:
            c5_last, ema21_5m = float(c[-1]), float(_ema(c, min(len(c), 105))[-1])
            adx_5m = float(_adx(h, l, c, 14)[-1])

        if adx_5m < 20.0:
            return _base_hold(cls, "HOLD", f"5m ADX={adx_5m:.1f} < 20.0; awaiting stronger trend.")

        ema9 = _ema(c, 9)
        rsi2 = _rsi(c, 2)
        rsi3 = _rsi(c, 3)
        atr_arr = _atr(h, l, c, 14)

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.0005, 1e-5)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_high = float(h[-1])
        cur_low = float(l[-1])
        cur_range = cur_high - cur_low
        if cur_range <= 0:
            return _base_hold(cls, "HOLD", "Zero-range candle.")

        lower_wick = min(cur_open, cur_close) - cur_low
        upper_wick = cur_high - max(cur_open, cur_close)

        dip_buy = ((rsi2[-2] <= 10.0 and rsi3[-2] <= 20.0 and l[-2] <= ema9[-2]) or
                   (rsi2[-1] <= 10.0 and rsi3[-1] <= 20.0 and cur_low <= ema9[-1]))
        dip_sell = ((rsi2[-2] >= 90.0 and rsi3[-2] >= 80.0 and h[-2] >= ema9[-2]) or
                    (rsi2[-1] >= 90.0 and rsi3[-1] >= 80.0 and cur_high >= ema9[-1]))

        buy_ok = (
            (c15_last > ema50_15m)
            and (c5_last > ema21_5m)
            and dip_buy
            and ((cur_close > cur_open) or (lower_wick >= 0.40 * cur_range))
        )
        sell_ok = (
            (c15_last < ema50_15m)
            and (c5_last < ema21_5m)
            and dip_sell
            and ((cur_close < cur_open) or (upper_wick >= 0.40 * cur_range))
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for HTF trend + 1m RSI(2/3) panic dip + EMA9 reclaim.")

        action = "BUY" if buy_ok else "SELL"
        sl_dist = 2.0 * cur_atr
        tp_dist = 1.5 * cur_atr

        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + tp_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - tp_dist

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.0,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": cls.MAX_HOLD_BARS,
                "no_be_choke": True,
            },
            "reasons": [
                f"{action} Connors 1m Dip Sniper: 15m/5m trend aligned, 5m ADX={adx_5m:.1f}, RSI2={rsi2[-1]:.1f}"
            ],
            "metadata": {"adx_5m": round(adx_5m, 2), "rsi2": round(float(rsi2[-1]), 1), "rsi3": round(float(rsi3[-1]), 1)},
        }


# ==============================================================================
# STRATEGY 9 (1m Momentum Sniper): GOLD_1M_IMPULSE_PULLBACK_SNIPER
# ==============================================================================

class Gold1MImpulsePullbackSniperStrategy:
    KEY = "GOLD_1M_IMPULSE_PULLBACK_SNIPER"
    NAME = "⚡ Gold 1m Impulse Pullback Sniper (Exp)"
    CATEGORY = "1m Momentum Sniper (Exp)"
    BE_MODE = "MOMENTUM_135R_BE"
    ALLOWED_SYMBOLS = {"XAUUSD"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = "London Impulse (07:00-11:00 UTC) & NY Impulse (12:30-16:30 UTC)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.35"}
    MAX_HOLD_BARS = 90

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 60:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 60 closed 1m candles for Gold 1m Impulse Pullback Sniper.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        session_tag = "LDN"
        if ts is not None:
            in_ldn = _in_utc_window(ts, [((7, 0), (11, 0))])
            in_ny = _in_utc_window(ts, [((12, 30), (16, 30))])
            if not in_ldn and not in_ny:
                return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside Gold Impulse windows (07:00-11:00 / 12:30-16:30 UTC), current {ts.strftime('%H:%M UTC')}.")
            session_tag = "LDN" if in_ldn else "NY"

        # HTF 15m EMA(50)
        df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
        if df_15m is not None and len(df_15m) >= 50:
            c15 = df_15m["close"].to_numpy(dtype=float)
            c15_last = float(c15[-1])
            ema50_15m = float(_ema(c15, 50)[-1])
        else:
            c_all = df["close"].to_numpy(dtype=float)
            c15_last = float(c_all[-1])
            ema50_15m = float(_ema(c_all, min(len(c_all), 750))[-1])

        # MTF 5m EMA(21) & 5m ATR(14)
        df_5m = _resample_5m(df, timeframe, kwargs.get("df_5m"))
        atr_5m = None
        if df_5m is not None and len(df_5m) >= 21:
            c5 = df_5m["close"].to_numpy(dtype=float)
            h5 = df_5m["high"].to_numpy(dtype=float)
            l5 = df_5m["low"].to_numpy(dtype=float)
            c5_last = float(c5[-1])
            ema21_5m = float(_ema(c5, 21)[-1])
            atr_5m = float(_atr(h5, l5, c5, 14)[-1])
        else:
            c_all = df["close"].to_numpy(dtype=float)
            c5_last = float(c_all[-1])
            ema21_5m = float(_ema(c_all, min(len(c_all), 105))[-1])

        htf_bull = (c15_last > ema50_15m) and (c5_last > ema21_5m)
        htf_bear = (c15_last < ema50_15m) and (c5_last < ema21_5m)
        if not htf_bull and not htf_bear:
            return _base_hold(cls, "HOLD", "HTF 15m EMA(50) / 5m EMA(21) misaligned.", metadata={"reject_stage": "HTF"})

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)

        atr_arr = _atr(h, l, c, 14)
        vol_sma20 = _sma(v, 20)
        ema9 = _ema(c, 9)
        vwap_arr = _vwap(df)

        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.0005, 0.01)

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_high = float(h[-1])
        cur_low = float(l[-1])

        # Impulse bar i-1 to i-4 (offsets 2..5) + Pullback trigger on bar i
        n = len(c)
        triggered_dir = None

        if htf_bull:
            for offset in (2, 3, 4, 5):
                idx_imp = n - offset
                if idx_imp < 10:
                    continue
                imp_rng = float(h[idx_imp] - l[idx_imp])
                if imp_rng <= 0:
                    continue
                is_imp = (
                    ((c[idx_imp] - o[idx_imp]) >= 0.55 * imp_rng)
                    and (imp_rng >= 1.2 * atr_arr[idx_imp])
                    and (v[idx_imp] >= 1.3 * vol_sma20[idx_imp])
                    and (c[idx_imp] > vwap_arr[idx_imp])
                    and (h[idx_imp] > float(np.max(h[idx_imp - 8:idx_imp])))
                )
                if is_imp:
                    imp_low = float(l[idx_imp])
                    imp_high = float(h[idx_imp])
                    retrace_level = imp_high - 0.20 * imp_rng
                    no_break = float(np.min(l[idx_imp + 1:n])) >= imp_low
                    tapped = (cur_low <= retrace_level) or (cur_low <= float(ema9[-1]))
                    if no_break and tapped and (cur_close > cur_open):
                        triggered_dir = "BUY"
                        break

        if triggered_dir is None and htf_bear:
            for offset in (2, 3, 4, 5):
                idx_imp = n - offset
                if idx_imp < 10:
                    continue
                imp_rng = float(h[idx_imp] - l[idx_imp])
                if imp_rng <= 0:
                    continue
                is_imp = (
                    ((o[idx_imp] - c[idx_imp]) >= 0.55 * imp_rng)
                    and (imp_rng >= 1.2 * atr_arr[idx_imp])
                    and (v[idx_imp] >= 1.3 * vol_sma20[idx_imp])
                    and (c[idx_imp] < vwap_arr[idx_imp])
                    and (l[idx_imp] < float(np.min(l[idx_imp - 8:idx_imp])))
                )
                if is_imp:
                    imp_low = float(l[idx_imp])
                    imp_high = float(h[idx_imp])
                    retrace_level = imp_low + 0.20 * imp_rng
                    no_break = float(np.max(h[idx_imp + 1:n])) <= imp_high
                    tapped = (cur_high >= retrace_level) or (cur_high >= float(ema9[-1]))
                    if no_break and tapped and (cur_close < cur_open):
                        triggered_dir = "SELL"
                        break

        if triggered_dir is None:
            return _base_hold(cls, "HOLD", "Waiting for 1m Gold Impulse + Pullback.", metadata={"reject_stage": "SETUP"})

        # Anchor SL to 5m ATR(14): SL = 1.2 * 5m_ATR(14) (fallback 3.5 * 1m_ATR)
        sl_dist = (1.2 * atr_5m) if (atr_5m is not None and atr_5m > 0) else (3.5 * cur_atr)
        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0:
            sp_ok, sp_msg = check_spread_resistant_1m_gate("XAUUSD", sl_dist, sp_price, cur_close)
            if not sp_ok:
                return _base_hold(cls, "HOLD", sp_msg, metadata={"reject_stage": "SPREAD_FLOOR"})

        if triggered_dir == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + 2.0 * sl_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - 2.0 * sl_dist

        sess_key = f"{ts.date().isoformat()}_{session_tag}" if ts is not None else session_tag
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": triggered_dir,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 88.0,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": cls.MAX_HOLD_BARS,
                "be_trigger_r": 1.35,
                "session_cap_id": sess_key,
            },
            "reasons": [
                f"{triggered_dir} Gold 1m Impulse Pullback: SL={sl_dist:.2f} (1.2x 5m_ATR), TP=2.0R"
            ],
            "metadata": {"sl_dist": round(sl_dist, 3), "atr_5m": round(float(atr_5m or 0.0), 3)},
        }


# ==============================================================================
# STRATEGY 10 (1m Momentum Sniper): QUANT_1M_SQUEEZE_EXPLOSION
# ==============================================================================

class Quant1MSqueezeExplosionStrategy:
    KEY = "QUANT_1M_SQUEEZE_EXPLOSION"
    NAME = "💥 Quant 1m Squeeze Explosion (Exp)"
    CATEGORY = "1m Momentum Sniper (Exp)"
    BE_MODE = "MOMENTUM_135R_BE"
    ALLOWED_SYMBOLS = {"BTCUSD"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = "NY Liquidity Window Only (12:30-20:00 UTC)"
    MAX_SPREAD_POINTS = {"BTCUSD": "0.05%"}
    MAX_HOLD_BARS = 90

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 40:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 40 closed 1m candles for Quant 1m Squeeze Explosion.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "BTCUSD"
        ts = _extract_utc_timestamp(df)
        session_tag = "NY"
        if ts is not None:
            if not _in_utc_window(ts, [((12, 30), (20, 0))]):
                return _base_hold(cls, "SESSION_INCOMPATIBLE", f"Outside BTCUSD NY Liquidity window (12:30-20:00 UTC), current {ts.strftime('%H:%M UTC')}.")

        # HTF 15m EMA(50)
        df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
        if df_15m is not None and len(df_15m) >= 50:
            c15 = df_15m["close"].to_numpy(dtype=float)
            c15_last, ema50_15m = float(c15[-1]), float(_ema(c15, 50)[-1])
        else:
            c_all = df["close"].to_numpy(dtype=float)
            c15_last, ema50_15m = float(c_all[-1]), float(_ema(c_all, min(len(c_all), 750))[-1])

        # MTF 5m EMA(21) & 5m ATR(14) (NO 5m ADX >= 22 contradiction!)
        df_5m = _resample_5m(df, timeframe, kwargs.get("df_5m"))
        atr_5m = None
        if df_5m is not None and len(df_5m) >= 21:
            c5 = df_5m["close"].to_numpy(dtype=float)
            h5 = df_5m["high"].to_numpy(dtype=float)
            l5 = df_5m["low"].to_numpy(dtype=float)
            c5_last, ema21_5m = float(c5[-1]), float(_ema(c5, 21)[-1])
            atr_5m = float(_atr(h5, l5, c5, 14)[-1])
        else:
            c_all = df["close"].to_numpy(dtype=float)
            c5_last, ema21_5m = float(c_all[-1]), float(_ema(c_all, min(len(c_all), 105))[-1])

        htf_bull = (c15_last > ema50_15m) and (c5_last > ema21_5m)
        htf_bear = (c15_last < ema50_15m) and (c5_last < ema21_5m)
        if not htf_bull and not htf_bear:
            return _base_hold(cls, "HOLD", "HTF 15m EMA(50) / 5m EMA(21) misaligned.", metadata={"reject_stage": "HTF"})

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)

        atr5 = _atr(h, l, c, 5)
        atr14 = _atr(h, l, c, 14)
        atr30 = _atr(h, l, c, 30)
        vol_sma20 = _sma(v, 20)
        vwap_arr = _vwap(df)

        cur_atr = float(atr) if atr and atr > 0 else float(atr14[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.0005, 0.01)

        # Prior squeeze on bar i-1: ATR5[i-1] / ATR30[i-1] < 0.85
        if atr30[-2] <= 0 or (atr5[-2] / atr30[-2]) >= 0.85:
            return _base_hold(cls, "HOLD", "No prior 1m ATR(5)/ATR(30) < 0.85 compression.", metadata={"reject_stage": "SETUP"})

        box_high = float(np.max(h[-11:-1]))
        box_low = float(np.min(l[-11:-1]))

        cur_close = float(c[-1])
        cur_open = float(o[-1])
        cur_high = float(h[-1])
        cur_low = float(l[-1])
        cur_range = cur_high - cur_low
        if cur_range <= 0:
            return _base_hold(cls, "HOLD", "Zero-range candle.", metadata={"reject_stage": "SETUP"})

        if v[-1] < 1.4 * vol_sma20[-1]:
            return _base_hold(cls, "HOLD", f"Volume {v[-1]:.0f} < 1.4x SMA20.", metadata={"reject_stage": "SETUP"})

        buy_ok = (
            htf_bull
            and (cur_close > box_high)
            and (cur_close > float(vwap_arr[-1]))
            and ((cur_close - cur_open) >= 0.55 * cur_range)
        )
        sell_ok = (
            htf_bear
            and (cur_close < box_low)
            and (cur_close < float(vwap_arr[-1]))
            and ((cur_open - cur_close) >= 0.55 * cur_range)
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for 1m Squeeze Explosion breakout.", metadata={"reject_stage": "SETUP"})

        action = "BUY" if buy_ok else "SELL"
        sl_dist = (1.2 * atr_5m) if (atr_5m is not None and atr_5m > 0) else (3.5 * cur_atr)

        sp_price = float(kwargs.get("spread_price") or 0.0)
        if sp_price > 0:
            sp_ok, sp_msg = check_spread_resistant_1m_gate(sym_norm, sl_dist, sp_price, cur_close)
            if not sp_ok:
                return _base_hold(cls, "HOLD", sp_msg, metadata={"reject_stage": "SPREAD_FLOOR"})

        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + 2.0 * sl_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - 2.0 * sl_dist

        sess_key = f"{ts.date().isoformat()}_{session_tag}" if ts is not None else session_tag
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 88.5,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": cls.MAX_HOLD_BARS,
                "be_trigger_r": 1.35,
                "session_cap_id": sess_key,
            },
            "reasons": [
                f"{action} Quant 1m Squeeze Explosion: SL={sl_dist:.2f} (1.2x 5m_ATR), ATR5/30={atr5[-2]/atr30[-2]:.2f}, TP=2.0R"
            ],
            "metadata": {"sl_dist": round(sl_dist, 3), "atr_5m": round(float(atr_5m or 0.0), 3)},
        }


# ==============================================================================
# BOOK-SYNTHESIZED 1m PRICE-ACTION SCALPING LAB (PATS H2/L2 & TURTLE SOUP)
# ==============================================================================

def _book_1m_session_ok(sym_norm: str, ts: Optional[datetime]) -> Tuple[bool, str]:
    if ts is None:
        return True, "NO_TS"
    ts_utc = ts.astimezone(timezone.utc)
    ts_ldn = ts.astimezone(_TZ_LONDON)
    ts_ny = ts.astimezone(_TZ_NY)
    utc_m = ts_utc.hour * 60 + ts_utc.minute
    ldn_m = ts_ldn.hour * 60 + ts_ldn.minute
    ny_m = ts_ny.hour * 60 + ts_ny.minute
    if sym_norm in ("XAUUSD", "XAGUSD", "GBPUSD", "EURUSD"):
        if (7 * 60) <= ldn_m < (11 * 60 + 30) or (8 * 60) <= ny_m < (12 * 60):
            return True, "LDN_NY"
        return False, f"Outside {sym_norm} 1m liquid window (07:00-11:30 LDN / 08:00-12:00 NY)"
    if sym_norm in ("USDJPY", "GBPJPY", "GBPAUD"):
        if (7 * 60) <= ldn_m < (11 * 60 + 30) or (8 * 60) <= ny_m < (12 * 60) or (0 <= utc_m < 4 * 60):
            return True, "ASIA_LDN_NY"
        return False, f"Outside {sym_norm} 1m liquid window (00:00-04:00 UTC Asia/Syd | 07:00-11:30 LDN | 08:00-12:00 NY)"
    if sym_norm in ("USTEC", "US30"):
        if (9 * 60 + 30) <= ny_m < (12 * 60 + 30) or (13 * 60 + 30) <= ny_m < (15 * 60 + 45):
            return True, "NY_CASH"
        return False, f"Outside {sym_norm} NY cash window (09:30-12:30 / 13:30-15:45 NY)"
    if sym_norm in ("BTCUSD", "ETHUSD"):
        if (8 * 60) <= ny_m < (16 * 60):
            return True, "NY_CRYPTO"
        return False, f"Outside {sym_norm} peak US liquidity (08:00-16:00 NY)"
    return True, "ANY"


def _book_1m_cost_geometry(
    sym_norm: str,
    atr1m: float,
    spread_price: float,
    commission_per_lot: float,
    exit_mode: str = "PATS_HIGH_WR",
    tp_atr_mult: float = 2.2,
    cur_price: float = 0.0,
) -> Tuple[bool, float, float, str]:
    if "XAU" in sym_norm:
        c_size = 100.0
    elif "XAG" in sym_norm:
        c_size = 5000.0
    elif any(k in sym_norm for k in ("BTC", "ETH", "SOL", "USTEC", "US30", "US100", "NAS100", "DJ30")):
        c_size = 1.0
    else:
        c_size = 100000.0
    comm_usd = max(0.0, float(commission_per_lot or 0.0))
    comm_in_price = comm_usd / c_size
    if comm_usd > 0 and c_size >= 100000.0:
        if sym_norm.endswith("JPY"):
            jpy_rate = float(cur_price) if (sym_norm == "USDJPY" and cur_price > 10.0) else 160.0
            comm_in_price = (comm_usd * jpy_rate) / c_size
        elif sym_norm.endswith("AUD"):
            comm_in_price = (comm_usd / 0.64) / c_size
    cost_price = max(0.0, float(spread_price or 0.0)) + comm_in_price
    tp_mult = float(tp_atr_mult) if (tp_atr_mult is not None and float(tp_atr_mult) > 0) else 2.2
    tp_dist = max(tp_mult * atr1m, 6.0 * cost_price)
    if atr1m <= 0 or tp_dist > 5.0 * atr1m:
        return False, 0.0, 0.0, f"Flat market: TP_dist {tp_dist:.5f} > 5.0x ATR {atr1m:.5f} (cost={cost_price:.5f})"
    mode = str(exit_mode or "PATS_HIGH_WR").upper().strip()
    sl_mult = 1.0 if mode == "VOLMAN_1TO1" else 1.65
    sl_dist = sl_mult * tp_dist
    return True, tp_dist, sl_dist, "OK"


class Book1MPatsH2L2ScalperStrategy:
    KEY = "BOOK_1M_PATS_H2L2_SCALPER"
    NAME = "📘 PATS 1m H2/L2 Second Entry (Exp)"
    CATEGORY = "Book 1m Price-Action Lab"
    BE_MODE = "NO_EARLY_BE"
    ALLOWED_SYMBOLS = {"XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "GBPUSD", "EURUSD", "USDJPY", "GBPJPY", "GBPAUD", "USTEC", "US30"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = "DST-Aware Liquid Windows (LDN/NY Cash)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.40", "BTCUSD": "0.08%", "USTEC": "2.0", "US30": "2.5", "GBPUSD": "0.00020"}
    MAX_HOLD_BARS = 20

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 40:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 40 closed 1m candles for PATS H2/L2.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "XAUUSD"
        ts = _extract_utc_timestamp(df)
        sess_ok, sess_msg = _book_1m_session_ok(sym_norm, ts)
        if not sess_ok:
            return _base_hold(cls, "SESSION_INCOMPATIBLE", sess_msg)

        # 5m EMA(21) HTF directional bias
        df_5m = _resample_5m(df, timeframe, kwargs.get("df_5m"))
        if df_5m is not None and len(df_5m) >= 21:
            c5 = df_5m["close"].to_numpy(dtype=float)
            c5_last = float(c5[-1])
            ema21_5m = float(_ema(c5, 21)[-1])
        else:
            c_all = df["close"].to_numpy(dtype=float)
            c5_last = float(c_all[-1])
            ema21_5m = float(_ema(c_all, min(len(c_all), 105))[-1])

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)

        ema21_1m = _ema(c, 21)
        atr_arr = _atr(h, l, c, 14)
        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.0005, 1e-5)

        cur_open, cur_high, cur_low, cur_close = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        cur_range = cur_high - cur_low
        if cur_range <= 0:
            return _base_hold(cls, "HOLD", "Zero-range bar.")

        slope_up = (c5_last > ema21_5m) and (ema21_1m[-1] > ema21_1m[-6])
        slope_dn = (c5_last < ema21_5m) and (ema21_1m[-1] < ema21_1m[-6])

        action = None
        if slope_up:
            # Trigger bar: strong bullish bar closing above prior bar high in top 35%
            if (cur_close > cur_open) and ((cur_close - cur_open) >= 0.45 * cur_range) and ((cur_high - cur_close) <= 0.35 * cur_range) and (cur_close > h[-2]):
                hh15 = float(np.max(h[-15:-1]))
                if h[-1] <= hh15 or True:
                    # Two-legged pullback state machine over last 12 closed bars before trigger ([-13:-1])
                    start_i = max(1, len(c) - 13)
                    end_i = len(c) - 1
                    stage = 0  # 0=need leg1 down, 1=need H1 bounce, 2=need leg2 down touching EMA21
                    ema_touch = False
                    for k in range(start_i, end_i):
                        if stage == 0:
                            if l[k] < l[k - 1]:
                                stage = 1
                        elif stage == 1:
                            if h[k] > h[k - 1] and h[k] < hh15:
                                stage = 2
                        elif stage == 2:
                            if l[k] < l[k - 1]:
                                if l[k] <= ema21_1m[k] + 0.5 * cur_atr and c[k] >= ema21_1m[k] - 1.5 * cur_atr:
                                    ema_touch = True
                    # Also allow current trigger bar's low to be the EMA21 touch on leg 2
                    if stage == 2 and (ema_touch or (cur_low < l[-2] and cur_low <= ema21_1m[-1] + 0.5 * cur_atr and cur_low >= ema21_1m[-1] - 1.5 * cur_atr)):
                        action = "BUY"

        if action is None and slope_dn:
            if (cur_close < cur_open) and ((cur_open - cur_close) >= 0.45 * cur_range) and ((cur_close - cur_low) <= 0.35 * cur_range) and (cur_close < l[-2]):
                ll15 = float(np.min(l[-15:-1]))
                start_i = max(1, len(c) - 13)
                end_i = len(c) - 1
                stage = 0
                ema_touch = False
                for k in range(start_i, end_i):
                    if stage == 0:
                        if h[k] > h[k - 1]:
                            stage = 1
                    elif stage == 1:
                        if l[k] < l[k - 1] and l[k] > ll15:
                            stage = 2
                    elif stage == 2:
                        if h[k] > h[k - 1]:
                            if h[k] >= ema21_1m[k] - 0.5 * cur_atr and c[k] <= ema21_1m[k] + 1.5 * cur_atr:
                                ema_touch = True
                if stage == 2 and (ema_touch or (cur_high > h[-2] and cur_high >= ema21_1m[-1] - 0.5 * cur_atr and cur_high <= ema21_1m[-1] + 1.5 * cur_atr)):
                    action = "SELL"

        if action is None:
            return _base_hold(cls, "HOLD", "Waiting for PATS H2/L2 second entry at 1m EMA(21).")

        kw_adx = kwargs.get("pats_min_15m_adx")
        min_15m_adx = float(kw_adx) if (kw_adx is not None and float(kw_adx) > 0) else 0.0
        if min_15m_adx > 0:
            df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
            if df_15m is not None and len(df_15m) >= 2:
                ts_15_ser = _get_utc_series(df_15m)
                if ts is not None and ts_15_ser is not None and len(ts_15_ser) > 0:
                    last_15 = ts_15_ser.iloc[-1]
                    if pd.notna(last_15) and (last_15 + pd.Timedelta(minutes=14)) > ts:
                        df_15m = df_15m.iloc[:-1]
            if df_15m is not None and len(df_15m) >= 20:
                adx15 = float(_adx(
                    df_15m["high"].to_numpy(dtype=float),
                    df_15m["low"].to_numpy(dtype=float),
                    df_15m["close"].to_numpy(dtype=float),
                    14,
                )[-1])
                if adx15 < min_15m_adx:
                    return _base_hold(
                        cls,
                        "HOLD",
                        f"15m ADX {adx15:.1f} < {min_15m_adx:.1f} (sideways chop, skip PATS H2/L2).",
                        metadata={"reject_stage": "HTF_ADX_CHOP", "adx15": round(adx15, 2)},
                    )

        if bool(kwargs.get("pats_vol_regime_enabled", False)):
            vol_mult = float(kwargs.get("pats_vol_regime_mult", 0.90) or 0.90)
            if "htf_1h_atr14" in df.columns and "htf_1h_atr_sma50" in df.columns:
                atr1h = float(df["htf_1h_atr14"].iloc[-1])
                sma50_1h = float(df["htf_1h_atr_sma50"].iloc[-1])
                if np.isfinite(atr1h) and np.isfinite(sma50_1h) and sma50_1h > 0 and atr1h < vol_mult * sma50_1h:
                    return _base_hold(
                        cls,
                        "HOLD",
                        f"1H ATR {atr1h:.5f} < {vol_mult:.2f}x SMA50 {sma50_1h:.5f} (dead compression, skip PATS H2/L2).",
                        metadata={"reject_stage": "HTF_VOL_REGIME"},
                    )

        sp_price = float(kwargs.get("spread_price") or 0.0)
        comm_lot = float(kwargs.get("commission_per_lot") or 0.0)
        exit_mode = str(kwargs.get("scalp_exit_mode", "PATS_HIGH_WR"))
        kw_tp_mult = kwargs.get("tp_atr_mult")
        tp_atr_mult = float(kw_tp_mult) if (kw_tp_mult is not None and float(kw_tp_mult) > 0) else 2.2
        kw_hold = kwargs.get("max_hold_bars")
        max_hold_bars = int(kw_hold) if (kw_hold is not None and int(kw_hold) > 0) else cls.MAX_HOLD_BARS
        ok_g, tp_dist, sl_dist, g_msg = _book_1m_cost_geometry(
            sym_norm, cur_atr, sp_price, comm_lot, exit_mode, tp_atr_mult=tp_atr_mult, cur_price=cur_close
        )
        if not ok_g:
            return _base_hold(cls, "HOLD", g_msg, metadata={"reject_stage": "SPREAD_FLAT"})

        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + tp_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - tp_dist

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.0,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": max_hold_bars,
                "be_trigger_r": 999.0,
            },
            "reasons": [f"{action} PATS 1m Second Entry ({exit_mode}): TP={tp_dist:.4f}, SL={sl_dist:.4f}"],
            "metadata": {
                "exit_mode": exit_mode,
                "tp_dist": tp_dist,
                "sl_dist": sl_dist,
                "tp_atr_mult": tp_atr_mult,
                "max_hold_bars": max_hold_bars,
            },
        }


class Book1MTurtleSoupSweepStrategy:
    KEY = "BOOK_1M_TURTLE_SOUP_SWEEP"
    NAME = "🐢 Turtle Soup 1m Liquidity Sweep (Exp)"
    CATEGORY = "Book 1m Price-Action Lab"
    BE_MODE = "NO_EARLY_BE"
    ALLOWED_SYMBOLS = {"XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "GBPUSD", "EURUSD", "USDJPY", "GBPJPY", "GBPAUD", "USTEC", "US30"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = "DST-Aware Liquid Windows (LDN/NY Cash)"
    MAX_SPREAD_POINTS = {"XAUUSD": "$0.40", "BTCUSD": "0.08%", "USTEC": "2.0", "US30": "2.5", "GBPUSD": "0.00020"}
    MAX_HOLD_BARS = 20

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "1m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        guard = _validate_asset_and_tf(cls, symbol, timeframe)
        if guard is not None:
            return guard
        if df is None or len(df) < 30:
            return _base_hold(cls, "INSUFFICIENT_DATA", "Need >= 30 closed 1m candles for Turtle Soup.")

        sym_norm = normalize_micro_symbol(symbol) if symbol else "XAUUSD"
        ts = _extract_utc_timestamp(df)
        sess_ok, sess_msg = _book_1m_session_ok(sym_norm, ts)
        if not sess_ok:
            return _base_hold(cls, "SESSION_INCOMPATIBLE", sess_msg)

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.ones(len(df), dtype=float)

        atr_arr = _atr(h, l, c, 14)
        vol_sma20 = _sma(v, 20)
        cur_atr = float(atr) if atr and atr > 0 else float(atr_arr[-1])
        if cur_atr <= 0:
            cur_atr = max(float(c[-1]) * 0.0005, 1e-5)

        cur_open, cur_high, cur_low, cur_close = float(o[-1]), float(h[-1]), float(l[-1]), float(c[-1])
        cur_range = cur_high - cur_low
        if cur_range <= 0:
            return _base_hold(cls, "HOLD", "Zero-range bar.")

        if v[-1] < 1.2 * vol_sma20[-1]:
            return _base_hold(cls, "HOLD", "Volume < 1.2x SMA20.")

        hh20_win = h[-21:-1]
        ll20_win = l[-21:-1]
        hh20 = float(np.max(hh20_win))
        ll20 = float(np.min(ll20_win))
        hh_age = 20 - int(np.argmax(hh20_win))
        ll_age = 20 - int(np.argmin(ll20_win))

        lower_wick = (min(cur_open, cur_close) - cur_low) / cur_range
        upper_wick = (cur_high - max(cur_open, cur_close)) / cur_range

        buy_ok = (
            (ll_age >= 4)
            and (cur_low <= ll20 - 0.25 * cur_atr)
            and (cur_close > ll20)
            and (lower_wick >= 0.40)
            and ((cur_close >= cur_open) or ((cur_high - cur_close) <= 0.40 * cur_range))
        )
        sell_ok = (
            (hh_age >= 4)
            and (cur_high >= hh20 + 0.25 * cur_atr)
            and (cur_close < hh20)
            and (upper_wick >= 0.40)
            and ((cur_close <= cur_open) or ((cur_close - cur_low) <= 0.40 * cur_range))
        )

        if not buy_ok and not sell_ok:
            return _base_hold(cls, "HOLD", "Waiting for Turtle Soup 20-bar liquidity sweep.")

        # 15m ADX(14) < 28 regime filter (strictly closed-bar aligned, evaluated on sweep candidates)
        df_15m = _resample_tf(df, "15min", timeframe, kwargs.get("df_15m"))
        if df_15m is not None and len(df_15m) >= 2:
            ts_15_ser = _get_utc_series(df_15m)
            if ts is not None and ts_15_ser is not None and len(ts_15_ser) > 0:
                last_15 = ts_15_ser.iloc[-1]
                if pd.notna(last_15) and (last_15 + pd.Timedelta(minutes=14)) > ts:
                    df_15m = df_15m.iloc[:-1]
        if df_15m is not None and len(df_15m) >= 20:
            adx15 = float(_adx(
                df_15m["high"].to_numpy(dtype=float),
                df_15m["low"].to_numpy(dtype=float),
                df_15m["close"].to_numpy(dtype=float),
                14,
            )[-1])
            if adx15 >= 28.0:
                return _base_hold(cls, "HOLD", f"15m ADX {adx15:.1f} >= 28.0 (trending, skip Turtle Soup fade).")

        action = "BUY" if buy_ok else "SELL"
        sp_price = float(kwargs.get("spread_price") or 0.0)
        comm_lot = float(kwargs.get("commission_per_lot") or 0.0)
        exit_mode = str(kwargs.get("scalp_exit_mode", "PATS_HIGH_WR"))
        kw_tp_mult = kwargs.get("tp_atr_mult")
        tp_atr_mult = float(kw_tp_mult) if (kw_tp_mult is not None and float(kw_tp_mult) > 0) else 2.2
        kw_hold = kwargs.get("max_hold_bars")
        max_hold_bars = int(kw_hold) if (kw_hold is not None and int(kw_hold) > 0) else cls.MAX_HOLD_BARS
        ok_g, tp_dist, sl_dist, g_msg = _book_1m_cost_geometry(
            sym_norm, cur_atr, sp_price, comm_lot, exit_mode, tp_atr_mult=tp_atr_mult, cur_price=cur_close
        )
        if not ok_g:
            return _base_hold(cls, "HOLD", g_msg, metadata={"reject_stage": "SPREAD_FLAT"})

        if action == "BUY":
            sl = cur_close - sl_dist
            tp1 = cur_close + tp_dist
        else:
            sl = cur_close + sl_dist
            tp1 = cur_close - tp_dist

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 87.5,
            "trade_setup": {
                "entry_price": round(cur_close, 5),
                "stop_loss": round(sl, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": max_hold_bars,
                "be_trigger_r": 999.0,
            },
            "reasons": [f"{action} Turtle Soup 1m Sweep ({exit_mode}): TP={tp_dist:.4f}, SL={sl_dist:.4f}"],
            "metadata": {
                "exit_mode": exit_mode,
                "tp_dist": tp_dist,
                "sl_dist": sl_dist,
                "tp_atr_mult": tp_atr_mult,
                "max_hold_bars": max_hold_bars,
            },
        }


# ==============================================================================
# STRATEGY REGISTRY & METADATA
# ==============================================================================

MICRO_SCALP_STRATEGY_MAP = {
    "APEX_VWAP_MICRO_PULLBACK": ApexVWAPMicroPullbackStrategy,
    "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER": GoldLiquiditySweepFVGSniperStrategy,
    "CRYPTO_VOLATILITY_SQUEEZE_IGNITION": CryptoVolatilitySqueezeIgnitionStrategy,
    "FOREX_MEANREVERSION_BANDSNAP": ForexMeanReversionBandSnapStrategy,
    "SESSION_MICRO_ORB_BREAKOUT": SessionMicroORBBreakoutStrategy,
    "VELOCITY_EMA_RIBBON_SCALPER": VelocityEMARibbonScalperStrategy,
    "QUANT_1M_VWAP_ZSCORE_SNAPBACK": Quant1MVWAPZScoreSnapbackStrategy,
    "CONNORS_1M_MICRO_DIP_SNIPER": Connors1MMicroDipSniperStrategy,
    "GOLD_1M_IMPULSE_PULLBACK_SNIPER": Gold1MImpulsePullbackSniperStrategy,
    "QUANT_1M_SQUEEZE_EXPLOSION": Quant1MSqueezeExplosionStrategy,
    "BOOK_1M_PATS_H2L2_SCALPER": Book1MPatsH2L2ScalperStrategy,
    "BOOK_1M_TURTLE_SOUP_SWEEP": Book1MTurtleSoupSweepStrategy,
}

MICRO_SCALP_METADATA = {
    cls.KEY: {
        "name": cls.NAME,
        "category": cls.CATEGORY,
        "allowed_symbols": sorted(cls.ALLOWED_SYMBOLS),
        "allowed_timeframes": sorted(cls.ALLOWED_TIMEFRAMES),
        "allowed_sessions_utc": cls.ALLOWED_SESSIONS_UTC,
        "max_spread_points": cls.MAX_SPREAD_POINTS,
        "breakeven_mode": cls.BE_MODE,
    }
    for cls in MICRO_SCALP_STRATEGY_MAP.values()
}
