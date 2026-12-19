"""
Stage 2: Iterative Optimization Loop for 6 1m Micro-Scalping Strategies
========================================================================
- Keeps `src/*` and `docs/STRATEGY_IMPROVEMENT_JOURNAL.md` 100% untouched.
- Patches `MT5BacktestEngine.save_results` to a no-op and sets `skip_state_save=True`.
- Uses cached Exness MT5 Parquet feeds (`1m`, `5m`, `15m`, `1h`) with 7-day warmup.
- Tests:
  - Iteration 1: UI Geometry & Volume Allocation (`sl_atr_mult`, `tp1_atr_mult`,
    `tp2_rr_mult`, `tp1/tp2/tp3_booking_pct`) + PATS/Turtle `max_hold_bars`,
    `pats_min_15m_adx`, `pats_vol_regime_enabled`.
  - Iteration 2: Structural Gates wrapper (`15m ADX(14)`, `1H ATR >= mult*SMA50`,
    `Sp/ATR` cap, liquid London/NY UTC window) + UI Geometry across all 6 strategies.
- Reports IS (`2025-12-18..2026-08-17`), OOS (`2026-08-18..2026-12-18`), and Full Year.
- Saves results to `reports/opt_1m_stage2.json`.
"""

from __future__ import annotations

import os

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.streamer_playbook import MasterStreamerPlaybook

MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)

WARMUP_START = datetime(2025, 12, 11, 0, 0, tzinfo=timezone.utc)
SIM_START_ISO = "2025-12-18T00:00:00+00:00"
IS_END_TS = pd.Timestamp("2026-08-17 23:59:59+00:00")
END_DT = datetime(2026, 12, 18, 23, 59, 59, tzinfo=timezone.utc)
INITIAL_BALANCE = 10000.0


def _adx_last(df_15m: pd.DataFrame, period: int = 14) -> float:
    if df_15m is None or len(df_15m) < period + 2:
        return 0.0
    h = df_15m["high"].to_numpy(dtype=float)
    l = df_15m["low"].to_numpy(dtype=float)
    c = df_15m["close"].to_numpy(dtype=float)
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    hl = h - l
    hc = np.abs(h - np.roll(c, 1))
    lc = np.abs(l - np.roll(c, 1))
    hc[0], lc[0] = hl[0], hl[0]
    tr = np.maximum(hl, np.maximum(hc, lc))
    tr_s = pd.Series(tr).rolling(period, min_periods=1).mean().to_numpy(dtype=float)
    p_di = 100.0 * pd.Series(plus_dm).rolling(period, min_periods=1).mean().to_numpy(dtype=float) / np.maximum(tr_s, 1e-12)
    m_di = 100.0 * pd.Series(minus_dm).rolling(period, min_periods=1).mean().to_numpy(dtype=float) / np.maximum(tr_s, 1e-12)
    dx = 100.0 * np.abs(p_di - m_di) / np.maximum(p_di + m_di, 1e-12)
    adx = pd.Series(dx).rolling(period, min_periods=1).mean().to_numpy(dtype=float)
    return float(adx[-1]) if len(adx) > 0 and np.isfinite(adx[-1]) else 0.0


def _load_symbol_feeds(sym: str) -> Dict[str, Any]:
    tfs: Dict[str, pd.DataFrame] = {}
    for tf in ("1m", "5m", "15m", "1h"):
        df = load_cached_mt5_data(sym, tf, date_from=WARMUP_START, date_to=END_DT)
        if df is None or len(df) < 30:
            raise RuntimeError(f"Cached MT5 data missing/insufficient for {sym} {tf}")
        df = df.copy()
        df.attrs["symbol"] = sym
        tfs[tf] = df
    med_spread = float(tfs["1m"]["spread_price"].median()) if "spread_price" in tfs["1m"].columns else 0.0
    return {
        "data_feeds": {sym: tfs},
        "broker_symbols": {sym: sym.replace("/", "") + "m"},
        "spread_maps": {sym: med_spread},
    }


