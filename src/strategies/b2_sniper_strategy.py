"""
B2 Verified Sniper — HTF Trend Micro-Pullback Strategy
======================================================
Production implementation of the stress-audited BTC/USD 15m winner:
- Strictly causal 1H trend gate (ONLY completed 1H bars closed <= 15m bar close):
    * ADX_1h(14) >= 22 (Wilder ADX)
    * BUY:  close_1h > EMA_1h(50) > EMA_1h(200)
    * SELL: close_1h < EMA_1h(50) < EMA_1h(200)
- Session window:
    * Default (P1 / P1B BTC): London + New York ONLY (07:00-20:00 UTC).
    * Opt-in (P2B XAU via override allow_24h=True, allow_xau=True): 24H (00:00-24:00 UTC),
      with SL >= 6.5x spread automatically skipping rollover spread spikes.
- 15m entry trigger (closed bar i):
    * Pullback within last 3 bars (i-3..i-1) touched/dipped EMA(20) without
      closing across EMA(50).
    * Resumption bar i:
        - BUY:  close > high[i-1], CLV >= +0.65, close > EMA(20), vol >= 1.20 * median(20)
        - SELL: close < low[i-1],  CLV <= -0.65, close < EMA(20), vol >= 1.20 * median(20)
    * Entry modes:
        - entry_mode="MARKET" (default P1, XAU 24H): MARKET on bar i+1 Open / live.
        - entry_mode="LIMIT_500" (P1B BTC): passive 50% retrace LIMIT of signal bar
          (BUY lim = high - 0.50*range < close; SELL lim = low + 0.50*range > close),
          TTL expiry = 3 bars (45 minutes), zero same-bar TP lookahead.
- Exit geometry (V4_CLEAN_FIXED_2R, StallCut=OFF, NO_EARLY_BE, NO trailing):
    * SL: 4-bar swing extreme + 0.20 * ATR(14), clamped to [1.0, 1.8] * ATR(14)
    * Strict spread guard: reject if SL_distance < 6.5 * spread_guard
    * Fixed TP = 2.0R (100/0/0 booking)
    * Max hold time-stop = 240 minutes (16 bars on 15m) from FILL time
"""

from __future__ import annotations

from typing import Any, Dict, Optional
import numpy as np
import pandas as pd


def _norm_symbol(symbol: Optional[str]) -> str:
    if not symbol:
        return ""
    s = str(symbol).upper().strip().replace("/", "").replace("_", "").replace("-", "").replace(" ", "")
    for suffix in ("PRO", "RAW", "ECN"):
        if len(s) > 6 + len(suffix) and s.endswith(suffix):
            s = s[:-len(suffix)]
    if len(s) > 6 and s[-1] in ("M", "C", "P"):
        s = s[:-1]
    return s


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    return pd.Series(arr, dtype=np.float64).ewm(span=int(span), adjust=False).mean().to_numpy(dtype=np.float64)


def _sma_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    c_prev = np.empty_like(c, dtype=np.float64)
    c_prev[0] = c[0]
    c_prev[1:] = c[:-1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - c_prev), np.abs(l - c_prev)))
    return pd.Series(tr, dtype=np.float64).rolling(int(period), min_periods=int(period)).mean().to_numpy(dtype=np.float64)


def _wilder_adx(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    if len(c) < period + 2:
        return np.zeros(len(c), dtype=np.float64)
    hs = pd.Series(h, dtype=np.float64)
    ls = pd.Series(l, dtype=np.float64)
    cs = pd.Series(c, dtype=np.float64)
    up = hs.diff()
    dn = -ls.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=cs.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=cs.index)
    tr = pd.concat([hs - ls, (hs - cs.shift(1)).abs(), (ls - cs.shift(1)).abs()], axis=1).max(axis=1)
    atr_s = tr.ewm(alpha=1.0 / float(period), adjust=False).mean().replace(0.0, np.nan)
    pdi = (pdm.ewm(alpha=1.0 / float(period), adjust=False).mean() / atr_s) * 100.0
    mdi = (mdm.ewm(alpha=1.0 / float(period), adjust=False).mean() / atr_s) * 100.0
    dx = (np.abs(pdi - mdi) / (pdi + mdi).replace(0.0, np.nan)) * 100.0
    return dx.ewm(alpha=1.0 / float(period), adjust=False).mean().fillna(0.0).to_numpy(dtype=np.float64)


