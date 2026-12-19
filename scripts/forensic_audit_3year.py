"""Forensic Anti-Fake Audit + 3-Year Slippage/Commission Stress Test + Portfolio Benchmark."""
import copy
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone

import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

# Never mutate canonical backtest state file
MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)


def _compute_metrics(trades, initial_balance=10000.0):
    if not trades:
        return {
            "trades": 0, "wr_pct": 0.0, "pf": 0.0, "avg_usd": 0.0,
            "net_pnl": 0.0, "max_dd_pct": 0.0, "green_months": 0,
            "total_months": 0, "worst_month": 0.0, "max_losing_month_streak": 0,
        }
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = sum(1 for b in st if str(b.get("status", "")).upper() == "WIN" or float(b.get("profit", 0.0)) > 0.15)
    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    wr = round(wins / len(st) * 100.0, 1)

    eq = initial_balance
    pk = initial_balance
    max_dd = 0.0
    monthly = {}
    for b in st:
        p = float(b.get("profit", 0.0))
        eq += p
        if eq > pk:
            pk = eq
        dd = ((pk - eq) / pk * 100.0) if pk > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
        m_key = str(b.get("closed_at") or b.get("executed_at") or "")[:7]
        if m_key:
            monthly[m_key] = monthly.get(m_key, 0.0) + p

    m_vals = [monthly[k] for k in sorted(monthly)]
    green_m = sum(1 for v in m_vals if v > 0)
    worst_m = round(min(m_vals), 2) if m_vals else 0.0
    cur_l, max_l = 0, 0
    for v in m_vals:
        if v < 0:
            cur_l += 1
            if cur_l > max_l:
                max_l = cur_l
        else:
            cur_l = 0

    return {
        "trades": len(st),
        "wr_pct": wr,
        "pf": pf,
        "avg_usd": round(net / len(st), 2),
        "net_pnl": round(net, 2),
        "max_dd_pct": round(max_dd, 2),
        "green_months": green_m,
        "total_months": len(m_vals),
        "worst_month": worst_m,
        "max_losing_month_streak": max_l,
    }


def _year_slices(trades, initial_balance=10000.0):
    windows = [
        ("Year 1", "2023-12-18", "2024-12-18"),
        ("Year 2", "2024-12-18", "2025-12-18"),
        ("Year 3", "2025-12-18", "2026-12-19"),
        ("Combined 3Y", "2023-12-18", "2026-12-19"),
    ]
    out = {}
    for lbl, d0, d1 in windows:
        sub = [b for b in trades if d0 <= str(b.get("executed_at") or "")[:10] < d1]
        out[lbl] = _compute_metrics(sub, initial_balance=initial_balance)
    return out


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
    return out


