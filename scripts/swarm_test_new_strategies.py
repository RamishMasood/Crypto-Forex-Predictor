"""Swarm R&D Runner — Test New Uncorrelated Scalping Strategies on In-Sample Years 1-2 ONLY.

Strictly calls MT5BacktestEngine().run_backtest() under BOTH S2_STD_FRICTION and S3_RAW_FRICTION.
NEVER touches Blind Year 3 (2025-12-19..2026-12-18).
Registers SWARM_STRATEGY_MAP in memory only (zero edits to production wiring).
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import load_cached_mt5_data
import src.engine.backtest_engine as be_mod
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.streamer_playbook import MasterStreamerPlaybook
from src.strategies.swarm_scalp_strategies import SWARM_SCALP_KEYS, SWARM_STRATEGY_MAP

SYMBOLS = ["XAU/USD", "BTC/USD", "EUR/USD", "GBP/USD", "USD/JPY"]
TIMEFRAMES = ["5m", "15m"]
SCENARIOS = ["S2_STD_FRICTION", "S3_RAW_FRICTION"]


def _register_in_memory() -> None:
    MasterStreamerPlaybook.STRATEGY_MAP.update(SWARM_STRATEGY_MAP)
    for k in SWARM_SCALP_KEYS:
        if k not in be_mod.MICRO_SCALP_KEYS:
            be_mod.MICRO_SCALP_KEYS.append(k)
        if k not in be_mod.AVAILABLE_STRATEGIES:
            be_mod.AVAILABLE_STRATEGIES[k] = SWARM_STRATEGY_MAP[k].NAME
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
    elif scenario == "S3_RAW_FRICTION":
        if "XAU" in sym:
            out["spread_price"] = 0.12
        elif "BTC" in sym:
            out["spread_price"] = 1.50
        elif "JPY" in sym:
            out["spread_price"] = 0.002
        else:
            out["spread_price"] = 0.00002
    return out


def _metrics(trades: List[Dict[str, Any]], initial_balance: float = 10000.0) -> Dict[str, Any]:
    if not trades:
        return {
            "t": 0, "tpm": 0.0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0,
            "gw": 0, "tw": 0, "gw_pct": 0.0, "worst_w": 0.0,
            "gm": 0, "tm": 0, "gm_pct": 0.0, "worst_m": 0.0,
        }
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = sum(1 for b in st if str(b.get("status", "")).upper() == "WIN" or float(b.get("profit", 0.0)) > 0.15)
    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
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
    gw = sum(1 for v in w_vals if v > 0)
    gm = sum(1 for v in m_vals if v > 0)
    return {
        "t": len(st),
        "tpm": round(len(st) / 24.0, 1),
        "wr": round(wins / len(st) * 100.0, 1),
        "pf": pf,
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gw": gw,
        "tw": len(w_vals),
        "gw_pct": round(gw / len(w_vals) * 100.0, 1) if w_vals else 0.0,
        "worst_w": round(min(w_vals), 2) if w_vals else 0.0,
        "gm": gm,
        "tm": len(m_vals),
        "gm_pct": round(gm / len(m_vals) * 100.0, 1) if m_vals else 0.0,
        "worst_m": round(min(m_vals), 2) if m_vals else 0.0,
    }


def _run_job(job: tuple) -> Dict[str, Any]:
    strat, sym, tf, scenario = job
    _register_in_memory()
    d0 = datetime(2023, 12, 11, tzinfo=timezone.utc)
    d1 = datetime(2025, 12, 17, 23, 59, tzinfo=timezone.utc)  # STRICT IN-SAMPLE Y1+Y2 ONLY

    feeds: Dict[str, Dict[str, pd.DataFrame]] = {sym: {}}
    need_tfs = list(dict.fromkeys([tf, "15m", "1h"]))
    for t in need_tfs:
        df = load_cached_mt5_data(sym, t, date_from=d0, date_to=d1)
        if df is not None and len(df) > 0:
            df = _apply_friction(df, sym, scenario)
            df.attrs["symbol"] = sym
            feeds[sym][t] = df

    if tf not in feeds[sym]:
        return {"strat": strat, "sym": sym, "tf": tf, "scenario": scenario, "error": "NO_DATA"}

    comm_map = {"XAU/USD": 7.0, "BTC/USD": 4.0, "EUR/USD": 7.0, "GBP/USD": 7.0, "USD/JPY": 7.0} if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0
    cfg = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "date_from": "2023-12-18",
        "date_to": "2025-12-17",
        "sim_start_utc": "2023-12-18T00:00:00+00:00",
        "initial_balance": 10000.0,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 2.0,
        "max_dollar_risk": 100.0,
        "max_daily_loss_pct": 3.0,
        "enforce_daily_cb_all_strategies": True,
        "max_consecutive_sl_per_strategy_day": 3,
        "max_active_batches": 3,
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
        "min_sl_spread_mult": 4.0,
        "preloaded_feeds": {
            "data_feeds": feeds,
            "broker_symbols": {sym: sym.replace("/", "") + "m"},
            "spread_maps": {sym: float(feeds[sym][tf]["spread_price"].median()) if "spread_price" in feeds[sym][tf].columns else 0.0},
        },
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    y1 = [b for b in batches if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in batches if "2024-12-18" <= str(b.get("executed_at") or "")[:10] <= "2025-12-18"]
    return {
        "strat": strat, "sym": sym, "tf": tf, "scenario": scenario,
        "y12": _metrics(batches),
        "y1": _metrics(y1),
        "y2": _metrics(y2),
    }


def main() -> None:
    cache_dir = ROOT_DIR / "data" / "mt5_cache"
    if not cache_dir.exists() or not any(cache_dir.glob("*.parquet")):
        print("NO_CACHE_DATA: data/mt5_cache/ has no parquet files yet.")
        sys.exit(2)

    strat_filter = os.environ.get("SWARM_STRATS", "").strip()
    strats = [s.strip() for s in strat_filter.split(",") if s.strip()] if strat_filter else list(SWARM_SCALP_KEYS)
    sym_filter = os.environ.get("SWARM_SYMS", "").strip()
    syms = [s.strip() for s in sym_filter.split(",") if s.strip()] if sym_filter else list(SYMBOLS)
    tf_filter = os.environ.get("SWARM_TFS", "").strip()
    tfs = [t.strip() for t in tf_filter.split(",") if t.strip()] if tf_filter else list(TIMEFRAMES)
    workers = int(os.environ.get("SWARM_WORKERS", "4"))

    jobs = [(st, sy, tf, sc) for st in strats for sy in syms for tf in tfs for sc in SCENARIOS]
    print(f"Running {len(jobs)} IS Y1-Y2 jobs across {workers} workers...")
    out_name = os.environ.get("SWARM_OUT", "swarm_new_strategies_is.json").strip()
    out_path = ROOT_DIR / "reports" / out_name
    out_path.parent.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []

    def _handle_result(r: Dict[str, Any]) -> None:
        results.append(r)
        if "error" in r:
            print(f"[ERR] {r['strat']} {r['sym']} {r['tf']} {r['scenario']}: {r['error']}", flush=True)
        else:
            m = r["y12"]
            print(
                f"[{r['scenario'][:2]}] {r['strat']:28s} {r['sym']:7s} {r['tf']:3s} | "
                f"T={m['t']:4d} ({m['tpm']:4.1f}/m) WR={m['wr']:5.1f}% PF={m['pf']:4.2f} "
                f"Net=${m['net']:9.2f} DD={m['dd']:5.2f}% GW={m['gw_pct']:5.1f}% GM={m['gm_pct']:5.1f}% "
                f"Y1=${r['y1']['net']:8.2f} Y2=${r['y2']['net']:8.2f}",
                flush=True,
            )
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)

    if workers <= 1:
        for j in jobs:
            _handle_result(_run_job(j))
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_run_job, j): j for j in jobs}
            for fut in as_completed(futs):
                _handle_result(fut.result())
    print(f"Saved {len(results)} results to {out_path}", flush=True)


if __name__ == "__main__":
    main()