def _extract_utc_ts(df: pd.DataFrame) -> Optional[pd.Timestamp]:
    if df is None or len(df) == 0:
        return None
    raw = df["timestamp"].iloc[-1] if "timestamp" in df.columns else (df.index[-1] if isinstance(df.index, pd.DatetimeIndex) else None)
    if raw is None:
        return None
    try:
        ts = pd.Timestamp(raw)
        return ts.tz_convert("UTC") if ts.tzinfo is not None else ts.tz_localize("UTC")
    except Exception:
        return None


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


def _causal_htf_regime(
    df_htf: Optional[pd.DataFrame],
    exec_close_utc: pd.Timestamp,
    htf_hours: int = 1,
    adx_min: float = 22.0,
) -> int:
    """
    Evaluate strictly completed HTF bars (1H or 4H) closed <= exec_close_utc.
    Returns +1 (bull trend), -1 (bear trend), or 0 (no trend / insufficient data).
    """
    if df_htf is None or len(df_htf) < 202:
        return 0

    delta = pd.Timedelta(hours=int(htf_hours))
    if "timestamp" in df_htf.columns:
        ts_h = pd.to_datetime(df_htf["timestamp"], utc=True, errors="coerce")
        closed_mask = (ts_h + delta) <= exec_close_utc
        df_c = df_htf.loc[closed_mask]
    elif isinstance(df_htf.index, pd.DatetimeIndex):
        idx_u = df_htf.index.tz_convert("UTC") if df_htf.index.tzinfo is not None else df_htf.index.tz_localize("UTC")
        df_c = df_htf.loc[(idx_u + delta) <= exec_close_utc]
    else:
        return 0

    if len(df_c) < 202:
        return 0

    # Sort ascending by timestamp for exact EMA/ADX causality
    if "timestamp" in df_c.columns:
        df_c = df_c.sort_values("timestamp")
    else:
        df_c = df_c.sort_index()

    h1 = df_c["high"].to_numpy(dtype=np.float64)
    l1 = df_c["low"].to_numpy(dtype=np.float64)
    c1 = df_c["close"].to_numpy(dtype=np.float64)

    ema50 = _ema(c1, 50)
    ema200 = _ema(c1, 200)
    adx14 = _wilder_adx(h1, l1, c1, 14)

    if adx14[-1] < adx_min:
        return 0
    if c1[-1] > ema50[-1] and ema50[-1] > ema200[-1]:
        return 1
    if c1[-1] < ema50[-1] and ema50[-1] < ema200[-1]:
        return -1
    return 0


def _causal_1h_regime(df_1h: Optional[pd.DataFrame], exec_close_utc: pd.Timestamp, adx_min: float = 22.0) -> int:
    """Backward-compatible 1H closed-bar regime wrapper."""
    return _causal_htf_regime(df_1h, exec_close_utc, htf_hours=1, adx_min=adx_min)


