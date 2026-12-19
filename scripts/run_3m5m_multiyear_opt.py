"""
Stage 1 Baseline 1-Year Audit for 3m/5m Micro-Scalping Strategies
================================================================
Runs each of the 6 3m/5m micro-scalping strategies cleanly isolated per
qualifying symbol and timeframe over 2025-12-18..2026-12-18 using local
Parquet caches (scripts/cache_mt5_micro_data.py) and MT5BacktestEngine.

Does NOT mutate .backtest_engine_state.json (MT5BacktestEngine.save_results
is patched to a no-op and skip_state_save=True is set).
Saves full results, IS/OOS splits, and Month-by-Month tables to:
    reports/opt_3m5m_multiyear.json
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
from src.engine.backtest_engine import MT5BacktestEngine

# Patch save_results to a no-op immediately so .backtest_engine_state.json is never mutated
MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("Stage1_3m5m_Audit")
logger.setLevel(logging.INFO)

WINDOW_START = "2025-12-18"
WINDOW_END = "2026-12-18"
WARMUP_DAYS = 7

IS_START = "2025-12-18"
IS_END = "2026-08-17"
OOS_START = "2026-08-18"
OOS_END = "2026-12-18"

INITIAL_BALANCE = 10000.0

# Stage 1 Strategy Matrix: (strategy_key, symbol, timeframe)
STAGE1_RUNS: List[Tuple[str, str, str]] = [
    # 1. APEX_VWAP_MICRO_PULLBACK (5m: XAU/USD, EUR/USD, GBP/USD)
    ("APEX_VWAP_MICRO_PULLBACK", "XAU/USD", "5m"),
    ("APEX_VWAP_MICRO_PULLBACK", "EUR/USD", "5m"),
    ("APEX_VWAP_MICRO_PULLBACK", "GBP/USD", "5m"),
    # 2. GOLD_LIQUIDITY_SWEEP_FVG_SNIPER (3m & 5m: XAU/USD)
    ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "3m"),
    ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "5m"),
    # 3. CRYPTO_VOLATILITY_SQUEEZE_IGNITION (5m: BTC/USD, ETH/USD)
    ("CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "BTC/USD", "5m"),
    ("CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "ETH/USD", "5m"),
    # 4. FOREX_MEANREVERSION_BANDSNAP (3m & 5m: EUR/USD, GBP/USD, USD/JPY)
    ("FOREX_MEANREVERSION_BANDSNAP", "EUR/USD", "3m"),
    ("FOREX_MEANREVERSION_BANDSNAP", "GBP/USD", "3m"),
    ("FOREX_MEANREVERSION_BANDSNAP", "USD/JPY", "3m"),
    ("FOREX_MEANREVERSION_BANDSNAP", "EUR/USD", "5m"),
    ("FOREX_MEANREVERSION_BANDSNAP", "GBP/USD", "5m"),
    ("FOREX_MEANREVERSION_BANDSNAP", "USD/JPY", "5m"),
    # 5. SESSION_MICRO_ORB_BREAKOUT (5m: XAU/USD, EUR/USD, GBP/USD)
    ("SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m"),
    ("SESSION_MICRO_ORB_BREAKOUT", "EUR/USD", "5m"),
    ("SESSION_MICRO_ORB_BREAKOUT", "GBP/USD", "5m"),
    # 6. VELOCITY_EMA_RIBBON_SCALPER (5m: XAU/USD, EUR/USD, GBP/USD)
    ("VELOCITY_EMA_RIBBON_SCALPER", "XAU/USD", "5m"),
    ("VELOCITY_EMA_RIBBON_SCALPER", "EUR/USD", "5m"),
    ("VELOCITY_EMA_RIBBON_SCALPER", "GBP/USD", "5m"),
]

OUTPUT_PATH = ROOT_DIR / "reports" / "opt_3m5m_multiyear.json"


def resample_1m_to_3m(df_1m: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Resample 1m cached OHLCV+spread DataFrame into 3m bars with ATR-14."""
    tmp = df_1m.copy()
    tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
    agg: Dict[str, str] = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
    }
    if "volume" in tmp.columns:
        agg["volume"] = "sum"
    if "spread" in tmp.columns:
        agg["spread"] = "mean"
    if "spread_price" in tmp.columns:
        agg["spread_price"] = "mean"

    df_3m = (
        tmp.set_index("timestamp")
        .sort_index()
        .resample("3min", label="left", closed="left")
        .agg(agg)
        .dropna(subset=["close"])
        .reset_index()
    )
    h = df_3m["high"].to_numpy(dtype=float)
    l = df_3m["low"].to_numpy(dtype=float)
    c = df_3m["close"].to_numpy(dtype=float)
    hl = h - l
    hc = np.abs(h - np.roll(c, 1))
    lc = np.abs(l - np.roll(c, 1))
    hc[0], lc[0] = hl[0], hl[0]
    tr = np.maximum(hl, np.maximum(hc, lc))
    df_3m["atr"] = pd.Series(tr).rolling(14, min_periods=1).mean().to_numpy(dtype=float)
    df_3m.attrs["symbol"] = symbol
    return df_3m


