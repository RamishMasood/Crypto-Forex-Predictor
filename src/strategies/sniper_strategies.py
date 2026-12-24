"""
Isolated Institutional Sniper Entry Module
==========================================
Kept 100% separate from MICRO_SCALP_KEYS and scalping portfolios:
  - SNIPER_LIQUIDITY_BOS_FVG: Sweep of Prior-Day / Asian / 15m swing extreme
    followed by Break of Structure (BOS) + displacement FVG limit entry.
  - SNIPER_NEWS_RELEASE_ENGINE: Isolated High-Impact news release sniper
    supporting NEWS_PRE_T1M_STRADDLE and NEWS_POST_T1M_PULLBACK_SNIPER sub-modes.

All evaluations are strictly zero-lookahead (closed bars only, NO_EARLY_BE).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

SNIPER_STRATEGY_KEYS = [
    "SNIPER_LIQUIDITY_BOS_FVG",
    "SNIPER_NEWS_RELEASE_ENGINE",
]


def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)
    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    v = float(tr.rolling(period, min_periods=1).mean().iloc[-1])
    return v if np.isfinite(v) and v > 0 else 0.0


def _hold(cls, status: str, reason: str) -> Dict[str, Any]:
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
        "metadata": {},
    }


class SniperLiquidityBosFvgStrategy:
    """
    Sweeps a 20-bar 15m / session swing extreme, confirms Break of Structure (BOS)
    with displacement creating a 3-candle Fair Value Gap (FVG), and enters via
    passive LIMIT order at the FVG midpoint (strict closed-bar 1H EMA bias).
    """
    KEY = "SNIPER_LIQUIDITY_BOS_FVG"
    NAME = "🎯 Sniper Liquidity Sweep BOS+FVG Limit"
    CATEGORY = "SNIPER"
    ALLOWED_SYMBOLS = {"XAUUSD", "BTCUSD", "GBPJPY", "GBPUSD", "EURUSD", "USDJPY"}
    ALLOWED_TIMEFRAMES = {"1m", "5m", "15m"}
    ALLOWED_SESSIONS_UTC = "SESSION_INDEPENDENT"
    MAX_SPREAD_POINTS = 0.0
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, **kwargs) -> Dict[str, Any]:
        if df is None or len(df) < 40:
            return _hold(cls, "WAIT_DATA", "Insufficient bars")

        df_1h = kwargs.get("df_1h")
        if df_1h is None or len(df_1h) < 30:
            return _hold(cls, "WAIT_HTF", "Need closed 1H bias bars")

        c1h = df_1h["close"].astype(float)
        h_e20 = float(_ema(c1h, 20).iloc[-1])
        h_e50 = float(_ema(c1h, 50).iloc[-1])
        h_last = float(c1h.iloc[-1])
        bull_bias = (h_last > h_e20 >= h_e50)
        bear_bias = (h_last < h_e20 <= h_e50)
        if not (bull_bias or bear_bias):
            return _hold(cls, "HTF_NEUTRAL", "1H EMA20/50 trend not aligned")

        cur_atr = float(kwargs.get("atr", 0.0) or _atr(df, 14))
        if cur_atr <= 0:
            return _hold(cls, "WAIT_ATR", "Invalid ATR")

        # Optional spread-to-ATR & rollover guard (preserves behavior unless passed)
        sp_price = float(kwargs.get("spread_price", 0.0) or 0.0)
        max_sp_atr = float(kwargs.get("max_spread_atr_ratio", 0.22) or 0.22)
        if sp_price > 0 and max_sp_atr > 0 and (sp_price / cur_atr) > max_sp_atr:
            return _hold(cls, "SPREAD_HIGH", f"spread/ATR {sp_price / cur_atr:.3f} > {max_sp_atr:.2f}")
        if bool(kwargs.get("block_rollover", False)) and "timestamp" in df.columns:
            _ts_last = pd.to_datetime(df["timestamp"].iloc[-1], utc=True)
            _mins = int(_ts_last.hour) * 60 + int(_ts_last.minute)
            if 1260 <= _mins < 1395:
                return _hold(cls, "ROLLOVER_BLOCK", f"Rollover blackout ({_ts_last.strftime('%H:%M UTC')})")

        h = df["high"].astype(float)
        l = df["low"].astype(float)
        c = df["close"].astype(float)
        o = df["open"].astype(float)

        lb = int(kwargs.get("sweep_lookback", 24) or 24)
        tp1_rr = float(kwargs.get("tp1_rr_mult", 1.0) or 1.0)
        exp_bars = int(kwargs.get("limit_expiry_bars", 6) or 6)
        max_hold = int(kwargs.get("max_hold_bars", 24) or 24)
        disp_mult = float(kwargs.get("disp_atr_mult", 1.10) or 1.10)

        # Look for liquidity sweep in the last 6 closed bars followed by 3-candle displacement FVG
        prev_hi = float(h.iloc[-lb - 4:-4].max())
        prev_lo = float(l.iloc[-lb - 4:-4].min())
        recent_lo = float(l.iloc[-5:-1].min())
        recent_hi = float(h.iloc[-5:-1].max())

        # 3-candle FVG on closed bars [-3, -2, -1]
        c0_hi, c0_lo = float(h.iloc[-3]), float(l.iloc[-3])
        c1_body = abs(float(c.iloc[-2]) - float(o.iloc[-2]))
        c2_hi, c2_lo = float(h.iloc[-1]), float(l.iloc[-1])

        if bull_bias and recent_lo < prev_lo and c2_lo > c0_hi and c1_body >= disp_mult * cur_atr and float(c.iloc[-1]) > prev_lo:
            action = "BUY"
            lim_p = (c0_hi + c2_lo) / 2.0
            sl_p = min(recent_lo - 0.25 * cur_atr, lim_p - 1.0 * cur_atr)
            risk_d = max(abs(lim_p - sl_p), (4.0 * sp_price) if sp_price > 0 else 0.0)
            sl_p = lim_p - risk_d
            tp1 = lim_p + tp1_rr * risk_d
            tp2 = lim_p + max(tp1_rr, 1.8) * risk_d
        elif bear_bias and recent_hi > prev_hi and c2_hi < c0_lo and c1_body >= disp_mult * cur_atr and float(c.iloc[-1]) < prev_hi:
            action = "SELL"
            lim_p = (c0_lo + c2_hi) / 2.0
            sl_p = max(recent_hi + 0.25 * cur_atr, lim_p + 1.0 * cur_atr)
            risk_d = max(abs(lim_p - sl_p), (4.0 * sp_price) if sp_price > 0 else 0.0)
            sl_p = lim_p + risk_d
            tp1 = lim_p - tp1_rr * risk_d
            tp2 = lim_p - max(tp1_rr, 1.8) * risk_d
        else:
            return _hold(cls, "NO_SWEEP_FVG", "No liquidity sweep + displacement FVG")

        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 89.0,
            "trade_setup": {
                "entry_type": "LIMIT",
                "limit_price": round(lim_p, 5),
                "limit_expiry_bars": exp_bars,
                "entry_price": round(lim_p, 5),
                "stop_loss": round(sl_p, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp2, 5),
                "tp3": round(tp2, 5),
                "atr_used": round(cur_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": max_hold,
                "be_trigger_r": 999.0,
            },
            "reasons": [f"{action} Sweep+BOS+FVG Limit @ {lim_p:.5f} (RR={tp1_rr:.2f})"],
            "metadata": {"entry_type": "LIMIT", "tp1_rr": tp1_rr},
        }


class NewsPostT1MPullbackSniperStrategy:
    """
    Isolated Post-News Displacement Pullback Sniper (BTC/USD 1m ONLY).
    Waits T+1..T+3 min after a High-Impact release for a decisive >= 2.0x pre-news
    ATR displacement bar, then places a passive LIMIT order at 45% retrace of the
    impulse body (expiry=5m, TP=1.0R clamped, SL beyond impulse origin, NO_EARLY_BE).
    Strictly isolated from regular scalpers' 30-min news blackout.
    """
    KEY = "NEWS_POST_T1M_PULLBACK_SNIPER"
    NAME = "⚡ Post-News Pullback Sniper (BTC 1m Isolated)"
    CATEGORY = "SNIPER"
    ALLOWED_SYMBOLS = {"BTCUSD"}
    ALLOWED_TIMEFRAMES = {"1m"}
    ALLOWED_SESSIONS_UTC = "NEWS_WINDOW_ONLY"
    MAX_SPREAD_POINTS = 0.0
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(cls, df: pd.DataFrame, **kwargs) -> Dict[str, Any]:
        symbol = kwargs.get("symbol")
        timeframe = str(kwargs.get("timeframe", "1m") or "1m").lower().strip()
        if timeframe and timeframe not in cls.ALLOWED_TIMEFRAMES:
            return _hold(cls, "TIMEFRAME_INCOMPATIBLE", f"{cls.KEY} restricted to {sorted(cls.ALLOWED_TIMEFRAMES)} (got {timeframe})")
        if symbol is not None and not bool(kwargs.get("allow_all_symbols", False)):
            norm_sym = str(symbol).upper().replace("/", "").replace("_", "").replace("-", "").strip()
            if norm_sym.endswith(("M", "C")) and len(norm_sym) >= 7:
                norm_sym = norm_sym[:-1]
            if norm_sym not in cls.ALLOWED_SYMBOLS:
                return _hold(cls, "ASSET_INCOMPATIBLE", f"{cls.KEY} restricted strictly to BTC/USD (got {symbol})")
        if df is None or len(df) < 25:
            return _hold(cls, "WAIT_DATA", "Insufficient 1m bars")
        minutes_since_news = kwargs.get("minutes_since_high_impact_news")
        if minutes_since_news is None or not (1.0 <= float(minutes_since_news) <= 3.0):
            return _hold(cls, "OUTSIDE_POST_NEWS", "Active strictly T+1m..T+3m after High-Impact news")

        pre_atr = float(kwargs.get("pre_news_atr", 0.0) or 0.0)
        if pre_atr <= 0:
            tr_pre = pd.concat([
                df["high"].astype(float).iloc[-20:-5] - df["low"].astype(float).iloc[-20:-5],
                (df["high"].astype(float).iloc[-20:-5] - df["close"].astype(float).shift(1).iloc[-20:-5]).abs(),
                (df["low"].astype(float).iloc[-20:-5] - df["close"].astype(float).shift(1).iloc[-20:-5]).abs(),
            ], axis=1).max(axis=1)
            pre_atr = float(tr_pre.median())
        if pre_atr <= 0:
            return _hold(cls, "WAIT_ATR", "Invalid pre-news ATR")

        cur_o = float(df["open"].iloc[-1])
        cur_c = float(df["close"].iloc[-1])
        body = cur_c - cur_o
        if abs(body) < 2.0 * pre_atr:
            return _hold(cls, "NO_DISPLACEMENT", f"|body| {abs(body):.2f} < 2.0x pre_atr {pre_atr:.2f}")

        action = "BUY" if body > 0 else "SELL"
        lim_p = cur_c - 0.45 * body
        sl_p = (cur_o - 0.30 * pre_atr) if action == "BUY" else (cur_o + 0.30 * pre_atr)
        risk_d = max(abs(lim_p - sl_p), pre_atr)
        tp1 = (lim_p + 1.0 * risk_d) if action == "BUY" else (lim_p - 1.0 * risk_d)
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 90.0,
            "trade_setup": {
                "entry_type": "LIMIT",
                "limit_price": round(lim_p, 5),
                "limit_expiry_bars": 5,
                "entry_price": round(lim_p, 5),
                "stop_loss": round(sl_p, 5),
                "tp1": round(tp1, 5),
                "tp2": round(tp1, 5),
                "tp3": round(tp1, 5),
                "atr_used": round(pre_atr, 5),
                "booking_pcts": (100.0, 0.0, 0.0),
                "max_hold_bars": 15,
                "be_trigger_r": 999.0,
            },
            "reasons": [f"{action} BTC Post-News Pullback Sniper Limit @ {lim_p:.2f} (T+{minutes_since_news:.1f}m)"],
            "metadata": {"entry_type": "LIMIT", "isolated_news_sniper": True, "tp1_rr": 1.0},
        }


SNIPER_STRATEGY_KEYS = [
    "SNIPER_LIQUIDITY_BOS_FVG",
    "NEWS_POST_T1M_PULLBACK_SNIPER",
]
SNIPER_STRATEGY_MAP = {
    "SNIPER_LIQUIDITY_BOS_FVG": SniperLiquidityBosFvgStrategy,
    "NEWS_POST_T1M_PULLBACK_SNIPER": NewsPostT1MPullbackSniperStrategy,
}