class B2HtfTrendMicroPullbackStrategy:
    KEY = "B2_HTF_TREND_MICRO_PULLBACK"
    NAME = "🎯 B2 Verified Sniper (BTC/USD 15m, 2R Fixed, 240m)"
    CATEGORY = "VERIFIED_SNIPER"
    ALLOWED_SYMBOLS = {"BTCUSD"}
    ALLOWED_TIMEFRAMES = {"15m"}
    ALLOWED_SESSIONS_UTC = "LDN/NY 07:00-20:00 UTC"
    MAX_SPREAD_POINTS = 5000
    BE_MODE = "NO_EARLY_BE"

    @classmethod
    def evaluate(
        cls,
        df: pd.DataFrame,
        atr: float = 0.0,
        timeframe: str = "15m",
        symbol: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        sym_norm = _norm_symbol(symbol)
        tf_norm = str(timeframe or "").lower().strip()
        allow_xau = bool(kwargs.get("allow_xau", False))
        allow_1h = bool(kwargs.get("allow_1h", False))
        user_symbol_override = bool(kwargs.get("user_symbol_override", False))
        user_tf_override = bool(kwargs.get("user_tf_override", False))
        allowed_syms = set(cls.ALLOWED_SYMBOLS)
        if allow_xau:
            allowed_syms.add("XAUUSD")
        allowed_tfs = set(cls.ALLOWED_TIMEFRAMES)
        if allow_1h:
            allowed_tfs.add("1h")
        if (not user_symbol_override) and sym_norm and sym_norm not in allowed_syms:
            return _hold(cls, "ASSET_INCOMPATIBLE", f"{sym_norm} excluded (B2 verified for BTC/USD 15m, opt-in XAU/USD 15m/1h).")
        if (not user_tf_override) and tf_norm and tf_norm not in allowed_tfs:
            return _hold(cls, "TIMEFRAME_INCOMPATIBLE", f"{tf_norm} excluded (B2 verified for 15m, opt-in 1h with 4H gate).")
        if df is None or len(df) < 62:
            return _hold(cls, "INSUFFICIENT_DATA", f"Need >= 62 closed {tf_norm or '15m'} bars.")

        bar_open_utc = _extract_utc_ts(df)
        if bar_open_utc is None:
            return _hold(cls, "INSUFFICIENT_DATA", f"Missing UTC timestamp on {tf_norm or '15m'} bars.")

        # Session Gate: London + NY ONLY (07:00 <= hour < 20:00 UTC) unless opt-in allow_24h=True
        # (for 15m; 1h requires explicit allow_24h_1h=True so ALL-STAR keeps XAU 1H LDN+NY while XAU 15m is 24H)
        # OR user explicitly edited Active Trading Sessions in the UI (SessionManager enforces their choice).
        allow_24h = bool(kwargs.get("allow_24h", False))
        allow_24h_1h = bool(kwargs.get("allow_24h_1h", False))
        _eff_allow_24h = allow_24h_1h if tf_norm == "1h" else allow_24h
        user_session_override = bool(kwargs.get("user_session_override", False))
        hr_utc = int(bar_open_utc.hour)
        if (not _eff_allow_24h) and (not user_session_override) and (hr_utc < 7 or hr_utc >= 20):
            return _hold(cls, "SESSION_INCOMPATIBLE", f"Outside London+NY 07:00-20:00 UTC ({hr_utc:02d}:00 UTC).")

        o = df["open"].to_numpy(dtype=np.float64)
        h = df["high"].to_numpy(dtype=np.float64)
        l = df["low"].to_numpy(dtype=np.float64)
        c = df["close"].to_numpy(dtype=np.float64)
        if "volume" in df.columns:
            v = df["volume"].to_numpy(dtype=np.float64)
        elif "tick_volume" in df.columns:
            v = df["tick_volume"].to_numpy(dtype=np.float64)
        else:
            return _hold(cls, "INSUFFICIENT_DATA", "Missing tick volume column.")

        # Cheap volume check BEFORE expensive 1H EMA/ADX computation (identical output, ~50x faster)
        prior_v = v[-21:-1]
        if len(prior_v) < 20:
            return _hold(cls, "INSUFFICIENT_DATA", "Need >= 20 prior bars for volume median.")
        v_med20 = float(np.median(prior_v))
        vol_mult = float(kwargs.get("vol_mult", 1.20))
        if not (v_med20 > 0 and v[-1] >= vol_mult * v_med20):
            return _hold(cls, "HOLD", "Volume below 1.20x prior 20-bar median.")

        rng = float(h[-1] - l[-1])
        if rng <= 0:
            return _hold(cls, "HOLD", "Zero-range signal bar.")
        clv = float(((c[-1] - l[-1]) - (h[-1] - c[-1])) / rng)
        clv_min = float(kwargs.get("clv_min", 0.65))
        if abs(clv) < clv_min:
            return _hold(cls, "HOLD", f"CLV {clv:+.2f} below threshold.")

        # Strictly cheap directional breakout check before 1H EMA/ADX
        cand_dir = 0
        if clv >= clv_min and c[-1] > h[-2]:
            cand_dir = 1
        elif clv <= -clv_min and c[-1] < l[-2]:
            cand_dir = -1
        if cand_dir == 0:
            return _hold(cls, "HOLD", "No B2 breakout resumption close.")

        ema20 = _ema(c, 20)
        ema50 = _ema(c, 50)
        action: Optional[str] = None
        sw_ref = 0.0
        if cand_dir == 1:
            if c[-1] > ema20[-1]:
                touched = any(l[k] <= ema20[k] for k in (-4, -3, -2))
                held_50 = all(c[k] >= ema50[k] for k in (-4, -3, -2))
                if touched and held_50:
                    action = "BUY"
                    sw_ref = float(np.min(l[-4:]))
        else:
            if c[-1] < ema20[-1]:
                touched = any(h[k] >= ema20[k] for k in (-4, -3, -2))
                held_50 = all(c[k] <= ema50[k] for k in (-4, -3, -2))
                if touched and held_50:
                    action = "SELL"
                    sw_ref = float(np.max(h[-4:]))

        if action is None:
            return _hold(cls, "HOLD", "No B2 pullback + resumption trigger.")

        # Strictly causal HTF Trend Gate:
        # - <=15m signal (incl. untouched P1/P1B/P2B/P2 15m) -> completed 1H bars closed <= bar close
        # - 30m / 1h signal (incl. R3 Gold 1H) -> completed 4H bars closed <= bar close
        # - 4h / 1d signal (user_tf_override) -> completed 1D bars (falling back to 4H if 1D unavailable)
        is_1h_sig = (tf_norm == "1h")
        _tf_mins_map = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
        exec_mins = _tf_mins_map.get(tf_norm, 15)
        exec_close_utc = bar_open_utc + pd.Timedelta(minutes=exec_mins)
        adx_min = float(kwargs.get("adx_min_htf", kwargs.get("adx_min_1h", 22.0)))
        if tf_norm in ("4h", "1d"):
            _df_1d = kwargs.get("df_1d")
            if _df_1d is not None and len(_df_1d) >= 202:
                htf_lbl = "1D"
                regime = _causal_htf_regime(_df_1d, exec_close_utc, htf_hours=24, adx_min=adx_min)
            else:
                htf_lbl = "4H"
                regime = _causal_htf_regime(kwargs.get("df_4h"), exec_close_utc, htf_hours=4, adx_min=adx_min)
            if (action == "BUY" and regime != 1) or (action == "SELL" and regime != -1):
                return _hold(cls, "HOLD", f"{htf_lbl} regime gate not aligned (need ADX>=22 & EMA50/200 stack).")
        elif tf_norm in ("30m", "1h"):
            htf_lbl = "4H"
            regime = _causal_htf_regime(kwargs.get("df_4h"), exec_close_utc, htf_hours=4, adx_min=adx_min)
            if (action == "BUY" and regime != 1) or (action == "SELL" and regime != -1):
                return _hold(cls, "HOLD", "4H regime gate not aligned (need ADX>=22 & EMA50/200 stack).")
        else:
            htf_lbl = "1H"
            regime = _causal_1h_regime(kwargs.get("df_1h"), exec_close_utc, adx_min=adx_min)
            if (action == "BUY" and regime != 1) or (action == "SELL" and regime != -1):
                return _hold(cls, "HOLD", "1H regime gate not aligned (need ADX>=22 & EMA50/200 stack).")

        atr_arr = _sma_atr(h, l, c, 14)
        cur_atr = float(atr) if (atr and atr > 0 and np.isfinite(atr)) else float(atr_arr[-1])
        if not (np.isfinite(cur_atr) and cur_atr > 0):
            return _hold(cls, "HOLD", "Invalid ATR(14).")

        sp_price = float(kwargs.get("spread_price") or 0.0)
        sp_guard = sp_price
        if "spread_price" in df.columns and len(df) >= 10:
            try:
                sp_med20 = float(pd.Series(df["spread_price"].tail(20), dtype=np.float64).median())
                if np.isfinite(sp_med20) and sp_med20 > sp_guard:
                    sp_guard = sp_med20
            except Exception:
                pass
        tp_r = float(kwargs.get("tp_r", 2.0))
        min_sl_sp_mult = float(kwargs.get("min_sl_spread_mult", 6.5))
        entry_mode = str(kwargs.get("entry_mode", "MARKET") or "MARKET").upper().strip()
        is_limit_mode = entry_mode in ("LIMIT_500", "LIMIT", "LIMIT500")
        limit_retrace = float(kwargs.get("limit_retrace", 0.50))
        limit_expiry_bars = int(kwargs.get("limit_expiry_bars", 3) or 3)

        if is_limit_mode:
            # Passive retrace limit of closed signal bar i (must rest strictly passive vs close[i])
            lim_px = float(h[-1] - limit_retrace * rng) if action == "BUY" else float(l[-1] + limit_retrace * rng)
            if action == "BUY" and not (lim_px < float(c[-1])):
                return _hold(cls, "HOLD", f"Passive BUY LIMIT {lim_px:.2f} not below close {c[-1]:.2f}.")
            if action == "SELL" and not (lim_px > float(c[-1])):
                return _hold(cls, "HOLD", f"Passive SELL LIMIT {lim_px:.2f} not above close {c[-1]:.2f}.")
            entry_est = lim_px
        else:
            entry_est = float(c[-1] + sp_price) if action == "BUY" else float(c[-1])

        if action == "BUY":
            raw_d = entry_est - (sw_ref - 0.20 * cur_atr)
            sl_dist = min(max(raw_d, 1.0 * cur_atr), 1.8 * cur_atr)
            sl = entry_est - sl_dist
            tp = entry_est + tp_r * sl_dist
        else:
            raw_d = (sw_ref + 0.20 * cur_atr) - entry_est
            sl_dist = min(max(raw_d, 1.0 * cur_atr), 1.8 * cur_atr)
            sl = entry_est + sl_dist
            tp = entry_est - tp_r * sl_dist

        if sl_dist <= 0:
            return _hold(cls, "HOLD", "Invalid SL distance.")
        if sp_guard > 0 and sl_dist < min_sl_sp_mult * sp_guard:
            return _hold(
                cls,
                "HOLD",
                f"Spread guard rejected: SL {sl_dist:.2f} < {min_sl_sp_mult:.1f}x spread ({sp_guard:.2f}).",
                metadata={"reject_stage": "SPREAD_GUARD"},
            )

        max_hb = int(kwargs.get("max_hold_bars", 16) or 16)
        if is_1h_sig:
            max_hm = int(kwargs.get("max_hold_minutes_1h", max_hb * 60))
        elif tf_norm == "15m":
            max_hm = int(kwargs.get("max_hold_minutes", max_hb * 15) or (max_hb * 15))
        else:
            max_hm = max_hb * exec_mins
        trade_setup: Dict[str, Any] = {
            "entry_type": "LIMIT" if is_limit_mode else "MARKET",
            "next_bar_open_entry": (not is_limit_mode),
            "entry_price": round(entry_est, 5),
            "stop_loss": round(sl, 5),
            "tp1": round(tp, 5),
            "tp2": round(tp, 5),
            "tp3": round(tp, 5),
            "tp_r": tp_r,
            "sl_swing_ref": round(sw_ref, 5),
            "atr_14_signal": round(cur_atr, 5),
            "atr_used": round(cur_atr, 5),
            "booking_pcts": (100.0, 0.0, 0.0),
            "max_hold_bars": max_hb,
            "max_hold_minutes": max_hm,
            "be_trigger_r": 999.0,
            "min_sl_spread_mult": min_sl_sp_mult,
            "breakeven_mode": "NO_EARLY_BE",
            "candle_ts": bar_open_utc.isoformat(),
        }
        if is_limit_mode:
            trade_setup["limit_price"] = round(entry_est, 5)
            trade_setup["limit_expiry_bars"] = limit_expiry_bars
            trade_setup["limit_expiry_minutes"] = limit_expiry_bars * exec_mins
            trade_setup["limit_retrace"] = limit_retrace

        mode_tag = f"LIMIT {int(round(limit_retrace * 100))}% TTL={limit_expiry_bars}b" if is_limit_mode else "MARKET"
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "category": cls.CATEGORY,
            "breakeven_mode": cls.BE_MODE,
            "action": action,
            "status": "SIGNAL_CONFIRMED",
            "confidence": 90.0,
            "candle_ts": bar_open_utc.isoformat(),
            "trade_setup": trade_setup,
            "reasons": [
                f"{action} B2 {htf_lbl}-Trend Micro-Pullback [{mode_tag}] (CLV={clv:+.2f}, Vol={v[-1]/v_med20:.2f}x, SL={sl_dist:.2f}, TP={tp_r:.1f}R)"
            ],
            "metadata": {
                "entry_type": "LIMIT" if is_limit_mode else "MARKET",
                "entry_mode": "LIMIT_500" if is_limit_mode else "MARKET",
                "allow_24h": _eff_allow_24h,
                "htf_used": htf_lbl,
                "regime_htf": regime,
                "regime_1h": regime,
                "clv": round(clv, 3),
                "vol_ratio": round(float(v[-1] / v_med20), 2),
            },
        }


B2_STRATEGY_MAP: Dict[str, Any] = {
    "B2_HTF_TREND_MICRO_PULLBACK": B2HtfTrendMicroPullbackStrategy,
}

B2_STRATEGY_KEYS = list(B2_STRATEGY_MAP.keys())

B2_STRATEGY_METADATA: Dict[str, Dict[str, Any]] = {
    k: {
        "name": cls.NAME,
        "category": cls.CATEGORY,
        "allowed_symbols": sorted(cls.ALLOWED_SYMBOLS),
        "opt_in_symbols": ["XAUUSD"],
        "allowed_timeframes": sorted(cls.ALLOWED_TIMEFRAMES),
        "allowed_sessions_utc": cls.ALLOWED_SESSIONS_UTC,
        "breakeven_mode": cls.BE_MODE,
    }
    for k, cls in B2_STRATEGY_MAP.items()
}
