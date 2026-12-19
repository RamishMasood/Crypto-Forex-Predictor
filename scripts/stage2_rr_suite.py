"""Stage 2 & Stage 3 — Dedicated 1:1 / 1:1.5 Quick-Scalping Suite Walk-Forward Runner.

Strict Anti-Overfitting Protocol:
  - Stage 2 (`--mode y12`): Screen ALL 5 strategies x (1:1.0, 1:1.5) R:R x (BTC, XAU, EUR, GBP, USDJPY)
    on `Y1+Y2` (2023-12-18..2025-12-17) ONLY under `S3_RAW_FRICTION` & `S2_STD_FRICTION`
    (keeping `Year 3` 100% untouched!).
  - Stage 3 (`--mode y3_verify`): Freeze surviving Y1+Y2 winners (Y1>0, Y2>0, PF>=1.15) with ZERO
    re-tuning and test on untouched `Y3` (2025-12-18..2026-12-18) + Combined 3Y + Portfolios A & B.
"""
import argparse
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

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


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD_MAP[sym])
    elif scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_FALLBACK[sym]) * 1.35
    return out


def _metrics_full(trades, initial_balance=10000.0):
    if not trades:
        return {"t": 0, "t_d": 0.0, "t_wk": 0.0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0, "gm": 0, "tm": 0, "gw": 0, "tw": 0, "worst_m": 0.0, "worst_w": 0.0}
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = sum(1 for b in st if str(b.get("status", "")).upper() == "WIN" or float(b.get("profit", 0.0)) > 0.15)
    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    eq, pk, max_dd = initial_balance, initial_balance, 0.0
    monthly, weekly = {}, {}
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
    return {
        "t": len(st),
        "t_d": round(len(st) / max(len(m_vals) * 22.0, 1.0), 2),
        "t_wk": round(len(st) / max(len(w_vals), 1.0), 2),
        "wr": round(wins / len(st) * 100.0, 1),
        "pf": pf,
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gm": sum(1 for v in m_vals if v > 0),
        "tm": len(m_vals),
        "gw": sum(1 for v in w_vals if v > 0),
        "tw": len(w_vals),
        "worst_m": round(min(m_vals), 2) if m_vals else 0.0,
        "worst_w": round(min(w_vals), 2) if w_vals else 0.0,
    }


def _load_feeds(sym: str, exec_tf: str, d0: datetime, d1: datetime, scenario: str):
    feeds = {sym: {}}
    tfs = list(set([exec_tf, "5m", "15m", "1h"]))
    sp_med = float(RAW_SPREAD_MAP[sym])
    for tf in tfs:
        df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
        if df is not None and len(df) > 0:
            df = _apply_friction(df, sym, scenario)
            df.attrs["symbol"] = sym
            feeds[sym][tf] = df
            if tf == exec_tf:
                sp_med = float(df["spread_price"].median())
    return {"data_feeds": feeds, "broker_symbols": {sym: sym.replace("/", "") + "m"}, "spread_maps": {sym: sp_med}}


def _run_job(job):
    label, sym, tf, strat, ov, scenario, start_d, end_d = job
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    d0 = datetime.strptime(start_d, "%Y-%m-%d").replace(tzinfo=timezone.utc) - pd.Timedelta(days=7)
    d1 = datetime.strptime(end_d, "%Y-%m-%d").replace(tzinfo=timezone.utc) + pd.Timedelta(days=1)
    feeds = _load_feeds(sym, tf, d0, d1, scenario)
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
        "preloaded_feeds": feeds,
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    y1 = [b for b in batches if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in batches if "2024-12-18" <= str(b.get("executed_at") or "")[:10] < "2025-12-18"]
    y3 = [b for b in batches if "2025-12-18" <= str(b.get("executed_at") or "")[:10] <= "2026-12-19"]
    return {
        "label": label, "symbol": sym, "tf": tf, "strategy": strat, "ov": ov, "scenario": scenario,
        "y1": _metrics_full(y1), "y2": _metrics_full(y2), "y3": _metrics_full(y3), "all": _metrics_full(batches),
    }