def load_symbol_feeds(symbol: str, need_3m: bool) -> Dict[str, Any]:
    """Load 5m, 15m, 1h (and 3m resampled from 1m if needed) for a single symbol."""
    warmup_from = datetime.fromisoformat(WINDOW_START).replace(tzinfo=timezone.utc) - timedelta(days=WARMUP_DAYS)
    date_to = datetime.fromisoformat(WINDOW_END).replace(tzinfo=timezone.utc) + timedelta(days=1)

    tfs: Dict[str, pd.DataFrame] = {}
    for tf in ("5m", "15m", "1h"):
        df = load_cached_mt5_data(symbol, tf, date_from=warmup_from, date_to=date_to, cache_dir=DEFAULT_CACHE_DIR)
        if df is None or len(df) == 0:
            raise RuntimeError(f"Missing cached data for {symbol} [{tf}] in {DEFAULT_CACHE_DIR}")
        df.attrs["symbol"] = symbol
        tfs[tf] = df

    if need_3m:
        df_1m = load_cached_mt5_data(symbol, "1m", date_from=warmup_from, date_to=date_to, cache_dir=DEFAULT_CACHE_DIR)
        if df_1m is None or len(df_1m) == 0:
            raise RuntimeError(f"Missing cached 1m data for {symbol} to resample 3m")
        tfs["3m"] = resample_1m_to_3m(df_1m, symbol)

    ref_df = tfs.get("5m")
    spread_val = 0.0
    if ref_df is not None and "spread_price" in ref_df.columns and len(ref_df) > 0:
        spread_val = float(ref_df["spread_price"].median())

    return {
        "data_feeds": {symbol: tfs},
        "broker_symbols": {symbol: f"{symbol.replace('/', '')}m"},
        "spread_maps": {symbol: spread_val} if spread_val > 0 else {},
    }


def _parse_batch_time(batch: Dict[str, Any]) -> Optional[datetime]:
    raw = batch.get("closed_at") or batch.get("executed_at")
    if not raw:
        return None
    try:
        dt = pd.Timestamp(raw)
        if dt.tzinfo is None:
            dt = dt.tz_localize("UTC")
        else:
            dt = dt.tz_convert("UTC")
        return dt.to_pydatetime()
    except Exception:
        return None


