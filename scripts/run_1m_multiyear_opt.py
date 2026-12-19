"""
Stage 1: Baseline 1-Year Audit for 6 1m Micro-Scalping Strategies
=================================================================
- Uses cached Exness MT5 Parquet feeds via `scripts/cache_mt5_micro_data.py`
  (`load_cached_mt5_data`) for 1m, 5m, 15m, and 1h with 7-day warmup before 2025-12-18.
- Patches `MT5BacktestEngine.save_results` to a no-op and sets `skip_state_save=True`
  so `.backtest_engine_state.json` is never mutated.
- Runs each (strategy, symbol) pair cleanly isolated on `1m` TF under untouched
  current rules + mandatory Stage 1 simulation settings.
- Computes 1-Year summary, In-Sample (2025-12-18..2026-08-17) vs Out-of-Sample
  (2026-08-18..2026-12-18) split, and full Month-by-Month breakdown.
- Saves results to `reports/opt_1m_multiyear.json`.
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
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

# Never mutate .backtest_engine_state.json
MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)

WARMUP_START = datetime(2025, 12, 11, 0, 0, tzinfo=timezone.utc)
SIM_START_ISO = "2025-12-18T00:00:00+00:00"
SIM_START_TS = pd.Timestamp("2025-12-18 00:00:00+00:00")
IS_END_TS = pd.Timestamp("2026-08-17 23:59:59+00:00")
OOS_START_TS = pd.Timestamp("2026-08-18 00:00:00+00:00")
END_DT = datetime(2026, 12, 18, 23, 59, 59, tzinfo=timezone.utc)

INITIAL_BALANCE = 10000.0

STRATEGY_PAIRS: List[Tuple[str, str]] = [
    ("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD"),
    ("BOOK_1M_PATS_H2L2_SCALPER", "BTC/USD"),
    ("BOOK_1M_TURTLE_SOUP_SWEEP", "BTC/USD"),
    ("BOOK_1M_TURTLE_SOUP_SWEEP", "XAU/USD"),
    ("BOOK_1M_TURTLE_SOUP_SWEEP", "GBP/USD"),
    ("QUANT_1M_VWAP_ZSCORE_SNAPBACK", "XAU/USD"),
    ("QUANT_1M_VWAP_ZSCORE_SNAPBACK", "EUR/USD"),
    ("QUANT_1M_VWAP_ZSCORE_SNAPBACK", "GBP/USD"),
    ("CONNORS_1M_MICRO_DIP_SNIPER", "BTC/USD"),
    ("CONNORS_1M_MICRO_DIP_SNIPER", "XAU/USD"),
    ("CONNORS_1M_MICRO_DIP_SNIPER", "EUR/USD"),
    ("CONNORS_1M_MICRO_DIP_SNIPER", "GBP/USD"),
    ("GOLD_1M_IMPULSE_PULLBACK_SNIPER", "XAU/USD"),
    ("QUANT_1M_SQUEEZE_EXPLOSION", "BTC/USD"),
]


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
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "wr_pct": 0.0,
            "pf": 0.0,
            "net_pnl": 0.0,
            "max_dd_pct": 0.0,
            "biggest_sl": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "expectancy": 0.0,
        }

    pnls = [float(b.get("profit", 0.0)) for b in trades_list]
    win_pnls = [p for p in pnls if p > 0.0]
    loss_pnls = [p for p in pnls if p < 0.0]
    wins = len(win_pnls)
    losses = len(loss_pnls)
    gp = sum(win_pnls)
    gl = sum(abs(p) for p in loss_pnls)
    pf = round(gp / gl, 2) if gl > 0 else (99.99 if gp > 0 else 0.0)
    wr_pct = round(100.0 * wins / n, 1)
    net_pnl = round(sum(pnls), 2)
    biggest_sl = round(min(pnls), 2) if min(pnls) < 0 else 0.0

    # Reconstruct closed-trade equity curve for Max DD %
    bal = start_balance
    peak = start_balance
    max_dd_pct = 0.0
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
        "wins": wins,
        "losses": losses,
        "wr_pct": wr_pct,
        "pf": pf,
        "net_pnl": net_pnl,
        "max_dd_pct": round(max_dd_pct, 2),
        "biggest_sl": biggest_sl,
        "avg_win": round(gp / wins, 2) if wins > 0 else 0.0,
        "avg_loss": round(-gl / losses, 2) if losses > 0 else 0.0,
        "expectancy": round(net_pnl / n, 2),
    }


def _trade_close_ts(b: Dict[str, Any]) -> pd.Timestamp:
    ts = pd.Timestamp(b.get("closed_at") or b.get("executed_at"))
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    return ts


def _run_pair(task: Tuple[str, str]) -> Dict[str, Any]:
    MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)
    strat, sym = task
    t0 = time.time()

    preloaded = _load_symbol_feeds(sym)
    df1 = preloaded["data_feeds"][sym]["1m"]
    first_ts = str(df1["timestamp"].iloc[0])
    last_ts = str(df1["timestamp"].iloc[-1])

    cfg = MT5BacktestEngine.load_settings()
    cfg.update({
        "selected_symbols": [sym],
        "timeframes": ["1m"],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, "1m"]]},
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

    eng = MT5BacktestEngine()
    res = eng.run_backtest(settings=cfg)
    elapsed = round(time.time() - t0, 1)

    closed = res.get("closed_batches", [])
    # Sort chronologically by close time
    closed_sorted = sorted(closed, key=_trade_close_ts)

    # Full 1-Year metrics (use engine's mark-to-market max_drawdown_pct & net_profit)
    overall = _compute_subset_metrics(closed_sorted, INITIAL_BALANCE)
    overall["engine_net_profit"] = round(float(res.get("net_profit", overall["net_pnl"])), 2)
    overall["engine_max_dd_pct"] = round(float(res.get("max_drawdown_pct", overall["max_dd_pct"])), 2)
    overall["max_cons_losses"] = int(res.get("max_cons_losses", 0))
    overall["daily_3sl_lockouts"] = int((res.get("strategy_daily_sl_lockouts_triggered") or {}).get(strat, 0))
    overall["daily_3sl_signals_blocked"] = int((res.get("strategy_daily_sl_signals_blocked") or {}).get(strat, 0))
    overall["daily_cb_triggered_days"] = len(res.get("daily_cb_triggered_days") or [])

    # Exit reason breakdown & hold duration
    tp_c = sl_c = ts_c = 0
    holds: List[float] = []
    for b in closed_sorted:
        er = str(b.get("exit_reason", "")).upper()
        if "TP" in er:
            tp_c += 1
        elif "SL" in er:
            sl_c += 1
        elif "TIME_STOP" in er or "END_OF_TEST" in er:
            ts_c += 1
        try:
            t_in = pd.Timestamp(b.get("executed_at"))
            t_out = pd.Timestamp(b.get("closed_at"))
            holds.append(max(0.0, (t_out - t_in).total_seconds() / 60.0))
        except Exception:
            pass
    overall["tp_exits"] = tp_c
    overall["sl_exits"] = sl_c
    overall["time_stop_exits"] = ts_c
    overall["avg_hold_min"] = round(sum(holds) / len(holds), 1) if holds else 0.0

    # IS vs OOS split (based on trade entry/execution timestamp)
    is_trades: List[Dict[str, Any]] = []
    oos_trades: List[Dict[str, Any]] = []
    for b in closed_sorted:
        t_ex = pd.Timestamp(b.get("executed_at"))
        if t_ex.tzinfo is None:
            t_ex = t_ex.tz_localize("UTC")
        else:
            t_ex = t_ex.tz_convert("UTC")
        if t_ex <= IS_END_TS:
            is_trades.append(b)
        else:
            oos_trades.append(b)

    is_metrics = _compute_subset_metrics(is_trades, INITIAL_BALANCE)
    is_end_bal = INITIAL_BALANCE + is_metrics["net_pnl"]
    oos_metrics = _compute_subset_metrics(oos_trades, max(is_end_bal, 100.0))

    # Month-by-Month table (2025-12 .. 2026-12)
    months_order = [
        "2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05",
        "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12",
    ]
    by_month: Dict[str, List[Dict[str, Any]]] = {m: [] for m in months_order}
    for b in closed_sorted:
        mk = _trade_close_ts(b).strftime("%Y-%m")
        if mk not in by_month:
            by_month[mk] = []
        by_month[mk].append(b)

    monthly_table: Dict[str, Dict[str, Any]] = {}
    running_bal = INITIAL_BALANCE
    prof_months = 0
    active_months = 0
    for mk in sorted(by_month.keys()):
        m_trades = by_month[mk]
        mm = _compute_subset_metrics(m_trades, max(running_bal, 100.0))
        running_bal += mm["net_pnl"]
        monthly_table[mk] = mm
        if mm["trades"] > 0:
            active_months += 1
            if mm["net_pnl"] > 0:
                prof_months += 1

    overall["profitable_months"] = f"{prof_months}/{active_months}"

    return {
        "strategy": strat,
        "symbol": sym,
        "elapsed_sec": elapsed,
        "bars_1m": int(len(df1)),
        "data_range": f"{first_ts} -> {last_ts}",
        "overall": overall,
        "in_sample": is_metrics,
        "out_of_sample": oos_metrics,
        "monthly": monthly_table,
    }


def main() -> None:
    t_all = time.time()
    print(f"Starting Stage 1 (Baseline 1-Year Audit) across {len(STRATEGY_PAIRS)} (strategy, symbol) pairs...")
    results: List[Dict[str, Any]] = []

    with ProcessPoolExecutor(max_workers=5) as ex:
        fut_map = {ex.submit(_run_pair, pair): pair for pair in STRATEGY_PAIRS}
        for fut in as_completed(fut_map):
            pair = fut_map[fut]
            res = fut.result()
            results.append(res)
            ov = res["overall"]
            print(
                f"  [DONE {res['elapsed_sec']:5.1f}s] {res['strategy']:32s} | {res['symbol']:7s} | "
                f"Trades={ov['trades']:4d} | WR={ov['wr_pct']:5.1f}% | PF={ov['pf']:5.2f} | "
                f"Net=${ov['engine_net_profit']:8.2f} | DD={ov['engine_max_dd_pct']:5.2f}% | "
                f"BigSL=${ov['biggest_sl']:7.2f} | 3SL_Lock={ov['daily_3sl_lockouts']} (blk={ov['daily_3sl_signals_blocked']})"
            )

    # Sort back into canonical order
    order_idx = {pair: i for i, pair in enumerate(STRATEGY_PAIRS)}
    results.sort(key=lambda r: order_idx[(r["strategy"], r["symbol"])])

    os.makedirs(ROOT_DIR / "reports", exist_ok=True)
    out_path = ROOT_DIR / "reports" / "opt_1m_multiyear.json"
    payload = {
        "stage": "Stage 1 - Baseline 1-Year Audit",
        "window": "2025-12-18 to 2026-12-18",
        "in_sample": "2025-12-18 to 2026-08-17",
        "out_of_sample": "2026-08-18 to 2026-12-18",
        "settings": {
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
        "total_elapsed_sec": round(time.time() - t_all, 1),
        "results": results,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"\nSaved Stage 1 report to {out_path} in {payload['total_elapsed_sec']}s.")


if __name__ == "__main__":
    main()
