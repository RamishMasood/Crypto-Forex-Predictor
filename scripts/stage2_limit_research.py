"""Stage 2 Checkpoint A/B — Limit-Order Micro-Scalpers Screening & Progressive Validation (Y1+Y2 Train Split ONLY)."""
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


def _apply_raw_friction(df: pd.DataFrame, sym: str) -> pd.DataFrame:
    out = df.copy()
    if "XAU" in sym:
        out["spread_price"] = 0.12
    elif "BTC" in sym:
        out["spread_price"] = 1.50
    elif "JPY" in sym:
        out["spread_price"] = 0.002
    else:
        out["spread_price"] = 0.00002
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


def _metrics(trades, initial_balance=10000.0):
    if not trades:
        return {"t": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0, "gm": 0, "tm": 0}
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = sum(1 for b in st if str(b.get("status", "")).upper() == "WIN" or float(b.get("profit", 0.0)) > 0.15)
    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    eq, pk, max_dd = initial_balance, initial_balance, 0.0
    monthly = {}
    for b in st:
        p = float(b.get("profit", 0.0))
        eq += p
        if eq > pk:
            pk = eq
        dd = ((pk - eq) / pk * 100.0) if pk > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
        mk = str(b.get("closed_at") or b.get("executed_at") or "")[:7]
        if mk:
            monthly[mk] = monthly.get(mk, 0.0) + p
    return {
        "t": len(st),
        "wr": round(wins / len(st) * 100.0, 1),
        "pf": pf,
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gm": sum(1 for v in monthly.values() if v > 0),
        "tm": len(monthly),
    }


def _run_job(job):
    strat, sym, tf, label, extra_cfg = job
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    d0 = datetime(2023, 12, 11, tzinfo=timezone.utc)
    d1 = datetime(2025, 12, 17, 23, 59, tzinfo=timezone.utc)  # STRICT TRAIN SPLIT (Y1+Y2 ONLY — Y3 UNTOUCHED!)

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

    comm_map = {"XAU/USD": 7.0, "BTC/USD": 4.0, "EUR/USD": 7.0, "GBP/USD": 7.0, "USD/JPY": 7.0}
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
        "slippage_pips": 2.0,  # $0.10 SL exit slip on Gold Limit orders (0 entry slip!)
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "preloaded_feeds": {"data_feeds": feeds, "broker_symbols": {sym: sym.replace("/", "") + "m"}, "spread_maps": {sym: float(feeds[sym][tf]["spread_price"].median())}},
    }
    cfg.update(extra_cfg or {})
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    y1 = [b for b in batches if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in batches if "2024-12-18" <= str(b.get("executed_at") or "")[:10] <= "2025-12-18"]
    # Checkpoint A sample windows (1M, 2M, 3M)
    m1 = [b for b in batches if "2024-05-01" <= str(b.get("executed_at") or "")[:10] < "2024-06-01"]
    m2 = [b for b in batches if "2024-10-01" <= str(b.get("executed_at") or "")[:10] < "2024-12-01"]
    m3 = [b for b in batches if "2025-07-01" <= str(b.get("executed_at") or "")[:10] < "2025-10-01"]
    return {
        "strat": strat, "sym": sym, "tf": tf, "label": label,
        "y1": _metrics(y1), "y2": _metrics(y2), "y12": _metrics(batches),
        "chk_1m": _metrics(m1), "chk_2m": _metrics(m2), "chk_3m": _metrics(m3),
    }


def main():
    syms = ["XAU/USD", "BTC/USD", "EUR/USD", "GBP/USD", "USD/JPY"]
    jobs = []
    for s in ("M5_VWAP_PULLBACK_M1_LIMIT", "SWEEP_RECLAIM_LIMIT_3M5M", "CONNORS_MULTI_BAR_RSI2_5M", "ORB_BREAK_RETEST_LIMIT_5M"):
        for sym in syms:
            jobs.append((s, sym, "5m", "BASE_5m", {}))
    # Also screen 3m on Gold for SWEEP & CONNORS
    jobs.append(("SWEEP_RECLAIM_LIMIT_3M5M", "XAU/USD", "3m", "BASE_3m", {}))
    jobs.append(("CONNORS_MULTI_BAR_RSI2_5M", "XAU/USD", "3m", "BASE_3m", {}))

    out = []
    with ProcessPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_run_job, j) for j in jobs]
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            m = r["y12"]
            y1, y2 = r["y1"], r["y2"]
            flag = " [PASS]" if (y1["net"] > 0 and y2["net"] > 0 and m["pf"] >= 1.25 and m["wr"] >= 65.0) else (" [NEAR]" if m["pf"] >= 1.0 else "")
            print(f"{r['strat']:28s} | {r['sym']:7s} {r['tf']} | Y1:{y1['t']:3d}T WR={y1['wr']:4.1f}% PF={y1['pf']:4.2f} ${y1['net']:8.2f} | Y2:{y2['t']:3d}T WR={y2['wr']:4.1f}% PF={y2['pf']:4.2f} ${y2['net']:8.2f} | Y12:{m['t']:4d}T WR={m['wr']:4.1f}% PF={m['pf']:4.2f} ${m['net']:9.2f} DD={m['dd']:5.1f}%{flag}", flush=True)

    os.makedirs("reports", exist_ok=True)
    with open("reports/stage2_limit_screen_y12.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print("SAVED reports/stage2_limit_screen_y12.json")


if __name__ == "__main__":
    main()