def _build_feeds(symbols, tfs, scenario: str):
    data_feeds = {}
    broker_syms = {}
    spread_maps = {}
    d_from = datetime(2023, 12, 11, tzinfo=timezone.utc)  # 7-day warmup before 2023-12-18
    d_to = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
    for sym in symbols:
        data_feeds[sym] = {}
        broker_syms[sym] = sym.replace("/", "") + "m"
        for tf in tfs:
            df = load_cached_mt5_data(sym, tf, date_from=d_from, date_to=d_to)
            if (df is None or len(df) == 0) and tf == "30m":
                df_5 = load_cached_mt5_data(sym, "5m", date_from=d_from, date_to=d_to)
                if df_5 is not None and len(df_5) > 0:
                    tmp = df_5.copy()
                    tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
                    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
                    if "volume" in tmp.columns:
                        agg["volume"] = "sum"
                    if "spread" in tmp.columns:
                        agg["spread"] = "median"
                    if "spread_price" in tmp.columns:
                        agg["spread_price"] = "median"
                    df = tmp.set_index("timestamp").sort_index().resample("30min", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
                    hl = df["high"] - df["low"]
                    hc = (df["high"] - df["close"].shift()).abs()
                    lc = (df["low"] - df["close"].shift()).abs()
                    df["atr"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14, min_periods=1).mean().bfill()
            if df is not None and len(df) > 0:
                df = _apply_friction(df, sym, scenario)
                df.attrs["symbol"] = sym
                data_feeds[sym][tf] = df
                if tf == tfs[0] and "spread_price" in df.columns:
                    spread_maps[sym] = float(df["spread_price"].median())
    return {"data_feeds": data_feeds, "broker_symbols": broker_syms, "spread_maps": spread_maps}


def _run_case(task):
    case_name, scenario, strategies, symbols, tfs, whitelist = task
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    feeds = _build_feeds(symbols, list(set(tfs + ["5m", "15m", "1h"])), scenario)

    slippage_pips = 0.0
    comm_by_sym = {}
    if scenario == "S2_STD_FRICTION":
        slippage_pips = 6.0  # Gold: 6.0 * 0.05 = $0.30 round-turn ($0.15/side); BTC: 6.0 * 5.0 = $30 round-turn
    elif scenario == "S3_RAW_FRICTION":
        slippage_pips = 4.0  # Gold: 4.0 * 0.05 = $0.20 round-turn ($0.10/side)
        comm_by_sym = {"XAU/USD": 7.0, "BTC/USD": 4.0}

    cfg = {
        "selected_symbols": symbols,
        "timeframes": tfs,
        "active_strategies": strategies,
        "strategy_pair_whitelist": whitelist,
        "date_from": "2023-12-18",
        "date_to": "2026-12-18",
        "sim_start_utc": "2023-12-18T00:00:00+00:00",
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
        "smart_solution_enabled": True,
        "spread_model": "broker",
        "slippage_pips": slippage_pips,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_by_sym,
        "enable_swaps": False,
        "tom_allow_all_assets": True,
        "tom_allowed_tfs": ["30m"],
        "preloaded_feeds": feeds,
    }
    eng = MT5BacktestEngine()
    res = eng.run_backtest(cfg)
    batches = res.get("closed_batches") or []
    return case_name, scenario, _year_slices(batches, 10000.0), res.get("max_drawdown_pct", 0.0)


def main():
    scenarios = ["S1_BASELINE", "S2_STD_FRICTION", "S3_RAW_FRICTION"]
    tasks = []
    for sc in scenarios:
        tasks.append((
            "CONNORS_1M_XAU", sc,
            ["CONNORS_1M_MICRO_DIP_SNIPER"], ["XAU/USD"], ["1m"],
            {"CONNORS_1M_MICRO_DIP_SNIPER": [["XAU/USD", "1m"]]},
        ))
        tasks.append((
            "ORB_5M_XAU", sc,
            ["SESSION_MICRO_ORB_BREAKOUT"], ["XAU/USD"], ["5m"],
            {"SESSION_MICRO_ORB_BREAKOUT": [["XAU/USD", "5m"]]},
        ))
        tasks.append((
            "TOM_HOUGAARD_30M", sc,
            ["TOM_HOUGAARD"], ["XAU/USD", "BTC/USD"], ["30m"],
            {"TOM_HOUGAARD": [["XAU/USD", "30m"], ["BTC/USD", "30m"]]},
        ))
        tasks.append((
            "PORT_CONNORS_TOM", sc,
            ["CONNORS_1M_MICRO_DIP_SNIPER", "TOM_HOUGAARD"], ["XAU/USD", "BTC/USD"], ["1m", "30m"],
            {"CONNORS_1M_MICRO_DIP_SNIPER": [["XAU/USD", "1m"]], "TOM_HOUGAARD": [["XAU/USD", "30m"], ["BTC/USD", "30m"]]},
        ))
        tasks.append((
            "PORT_CONNORS_ORB_TOM", sc,
            ["CONNORS_1M_MICRO_DIP_SNIPER", "SESSION_MICRO_ORB_BREAKOUT", "TOM_HOUGAARD"], ["XAU/USD", "BTC/USD"], ["1m", "5m", "30m"],
            {
                "CONNORS_1M_MICRO_DIP_SNIPER": [["XAU/USD", "1m"]],
                "SESSION_MICRO_ORB_BREAKOUT": [["XAU/USD", "5m"]],
                "TOM_HOUGAARD": [["XAU/USD", "30m"], ["BTC/USD", "30m"]],
            },
        ))

    results = {}
    with ProcessPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_run_case, t): (t[0], t[1]) for t in tasks}
        for fut in as_completed(futs):
            cname, sc, slices, eng_dd = fut.result()
            results[f"{cname}::{sc}"] = {"slices": slices, "engine_dd_pct": eng_dd}
            c3 = slices["Combined 3Y"]
            print(f"[DONE] {cname:22s} | {sc:15s} | T={c3['trades']:4d} | WR={c3['wr_pct']:5.1f}% | PF={c3['pf']:4.2f} | Avg=${c3['avg_usd']:6.2f} | Net=${c3['net_pnl']:9.2f} | DD={c3['max_dd_pct']:5.2f}% | GreenM={c3['green_months']}/{c3['total_months']}", flush=True)

    os.makedirs("reports", exist_ok=True)
    with open("reports/forensic_audit_3year.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("SAVED reports/forensic_audit_3year.json")


if __name__ == "__main__":
    main()
