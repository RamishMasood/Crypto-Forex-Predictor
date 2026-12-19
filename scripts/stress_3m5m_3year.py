"""
Stage 3 — Year-by-Year & Combined 3-Year Stress Test (3m/5m Locked Winners)
=============================================================================
Tests exact locked Stage 2 winners (NO re-tuning) across 3-year cached MT5 data:
  - Year 1: 2023-12-18 .. 2024-12-17
  - Year 2: 2024-12-18 .. 2025-12-17
  - Year 3: 2025-12-18 .. 2026-12-18
  - Combined 3-Year: 2023-12-18 .. 2026-12-18

Saves results to: reports/stress_3m5m_3year.json
Does NOT touch src/* or .backtest_engine_state.json.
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
from typing import Any, Dict, List, Tuple

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import DEFAULT_CACHE_DIR, load_cached_mt5_data
from scripts.opt_3m5m_stage2 import _make_filtered_evaluate, attach_htf_features
from scripts.run_3m5m_multiyear_opt import INITIAL_BALANCE, WARMUP_DAYS, compute_slice_metrics
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP

MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("Stage3_3m5m_Stress")
logger.setLevel(logging.INFO)

OUTPUT_PATH = ROOT_DIR / "reports" / "stress_3m5m_3year.json"

WINDOWS: List[Tuple[str, str, str]] = [
    ("Year1_2024", "2023-12-18", "2024-12-17"),
    ("Year2_2025", "2024-12-18", "2025-12-17"),
    ("Year3_2026", "2025-12-18", "2026-12-18"),
    ("Combined_3Y", "2023-12-18", "2026-12-18"),
]

LOCKED_WINNERS: List[Dict[str, Any]] = [
    {
        "config_name": "ORB_XAU_5m_Iter2_Geom100_0",
        "strategy": "SESSION_MICRO_ORB_BREAKOUT",
        "symbol": "XAU/USD",
        "timeframe": "5m",
        "filters": {"min_15m_adx": 20, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25},
        "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0},
    },
    {
        "config_name": "ORB_XAU_5m_Iter2_Geom80_20",
        "strategy": "SESSION_MICRO_ORB_BREAKOUT",
        "symbol": "XAU/USD",
        "timeframe": "5m",
        "filters": {"min_15m_adx": 20, "min_1h_atr_ratio": 0.90, "max_spread_atr": 0.25},
        "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.75, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 80.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 0.0},
    },
    {
        "config_name": "ORB_XAU_5m_Iter3_Strict85_15",
        "strategy": "SESSION_MICRO_ORB_BREAKOUT",
        "symbol": "XAU/USD",
        "timeframe": "5m",
        "filters": {"min_15m_adx": 22, "min_1h_atr_ratio": 1.00, "max_spread_atr": 0.22, "min_body_ratio": 0.35},
        "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
    },
    {
        "config_name": "SQUEEZE_BTC_5m_Iter3_Strict85_15",
        "strategy": "CRYPTO_VOLATILITY_SQUEEZE_IGNITION",
        "symbol": "BTC/USD",
        "timeframe": "5m",
        "filters": {"min_15m_adx": 24, "min_1h_atr_ratio": 1.05, "max_spread_atr": 0.18, "min_body_ratio": 0.45, "utc_windows": [((12, 0), (20, 0))]},
        "geometry": {"sl_atr_mult": 1.50, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20, "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0},
    },
]

_FULL_3Y_CACHE: Dict[str, Dict[str, pd.DataFrame]] = {}


def load_window_feeds(symbol: str, win_start: str, win_end: str) -> Dict[str, Any]:
    """Load 3-year symbol cache once per worker and slice [win_start - 7d .. win_end + 1d]."""
    if symbol not in _FULL_3Y_CACHE:
        g_from = datetime(2023, 12, 10, tzinfo=timezone.utc)
        g_to = datetime(2026, 12, 19, 23, 59, 59, tzinfo=timezone.utc)
        df_5m = load_cached_mt5_data(symbol, "5m", date_from=g_from, date_to=g_to, cache_dir=DEFAULT_CACHE_DIR)
        df_15m = load_cached_mt5_data(symbol, "15m", date_from=g_from, date_to=g_to, cache_dir=DEFAULT_CACHE_DIR)
        df_1h = load_cached_mt5_data(symbol, "1h", date_from=g_from, date_to=g_to, cache_dir=DEFAULT_CACHE_DIR)
        if df_5m is None or df_15m is None or df_1h is None:
            raise RuntimeError(f"Missing 3Y cached data for {symbol}")
        df_5m_enr = attach_htf_features(df_5m, df_15m, df_1h)
        df_5m_enr.attrs["symbol"] = symbol
        df_15m.attrs["symbol"] = symbol
        df_1h.attrs["symbol"] = symbol
        _FULL_3Y_CACHE[symbol] = {"5m": df_5m_enr, "15m": df_15m, "1h": df_1h}

    base = _FULL_3Y_CACHE[symbol]
    w_from = pd.Timestamp(datetime.fromisoformat(win_start).replace(tzinfo=timezone.utc) - timedelta(days=WARMUP_DAYS))
    w_to = pd.Timestamp(datetime.fromisoformat(win_end).replace(tzinfo=timezone.utc) + timedelta(days=1))

    sliced_tfs: Dict[str, pd.DataFrame] = {}
    for tf, df in base.items():
        ts = pd.to_datetime(df["timestamp"], utc=True)
        sub = df[(ts >= w_from) & (ts <= w_to)].copy().reset_index(drop=True)
        sub.attrs["symbol"] = symbol
        sliced_tfs[tf] = sub

    spread_val = float(sliced_tfs["5m"]["spread_price"].median()) if "spread_price" in sliced_tfs["5m"].columns else 0.0
    return {
        "data_feeds": {symbol: sliced_tfs},
        "broker_symbols": {symbol: f"{symbol.replace('/', '')}m"},
        "spread_maps": {symbol: spread_val} if spread_val > 0 else {},
    }


def run_stress_task(task: Tuple[Dict[str, Any], Tuple[str, str, str]]) -> Dict[str, Any]:
    MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)
    cfg_spec, (win_name, win_start, win_end) = task
    t0 = time.time()

    strat_key = cfg_spec["strategy"]
    symbol = cfg_spec["symbol"]
    tf = cfg_spec["timeframe"]
    filters = cfg_spec["filters"]
    geom = cfg_spec["geometry"]

    strat_cls = MICRO_SCALP_STRATEGY_MAP[strat_key]
    orig_eval = strat_cls.evaluate
    strat_cls.evaluate = _make_filtered_evaluate(orig_eval, strat_key, filters)

    try:
        preloaded = load_window_feeds(symbol, win_start, win_end)
        engine = MT5BacktestEngine()
        cfg: Dict[str, Any] = {
            "selected_symbols": [symbol],
            "timeframes": [tf],
            "active_strategies": [strat_key],
            "date_from": win_start,
            "date_to": win_end,
            "sim_start_utc": f"{win_start}T00:00:00Z",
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
            **geom,
        }
        res = engine.run_backtest(settings=cfg)
    finally:
        strat_cls.evaluate = orig_eval

    elapsed = round(time.time() - t0, 2)
    closed = res.get("closed_batches", [])
    metrics = compute_slice_metrics(closed, start_balance=INITIAL_BALANCE)

    return {
        "config_name": cfg_spec["config_name"],
        "strategy": strat_key,
        "symbol": symbol,
        "timeframe": tf,
        "window": win_name,
        "date_from": win_start,
        "date_to": win_end,
        "elapsed_sec": elapsed,
        **metrics,
    }


def main() -> None:
    t_start = time.time()
    tasks = [(spec, win) for spec in LOCKED_WINNERS for win in WINDOWS]
    max_workers = min(4, os.cpu_count() or 2)
    logger.info("Starting Stage 3 3-Year Stress Test (%d runs, workers=%d)...", len(tasks), max_workers)

    rows: List[Dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(run_stress_task, t): t for t in tasks}
        for fut in concurrent.futures.as_completed(future_map):
            r = fut.result()
            rows.append(r)
            logger.info(
                "%-32s | %-11s | T=%3d | WR=%5.1f%% | PF=%4.2f | PnL=$%+8.2f | DD=%5.2f%% | MaxSL=$%6.2f | %.1fs",
                r["config_name"],
                r["window"],
                r["trades"],
                r["win_rate_pct"],
                r["profit_factor"],
                r["net_pnl_usd"],
                r["max_dd_pct"],
                r["biggest_sl_usd"],
                r["elapsed_sec"],
            )

    order_cfg = {s["config_name"]: i for i, s in enumerate(LOCKED_WINNERS)}
    order_win = {w[0]: i for i, w in enumerate(WINDOWS)}
    rows.sort(key=lambda r: (order_cfg[r["config_name"]], order_win[r["window"]]))

    payload = {
        "stage": "Stage 3 - 3-Year Stress Test (Locked Stage 2 Winners)",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_runs": len(rows),
        "results": rows,
        "total_elapsed_sec": round(time.time() - t_start, 2),
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    logger.info("Saved Stage 3 stress report to %s (%.1fs)", OUTPUT_PATH, payload["total_elapsed_sec"])


if __name__ == "__main__":
    main()
