"""Stage 2 Checkpoint B — Iterative Structural Optimization on Y1+Y2 (2023-12-18..2025-12-17) ONLY. Year 3 UNTOUCHED."""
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
from scripts.stage2_limit_research import _apply_raw_friction, _metrics, _resample_3m
from src.engine.backtest_engine import MT5BacktestEngine

MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)


def _run_iter(job):
    strat, sym, tf, label, ov = job
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    d0 = datetime(2023, 12, 11, tzinfo=timezone.utc)
    d1 = datetime(2025, 12, 17, 23, 59, tzinfo=timezone.utc)  # STRICT TRAIN SPLIT

    feeds = {sym: {}}
    for htf in ("5m", "15m", "1h"):
        df_h = load_cached_mt5_data(sym, htf, date_from=d0, date_to=d1)
        if df_h is not None and len(df_h) > 0:
            df_h = _apply_raw_friction(df_h, sym)
            df_h.attrs["symbol"] = sym
            feeds[sym][htf] = df_h
    if tf == "3m":
        df_1 = load_cached_mt5_data(sym, "1m", date_from=d0, date_to=d1)
        if df_1 is not None and len(df_1) > 0:
            df_3 = _apply_raw_friction(_resample_3m(df_1), sym)
            df_3.attrs["symbol"] = sym
            feeds[sym]["3m"] = df_3

    comm_map = {"XAU/USD": 7.0, "BTC/USD": 4.0}
    cfg = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "symbol_strategy_overrides": {f"{sym}::{strat}": ov},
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
        "slippage_pips": 2.0,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "preloaded_feeds": {"data_feeds": feeds, "broker_symbols": {sym: sym.replace("/", "") + "m"}, "spread_maps": {sym: float(feeds[sym][tf]["spread_price"].median())}},
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    y1 = [b for b in batches if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in batches if "2024-12-18" <= str(b.get("executed_at") or "")[:10] <= "2025-12-18"]
    return {
        "strat": strat, "sym": sym, "tf": tf, "label": label, "ov": ov,
        "y1": _metrics(y1), "y2": _metrics(y2), "y12": _metrics(batches),
    }