def compute_slice_metrics(
    batches: List[Dict[str, Any]],
    start_balance: float = INITIAL_BALANCE,
) -> Dict[str, Any]:
    """Compute Trades, WR %, PF, Net PnL $, Max DD %, Biggest SL $ for a slice of closed batches."""
    sorted_b = sorted(batches, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    total = len(sorted_b)
    if total == 0:
        return {
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "breakevens": 0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "net_pnl_usd": 0.0,
            "max_dd_pct": 0.0,
            "max_dd_usd": 0.0,
            "biggest_sl_usd": 0.0,
        }

    wins = 0
    losses = 0
    breakevens = 0
    gross_profit = 0.0
    gross_loss = 0.0
    biggest_sl = 0.0

    bal = float(start_balance)
    peak = float(start_balance)
    max_dd_usd = 0.0
    max_dd_pct = 0.0

    for b in sorted_b:
        pnl = float(b.get("profit", 0.0))
        if pnl > 0.0:
            wins += 1
            gross_profit += pnl
        elif pnl < -0.05:
            losses += 1
            gross_loss += abs(pnl)
        else:
            breakevens += 1

        stt = str(b.get("status", "")).upper()
        exit_r = str(b.get("exit_reason", "")).upper()
        tp1_hit = bool(b.get("tp1_hit", False))
        is_be = (stt == "BREAKEVEN") or ("BE" in exit_r) or (abs(pnl) <= 0.15)
        is_loss = (not is_be) and ((stt == "LOSS") or ("FULL_SL" in exit_r) or (not tp1_hit and pnl < -0.15))
        if is_loss and abs(pnl) > biggest_sl:
            biggest_sl = abs(pnl)

        bal += pnl
        if bal > peak:
            peak = bal
        dd_usd = peak - bal
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd
        dd_pct = (dd_usd / peak * 100.0) if peak > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

    net_pnl = bal - start_balance
    wr = round((wins / total) * 100.0, 1)
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)
    return {
        "trades": total,
        "wins": wins,
        "losses": losses,
        "breakevens": breakevens,
        "win_rate_pct": wr,
        "profit_factor": pf,
        "net_pnl_usd": round(net_pnl, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "max_dd_usd": round(max_dd_usd, 2),
        "biggest_sl_usd": round(biggest_sl, 2),
    }


def compute_monthly_breakdown(batches: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Compute Month-by-Month metrics (2025-12 through 2026-12) using running start-of-month balance."""
    # Generate ordered month keys from 2025-12 to 2026-12
    months = ["2025-12"] + [f"2026-{m:02d}" for m in range(1, 13)]
    by_month: Dict[str, List[Dict[str, Any]]] = {m: [] for m in months}
    for b in batches:
        dt = _parse_batch_time(b)
        if dt is None:
            continue
        mk = dt.strftime("%Y-%m")
        if mk in by_month:
            by_month[mk].append(b)

    running_bal = INITIAL_BALANCE
    rows: List[Dict[str, Any]] = []
    for mk in months:
        m_batches = by_month[mk]
        metrics = compute_slice_metrics(m_batches, start_balance=running_bal)
        running_bal += metrics["net_pnl_usd"]
        rows.append({"month": mk, **metrics})
    return rows


def run_single_task(task: Tuple[str, str, str]) -> Dict[str, Any]:
    """Worker function for one isolated (strategy, symbol, timeframe) backtest."""
    MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)
    strat_key, symbol, tf = task
    t0 = time.time()

    preloaded = load_symbol_feeds(symbol, need_3m=(tf == "3m"))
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

    res = engine.run_backtest(settings=cfg)
    elapsed = round(time.time() - t0, 2)
    closed_batches = res.get("closed_batches", [])

    # IS vs OOS splits
    is_end_dt = datetime(2026, 8, 17, 23, 59, 59, tzinfo=timezone.utc)
    oos_start_dt = datetime(2026, 8, 18, 0, 0, 0, tzinfo=timezone.utc)

    is_batches: List[Dict[str, Any]] = []
    oos_batches: List[Dict[str, Any]] = []
    for b in closed_batches:
        dt = _parse_batch_time(b)
        if dt is None:
            continue
        if dt <= is_end_dt:
            is_batches.append(b)
        elif dt >= oos_start_dt:
            oos_batches.append(b)

    is_metrics = compute_slice_metrics(is_batches, start_balance=INITIAL_BALANCE)
    oos_start_bal = INITIAL_BALANCE + is_metrics["net_pnl_usd"]
    oos_metrics = compute_slice_metrics(oos_batches, start_balance=oos_start_bal if oos_start_bal > 0 else INITIAL_BALANCE)
    monthly = compute_monthly_breakdown(closed_batches)

    # Compact batch list for portfolio aggregation without bloating JSON excessively
    compact_batches = [
        {
            "strategy_used": b.get("strategy_used", strat_key),
            "symbol": b.get("symbol", symbol),
            "timeframe": b.get("timeframe", tf),
            "executed_at": b.get("executed_at"),
            "closed_at": b.get("closed_at"),
            "profit": round(float(b.get("profit", 0.0)), 4),
            "status": b.get("status"),
            "exit_reason": b.get("exit_reason"),
            "tp1_hit": bool(b.get("tp1_hit", False)),
        }
        for b in closed_batches
    ]

    return {
        "strategy": strat_key,
        "symbol": symbol,
        "timeframe": tf,
        "elapsed_sec": elapsed,
        "full_year": {
            "trades": res.get("total_trades", 0),
            "wins": res.get("wins", 0),
            "losses": res.get("losses", 0),
            "breakevens": res.get("breakevens", 0),
            "win_rate_pct": res.get("win_rate", 0.0),
            "profit_factor": res.get("profit_factor", 0.0),
            "net_pnl_usd": res.get("net_profit", 0.0),
            "roi_pct": res.get("roi_pct", 0.0),
            "max_dd_pct": res.get("max_drawdown_pct", 0.0),
            "max_dd_usd": res.get("max_drawdown_usd", 0.0),
            "biggest_sl_usd": res.get("biggest_sl_loss", 0.0),
            "biggest_tp_usd": res.get("biggest_tp_win", 0.0),
            "max_cons_losses": res.get("max_cons_losses", 0),
            "daily_cb_trigger_count": res.get("daily_cb_trigger_count", 0),
            "daily_sl_lockouts": res.get("strategy_daily_sl_lockouts_triggered", {}),
            "daily_sl_signals_blocked": res.get("strategy_daily_sl_signals_blocked", {}),
            "news_blackout_blocks": res.get("news_blackout_blocks", 0),
        },
        "in_sample": is_metrics,
        "out_of_sample": oos_metrics,
        "monthly": monthly,
        "closed_batches": compact_batches,
    }


def aggregate_strategy_summaries(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate isolated symbol/TF runs per strategy (and overall 3m/5m portfolio)."""
    by_strat: Dict[str, List[Dict[str, Any]]] = {}
    for r in runs:
        by_strat.setdefault(r["strategy"], []).append(r)

    summaries: Dict[str, Any] = {}
    is_end_dt = datetime(2026, 8, 17, 23, 59, 59, tzinfo=timezone.utc)
    oos_start_dt = datetime(2026, 8, 18, 0, 0, 0, tzinfo=timezone.utc)

    for strat_key, strat_runs in by_strat.items():
        all_batches: List[Dict[str, Any]] = []
        for sr in strat_runs:
            all_batches.extend(sr["closed_batches"])

        full_m = compute_slice_metrics(all_batches, start_balance=INITIAL_BALANCE)
        is_b = [b for b in all_batches if (_parse_batch_time(b) or is_end_dt) <= is_end_dt]
        oos_b = [b for b in all_batches if (_parse_batch_time(b) or oos_start_dt) >= oos_start_dt]
        is_m = compute_slice_metrics(is_b, start_balance=INITIAL_BALANCE)
        oos_start_bal = INITIAL_BALANCE + is_m["net_pnl_usd"]
        oos_m = compute_slice_metrics(oos_b, start_balance=oos_start_bal if oos_start_bal > 0 else INITIAL_BALANCE)
        monthly = compute_monthly_breakdown(all_batches)

        summaries[strat_key] = {
            "runs_count": len(strat_runs),
            "pairs": [f"{r['symbol']} ({r['timeframe']})" for r in strat_runs],
            "full_year": full_m,
            "in_sample": is_m,
            "out_of_sample": oos_m,
            "monthly": monthly,
        }

    # Overall combined across all 19 runs
    all_combined = [b for r in runs for b in r["closed_batches"]]
    comb_full = compute_slice_metrics(all_combined, start_balance=INITIAL_BALANCE)
    comb_is_b = [b for b in all_combined if (_parse_batch_time(b) or is_end_dt) <= is_end_dt]
    comb_oos_b = [b for b in all_combined if (_parse_batch_time(b) or oos_start_dt) >= oos_start_dt]
    comb_is = compute_slice_metrics(comb_is_b, start_balance=INITIAL_BALANCE)
    comb_oos = compute_slice_metrics(comb_oos_b, start_balance=INITIAL_BALANCE + comb_is["net_pnl_usd"])
    comb_monthly = compute_monthly_breakdown(all_combined)

    return {
        "by_strategy": summaries,
        "combined_portfolio": {
            "full_year": comb_full,
            "in_sample": comb_is,
            "out_of_sample": comb_oos,
            "monthly": comb_monthly,
        },
    }


def main() -> None:
    t_start = time.time()
    max_workers = min(4, os.cpu_count() or 2)
    logger.info("Starting Stage 1 3m/5m 1-Year Baseline Audit (%d isolated runs, workers=%d)...", len(STAGE1_RUNS), max_workers)

    results_list: List[Dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(run_single_task, task): task for task in STAGE1_RUNS}
        for fut in concurrent.futures.as_completed(future_map):
            task = future_map[fut]
            res = fut.result()
            results_list.append(res)
            fy = res["full_year"]
            logger.info(
                "Done %-36s | %-7s %-2s | T=%4d | WR=%5.1f%% | PF=%5.2f | PnL=$%+8.2f | DD=%5.2f%% | MaxSL=$%6.2f | %.1fs",
                res["strategy"],
                res["symbol"],
                res["timeframe"],
                fy["trades"],
                fy["win_rate_pct"],
                fy["profit_factor"],
                fy["net_pnl_usd"],
                fy["max_dd_pct"],
                fy["biggest_sl_usd"],
                res["elapsed_sec"],
            )

    # Preserve deterministic STAGE1_RUNS order
    order_idx = {task: i for i, task in enumerate(STAGE1_RUNS)}
    results_list.sort(key=lambda r: order_idx[(r["strategy"], r["symbol"], r["timeframe"])])

    aggregated = aggregate_strategy_summaries(results_list)

    # Strip raw closed_batches from saved JSON to keep file clean & readable, or keep summary-only
    for r in results_list:
        r.pop("closed_batches", None)

    payload = {
        "stage": "Stage 1 - Baseline 1-Year Audit (Untouched Rules)",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "window": {"start": WINDOW_START, "end": WINDOW_END},
        "is_window": {"start": IS_START, "end": IS_END},
        "oos_window": {"start": OOS_START, "end": OOS_END},
        "simulation_settings": {
            "initial_balance": INITIAL_BALANCE,
            "use_dynamic_risk_sizing": True,
            "dynamic_risk_pct": 1.0,
            "max_dollar_risk": 100.0,
            "max_daily_loss_pct": 0.0,
            "worst_case_sl_first": True,
            "news_filter_enabled": True,
            "max_consecutive_sl_per_strategy_day": 3,
            "spread_model": "broker",
        },
        "runs": results_list,
        "aggregated": aggregated,
        "total_elapsed_sec": round(time.time() - t_start, 2),
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    logger.info("Saved Stage 1 report to %s (total %.1fs)", OUTPUT_PATH, payload["total_elapsed_sec"])


if __name__ == "__main__":
    main()