def _compute_subset_metrics(trades_list: List[Dict[str, Any]], start_balance: float = INITIAL_BALANCE) -> Dict[str, Any]:
    n = len(trades_list)
    if n == 0:
        return {
            "trades": 0, "wins": 0, "losses": 0, "wr_pct": 0.0,
            "pf": 0.0, "net_pnl": 0.0, "max_dd_pct": 0.0, "biggest_sl": 0.0,
        }
    pnls = [float(b.get("profit", 0.0)) for b in trades_list]
    win_pnls = [p for p in pnls if p > 0.0]
    loss_pnls = [p for p in pnls if p < 0.0]
    gp = sum(win_pnls)
    gl = sum(abs(p) for p in loss_pnls)
    pf = round(gp / gl, 2) if gl > 0 else (99.99 if gp > 0 else 0.0)
    bal, peak, max_dd_pct = start_balance, start_balance, 0.0
    for p in pnls:
        bal += p
        if bal > peak:
            peak = bal
        if peak > 0:
            dd = ((peak - bal) / peak) * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd
    return {
        "trades": n,
        "wins": len(win_pnls),
        "losses": len(loss_pnls),
        "wr_pct": round(100.0 * len(win_pnls) / n, 1),
        "pf": pf,
        "net_pnl": round(sum(pnls), 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "biggest_sl": round(min(pnls), 2) if min(pnls) < 0 else 0.0,
    }


def _trade_close_ts(b: Dict[str, Any]) -> pd.Timestamp:
    ts = pd.Timestamp(b.get("closed_at") or b.get("executed_at"))
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _build_cases() -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = [
        # --- Iteration 1 & 2: BOOK_1M_PATS_H2L2_SCALPER | XAU/USD ---
        {
            "id": "PATS_XAU_Iter1_P3_85_15",
            "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 0.90,
                "pats_min_15m_adx": 20.0, "max_hold_bars": 30,
            },
            "gate": {"max_sp_atr": 0.25},
        },
        {
            "id": "PATS_XAU_Iter2_Strict_85_15",
            "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 1.00,
                "pats_min_15m_adx": 22.0, "max_hold_bars": 35,
            },
            "gate": {"max_sp_atr": 0.22},
        },
        {
            "id": "PATS_XAU_Iter2_Scalp_100_0",
            "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 1.00,
                "pats_min_15m_adx": 22.0, "max_hold_bars": 35,
            },
            "gate": {"max_sp_atr": 0.22},
        },
        # --- BOOK_1M_TURTLE_SOUP_SWEEP | XAU/USD & BTC/USD ---
        {
            "id": "TURTLE_XAU_Iter1_85_15",
            "strategy": "BOOK_1M_TURTLE_SOUP_SWEEP",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 0.90,
                "max_hold_bars": 35,
            },
            "gate": {"min_15m_adx": 20.0, "max_sp_atr": 0.25},
        },
        {
            "id": "TURTLE_XAU_Iter2_Strict_100_0",
            "strategy": "BOOK_1M_TURTLE_SOUP_SWEEP",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 1.00,
                "max_hold_bars": 45,
            },
            "gate": {"min_15m_adx": 22.0, "max_sp_atr": 0.22},
        },
        {
            "id": "TURTLE_BTC_Iter1_85_15",
            "strategy": "BOOK_1M_TURTLE_SOUP_SWEEP",
            "symbol": "BTC/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 0.90,
                "max_hold_bars": 35,
            },
            "gate": {"min_15m_adx": 20.0, "max_sp_atr": 0.25},
        },
        {
            "id": "TURTLE_BTC_Iter2_Strict_100_0",
            "strategy": "BOOK_1M_TURTLE_SOUP_SWEEP",
            "symbol": "BTC/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.85, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 1.00,
                "max_hold_bars": 45,
            },
            "gate": {"min_15m_adx": 22.0, "max_sp_atr": 0.22},
        },
        # --- CONNORS_1M_MICRO_DIP_SNIPER | XAU/USD ---
        {
            "id": "CONNORS_XAU_Iter1_85_15",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 20.0, "min_1h_vol_mult": 0.90, "max_sp_atr": 0.25, "utc_hours": (7, 20)},
        },
        {
            "id": "CONNORS_XAU_Iter2_Strict_100_0",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (8, 19)},
        },
        {
            "id": "CONNORS_XAU_Iter2_80_20_TP090",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.90, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 80.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (8, 19)},
        },
        # --- QUANT_1M_VWAP_ZSCORE_SNAPBACK | XAU/USD ---
        {
            "id": "VWAP_XAU_Iter1_85_15",
            "strategy": "QUANT_1M_VWAP_ZSCORE_SNAPBACK",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 20.0, "min_1h_vol_mult": 0.90, "max_sp_atr": 0.25, "utc_hours": (7, 20)},
        },
        {
            "id": "VWAP_XAU_Iter2_Strict_100_0",
            "strategy": "QUANT_1M_VWAP_ZSCORE_SNAPBACK",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (8, 19)},
        },
        # --- GOLD_1M_IMPULSE_PULLBACK_SNIPER | XAU/USD ---
        {
            "id": "IMPULSE_XAU_Iter1_85_15",
            "strategy": "GOLD_1M_IMPULSE_PULLBACK_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (8, 19)},
        },
        {
            "id": "IMPULSE_XAU_Iter2_100_0",
            "strategy": "GOLD_1M_IMPULSE_PULLBACK_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.90, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 24.0, "min_1h_vol_mult": 1.05, "max_sp_atr": 0.20, "utc_hours": (8, 19)},
        },
        # --- QUANT_1M_SQUEEZE_EXPLOSION | BTC/USD ---
        {
            "id": "SQUEEZE_BTC_Iter1_85_15",
            "strategy": "QUANT_1M_SQUEEZE_EXPLOSION",
            "symbol": "BTC/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (12, 20)},
        },
        {
            "id": "SQUEEZE_BTC_Iter2_100_0",
            "strategy": "QUANT_1M_SQUEEZE_EXPLOSION",
            "symbol": "BTC/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.90, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 24.0, "min_1h_vol_mult": 1.05, "max_sp_atr": 0.20, "utc_hours": (12, 20)},
        },
    ]
    return cases


