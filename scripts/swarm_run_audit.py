"""Worker 1 — Baseline & Granular Weekly/Monthly Forensic Auditor.

STRICT ANTI-CHEAT INVARIANTS:
- Executes EVERY backtest exclusively through MT5BacktestEngine.run_backtest().
- Uses ONLY real cached Exness MT5 historical Parquet data in data/mt5_cache/.
- STRICT In-Sample Discovery window: 2023-12-18 to 2025-12-18 (NO Year 3 tuning!).
- Evaluates under BOTH S2_STD_FRICTION and S3_RAW_FRICTION.
- Preserves worst_case_sl_first=True, news_filter_enabled=True,
  max_consecutive_sl_per_strategy_day=3, NO_EARLY_BE, and trade_geometry.py.
- Never mutates .backtest_engine_state.json or .autonomous_trader_settings.json.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.micro_scalp_strategies import MICRO_SCALP_METADATA

# Never mutate canonical backtest state file
MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)

IS_START = "2023-12-18"
IS_END = "2025-12-18"
WARMUP_DAYS = 7
INITIAL_BALANCE = 10000.0
MAX_DOLLAR_RISK = 100.0  # 1% of $10,000

RAW_SPREAD = {
    "XAU/USD": 0.12,
    "BTC/USD": 1.50,
    "EUR/USD": 0.00002,
    "GBP/USD": 0.00004,
    "USD/JPY": 0.003,
}
RAW_COMM = {
    "XAU/USD": 7.0,
    "BTC/USD": 4.0,
    "EUR/USD": 7.0,
    "GBP/USD": 7.0,
    "USD/JPY": 7.0,
}
STD_FALLBACK = {
    "XAU/USD": 0.24,
    "BTC/USD": 6.40,
    "EUR/USD": 0.00010,
    "GBP/USD": 0.00012,
    "USD/JPY": 0.012,
}

# Representative primary (symbol, tf) audit matrix covering EVERY existing scalping strategy
# on its native Exness symbol/timeframe within our 5-symbol cached universe.
AUDIT_MATRIX: List[Tuple[str, str, str, Dict[str, Any]]] = [
    # Core Limit & Pullback Scalpers
    ("M5_VWAP_PULLBACK_M1_LIMIT", "XAU/USD", "5m", {}),
    ("M5_VWAP_PULLBACK_M1_LIMIT", "BTC/USD", "5m", {}),
    ("M5_VWAP_PULLBACK_M1_LIMIT", "EUR/USD", "5m", {}),
    ("NEXT_CANDLE_MICRO_3M5M", "XAU/USD", "5m", {}),
    ("NEXT_CANDLE_MICRO_3M5M", "BTC/USD", "5m", {}),
    ("NEXT_CANDLE_MICRO_3M5M", "EUR/USD", "5m", {}),
    ("SWEEP_RECLAIM_LIMIT_3M5M", "XAU/USD", "5m", {}),
    ("SWEEP_RECLAIM_LIMIT_3M5M", "EUR/USD", "5m", {}),
    ("M5_RANGE_BB_RSI2_SNAPBACK", "EUR/USD", "5m", {}),
    ("M5_RANGE_BB_RSI2_SNAPBACK", "GBP/USD", "5m", {}),
    ("ASIAN_NIGHT_REVERSION_5M", "EUR/USD", "5m", {}),
    ("ASIAN_NIGHT_REVERSION_5M", "GBP/USD", "5m", {}),
    ("ORB_BREAK_RETEST_LIMIT_5M", "XAU/USD", "5m", {}),
    ("H1_M5_EMA_STOPLIMIT_1TO1", "XAU/USD", "5m", {}),
    ("M5_BB_KC_SQUEEZE_INSIDE", "BTC/USD", "5m", {}),
    ("CONNORS_MULTI_BAR_RSI2_5M", "XAU/USD", "5m", {}),
    # Suite 6
    ("APEX_VWAP_MICRO_PULLBACK", "XAU/USD", "5m", {}),
    ("GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", "XAU/USD", "5m", {}),
    ("CRYPTO_VOLATILITY_SQUEEZE_IGNITION", "BTC/USD", "5m", {}),
    ("FOREX_MEANREVERSION_BANDSNAP", "EUR/USD", "5m", {}),
    ("SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m", {}),
    ("SESSION_MICRO_ORB_BREAKOUT", "EUR/USD", "5m", {}),
    ("VELOCITY_EMA_RIBBON_SCALPER", "XAU/USD", "5m", {}),
    # 1m High-WR / Momentum / Book Scalpers
    ("QUANT_1M_VWAP_ZSCORE_SNAPBACK", "XAU/USD", "1m", {}),
    ("CONNORS_1M_MICRO_DIP_SNIPER", "XAU/USD", "1m", {}),
    ("GOLD_1M_IMPULSE_PULLBACK_SNIPER", "XAU/USD", "1m", {}),
    ("QUANT_1M_SQUEEZE_EXPLOSION", "BTC/USD", "1m", {}),
    ("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD", "1m", {}),
    ("BOOK_1M_TURTLE_SOUP_SWEEP", "XAU/USD", "1m", {}),
    # Sniper Strategy Key
    ("SNIPER_LIQUIDITY_BOS_FVG", "XAU/USD", "5m", {}),
    ("SNIPER_LIQUIDITY_BOS_FVG", "EUR/USD", "5m", {}),
]


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD[sym])
    elif scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_FALLBACK[sym]) * 1.35
    return out


def _load_feeds(sym: str, exec_tf: str, start_d: str, end_d: str, scenario: str) -> Dict[str, Any]:
    d0 = datetime.strptime(start_d, "%Y-%m-%d").replace(tzinfo=timezone.utc) - pd.Timedelta(days=WARMUP_DAYS)
    d1 = datetime.strptime(end_d, "%Y-%m-%d").replace(tzinfo=timezone.utc) + pd.Timedelta(days=1)
    tfs = sorted(set([exec_tf, "5m", "15m", "1h"]))
    feeds: Dict[str, Dict[str, pd.DataFrame]] = {sym: {}}
    sp_med = float(RAW_SPREAD[sym])
    for tf in tfs:
        df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
        if df is not None and len(df) > 0:
            df = _apply_friction(df, sym, scenario)
            df.attrs["symbol"] = sym
            feeds[sym][tf] = df
            if tf == exec_tf and "spread_price" in df.columns:
                sp_med = float(df["spread_price"].median())
    return {
        "data_feeds": feeds,
        "broker_symbols": {sym: sym.replace("/", "") + "m"},
        "spread_maps": {sym: sp_med},
    }


def _session_bucket(hour: int) -> str:
    if 0 <= hour < 7:
        return "ASIAN_00_06"
    if 7 <= hour < 12:
        return "LONDON_07_11"
    if 12 <= hour < 17:
        return "NY_OVERLAP_12_16"
    if 17 <= hour < 21:
        return "NY_LATE_17_20"
    return "ROLLOVER_21_23"


def _compute_granular_metrics(trades: List[Dict[str, Any]], initial_balance: float = INITIAL_BALANCE) -> Dict[str, Any]:
    if not trades:
        return {
            "summary": {
                "trades": 0, "trades_per_month": 0.0, "wr_pct": 0.0, "pf": 0.0,
                "net_pnl": 0.0, "avg_pnl": 0.0, "max_dd_pct": 0.0,
                "green_weeks": 0, "total_weeks": 0, "green_weeks_pct": 0.0, "worst_week": 0.0,
                "green_months": 0, "total_months": 0, "green_months_pct": 0.0, "worst_month": 0.0,
                "max_losing_week_streak": 0, "max_losing_month_streak": 0,
            },
            "yearly": {},
            "monthly": {},
            "weekly": {},
            "session_buckets": {},
            "failure_clusters": {},
            "worst_5_weeks": [],
        }

    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = 0
    gp = 0.0
    gl = 0.0
    net = 0.0
    eq = initial_balance
    pk = initial_balance
    max_dd = 0.0

    weekly = defaultdict(lambda: {"trades": 0, "wins": 0, "gp": 0.0, "gl": 0.0, "net": 0.0})
    monthly = defaultdict(lambda: {"trades": 0, "wins": 0, "gp": 0.0, "gl": 0.0, "net": 0.0})
    yearly = defaultdict(lambda: {"trades": 0, "wins": 0, "gp": 0.0, "gl": 0.0, "net": 0.0})
    sess_b = defaultdict(lambda: {"trades": 0, "wins": 0, "net": 0.0})
    clusters = defaultdict(int)
    losing_week_reasons = defaultdict(lambda: defaultdict(int))

    for b in st:
        p = float(b.get("profit", 0.0))
        is_win = str(b.get("status", "")).upper() == "WIN" or p > 0.15
        if is_win:
            wins += 1
        if p > 0:
            gp += p
        elif p < 0:
            gl += abs(p)
        net += p
        eq += p
        if eq > pk:
            pk = eq
        dd = ((pk - eq) / pk * 100.0) if pk > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

        exec_s = str(b.get("executed_at") or b.get("closed_at") or "")
        close_s = str(b.get("closed_at") or exec_s)
        d_key = exec_s[:10]
        m_key = close_s[:7]
        if "2023-12-18" <= d_key < "2024-12-18":
            y_key = "Y1_2024"
        elif "2024-12-18" <= d_key < "2025-12-19":
            y_key = "Y2_2025"
        else:
            y_key = "OTHER"

        try:
            dt_e = pd.to_datetime(exec_s, utc=True)
            iso = dt_e.isocalendar()
            w_key = f"{iso[0]}-W{iso[1]:02d}"
            sb = _session_bucket(int(dt_e.hour))
            hold_min = (pd.to_datetime(close_s, utc=True) - dt_e).total_seconds() / 60.0
        except Exception:
            w_key = "UNKNOWN"
            sb = "UNKNOWN"
            hold_min = -1.0

        for bucket_map, bk in ((weekly, w_key), (monthly, m_key), (yearly, y_key)):
            rec = bucket_map[bk]
            rec["trades"] += 1
            if is_win:
                rec["wins"] += 1
            if p > 0:
                rec["gp"] += p
            elif p < 0:
                rec["gl"] += abs(p)
            rec["net"] += p

        sr = sess_b[sb]
        sr["trades"] += 1
        if is_win:
            sr["wins"] += 1
        sr["net"] += p

        # Failure cluster heuristics on losing trades (observable fields only)
        if p < 0:
            tags = []
            if sb in ("ASIAN_00_06", "ROLLOVER_21_23"):
                tags.append("asian_or_rollover_spread")
            if 0 <= hold_min <= 10.0:
                tags.append("fast_stopout_whipsaw")
            entry_p = float(b.get("entry_price") or 0.0)
            sl_p = float(b.get("sl_price") or b.get("initial_sl") or 0.0)
            sp_p = float(b.get("spread_price") or b.get("entry_spread") or 0.0)
            if entry_p > 0 and sl_p > 0 and sp_p > 0:
                sl_dist = abs(entry_p - sl_p)
                if sl_dist > 0 and (sl_dist < 6.0 * sp_p or sp_p / sl_dist > 0.15):
                    tags.append("thin_sl_vs_spread")
            reason_s = str(b.get("close_reason") or b.get("exit_reason") or "").upper()
            if "TIME" in reason_s:
                tags.append("time_stop_chop")
            if "NEWS" in reason_s:
                tags.append("news_whipsaw")
            if not tags:
                tags.append("trend_or_regime_stop")
            for tg in tags:
                clusters[tg] += 1
                losing_week_reasons[w_key][tg] += 1

    def _finalize_bucket(bm: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        out = {}
        for k in sorted(bm):
            r = bm[k]
            pf = round(r["gp"] / r["gl"], 2) if r["gl"] > 0 else (99.9 if r["gp"] > 0 else 0.0)
            out[k] = {
                "trades": r["trades"],
                "wr_pct": round(r["wins"] / r["trades"] * 100.0, 1) if r["trades"] else 0.0,
                "pf": pf,
                "net_pnl": round(r["net"], 2),
            }
        return out

    w_out = _finalize_bucket(weekly)
    m_out = _finalize_bucket(monthly)
    y_out = _finalize_bucket(yearly)

    w_vals = [w_out[k]["net_pnl"] for k in sorted(w_out)]
    m_vals = [m_out[k]["net_pnl"] for k in sorted(m_out)]
    green_w = sum(1 for v in w_vals if v > 0)
    green_m = sum(1 for v in m_vals if v > 0)

    def _max_loss_streak(vals: List[float]) -> int:
        cur = mx = 0
        for v in vals:
            if v < 0:
                cur += 1
                mx = max(mx, cur)
            else:
                cur = 0
        return mx

    worst_weeks = sorted(
        [
            {
                "week": wk,
                "net_pnl": w_out[wk]["net_pnl"],
                "trades": w_out[wk]["trades"],
                "wr_pct": w_out[wk]["wr_pct"],
                "top_reasons": dict(sorted(losing_week_reasons[wk].items(), key=lambda x: -x[1])[:3]),
            }
            for wk in w_out if w_out[wk]["net_pnl"] < 0
        ],
        key=lambda x: x["net_pnl"],
    )[:5]

    pf_all = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    return {
        "summary": {
            "trades": len(st),
            "trades_per_month": round(len(st) / max(len(m_vals), 1), 1),
            "wr_pct": round(wins / len(st) * 100.0, 1),
            "pf": pf_all,
            "net_pnl": round(net, 2),
            "avg_pnl": round(net / len(st), 2),
            "max_dd_pct": round(max_dd, 2),
            "green_weeks": green_w,
            "total_weeks": len(w_vals),
            "green_weeks_pct": round(green_w / len(w_vals) * 100.0, 1) if w_vals else 0.0,
            "worst_week": round(min(w_vals), 2) if w_vals else 0.0,
            "green_months": green_m,
            "total_months": len(m_vals),
            "green_months_pct": round(green_m / len(m_vals) * 100.0, 1) if m_vals else 0.0,
            "worst_month": round(min(m_vals), 2) if m_vals else 0.0,
            "max_losing_week_streak": _max_loss_streak(w_vals),
            "max_losing_month_streak": _max_loss_streak(m_vals),
        },
        "yearly": y_out,
        "monthly": m_out,
        "weekly": w_out,
        "session_buckets": {
            k: {
                "trades": v["trades"],
                "wr_pct": round(v["wins"] / v["trades"] * 100.0, 1) if v["trades"] else 0.0,
                "net_pnl": round(v["net"], 2),
            }
            for k, v in sorted(sess_b.items())
        },
        "failure_clusters": dict(sorted(clusters.items(), key=lambda x: -x[1])),
        "worst_5_weeks": worst_weeks,
    }


def _run_one(task: Tuple[str, str, str, Dict[str, Any], str]) -> Dict[str, Any]:
    strat, sym, tf, ov, scenario = task
    t0 = time.time()
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    feeds = _load_feeds(sym, tf, IS_START, IS_END, scenario)
    comm_map = {sym: RAW_COMM[sym]} if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0

    cfg = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "symbol_strategy_overrides": {f"{sym}::{strat}": ov} if ov else {},
        "date_from": IS_START,
        "date_to": IS_END,
        "sim_start_utc": f"{IS_START}T00:00:00+00:00",
        "initial_balance": INITIAL_BALANCE,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 2.0,
        "max_dollar_risk": MAX_DOLLAR_RISK,
        "max_daily_loss_pct": 3.0,
        "enforce_daily_cb_all_strategies": True,
        "max_consecutive_sl_per_strategy_day": 3,
        "max_active_batches": 5,
        "max_micro_concurrent": 3,
        "max_open_per_symbol": 1,
        "worst_case_sl_first": True,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "smart_solution_enabled": False,
        "spread_model": "broker",
        "slippage_pips": slip,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "preloaded_feeds": feeds,
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    metrics = _compute_granular_metrics(batches, initial_balance=INITIAL_BALANCE)
    elapsed = round(time.time() - t0, 1)
    return {
        "id": f"{strat}::{sym}::{tf}",
        "strategy": strat,
        "symbol": sym,
        "tf": tf,
        "scenario": scenario,
        "elapsed_sec": elapsed,
        "engine_dd_pct": round(float(res.get("max_drawdown_pct", 0.0)), 2),
        "metrics": metrics,
    }


def _save_payload(out_path: str, results_map: Dict[str, Dict[str, Any]], matrix: List[Tuple[str, str, str, Dict[str, Any]]], t_start: float) -> None:
    comparison = []
    unique_ids = sorted(set(f"{s}::{sym}::{tf}" for s, sym, tf, _ in matrix))
    for uid in unique_ids:
        s2 = results_map.get(f"{uid}::S2_STD_FRICTION")
        s3 = results_map.get(f"{uid}::S3_RAW_FRICTION")
        if s2 and s3:
            m2 = s2["metrics"]["summary"]
            m3 = s3["metrics"]["summary"]
            comparison.append({
                "id": uid,
                "s2_net": m2["net_pnl"], "s2_pf": m2["pf"], "s2_wr": m2["wr_pct"], "s2_trades": m2["trades"], "s2_gw_pct": m2["green_weeks_pct"], "s2_gm_pct": m2["green_months_pct"], "s2_dd": m2["max_dd_pct"], "s2_worst_wk": m2["worst_week"], "s2_worst_mo": m2["worst_month"],
                "s3_net": m3["net_pnl"], "s3_pf": m3["pf"], "s3_wr": m3["wr_pct"], "s3_trades": m3["trades"], "s3_gw_pct": m3["green_weeks_pct"], "s3_gm_pct": m3["green_months_pct"], "s3_dd": m3["max_dd_pct"], "s3_worst_wk": m3["worst_week"], "s3_worst_mo": m3["worst_month"],
                "friction_drag_net_s3_minus_s2": round(m3["net_pnl"] - m2["net_pnl"], 2),
                "pf_delta_s3_minus_s2": round(m3["pf"] - m2["pf"], 2),
            })
    comparison.sort(key=lambda x: (-x["s2_pf"], -x["s2_net"]))

    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "window": {"start": IS_START, "end": IS_END, "split": "IN_SAMPLE_YEARS_1_2"},
        "config": {
            "initial_balance": INITIAL_BALANCE,
            "max_dollar_risk": MAX_DOLLAR_RISK,
            "worst_case_sl_first": True,
            "news_filter_enabled": True,
            "max_consecutive_sl_per_strategy_day": 3,
            "enforce_daily_cb_all_strategies": True,
            "max_daily_loss_pct": 3.0,
            "scenarios": {
                "S2_STD_FRICTION": {"spread_mult": 1.35, "slippage_pips": 6.0, "commission_by_symbol": {}},
                "S3_RAW_FRICTION": {"raw_spread": RAW_SPREAD, "slippage_pips": 2.0, "commission_by_symbol": RAW_COMM},
            },
        },
        "total_elapsed_sec": round(time.time() - t_start, 1),
        "ranked_comparison": comparison,
        "runs": results_map,
    }
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--out", type=str, default="reports/swarm_baseline_audit.json")
    parser.add_argument("--scenarios", nargs="+", default=["S2_STD_FRICTION", "S3_RAW_FRICTION"])
    parser.add_argument("--mode", choices=["core", "all", "resume"], default="core")
    args = parser.parse_args()

    core_strats = {
        "M5_VWAP_PULLBACK_M1_LIMIT",
        "NEXT_CANDLE_MICRO_3M5M",
        "SWEEP_RECLAIM_LIMIT_3M5M",
        "M5_RANGE_BB_RSI2_SNAPBACK",
        "CRYPTO_VOLATILITY_SQUEEZE_IGNITION",
        "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER",
        "BOOK_1M_PATS_H2L2_SCALPER",
        "BOOK_1M_TURTLE_SOUP_SWEEP",
        "SESSION_MICRO_ORB_BREAKOUT",
    }
    if args.mode == "core":
        matrix = [m for m in AUDIT_MATRIX if m[0] in core_strats and m[1] in ("XAU/USD", "BTC/USD", "EUR/USD")][:12]
    else:
        matrix = list(AUDIT_MATRIX)

    # Load existing partial results if resuming
    results_map: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(args.out):
        try:
            with open(args.out, "r", encoding="utf-8") as f:
                results_map = json.load(f).get("runs", {}) or {}
        except Exception:
            results_map = {}

    tasks = []
    for strat, sym, tf, ov in matrix:
        for sc in args.scenarios:
            k = f"{strat}::{sym}::{tf}::{sc}"
            if k not in results_map:
                tasks.append((strat, sym, tf, ov, sc))

    print(f"Running {len(tasks)} In-Sample (Y1-Y2 {IS_START}..{IS_END}) baseline audits with {args.workers} workers (cached={len(results_map)})...", flush=True)
    t_start = time.time()

    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_run_one, t): t for t in tasks}
        done_n = 0
        for fut in as_completed(futs):
            done_n += 1
            t = futs[fut]
            try:
                r = fut.result()
                key = f"{r['id']}::{r['scenario']}"
                results_map[key] = r
                _save_payload(args.out, results_map, AUDIT_MATRIX, t_start)
                s = r["metrics"]["summary"]
                print(
                    f"[{done_n:2d}/{len(tasks)}] {r['id']:48s} | {r['scenario']:15s} | "
                    f"T={s['trades']:4d} | WR={s['wr_pct']:5.1f}% | PF={s['pf']:4.2f} | "
                    f"Net=${s['net_pnl']:9.2f} | DD={s['max_dd_pct']:5.1f}% | "
                    f"GW={s['green_weeks_pct']:5.1f}% | GM={s['green_months_pct']:5.1f}% | {r['elapsed_sec']}s",
                    flush=True,
                )
            except Exception as exc:
                print(f"[{done_n:2d}/{len(tasks)}] ERROR {t[0]}::{t[1]}::{t[2]}::{t[4]} -> {exc}", flush=True)

    _save_payload(args.out, results_map, AUDIT_MATRIX, t_start)
    print(f"SAVED {args.out} in {round(time.time() - t_start, 1)}s", flush=True)


if __name__ == "__main__":
    main()