def _build_y12_jobs(scenario: str):
    # Focus on 5m where Exness Raw/Std spread-to-ATR stays disciplined across BTC/XAU/FX
    syms = ["BTC/USD", "XAU/USD", "EUR/USD", "GBP/USD", "USD/JPY"]
    jobs = []
    for sym in syms:
        for rr_tag, rr in (("1R", 1.0), ("1.5R", 1.5)):
            jobs.append((f"EMA_SL_{sym}_{rr_tag}", sym, "5m", "H1_M5_EMA_STOPLIMIT_1TO1",
                         {"tp1_rr_mult": rr, "tp1_pct": 100.0, "sl_atr_mult": 1.20, "max_hold_bars": 18}, scenario, "2023-12-18", "2025-12-17"))
            jobs.append((f"BBKC_{sym}_{rr_tag}", sym, "5m", "M5_BB_KC_SQUEEZE_INSIDE",
                         {"tp1_rr_mult": rr, "tp1_pct": 100.0, "sl_atr_mult": 1.00, "max_hold_bars": 6}, scenario, "2023-12-18", "2025-12-17"))
            jobs.append((f"VWAP_{sym}_{rr_tag}", sym, "5m", "M5_VWAP_PULLBACK_M1_LIMIT",
                         {"min_adx_15m": 22.0, "vol_regime_mult": 1.00, "wick_min_ratio": 0.45, "limit_retrace": 0.60, "tp1_rr_mult": rr, "tp1_pct": 100.0}, scenario, "2023-12-18", "2025-12-17"))
            jobs.append((f"SWEEP_{sym}_{rr_tag}", sym, "5m", "SWEEP_RECLAIM_LIMIT_3M5M",
                         {"wick_min_ratio": 0.55, "sweep_lookback": 25, "tp1_rr_mult": rr, "tp1_pct": 100.0}, scenario, "2023-12-18", "2025-12-17"))
        jobs.append((f"RANGE_{sym}_1R", sym, "5m", "M5_RANGE_BB_RSI2_SNAPBACK",
                     {"max_adx_15m": 20.0, "tp1_rr_mult": 1.0, "tp1_pct": 100.0, "sl_atr_mult": 1.15, "max_hold_bars": 6}, scenario, "2023-12-18", "2025-12-17"))
    return jobs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["y12_raw", "y12_std", "y3_verify"], default="y12_raw")
    parser.add_argument("--symbols", nargs="+", default=None)
    args = parser.parse_args()

    if args.mode in ("y12_raw", "y12_std"):
        sc = "S3_RAW_FRICTION" if args.mode == "y12_raw" else "S2_STD_FRICTION"
        jobs = _build_y12_jobs(sc)
        if args.symbols:
            sym_set = set(args.symbols)
            jobs = [j for j in jobs if j[1] in sym_set]
        out_path = f"reports/stage2_rr_{args.mode}.json"
    else:
        # Load surviving Y1+Y2 winners (Y1>0, Y2>0, PF>=1.10, T>=40) from both raw & std screens
        candidates = []
        for fn in ("reports/stage2_rr_y12_raw.json", "reports/stage2_rr_y12_std.json"):
            if os.path.exists(fn):
                with open(fn, "r", encoding="utf-8") as f:
                    for r in json.load(f):
                        if r["y1"]["net"] > 0 and r["y2"]["net"] > 0 and r["all"]["pf"] >= 1.10 and r["all"]["t"] >= 40:
                            candidates.append(r)
        # Deduplicate by (symbol, strategy, rr)
        seen = set()
        jobs = []
        for r in sorted(candidates, key=lambda x: x["all"]["net"], reverse=True):
            rr = r["ov"].get("tp1_rr_mult", 1.0)
            key = (r["symbol"], r["strategy"], rr)
            if key in seen:
                continue
            seen.add(key)
            for sc in ("S3_RAW_FRICTION", "S2_STD_FRICTION"):
                jobs.append((r["label"], r["symbol"], r["tf"], r["strategy"], r["ov"], sc, "2023-12-18", "2026-12-18"))
        out_path = "reports/stage3_rr_3y_frozen.json"

    print(f"Launching {len(jobs)} jobs -> {out_path}", flush=True)
    out = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_job, j) for j in jobs]
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(out, f, indent=2)
            a, y1, y2, y3 = r["all"], r["y1"], r["y2"], r["y3"]
            print(f"{r['label']:22s} | {r['scenario']:15s} | Y1:{y1['net']:8.2f}({y1['pf']:.2f}) | Y2:{y2['net']:8.2f}({y2['pf']:.2f}) | Y3:{y3['net']:8.2f}({y3['pf']:.2f}) | ALL:{a['t']:4d}T WR={a['wr']:.1f}% PF={a['pf']:.2f} ${a['net']:9.2f} DD={a['dd']:.1f}% GM={a['gm']}/{a['tm']}", flush=True)


if __name__ == "__main__":
    main()