def _run_case(case: Dict[str, Any]) -> Dict[str, Any]:
    MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)
    cid = case["id"]
    strat = case["strategy"]
    sym = case["symbol"]
    gate = case.get("gate") or {}
    t0 = time.time()

    preloaded = _load_symbol_feeds(sym)

    # In-memory structural gate wrapper (zero edits to src/*)
    orig_cls = MasterStreamerPlaybook.STRATEGY_MAP[strat]
    orig_eval = orig_cls.evaluate

    class _GatedWrapper:
        @classmethod
        def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "1m", symbol: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
            # Fast pre-checks BEFORE calling underlying evaluate()
            if gate:
                if "utc_hours" in gate and "timestamp" in df.columns and len(df) > 0:
                    ts = pd.Timestamp(df["timestamp"].iloc[-1])
                    h_utc = ts.tz_convert("UTC").hour if ts.tzinfo else ts.hour
                    lo_h, hi_h = gate["utc_hours"]
                    if not (lo_h <= h_utc <= hi_h):
                        return {"action": "HOLD", "status": "HOLD", "reasons": ["UTC window gate"]}
                sp_p = float(kwargs.get("spread_price") or 0.0)
                max_sp = gate.get("max_sp_atr")
                if max_sp is not None and atr > 0 and (sp_p / atr) > float(max_sp):
                    return {"action": "HOLD", "status": "HOLD", "reasons": ["Sp/ATR gate"]}
                min_1h = gate.get("min_1h_vol_mult")
                if min_1h is not None and "htf_1h_atr14" in df.columns and "htf_1h_atr_sma50" in df.columns:
                    a1h = float(df["htf_1h_atr14"].iloc[-1])
                    s1h = float(df["htf_1h_atr_sma50"].iloc[-1])
                    if np.isfinite(a1h) and np.isfinite(s1h) and s1h > 0 and a1h < float(min_1h) * s1h:
                        return {"action": "HOLD", "status": "HOLD", "reasons": ["1H vol gate"]}

            res = orig_eval(df, atr=atr, timeframe=timeframe, symbol=symbol, **kwargs)
            if not res or res.get("action") not in ("BUY", "SELL"):
                return res

            min_adx = gate.get("min_15m_adx")
            if min_adx is not None:
                adx15 = _adx_last(kwargs.get("df_15m"), 14)
                if adx15 < float(min_adx):
                    return {"action": "HOLD", "status": "HOLD", "reasons": [f"15m ADX {adx15:.1f} < {min_adx}"]}
            return res

    MasterStreamerPlaybook.STRATEGY_MAP[strat] = _GatedWrapper
    try:
        cfg = MT5BacktestEngine.load_settings()
        # Clear default symbol_strategy_overrides for this pair so our Stage 2 params apply cleanly
        ov_map = dict(cfg.get("symbol_strategy_overrides") or {})
        ov_map.pop(f"{sym}::{strat}", None)
        cfg.update({
            "selected_symbols": [sym],
            "timeframes": ["1m"],
            "active_strategies": [strat],
            "strategy_pair_whitelist": {strat: [[sym, "1m"]]},
            "symbol_strategy_overrides": ov_map,
            "date_from": "2025-12-18",
            "date_to": "2026-12-18",
            "sim_start_utc": SIM_START_ISO,
            "initial_balance": INITIAL_BALANCE,
            "use_dynamic_risk_sizing": True,
            "dynamic_risk_pct": 1.0,
            "micro_risk_pct": 1.0,
            "risk_pct_by_strategy": {},
            "max_dollar_risk": 100.0,
            "max_daily_loss_pct": 0.0,
            "enforce_daily_cb_all_strategies": False,
            "worst_case_sl_first": True,
            "news_filter_enabled": True,
            "max_consecutive_sl_per_strategy_day": 3,
            "spread_model": "broker",
            "skip_state_save": True,
            "fail_fast_synthetic": True,
            "preloaded_feeds": preloaded,
        })
        cfg.update(case["cfg"])

        eng = MT5BacktestEngine()
        res = eng.run_backtest(settings=cfg)
    finally:
        MasterStreamerPlaybook.STRATEGY_MAP[strat] = orig_cls

    elapsed = round(time.time() - t0, 1)
    closed = sorted(res.get("closed_batches", []), key=_trade_close_ts)
    overall = _compute_subset_metrics(closed, INITIAL_BALANCE)
    overall["engine_net_profit"] = round(float(res.get("net_profit", overall["net_pnl"])), 2)
    overall["engine_max_dd_pct"] = round(float(res.get("max_drawdown_pct", overall["max_dd_pct"])), 2)

    is_trades, oos_trades = [], []
    for b in closed:
        t_ex = pd.Timestamp(b.get("executed_at"))
        t_ex = t_ex.tz_localize("UTC") if t_ex.tzinfo is None else t_ex.tz_convert("UTC")
        (is_trades if t_ex <= IS_END_TS else oos_trades).append(b)

    is_m = _compute_subset_metrics(is_trades, INITIAL_BALANCE)
    oos_m = _compute_subset_metrics(oos_trades, max(INITIAL_BALANCE + is_m["net_pnl"], 100.0))

    passed = (
        overall["trades"] >= 30
        and overall["wr_pct"] >= 65.0
        and overall["pf"] >= 1.35
        and overall["engine_max_dd_pct"] <= 15.0
        and is_m["net_pnl"] > 0
        and oos_m["net_pnl"] > 0
    )

    return {
        "id": cid,
        "strategy": strat,
        "symbol": sym,
        "elapsed_sec": elapsed,
        "cfg": case["cfg"],
        "gate": gate,
        "passed": passed,
        "overall": overall,
        "in_sample": is_m,
        "out_of_sample": oos_m,
    }


