"""Worker 2 (improver) — Focused In-Sample Y1-Y2 Backtest Runner.

Calls ONLY MT5BacktestEngine.run_backtest() on real cached Exness MT5 data
for In-Sample Years 1-2 (2023-12-18 to 2025-12-18) under BOTH S2_STD_FRICTION
and S3_RAW_FRICTION. Blind Year 3 (2025-12-19..2026-12-18) is NEVER touched.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

# Prevent overwriting live backtest state
MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)

RAW_SPREAD_MAP = {
    "BTC/USD": 1.50,
    "XAU/USD": 0.12,
    "EUR/USD": 0.00002,
    "GBP/USD": 0.00004,
    "USD/JPY": 0.003,
}
RAW_COMM_MAP = {
    "BTC/USD": 4.00,
    "XAU/USD": 7.00,
    "EUR/USD": 7.00,
    "GBP/USD": 7.00,
    "USD/JPY": 7.00,
}
STD_FALLBACK = {
    "BTC/USD": 6.40,
    "XAU/USD": 0.24,
    "EUR/USD": 0.00010,
    "GBP/USD": 0.00012,
    "USD/JPY": 0.012,
}

START_D = "2023-12-18"
END_D = "2025-12-18"


def apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD_MAP[sym])
    elif scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_FALLBACK[sym]) * 1.35
    return out


def load_feeds(sym: str, exec_tf: str, d0: datetime, d1: datetime, scenario: str) -> Dict[str, Any]:
    feeds: Dict[str, Dict[str, pd.DataFrame]] = {sym: {}}
    tfs = list(dict.fromkeys([exec_tf, "5m", "15m", "1h"]))
    sp_med = float(RAW_SPREAD_MAP[sym])
    for tf in tfs:
        df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
        if df is not None and len(df) > 0:
            df = apply_friction(df, sym, scenario)
            df.attrs["symbol"] = sym
            feeds[sym][tf] = df
            if tf == exec_tf:
                sp_med = float(df["spread_price"].median())
    return {
        "data_feeds": feeds,
        "broker_symbols": {sym: sym.replace("/", "") + "m"},
        "spread_maps": {sym: sp_med},
    }


def compute_metrics(trades: List[Dict[str, Any]], initial_balance: float = 10000.0) -> Dict[str, Any]:
    if not trades:
        return {
            "t": 0, "t_mo": 0.0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0,
            "gw": 0, "tw": 0, "gw_pct": 0.0, "gm": 0, "tm": 0, "gm_pct": 0.0,
            "worst_w": 0.0, "worst_m": 0.0, "avg_win": 0.0, "avg_loss": 0.0,
        }
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins_l = [float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0.05]
    loss_l = [float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) < -0.05]
    gp = sum(wins_l)
    gl = sum(abs(x) for x in loss_l)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    eq, pk, max_dd = initial_balance, initial_balance, 0.0
    monthly: Dict[str, float] = {}
    weekly: Dict[str, float] = {}
    for b in st:
        p = float(b.get("profit", 0.0))
        eq += p
        if eq > pk:
            pk = eq
        dd = ((pk - eq) / pk * 100.0) if pk > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
        dt_s = str(b.get("closed_at") or b.get("executed_at") or "")
        if len(dt_s) >= 10:
            monthly[dt_s[:7]] = monthly.get(dt_s[:7], 0.0) + p
            try:
                iso = datetime.fromisoformat(dt_s[:10]).isocalendar()
                wk = f"{iso[0]}-W{iso[1]:02d}"
                weekly[wk] = weekly.get(wk, 0.0) + p
            except Exception:
                pass
    m_vals = list(monthly.values())
    w_vals = list(weekly.values())
    gm = sum(1 for v in m_vals if v > 0)
    gw = sum(1 for v in w_vals if v > 0)
    return {
        "t": len(st),
        "t_mo": round(len(st) / max(len(m_vals), 1), 1),
        "wr": round(len(wins_l) / len(st) * 100.0, 1),
        "pf": pf,
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gw": gw, "tw": len(w_vals), "gw_pct": round(gw / max(len(w_vals), 1) * 100.0, 1),
        "gm": gm, "tm": len(m_vals), "gm_pct": round(gm / max(len(m_vals), 1) * 100.0, 1),
        "worst_w": round(min(w_vals), 2) if w_vals else 0.0,
        "worst_m": round(min(m_vals), 2) if m_vals else 0.0,
        "avg_win": round(gp / len(wins_l), 2) if wins_l else 0.0,
        "avg_loss": round(-gl / len(loss_l), 2) if loss_l else 0.0,
    }


def run_one(label: str, strat: str, sym: str, tf: str, ov: Dict[str, Any], scenario: str,
            start_d: str = START_D, end_d: str = END_D,
            feeds_cache: Dict[Any, Any] | None = None) -> Dict[str, Any]:
    t0 = time.time()
    d0 = datetime.strptime(start_d, "%Y-%m-%d").replace(tzinfo=timezone.utc) - pd.Timedelta(days=7)
    d1 = datetime.strptime(end_d, "%Y-%m-%d").replace(tzinfo=timezone.utc) + pd.Timedelta(days=1)
    fkey = (sym, tf, start_d, end_d, scenario)
    if feeds_cache is not None and fkey in feeds_cache:
        feeds = feeds_cache[fkey]
    else:
        feeds = load_feeds(sym, tf, d0, d1, scenario)
        if feeds_cache is not None:
            feeds_cache[fkey] = feeds

    comm_map = {sym: RAW_COMM_MAP[sym]} if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0
    cfg = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "symbol_strategy_overrides": {f"{sym}::{strat}": ov},
        "date_from": start_d,
        "date_to": end_d,
        "sim_start_utc": f"{start_d}T00:00:00+00:00",
        "initial_balance": 10000.0,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 2.0,
        "max_dollar_risk": 100.0,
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
        "skip_state_save": True,
        "preloaded_feeds": feeds,
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    y1 = [b for b in batches if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in batches if "2024-12-18" <= str(b.get("executed_at") or "")[:10] <= "2025-12-18"]
    elapsed = round(time.time() - t0, 1)
    out = {
        "label": label,
        "strategy": strat,
        "symbol": sym,
        "tf": tf,
        "scenario": scenario,
        "ov": ov,
        "elapsed_s": elapsed,
        "y1": compute_metrics(y1),
        "y2": compute_metrics(y2),
        "y12": compute_metrics(batches),
    }
    m = out["y12"]
    print(
        f"[{label} | {strat} {sym} {tf} | {scenario}] "
        f"T={m['t']} ({m['t_mo']}/mo) WR={m['wr']}% PF={m['pf']} Net=${m['net']:+,.2f} "
        f"DD={m['dd']}% GW={m['gw']}/{m['tw']} ({m['gw_pct']}%) GM={m['gm']}/{m['tm']} ({m['gm_pct']}%) "
        f"WW=${m['worst_w']:+,.0f} WM=${m['worst_m']:+,.0f} "
        f"[Y1:${out['y1']['net']:+,.0f}/PF{out['y1']['pf']} | Y2:${out['y2']['net']:+,.0f}/PF{out['y2']['pf']}] ({elapsed}s)",
        flush=True,
    )
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="JSON file with list of experiment dicts")
    parser.add_argument("--out", default="reports/swarm_improver_iterations.json")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        exps = json.load(f)

    feeds_cache: Dict[Any, Any] = {}
    existing: List[Dict[str, Any]] = []
    if os.path.exists(args.out):
        try:
            with open(args.out, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = []

    for exp in exps:
        scenarios = exp.get("scenarios", ["S2_STD_FRICTION", "S3_RAW_FRICTION"])
        for sc in scenarios:
            r = run_one(
                label=exp["label"],
                strat=exp["strategy"],
                sym=exp["symbol"],
                tf=exp["tf"],
                ov=exp.get("ov", {}),
                scenario=sc,
                start_d=exp.get("start_d", START_D),
                end_d=exp.get("end_d", END_D),
                feeds_cache=feeds_cache,
            )
            existing.append(r)
            os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2)


if __name__ == "__main__":
    main()
