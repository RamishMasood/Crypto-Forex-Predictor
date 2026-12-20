"""3-Year Real-Friction Verification of Custom UI Geometry:
  SL=1.00x ATR | TP1=0.55x ATR (65%) | TP2=1.20R (20%) | TP3=1.50R (15%) | London + NY

Runs all 11 candidate slots across S1_BASELINE, S2_STD_FRICTION, and S3_RAW_FRICTION
through production MT5BacktestEngine.run_backtest() on real cached Exness MT5 Parquet
data (2023-12-18..2026-12-18). Also runs A/B comparison on BTC/USD 5m VWAP_V2:
  Old Preset (0.65R / 85-15, 24/7) vs New UI Geometry (0.55 TP1 / 65-20-15, London+NY).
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

RAW_SPREAD_MAP = {"BTC/USD": 1.50, "XAU/USD": 0.12}
RAW_COMM_MAP = {"BTC/USD": 4.00, "XAU/USD": 7.00}
STD_FALLBACK = {"BTC/USD": 6.40, "XAU/USD": 0.24}

OUT_PATH = os.path.join(ROOT_DIR, "reports", "verify_custom_055_geometry_3year.json")


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD_MAP[sym])
    elif scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_FALLBACK[sym]) * 1.35
    # S1_BASELINE leaves raw MT5 bar spread untouched
    return out


def _resample_3m(df_1m: pd.DataFrame) -> pd.DataFrame:
    tmp = df_1m.copy()
    tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in tmp.columns:
        agg["volume"] = "sum"
    if "spread" in tmp.columns:
        agg["spread"] = "median"
    if "spread_price" in tmp.columns:
        agg["spread_price"] = "median"
    out = tmp.set_index("timestamp").sort_index().resample("3min", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
    hl = out["high"] - out["low"]
    hc = (out["high"] - out["close"].shift()).abs()
    lc = (out["low"] - out["close"].shift()).abs()
    out["atr"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14, min_periods=1).mean().bfill()
    return out


def _metrics_full(trades, initial_balance=10000.0):
    if not trades:
        return {"t": 0, "t_d": 0.0, "wr": 0.0, "pf": 0.0, "avg": 0.0, "net": 0.0, "dd": 0.0, "gw": 0, "tw": 0, "gm": 0, "tm": 0, "worst_m": 0.0, "pre_tp1_be": 0}
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = sum(1 for b in st if str(b.get("status", "")).upper() == "WIN" or float(b.get("profit", 0.0)) > 0.15)
    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    pre_be = sum(1 for b in st if "BREAKEVEN" in str(b.get("exit_reason", "")).upper() and not bool(b.get("tp1_hit", False)))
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
        "wr": round(wins / len(st) * 100.0, 1),
        "pf": pf,
        "avg": round(net / len(st), 2),
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gw": sum(1 for v in w_vals if v > 0),
        "tw": len(w_vals),
        "gm": sum(1 for v in m_vals if v > 0),
        "tm": len(m_vals),
        "worst_m": round(min(m_vals), 2) if m_vals else 0.0,
        "pre_tp1_be": pre_be,
    }


def _load_feeds(sym: str, exec_tf: str, scenario: str):
    d0 = datetime(2023, 12, 11, tzinfo=timezone.utc)
    d1 = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
    feeds = {sym: {}}
    tfs_need = list(set([exec_tf, "5m", "15m", "1h"]))
    sp_med = float(RAW_SPREAD_MAP[sym])
    for tf in tfs_need:
        if tf == "3m":
            df = load_cached_mt5_data(sym, "3m", date_from=d0, date_to=d1)
            if df is None or len(df) == 0:
                df1 = load_cached_mt5_data(sym, "1m", date_from=d0, date_to=d1)
                df = _resample_3m(df1) if df1 is not None and len(df1) > 0 else None
        else:
            df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
        if df is not None and len(df) > 0:
            df = _apply_friction(df, sym, scenario)
            df.attrs["symbol"] = sym
            feeds[sym][tf] = df
            if tf == exec_tf:
                sp_med = float(df["spread_price"].median())
    return {"data_feeds": feeds, "broker_symbols": {sym: sym.replace("/", "") + "m"}, "spread_maps": {sym: sp_med}}


def _run_job(job):
    label, sym, tf, strat, ov, scenario, geom_mode = job
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    feeds = _load_feeds(sym, tf, scenario)
    if tf not in feeds["data_feeds"][sym]:
        return {"label": label, "symbol": sym, "tf": tf, "strategy": strat, "scenario": scenario, "geom": geom_mode, "error": f"NO_{tf}_DATA"}

    comm_map = {sym: RAW_COMM_MAP[sym]} if scenario == "S3_RAW_FRICTION" else {}
    slip = 0.0 if scenario == "S1_BASELINE" else (2.0 if scenario == "S3_RAW_FRICTION" else 6.0)

    if geom_mode == "CUSTOM_055":
        geom_cfg = {
            "sl_atr_mult": 1.00,
            "tp1_atr_mult": 0.55,
            "tp2_rr_mult": 1.20,
            "tp3_rr_mult": 1.50,
            "tp1_booking_pct": 65.0,
            "tp2_booking_pct": 20.0,
            "tp3_booking_pct": 15.0,
            "active_sessions": ["London Session", "New York Session"],
        }
    else:
        # Old preset baseline: native 0.65R / 85-15, 24/7
        geom_cfg = {
            "sl_atr_mult": 1.80,
            "tp1_atr_mult": 0.55,
            "tp2_rr_mult": 1.15,
            "tp3_rr_mult": 2.20,
            "tp1_booking_pct": 65.0,
            "tp2_booking_pct": 20.0,
            "tp3_booking_pct": 15.0,
            "active_sessions": ["24/7 (Any Session)"],
        }

    cfg = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "symbol_strategy_overrides": {f"{sym}::{strat}": ov} if ov else {},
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
        "smart_solution_enabled": False,
        "breakeven_mode": "tight",
        "spread_model": "broker",
        "slippage_pips": slip,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "preloaded_feeds": feeds,
    }
    cfg.update(geom_cfg)
    res = MT5BacktestEngine().run_backtest(cfg)
    bs = res.get("closed_batches") or []
    y1 = [b for b in bs if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in bs if "2024-12-18" <= str(b.get("executed_at") or "")[:10] < "2025-12-18"]
    y3 = [b for b in bs if "2025-12-18" <= str(b.get("executed_at") or "")[:10] <= "2026-12-19"]
    return {
        "label": label,
        "symbol": sym,
        "tf": tf,
        "strategy": strat,
        "scenario": scenario,
        "geom": geom_mode,
        "y1": _metrics_full(y1),
        "y2": _metrics_full(y2),
        "y3": _metrics_full(y3),
        "all": _metrics_full(bs),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenarios", nargs="+", default=["S2_STD_FRICTION", "S3_RAW_FRICTION", "S1_BASELINE"])
    args = parser.parse_args()

    vwap_ov = {"min_adx_15m": 22.0, "vol_regime_mult": 1.0, "wick_min_ratio": 0.45, "limit_retrace": 0.6, "tp1_rr_mult": 0.65, "tp1_pct": 85.0}
    sw_ov = {"wick_min_ratio": 0.55, "sweep_lookback": 25, "tp1_rr_mult": 0.65, "tp2_rr_mult": 1.35, "tp1_pct": 100.0}

    slots = [
        ("VWAP_BTC_5m", "BTC/USD", "5m", "M5_VWAP_PULLBACK_M1_LIMIT", vwap_ov),
        ("VWAP_BTC_3m", "BTC/USD", "3m", "M5_VWAP_PULLBACK_M1_LIMIT", vwap_ov),
        ("VWAP_BTC_1m", "BTC/USD", "1m", "M5_VWAP_PULLBACK_M1_LIMIT", vwap_ov),
        ("VWAP_XAU_5m", "XAU/USD", "5m", "M5_VWAP_PULLBACK_M1_LIMIT", vwap_ov),
        ("SWEEP_BTC_5m", "BTC/USD", "5m", "SWEEP_RECLAIM_LIMIT_3M5M", sw_ov),
        ("SWEEP_BTC_3m", "BTC/USD", "3m", "SWEEP_RECLAIM_LIMIT_3M5M", sw_ov),
        ("MICRO_BTC_5m", "BTC/USD", "5m", "NEXT_CANDLE_MICRO_3M5M", {}),
        ("MICRO_XAU_5m", "XAU/USD", "5m", "NEXT_CANDLE_MICRO_3M5M", {}),
        ("RANGE_BTC_5m", "BTC/USD", "5m", "M5_RANGE_BB_RSI2_SNAPBACK", {}),
        ("RANGE_BTC_3m", "BTC/USD", "3m", "M5_RANGE_BB_RSI2_SNAPBACK", {}),
        ("GOLD_FVG_XAU_5m", "XAU/USD", "5m", "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER", {}),
    ]

    jobs = []
    for sc in args.scenarios:
        for label, sym, tf, strat, ov in slots:
            jobs.append((label, sym, tf, strat, ov, sc, "CUSTOM_055"))
    # A/B benchmark: Old 0.65R/85-15 BTC 5m VWAP_V2
    for sc in ("S2_STD_FRICTION", "S3_RAW_FRICTION"):
        if sc in args.scenarios:
            jobs.append(("AB_OLD_VWAP_BTC_5m", "BTC/USD", "5m", "M5_VWAP_PULLBACK_M1_LIMIT", vwap_ov, sc, "OLD_065"))

    print(f"Launching {len(jobs)} 3-year jobs -> {OUT_PATH}", flush=True)
    out = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_job, j) for j in jobs]
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            with open(OUT_PATH, "w", encoding="utf-8") as f:
                json.dump(out, f, indent=2)
            if "error" in r:
                print(f"{r['label']:20s} | {r['scenario']:15s} | ERROR={r['error']}", flush=True)
                continue
            a, y1, y2, y3 = r["all"], r["y1"], r["y2"], r["y3"]
            pass3 = (y1["net"] > 0 and y2["net"] > 0 and y3["net"] > 0 and a["pf"] >= 1.15 and a["dd"] <= 15.0)
            tag = "PASS" if pass3 else "FAIL"
            print(
                f"{r['label']:20s} | {r['scenario']:15s} | {tag} | "
                f"Y1:{y1['net']:8.2f}({y1['pf']:.2f}) | Y2:{y2['net']:8.2f}({y2['pf']:.2f}) | Y3:{y3['net']:8.2f}({y3['pf']:.2f}) | "
                f"3Y:{a['t']:4d}T ({a['t_d']:.1f}/d) WR={a['wr']:4.1f}% PF={a['pf']:.2f} ${a['net']:9.2f} DD={a['dd']:5.1f}% GW={a['gw']}/{a['tw']} GM={a['gm']}/{a['tm']} BE={a['pre_tp1_be']}",
                flush=True,
            )


if __name__ == "__main__":
    main()
