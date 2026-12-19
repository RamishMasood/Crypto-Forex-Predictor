"""Checkpoint C — UNTOUCHED Year 3 OOS (2025-12-18..2026-12-18) & Combined 3-Year Portfolio Stress Test."""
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


def _metrics_full(trades, initial_balance=10000.0):
    if not trades:
        return {"t": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0, "gm": 0, "tm": 0, "gw": 0, "tw": 0, "worst_m": 0.0, "max_red_m": 0}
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
    m_vals = [monthly[k] for k in sorted(monthly)]
    cur_r, max_r = 0, 0
    for v in m_vals:
        if v < 0:
            cur_r += 1
            if cur_r > max_r:
                max_r = cur_r
        else:
            cur_r = 0
    return {
        "t": len(st),
        "wr": round(wins / len(st) * 100.0, 1),
        "pf": pf,
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gm": sum(1 for v in m_vals if v > 0),
        "tm": len(m_vals),
        "gw": sum(1 for v in weekly.values() if v > 0),
        "tw": len(weekly),
        "worst_m": round(min(m_vals), 2) if m_vals else 0.0,
        "max_red_m": max_r,
    }


def _load_feeds(symbols, tfs, scenario):
    d0 = datetime(2023, 12, 11, tzinfo=timezone.utc)
    d1 = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
    feeds, bsyms, spmaps = {}, {}, {}
    for sym in symbols:
        feeds[sym] = {}
        bsyms[sym] = sym.replace("/", "") + "m"
        for tf in tfs:
            df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
            if (df is None or len(df) == 0) and tf == "30m":
                df5 = load_cached_mt5_data(sym, "5m", date_from=d0, date_to=d1)
                if df5 is not None and len(df5) > 0:
                    tmp = df5.copy()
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
                feeds[sym][tf] = df
                if tf == tfs[0] and "spread_price" in df.columns:
                    spmaps[sym] = float(df["spread_price"].median())
    return {"data_feeds": feeds, "broker_symbols": bsyms, "spread_maps": spmaps}


def _run_case(job):
    label, scenario, strats, syms, tfs, wl, ov_map = job
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    all_tfs = list(set(tfs + ["5m", "15m", "1h"]))
    feeds = _load_feeds(syms, all_tfs, scenario)
    comm_map = {"XAU/USD": 7.0, "BTC/USD": 4.0} if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0
    cfg = {
        "selected_symbols": syms,
        "timeframes": tfs,
        "active_strategies": strats,
        "strategy_pair_whitelist": wl,
        "symbol_strategy_overrides": ov_map,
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
        "spread_model": "broker",
        "slippage_pips": slip,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "tom_allow_all_assets": True,
        "tom_allowed_tfs": ["30m"],
        "preloaded_feeds": feeds,
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []
    y1 = [b for b in batches if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in batches if "2024-12-18" <= str(b.get("executed_at") or "")[:10] < "2025-12-18"]
    y3 = [b for b in batches if "2025-12-18" <= str(b.get("executed_at") or "")[:10] <= "2026-12-19"]
    return {
        "label": label, "scenario": scenario,
        "y1": _metrics_full(y1), "y2": _metrics_full(y2), "y3_oos": _metrics_full(y3),
        "c3y": _metrics_full(batches),
    }


def main():
    s4_ov = {"wick_min_ratio": 0.55, "sweep_lookback": 25, "tp1_rr_mult": 0.65, "tp2_rr_mult": 1.35, "tp1_pct": 100.0}
    s3_ov = {"wick_min_ratio": 0.50, "sweep_lookback": 25, "tp1_rr_mult": 0.65, "tp2_rr_mult": 1.35, "tp1_pct": 90.0}
    v2_ov = {"min_adx_15m": 22.0, "vol_regime_mult": 1.00, "wick_min_ratio": 0.45, "limit_retrace": 0.60, "tp1_rr_mult": 0.65, "tp1_pct": 85.0}

    jobs = []
    for sc in ("S3_RAW_FRICTION", "S2_STD_FRICTION"):
        jobs.append(("SWEEP_S4_BTC_5m", sc, ["SWEEP_RECLAIM_LIMIT_3M5M"], ["BTC/USD"], ["5m"], {"SWEEP_RECLAIM_LIMIT_3M5M": [["BTC/USD", "5m"]]}, {"BTC/USD::SWEEP_RECLAIM_LIMIT_3M5M": s4_ov}))
        jobs.append(("SWEEP_S3_BTC_5m", sc, ["SWEEP_RECLAIM_LIMIT_3M5M"], ["BTC/USD"], ["5m"], {"SWEEP_RECLAIM_LIMIT_3M5M": [["BTC/USD", "5m"]]}, {"BTC/USD::SWEEP_RECLAIM_LIMIT_3M5M": s3_ov}))
        jobs.append(("VWAP_V2_BTC_5m", sc, ["M5_VWAP_PULLBACK_M1_LIMIT"], ["BTC/USD"], ["5m"], {"M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"]]}, {"BTC/USD::M5_VWAP_PULLBACK_M1_LIMIT": v2_ov}))
        jobs.append(("PORT_SWEEP_S4_VWAP_V2_TOM", sc, ["SWEEP_RECLAIM_LIMIT_3M5M", "M5_VWAP_PULLBACK_M1_LIMIT", "TOM_HOUGAARD"], ["BTC/USD", "XAU/USD"], ["5m", "30m"], {"SWEEP_RECLAIM_LIMIT_3M5M": [["BTC/USD", "5m"]], "M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"]], "TOM_HOUGAARD": [["BTC/USD", "30m"], ["XAU/USD", "30m"]]}, {"BTC/USD::SWEEP_RECLAIM_LIMIT_3M5M": s4_ov, "BTC/USD::M5_VWAP_PULLBACK_M1_LIMIT": v2_ov}))

    out = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_case, j) for j in jobs]
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            with open("reports/checkpoint_c_3year_oos.json", "w", encoding="utf-8") as f:
                json.dump(out, f, indent=2)
            c, y1, y2, y3 = r["c3y"], r["y1"], r["y2"], r["y3_oos"]
            print(f"{r['label']:26s} | {r['scenario']:15s} | Y1:{y1['net']:8.2f}({y1['pf']:.2f}) | Y2:{y2['net']:8.2f}({y2['pf']:.2f}) | Y3(OOS):{y3['net']:8.2f}({y3['pf']:.2f}) | 3Y:{c['t']:4d}T WR={c['wr']:.1f}% PF={c['pf']:.2f} ${c['net']:9.2f} DD={c['dd']:.1f}% GM={c['gm']}/{c['tm']} GW={c['gw']}/{c['tw']}", flush=True)


if __name__ == "__main__":
    main()