def main():
    jobs = [
        # --- SWEEP_RECLAIM_LIMIT_3M5M | BTC/USD 5m (Baseline: 2016T, 66.1% WR, PF 1.18, +$13,308, DD 17.5%) ---
        ("SWEEP_RECLAIM_LIMIT_3M5M", "BTC/USD", "5m", "S1_Wick50_LB25", {"wick_min_ratio": 0.50, "sweep_lookback": 25}),
        ("SWEEP_RECLAIM_LIMIT_3M5M", "BTC/USD", "5m", "S2_Wick55_LB30", {"wick_min_ratio": 0.55, "sweep_lookback": 30}),
        ("SWEEP_RECLAIM_LIMIT_3M5M", "BTC/USD", "5m", "S3_Wick50_TP065_90_10", {"wick_min_ratio": 0.50, "sweep_lookback": 25, "tp1_rr_mult": 0.65, "tp2_rr_mult": 1.35, "tp1_pct": 90.0}),
        ("SWEEP_RECLAIM_LIMIT_3M5M", "BTC/USD", "5m", "S4_Wick55_TP065_100", {"wick_min_ratio": 0.55, "sweep_lookback": 25, "tp1_rr_mult": 0.65, "tp2_rr_mult": 1.35, "tp1_pct": 100.0}),
        ("SWEEP_RECLAIM_LIMIT_3M5M", "BTC/USD", "5m", "S5_Wick50_TP080_80_20_SL050", {"wick_min_ratio": 0.50, "sweep_lookback": 25, "sl_buf_atr": 0.50, "tp1_rr_mult": 0.80, "tp2_rr_mult": 1.60, "tp1_pct": 80.0}),
        ("SWEEP_RECLAIM_LIMIT_3M5M", "BTC/USD", "5m", "S6_Wick50_Exp2_LB30", {"wick_min_ratio": 0.50, "sweep_lookback": 30, "limit_expiry_bars": 2, "tp1_rr_mult": 0.70, "tp1_pct": 85.0}),
        # --- SWEEP_RECLAIM_LIMIT_3M5M | XAU/USD 5m (Baseline PF 0.89) ---
        ("SWEEP_RECLAIM_LIMIT_3M5M", "XAU/USD", "5m", "XAU_Wick55_LB30_SL050", {"wick_min_ratio": 0.55, "sweep_lookback": 30, "sl_buf_atr": 0.50, "tp1_rr_mult": 0.70, "tp1_pct": 85.0}),
        # --- M5_VWAP_PULLBACK_M1_LIMIT | BTC/USD 5m (Baseline: 2519T, 60.3% WR, PF 1.04, +$4,500) ---
        ("M5_VWAP_PULLBACK_M1_LIMIT", "BTC/USD", "5m", "V1_ADX24_Vol105_W40", {"min_adx_15m": 24.0, "vol_regime_mult": 1.05, "wick_min_ratio": 0.40, "tp1_rr_mult": 0.65, "tp1_pct": 85.0}),
        ("M5_VWAP_PULLBACK_M1_LIMIT", "BTC/USD", "5m", "V2_ADX22_W45_Retr60", {"min_adx_15m": 22.0, "vol_regime_mult": 1.00, "wick_min_ratio": 0.45, "limit_retrace": 0.60, "tp1_rr_mult": 0.65, "tp1_pct": 85.0}),
        ("M5_VWAP_PULLBACK_M1_LIMIT", "BTC/USD", "5m", "V3_ADX24_W40_TP080_80", {"min_adx_15m": 24.0, "vol_regime_mult": 1.00, "wick_min_ratio": 0.40, "tp1_rr_mult": 0.80, "tp2_rr_mult": 1.50, "tp1_pct": 80.0}),
        # --- ORB_BREAK_RETEST_LIMIT_5M | BTC/USD 5m (Baseline: 1303T, 64.0% WR, PF 1.01, +$414) ---
        ("ORB_BREAK_RETEST_LIMIT_5M", "BTC/USD", "5m", "O1_ADX24_Body50_TP060", {"min_adx_15m": 24.0, "vol_regime_mult": 1.00, "min_body_ratio": 0.50, "tp1_rr_mult": 0.60, "tp1_pct": 85.0}),
        ("ORB_BREAK_RETEST_LIMIT_5M", "BTC/USD", "5m", "O2_ADX22_Body45_TP075_80", {"min_adx_15m": 22.0, "vol_regime_mult": 1.00, "min_body_ratio": 0.45, "tp1_rr_mult": 0.75, "tp2_rr_mult": 1.45, "tp1_pct": 80.0}),
        # --- ORB_BREAK_RETEST_LIMIT_5M | XAU/USD 5m (Baseline PF 0.90) ---
        ("ORB_BREAK_RETEST_LIMIT_5M", "XAU/USD", "5m", "OXAU_ADX24_Vol105_B50", {"min_adx_15m": 24.0, "vol_regime_mult": 1.05, "min_body_ratio": 0.50, "tp1_rr_mult": 0.65, "tp1_pct": 85.0}),
    ]

    out = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_iter, j) for j in jobs]
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            with open("reports/stage2_limit_iter_y12.json", "w", encoding="utf-8") as f:
                json.dump(out, f, indent=2)
            m, y1, y2 = r["y12"], r["y1"], r["y2"]
            flag = " [PASS]" if (y1["net"] > 0 and y2["net"] > 0 and m["pf"] >= 1.30 and m["wr"] >= 70.0) else (" [STRONG]" if (y1["net"] > 0 and y2["net"] > 0 and m["pf"] >= 1.20) else "")
            print(f"{r['strat']:25s} | {r['sym']} {r['tf']} | {r['label']:26s} | Y1:{y1['t']:3d}T WR={y1['wr']:4.1f}% PF={y1['pf']:4.2f} ${y1['net']:8.2f} | Y2:{y2['t']:3d}T WR={y2['wr']:4.1f}% PF={y2['pf']:4.2f} ${y2['net']:8.2f} | Y12:{m['t']:4d}T WR={m['wr']:4.1f}% PF={m['pf']:4.2f} ${m['net']:9.2f} DD={m['dd']:5.1f}% GM={m['gm']}/{m['tm']}{flag}", flush=True)

    with open("reports/stage2_limit_iter_y12.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print("SAVED reports/stage2_limit_iter_y12.json")


if __name__ == "__main__":
    main()