def _build_iter3_cases() -> List[Dict[str, Any]]:
    return [
        {
            "id": "CONNORS_Iter3_SL1.5_TP0.90_80_20",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.90, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 80.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (8, 19)},
        },
        {
            "id": "CONNORS_Iter3_SL1.5_TP0.85_85_15_Strict",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.85, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 24.0, "min_1h_vol_mult": 1.05, "max_sp_atr": 0.18, "utc_hours": (8, 18)},
        },
        {
            "id": "CONNORS_Iter3_SL1.8_TP1.00_75_25",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 1.00, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 75.0, "tp2_booking_pct": 25.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.20, "utc_hours": (8, 19)},
        },
        {
            "id": "CONNORS_Iter3_SL1.6_TP0.85_85_15_NY",
            "strategy": "CONNORS_1M_MICRO_DIP_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.60, "tp1_atr_mult": 0.85, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.20, "utc_hours": (12, 19)},
        },
        {
            "id": "PATS_Iter3_SL1.5_TP0.85_80_20",
            "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.85, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 80.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 1.05,
                "pats_min_15m_adx": 24.0, "max_hold_bars": 35,
            },
            "gate": {"max_sp_atr": 0.18},
        },
        {
            "id": "PATS_Iter3_SL1.8_TP0.95_75_25",
            "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 0.95, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 75.0, "tp2_booking_pct": 25.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True, "pats_vol_regime_mult": 1.05,
                "pats_min_15m_adx": 24.0, "max_hold_bars": 40,
            },
            "gate": {"max_sp_atr": 0.18},
        },
        {
            "id": "IMPULSE_Iter3_SL1.5_TP0.85_80_20",
            "strategy": "GOLD_1M_IMPULSE_PULLBACK_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.50, "tp1_atr_mult": 0.85, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 80.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 24.0, "min_1h_vol_mult": 1.05, "max_sp_atr": 0.18, "utc_hours": (12, 19)},
        },
        {
            "id": "IMPULSE_Iter3_SL1.8_TP1.00_75_25",
            "strategy": "GOLD_1M_IMPULSE_PULLBACK_SNIPER",
            "symbol": "XAU/USD",
            "cfg": {
                "sl_atr_mult": 1.80, "tp1_atr_mult": 1.00, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
                "tp1_booking_pct": 75.0, "tp2_booking_pct": 25.0, "tp3_booking_pct": 0.0,
                "pats_vol_regime_enabled": True,
            },
            "gate": {"min_15m_adx": 24.0, "min_1h_vol_mult": 1.05, "max_sp_atr": 0.18, "utc_hours": (8, 19)},
        },
    ]


