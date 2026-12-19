"""
Stage 2 Iterative Optimization Loop for 3m/5m Micro-Scalping Strategies
=======================================================================
Tests structural filters (15m ADX(14), 1H ATR(14)/SMA50 volatility regime,
spread-to-ATR guard, tightened killzones, candle body confirmation) AND
Stage 0 UI Geometry & Volume Allocation controls (sl_atr_mult, tp1_atr_mult,
tp2_rr_mult, tp3_rr_mult, tp1/tp2/tp3 booking %) without modifying src/*.

In-Sample (IS):      2025-12-18 .. 2026-08-17
Out-of-Sample (OOS): 2026-08-18 .. 2026-12-18
Targets: WR >= 65% (stretch >= 70%), PF >= 1.35 (stretch >= 1.40),
         Max DD <= 15%, positive PnL on BOTH IS and OOS.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import DEFAULT_CACHE_DIR, load_cached_mt5_data
from scripts.run_3m5m_multiyear_opt import (
    INITIAL_BALANCE,
    WARMUP_DAYS,
    WINDOW_END,
    WINDOW_START,
    _parse_batch_time,
    compute_monthly_breakdown,
    compute_slice_metrics,
    resample_1m_to_3m,
)
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP

MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("Stage2_3m5m_Opt")
logger.setLevel(logging.INFO)

OUTPUT_PATH = ROOT_DIR / "reports" / "opt_3m5m_stage2.json"


def _compute_adx_series(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    """Wilder-smoothed ADX(14) array."""
    n = len(close)
    if n < period * 2:
        return np.zeros(n, dtype=float)
    up_move = np.diff(high, prepend=high[0])
    down_move = -np.diff(low, prepend=low[0])
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    hl = high - low
    hc = np.abs(high - np.roll(close, 1))
    lc = np.abs(low - np.roll(close, 1))
    hc[0], lc[0] = hl[0], hl[0]
    tr = np.maximum(hl, np.maximum(hc, lc))

    tr_s = pd.Series(tr).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy(dtype=float)
    p_s = pd.Series(plus_dm).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy(dtype=float)
    m_s = pd.Series(minus_dm).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy(dtype=float)

    tr_safe = np.where(tr_s > 1e-12, tr_s, 1e-12)
    plus_di = 100.0 * p_s / tr_safe
    minus_di = 100.0 * m_s / tr_safe
    di_sum = np.where((plus_di + minus_di) > 1e-12, plus_di + minus_di, 1e-12)
    dx = 100.0 * np.abs(plus_di - minus_di) / di_sum
    adx = pd.Series(dx).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy(dtype=float)
    return adx


def attach_htf_features(df_target: pd.DataFrame, df_15m: pd.DataFrame, df_1h: pd.DataFrame) -> pd.DataFrame:
    """Attach zero-lookahead closed-bar 15m ADX(14) and 1H ATR(14)/SMA50 ratio onto target TF."""
    out = df_target.copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True).dt.as_unit("ns")

    # 15m ADX(14) shifted +15m so only closed 15m bars are visible
    d15 = df_15m.copy().sort_values("timestamp")
    d15["timestamp"] = (pd.to_datetime(d15["timestamp"], utc=True) + timedelta(minutes=15)).dt.as_unit("ns")
    d15["htf_15m_adx14"] = _compute_adx_series(
        d15["high"].to_numpy(dtype=float),
        d15["low"].to_numpy(dtype=float),
        d15["close"].to_numpy(dtype=float),
        14,
    )

    # 1H ATR(14) / SMA50 shifted +1h so only closed 1h bars are visible
    d1h = df_1h.copy().sort_values("timestamp")
    d1h["timestamp"] = (pd.to_datetime(d1h["timestamp"], utc=True) + timedelta(hours=1)).dt.as_unit("ns")
    h1 = d1h["high"].to_numpy(dtype=float)
    l1 = d1h["low"].to_numpy(dtype=float)
    c1 = d1h["close"].to_numpy(dtype=float)
    hl1 = h1 - l1
    hc1 = np.abs(h1 - np.roll(c1, 1))
    lc1 = np.abs(l1 - np.roll(c1, 1))
    hc1[0], lc1[0] = hl1[0], hl1[0]
    tr1 = np.maximum(hl1, np.maximum(hc1, lc1))
    atr1h = pd.Series(tr1).rolling(14, min_periods=1).mean()
    sma50 = atr1h.rolling(50, min_periods=1).mean()
    d1h["htf_1h_atr14"] = atr1h.to_numpy(dtype=float)
    d1h["htf_1h_atr_sma50"] = sma50.to_numpy(dtype=float)
    d1h["htf_1h_atr_ratio"] = np.where(
        d1h["htf_1h_atr_sma50"] > 1e-12,
        d1h["htf_1h_atr14"] / d1h["htf_1h_atr_sma50"],
        1.0,
    )

    out = pd.merge_asof(
        out.sort_values("timestamp"),
        d15[["timestamp", "htf_15m_adx14"]].sort_values("timestamp"),
        on="timestamp",
        direction="backward",
    )
    out = pd.merge_asof(
        out.sort_values("timestamp"),
        d1h[["timestamp", "htf_1h_atr14", "htf_1h_atr_sma50", "htf_1h_atr_ratio"]].sort_values("timestamp"),
        on="timestamp",
        direction="backward",
    ).reset_index(drop=True)
    return out


_WORKER_FEED_CACHE: Dict[Tuple[str, bool], Dict[str, Any]] = {}


def load_enriched_symbol_feeds(symbol: str, need_3m: bool) -> Dict[str, Any]:
    """Load 5m, 15m, 1h (and 3m if needed) with pre-attached zero-lookahead HTF columns."""
    cache_key = (symbol, need_3m)
    if cache_key in _WORKER_FEED_CACHE:
        cached = _WORKER_FEED_CACHE[cache_key]
        return {
            "data_feeds": {symbol: {tf: df.copy() for tf, df in cached["data_feeds"][symbol].items()}},
            "broker_symbols": dict(cached["broker_symbols"]),
            "spread_maps": dict(cached["spread_maps"]),
        }

    warmup_from = datetime.fromisoformat(WINDOW_START).replace(tzinfo=timezone.utc) - timedelta(days=WARMUP_DAYS)
    date_to = datetime.fromisoformat(WINDOW_END).replace(tzinfo=timezone.utc) + timedelta(days=1)

    df_5m = load_cached_mt5_data(symbol, "5m", date_from=warmup_from, date_to=date_to, cache_dir=DEFAULT_CACHE_DIR)
    df_15m = load_cached_mt5_data(symbol, "15m", date_from=warmup_from, date_to=date_to, cache_dir=DEFAULT_CACHE_DIR)
    df_1h = load_cached_mt5_data(symbol, "1h", date_from=warmup_from, date_to=date_to, cache_dir=DEFAULT_CACHE_DIR)
    if df_5m is None or df_15m is None or df_1h is None:
        raise RuntimeError(f"Missing cached data for {symbol}")

    tfs: Dict[str, pd.DataFrame] = {}
    df_5m_enr = attach_htf_features(df_5m, df_15m, df_1h)
    df_5m_enr.attrs["symbol"] = symbol
    tfs["5m"] = df_5m_enr

    df_15m.attrs["symbol"] = symbol
    df_1h.attrs["symbol"] = symbol
    tfs["15m"] = df_15m
    tfs["1h"] = df_1h

    if need_3m:
        df_1m = load_cached_mt5_data(symbol, "1m", date_from=warmup_from, date_to=date_to, cache_dir=DEFAULT_CACHE_DIR)
        if df_1m is None:
            raise RuntimeError(f"Missing 1m cache for {symbol}")
        df_3m = resample_1m_to_3m(df_1m, symbol)
        df_3m_enr = attach_htf_features(df_3m, df_15m, df_1h)
        df_3m_enr.attrs["symbol"] = symbol
        tfs["3m"] = df_3m_enr

    spread_val = float(df_5m["spread_price"].median()) if "spread_price" in df_5m.columns else 0.0
    result = {
        "data_feeds": {symbol: tfs},
        "broker_symbols": {symbol: f"{symbol.replace('/', '')}m"},
        "spread_maps": {symbol: spread_val} if spread_val > 0 else {},
    }
    _WORKER_FEED_CACHE[cache_key] = result
    return {
        "data_feeds": {symbol: {tf: df.copy() for tf, df in tfs.items()}},
        "broker_symbols": dict(result["broker_symbols"]),
        "spread_maps": dict(result["spread_maps"]),
    }


def _make_filtered_evaluate(orig_eval: Any, strat_key: str, filters: Dict[str, Any]) -> Any:
    """Wrap StrategyClass.evaluate in-memory with O(1) structural gates + signal confirmation."""
    min_15m_adx = filters.get("min_15m_adx")
    max_15m_adx = filters.get("max_15m_adx")
    min_1h_ratio = filters.get("min_1h_atr_ratio")
    max_spread_atr = filters.get("max_spread_atr")
    min_body_ratio = filters.get("min_body_ratio")
    utc_windows = filters.get("utc_windows")  # list of ((h1,m1),(h2,m2))

    def _wrapped(df: pd.DataFrame, atr: float = 0.0, timeframe: str = "5m", symbol: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
        if df is None or len(df) < 20:
            return {"strategy_key": strat_key, "action": "HOLD", "reason": "INSUFFICIENT_DATA"}

        last = df.iloc[-1]
        if utc_windows is not None and "timestamp" in df.columns:
            ts = pd.Timestamp(last["timestamp"])
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            else:
                ts = ts.tz_convert("UTC")
            mins = ts.hour * 60 + ts.minute
            if not any((s[0] * 60 + s[1]) <= mins < (e[0] * 60 + e[1]) for s, e in utc_windows):
                return {"strategy_key": strat_key, "action": "HOLD", "reason": "OPT_KILLZONE_GATE"}

        if min_1h_ratio is not None and "htf_1h_atr_ratio" in df.columns:
            ratio = float(last["htf_1h_atr_ratio"])
            if ratio < float(min_1h_ratio):
                return {"strategy_key": strat_key, "action": "HOLD", "reason": "OPT_1H_VOL_GATE"}

        if min_15m_adx is not None and "htf_15m_adx14" in df.columns:
            adx15 = float(last["htf_15m_adx14"])
            if adx15 < float(min_15m_adx):
                return {"strategy_key": strat_key, "action": "HOLD", "reason": "OPT_15M_ADX_MIN_GATE"}

        if max_15m_adx is not None and "htf_15m_adx14" in df.columns:
            adx15 = float(last["htf_15m_adx14"])
            if adx15 > float(max_15m_adx):
                return {"strategy_key": strat_key, "action": "HOLD", "reason": "OPT_15M_ADX_MAX_GATE"}

        if max_spread_atr is not None and "spread_price" in df.columns:
            sp = float(last["spread_price"])
            cur_atr = float(atr) if atr and atr > 0 else float(last.get("atr", 0.0))
            if cur_atr > 0 and (sp / cur_atr) > float(max_spread_atr):
                return {"strategy_key": strat_key, "action": "HOLD", "reason": "OPT_SPREAD_ATR_GATE"}

        if min_body_ratio is not None:
            rng = float(last["high"]) - float(last["low"])
            body = abs(float(last["close"]) - float(last["open"]))
            if rng <= 0 or (body / rng) < float(min_body_ratio):
                return {"strategy_key": strat_key, "action": "HOLD", "reason": "OPT_BODY_RATIO_GATE"}

        res = orig_eval(df, atr=atr, timeframe=timeframe, symbol=symbol, **kwargs)
        return res

    return staticmethod(_wrapped)


def run_opt_case(case: Dict[str, Any]) -> Dict[str, Any]:
    """Execute one Stage 2 optimization case in an isolated worker process."""
    MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)
    t0 = time.time()

    strat_key = case["strategy"]
    symbol = case["symbol"]
    tf = case["timeframe"]
    filters = case.get("filters", {})
    geom = case.get("geometry", {})

    # Patch strategy evaluate in-memory for this worker
    strat_cls = MICRO_SCALP_STRATEGY_MAP[strat_key]
    orig_eval = strat_cls.evaluate
    if filters:
        strat_cls.evaluate = _make_filtered_evaluate(orig_eval, strat_key, filters)

    try:
        preloaded = load_enriched_symbol_feeds(symbol, need_3m=(tf == "3m"))
        engine = MT5BacktestEngine()

        cfg: Dict[str, Any] = {
            "selected_symbols": [symbol],
            "timeframes": [tf],
            "active_strategies": [strat_key],
            "date_from": WINDOW_START,
            "date_to": WINDOW_END,
            "sim_start_utc": f"{WINDOW_START}T00:00:00Z",
            "initial_balance": INITIAL_BALANCE,
            "use_dynamic_risk_sizing": True,
            "dynamic_risk_pct": 1.0,
            "max_dollar_risk": 100.0,
            "max_daily_loss_pct": 0.0,
            "worst_case_sl_first": True,
            "news_filter_enabled": True,
            "max_consecutive_sl_per_strategy_day": 3,
            "spread_model": "broker",
            "active_sessions": ["London Session", "New York Session", "24/7 (Any Session)"],
            "skip_state_save": True,
            "fail_fast_synthetic": True,
            "preloaded_feeds": preloaded,
        }
        # Apply Stage 0 UI Geometry & Volume Allocation controls
        for gk in (
            "sl_atr_mult",
            "tp1_atr_mult",
            "tp2_rr_mult",
            "tp3_rr_mult",
            "tp1_booking_pct",
            "tp2_booking_pct",
            "tp3_booking_pct",
        ):
            if gk in geom:
                cfg[gk] = geom[gk]

        res = engine.run_backtest(settings=cfg)
    finally:
        strat_cls.evaluate = orig_eval

    elapsed = round(time.time() - t0, 2)
    closed_batches = res.get("closed_batches", [])

    is_end_dt = datetime(2026, 8, 17, 23, 59, 59, tzinfo=timezone.utc)
    oos_start_dt = datetime(2026, 8, 18, 0, 0, 0, tzinfo=timezone.utc)
    is_b = [b for b in closed_batches if (_parse_batch_time(b) or is_end_dt) <= is_end_dt]
    oos_b = [b for b in closed_batches if (_parse_batch_time(b) or oos_start_dt) >= oos_start_dt]

    is_m = compute_slice_metrics(is_b, start_balance=INITIAL_BALANCE)
    oos_start_bal = INITIAL_BALANCE + is_m["net_pnl_usd"]
    oos_m = compute_slice_metrics(oos_b, start_balance=oos_start_bal if oos_start_bal > 0 else INITIAL_BALANCE)
    fy_m = compute_slice_metrics(closed_batches, start_balance=INITIAL_BALANCE)

    passed_target = (
        fy_m["win_rate_pct"] >= 65.0
        and fy_m["profit_factor"] >= 1.35
        and fy_m["max_dd_pct"] <= 15.0
        and is_m["net_pnl_usd"] > 0
        and oos_m["net_pnl_usd"] > 0
        and fy_m["trades"] >= 30
    )

    return {
        "iteration": case["iteration"],
        "label": case["label"],
        "strategy": strat_key,
        "symbol": symbol,
        "timeframe": tf,
        "filters": filters,
        "geometry": geom,
        "elapsed_sec": elapsed,
        "passed_target": passed_target,
        "full_year": fy_m,
        "in_sample": is_m,
        "out_of_sample": oos_m,
    }


def build_cases() -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # ITERATION 1: Structural Regime + Spread/ATR Gates (Default Geometry)
    # ------------------------------------------------------------------
    iter1_specs = [
        ("SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m", {"min_15m_adx": 20, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25}),
        ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "3m", {"min_15m_adx": 18, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25}),
        ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "5m", {"min_15m_adx": 18, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25}),
        ("CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "BTC/USD", "5m", {"min_15m_adx": 20, "min_1h_atr_ratio": 0.95, "max_spread_atr": 0.20}),
        ("CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "ETH/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.95, "max_spread_atr": 0.20}),
        ("APEX_VWAP_MICRO_PULLBACK", "XAU/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.22}),
        ("APEX_VWAP_MICRO_PULLBACK", "EUR/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.22}),
        ("VELOCITY_EMA_RIBBON_SCALPER", "XAU/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.22}),
        ("VELOCITY_EMA_RIBBON_SCALPER", "GBP/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.22}),
        ("FOREX_MEANREVERSION_BANDSNAP", "USD/JPY", "3m", {"max_15m_adx": 22, "min_1h_atr_ratio": 0.75, "max_spread_atr": 0.20}),
        ("FOREX_MEANREVERSION_BANDSNAP", "EUR/USD", "3m", {"max_15m_adx": 22, "min_1h_atr_ratio": 0.75, "max_spread_atr": 0.20}),
    ]
    for s, sym, tf, flt in iter1_specs:
        cases.append({
            "iteration": "Iter1_StructuralGates",
            "label": f"{s}|{sym}|{tf}|Gates",
            "strategy": s, "symbol": sym, "timeframe": tf,
            "filters": flt, "geometry": {},
        })

    # ------------------------------------------------------------------
    # ITERATION 2: UI Geometry & Booking Allocation (80/20/0 & 100/0/0)
    # ------------------------------------------------------------------
    geom_presets = [
        ("Geom80_20_SL1.5_TP0.75", {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 80.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 0.0}),
        ("Geom100_0_SL1.5_TP0.80", {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0}),
        ("Geom70_30_SL1.8_TP0.80", {"sl_atr_mult": 1.80, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 70.0, "tp2_booking_pct": 30.0, "tp3_booking_pct": 0.0}),
    ]
    primary_pairs = [
        ("SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m", {"min_15m_adx": 20, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25}),
        ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "3m", {"min_15m_adx": 18, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25}),
        ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "5m", {"min_15m_adx": 18, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25}),
        ("CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "BTC/USD", "5m", {"min_15m_adx": 20, "min_1h_atr_ratio": 0.95, "max_spread_atr": 0.20}),
        ("APEX_VWAP_MICRO_PULLBACK", "XAU/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.22}),
        ("VELOCITY_EMA_RIBBON_SCALPER", "XAU/USD", "5m", {"min_15m_adx": 22, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.22}),
    ]
    for g_name, g_dict in geom_presets:
        for s, sym, tf, flt in primary_pairs:
            cases.append({
                "iteration": f"Iter2_{g_name}",
                "label": f"{s}|{sym}|{tf}|{g_name}",
                "strategy": s, "symbol": sym, "timeframe": tf,
                "filters": flt, "geometry": g_dict,
            })

    # ------------------------------------------------------------------
    # ITERATION 3: Tightened Trend/Impulse + Killzones + Geom80/20 & 85/15
    # ------------------------------------------------------------------
    iter3_specs = [
        (
            "SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m",
            {"min_15m_adx": 22, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.22, "min_body_ratio": 0.35},
            {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        ),
        (
            "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "3m",
            {"min_15m_adx": 22, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.22, "utc_windows": [((7, 30), (10, 30)), ((13, 0), (16, 30))]},
            {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        ),
        (
            "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "5m",
            {"min_15m_adx": 22, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.22, "utc_windows": [((7, 30), (10, 30)), ((13, 0), (16, 30))]},
            {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        ),
        (
            "CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "BTC/USD", "5m",
            {"min_15m_adx": 24, "min_1h_atr_ratio": 1.05, "max_spread_atr": 0.18, "min_body_ratio": 0.45, "utc_windows": [((12, 0), (20, 0))]},
            {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        ),
        (
            "APEX_VWAP_MICRO_PULLBACK", "XAU/USD", "5m",
            {"min_15m_adx": 25, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.20, "min_body_ratio": 0.40},
            {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        ),
        (
            "VELOCITY_EMA_RIBBON_SCALPER", "XAU/USD", "5m",
            {"min_15m_adx": 25, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.20, "min_body_ratio": 0.40},
            {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        ),
    ]
    for s, sym, tf, flt, g_dict in iter3_specs:
        cases.append({
            "iteration": "Iter3_StrictRegime_85_15",
            "label": f"{s}|{sym}|{tf}|Strict85_15",
            "strategy": s, "symbol": sym, "timeframe": tf,
            "filters": flt, "geometry": g_dict,
        })

    return cases


def build_iter4_cases() -> List[Dict[str, Any]]:
    """Iteration 4: Targeted refinement for BTC Squeeze, XAU Apex Pullback, and XAU Gold Sweep 3m."""
    return [
        # BTC Squeeze: slightly wider killzone / ADX=22 to lift T>=35 while keeping WR>=70% & PF>=1.40
        {
            "iteration": "Iter4_Refinement",
            "label": "CRYPTO_VOLATILITY_SQUEEZE_IGNITION|BTC/USD|5m|RefinedA",
            "strategy": "CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "symbol": "BTC/USD", "timeframe": "5m",
            "filters": {"min_15m_adx": 22, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.18, "min_body_ratio": 0.40, "utc_windows": [((11, 0), (21, 0))]},
            "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        },
        {
            "iteration": "Iter4_Refinement",
            "label": "CRYPTO_VOLATILITY_SQUEEZE_IGNITION|BTC/USD|5m|RefinedB_24_7",
            "strategy": "CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "symbol": "BTC/USD", "timeframe": "5m",
            "filters": {"min_15m_adx": 24, "min_1h_atr_ratio": 1.05, "max_spread_atr": 0.18, "min_body_ratio": 0.45},
            "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0},
        },
        # XAU Apex Pullback: NO min_body_ratio (pullbacks have small bodies), stronger 15m ADX>=25 + 1H Vol>=0.95 + 100/0/0
        {
            "iteration": "Iter4_Refinement",
            "label": "APEX_VWAP_MICRO_PULLBACK|XAU/USD|5m|RefinedA_ADX25",
            "strategy": "APEX_VWAP_MICRO_PULLBACK", "symbol": "XAU/USD", "timeframe": "5m",
            "filters": {"min_15m_adx": 25, "min_1h_atr_ratio": 0.95, "max_spread_atr": 0.20},
            "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0},
        },
        {
            "iteration": "Iter4_Refinement",
            "label": "APEX_VWAP_MICRO_PULLBACK|XAU/USD|5m|RefinedB_ADX28",
            "strategy": "APEX_VWAP_MICRO_PULLBACK", "symbol": "XAU/USD", "timeframe": "5m",
            "filters": {"min_15m_adx": 28, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.18},
            "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
        },
        # XAU Gold Sweep 3m: 15m ADX>=22, 1H Vol>=0.95, NY/London Prime, 100/0/0 SL=1.5 TP1=0.75
        {
            "iteration": "Iter4_Refinement",
            "label": "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER|XAU/USD|3m|Refined_100_0",
            "strategy": "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "symbol": "XAU/USD", "timeframe": "3m",
            "filters": {"min_15m_adx": 22, "min_1h_atr_ratio": 0.95, "max_spread_atr": 0.20, "utc_windows": [((7, 30), (10, 30)), ((13, 0), (16, 30))]},
            "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0},
        },
    ]


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--iter4", action="store_true", help="Run Iteration 4 refinement and merge into opt_3m5m_stage2.json")
    args = parser.parse_args()

    t_start = time.time()
    cases = build_iter4_cases() if args.iter4 else build_cases()
    max_workers = min(4, os.cpu_count() or 2)
    logger.info("Starting Stage 2 3m/5m Optimization (%d cases, workers=%d, iter4=%s)...", len(cases), max_workers, args.iter4)

    results: List[Dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(run_opt_case, c): c for c in cases}
        for fut in concurrent.futures.as_completed(future_map):
            res = fut.result()
            results.append(res)
            fy = res["full_year"]
            is_m = res["in_sample"]
            oos_m = res["out_of_sample"]
            tag = "PASS" if res["passed_target"] else "    "
            logger.info(
                "[%s] %-24s | %-36s | %s %s | FY T=%3d WR=%5.1f%% PF=%4.2f PnL=$%+7.2f DD=%5.2f%% | IS PF=%4.2f $%+7.2f | OOS PF=%4.2f $%+7.2f | %.1fs",
                tag,
                res["iteration"],
                res["strategy"],
                res["symbol"],
                res["timeframe"],
                fy["trades"],
                fy["win_rate_pct"],
                fy["profit_factor"],
                fy["net_pnl_usd"],
                fy["max_dd_pct"],
                is_m["profit_factor"],
                is_m["net_pnl_usd"],
                oos_m["profit_factor"],
                oos_m["net_pnl_usd"],
                res["elapsed_sec"],
            )

    if args.iter4 and OUTPUT_PATH.exists():
        with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
            prev = json.load(f)
        prev_cases = [r for r in prev.get("all_cases", []) if r.get("iteration") != "Iter4_Refinement"]
        results = prev_cases + results

    results.sort(key=lambda r: (r["iteration"], r["strategy"], r["symbol"], r["timeframe"]))
    winners = [r for r in results if r["passed_target"]]

    payload = {
        "stage": "Stage 2 - Iterative Optimization Loop (3m/5m)",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_cases": len(results),
        "winners_count": len(winners),
        "winners": winners,
        "all_cases": results,
        "total_elapsed_sec": round(time.time() - t_start, 2),
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    logger.info("Saved Stage 2 report to %s (%d winners / %d cases, %.1fs)", OUTPUT_PATH, len(winners), len(results), payload["total_elapsed_sec"])


if __name__ == "__main__":
    main()