def main() -> None:
    iter3_only = "--iter3" in sys.argv
    t_all = time.time()
    cases = _build_iter3_cases() if iter3_only else _build_cases()
    print(f"Starting Stage 2 (1m Optimization{' Iter3' if iter3_only else ''}) across {len(cases)} cases with 8 workers...")
    results: List[Dict[str, Any]] = []

    with ProcessPoolExecutor(max_workers=8) as ex:
        fut_map = {ex.submit(_run_case, c): c for c in cases}
        for fut in as_completed(fut_map):
            r = fut.result()
            results.append(r)
            ov, ism, oosm = r["overall"], r["in_sample"], r["out_of_sample"]
            tag = "[PASS]" if r["passed"] else "[FAIL]"
            print(
                f"  {tag} [{r['elapsed_sec']:5.1f}s] {r['id']:30s} | "
                f"FY T={ov['trades']:4d} WR={ov['wr_pct']:5.1f}% PF={ov['pf']:5.2f} Net=${ov['engine_net_profit']:8.2f} DD={ov['engine_max_dd_pct']:5.2f}% | "
                f"IS PF={ism['pf']:4.2f} (${ism['net_pnl']:7.2f}) | OOS PF={oosm['pf']:4.2f} (${oosm['net_pnl']:7.2f})",
                flush=True,
            )

    order_idx = {c["id"]: i for i, c in enumerate(cases)}
    results.sort(key=lambda r: order_idx[r["id"]])

    os.makedirs(ROOT_DIR / "reports", exist_ok=True)
    out_path = ROOT_DIR / "reports" / "opt_1m_stage2.json"
    existing_results: List[Dict[str, Any]] = []
    if iter3_only and out_path.exists():
        try:
            with open(out_path, "r", encoding="utf-8") as f:
                existing_results = json.load(f).get("results", [])
        except Exception:
            existing_results = []
    merged_by_id = {r["id"]: r for r in existing_results}
    for r in results:
        merged_by_id[r["id"]] = r
    merged = list(merged_by_id.values())
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"stage": "Stage 2 - 1m Optimization", "total_elapsed_sec": round(time.time() - t_all, 1), "results": merged}, f, indent=2)
    print(f"\nSaved Stage 2 report to {out_path} ({len(merged)} total cases) in {round(time.time() - t_all, 1)}s.")


if __name__ == "__main__":
    main()
