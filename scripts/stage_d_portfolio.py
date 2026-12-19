"""Stage D — Clean Multi-Symbol 3-Year Portfolio ("1 Dedicated Strategy Per Symbol").

Slots (Zero same-symbol collision):
  - BTC/USD 5m  -> M5_VWAP_PULLBACK_M1_LIMIT (VWAP_V2)
  - USTEC   5m  -> SWEEP_RECLAIM_LIMIT_3M5M  (SWEEP_S4)
  - XAU/USD 30m -> TOM_HOUGAARD              (Anchor)
"""
import json
import os
import sys
from datetime import datetime, timezone

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)

RAW_SPREAD_MAP = {"BTC/USD": 1.50, "USTEC": 0.70, "XAU/USD": 0.12}
RAW_COMM_MAP = {"BTC/USD": 4.00, "USTEC": 0.63, "XAU/USD": 7.00}
STD_SPREAD_FALLBACK = {"BTC/USD": 6.40, "USTEC": 1.12, "XAU/USD": 0.24}


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD_MAP[sym])
    elif scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_SPREAD_FALLBACK[sym]) * 1.35
    return out


def _metrics_full(trades, initial_balance=10000.0):
    if not trades:
        return {"t": 0, "t_wk": 0.0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0, "gm": 0, "tm": 0, "gw": 0, "tw": 0, "worst_m": 0.0}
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
    return {
        "t": len(st),
        "t_wk": round(len(st) / 156.5, 1),
        "wr": round(wins / len(st) * 100.0, 1),
        "pf": pf,
        "net": round(net, 2),
        "dd": round(max_dd, 2),
        "gm": sum(1 for v in m_vals if v > 0),
        "tm": len(m_vals),
        "gw": sum(1 for v in weekly.values() if v > 0),
        "tw": len(weekly),
        "worst_m": round(min(m_vals), 2) if m_vals else 0.0,
    }


def _load_all_feeds(scenario: str):
    d0 = datetime(2023, 12, 11, tzinfo=timezone.utc)
    d1 = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
    feeds, bsyms, spmaps = {}, {}, {}
    for sym in ("BTC/USD", "USTEC", "XAU/USD"):
        feeds[sym] = {}
        bsyms[sym] = sym.replace("/", "") + "m"
        for tf in ("5m", "15m", "1h"):
            df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
            if df is not None and len(df) > 0:
                df = _apply_friction(df, sym, scenario)
                df.attrs["symbol"] = sym
                feeds[sym][tf] = df
                if tf == "5m":
                    spmaps[sym] = float(df["spread_price"].median())
        if sym == "XAU/USD":
            tmp = feeds[sym]["5m"].copy()
            tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
            agg = {"open": "first", "high": "max", "low": "min", "close": "last", "spread_price": "median"}
            if "volume" in tmp.columns:
                agg["volume"] = "sum"
            df30 = tmp.set_index("timestamp").sort_index().resample("30min", label="left", closed="left").agg(agg).dropna(subset=["close"]).reset_index()
            hl = df30["high"] - df30["low"]
            hc = (df30["high"] - df30["close"].shift()).abs()
            lc = (df30["low"] - df30["close"].shift()).abs()
            df30["atr"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14, min_periods=1).mean().bfill()
            df30.attrs["symbol"] = sym
            feeds[sym]["30m"] = df30
    return {"data_feeds": feeds, "broker_symbols": bsyms, "spread_maps": spmaps}


def run_scenario(scenario: str):
    feeds = _load_all_feeds(scenario)
    comm_map = RAW_COMM_MAP if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0
    v2_ov = {"min_adx_15m": 22.0, "vol_regime_mult": 1.00, "wick_min_ratio": 0.45, "limit_retrace": 0.60, "tp1_rr_mult": 0.65, "tp1_pct": 85.0}
    s4_ov = {"wick_min_ratio": 0.55, "sweep_lookback": 25, "tp1_rr_mult": 0.65, "tp2_rr_mult": 1.35, "tp1_pct": 100.0}
    res = MT5BacktestEngine().run_backtest({
        "selected_symbols": ["BTC/USD", "USTEC", "XAU/USD"],
        "timeframes": ["5m", "30m"],
        "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWEEP_RECLAIM_LIMIT_3M5M", "TOM_HOUGAARD"],
        "strategy_pair_whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"]],
            "SWEEP_RECLAIM_LIMIT_3M5M": [["USTEC", "5m"]],
            "TOM_HOUGAARD": [["XAU/USD", "30m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::M5_VWAP_PULLBACK_M1_LIMIT": v2_ov,
            "USTEC::SWEEP_RECLAIM_LIMIT_3M5M": s4_ov,
        },
        "date_from": "2023-12-18",
        "date_to": "2026-12-18",
        "sim_start_utc": "2023-12-18T00:00:00+00:00",
        "initial_balance": 10000.0,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 5.0,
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
    })
    bs = res.get("closed_batches") or []
    y1 = [b for b in bs if "2023-12-18" <= str(b.get("executed_at") or "")[:10] < "2024-12-18"]
    y2 = [b for b in bs if "2024-12-18" <= str(b.get("executed_at") or "")[:10] < "2025-12-18"]
    y3 = [b for b in bs if "2025-12-18" <= str(b.get("executed_at") or "")[:10] <= "2026-12-19"]
    all_m = _metrics_full(bs)
    by_slot = {}
    for b in bs:
        k = f"{b.get('symbol')}|{b.get('timeframe')}|{b.get('strategy_used')}"
        by_slot.setdefault(k, []).append(b)
    slot_summary = {k: _metrics_full(v) for k, v in sorted(by_slot.items())}
    rec = {
        "scenario": scenario,
        "y1": _metrics_full(y1),
        "y2": _metrics_full(y2),
        "y3": _metrics_full(y3),
        "all": all_m,
        "slots": slot_summary,
    }
    print(f"=== {scenario} ===", flush=True)
    print(f"  COMBINED: T={all_m['t']} ({all_m['t_wk']}/wk) WR={all_m['wr']}% PF={all_m['pf']} Net=${all_m['net']:.2f} DD={all_m['dd']}% GM={all_m['gm']}/{all_m['tm']} GW={all_m['gw']}/{all_m['tw']} WorstM=${all_m['worst_m']:.2f}", flush=True)
    print(f"  YEARS:    Y1=${rec['y1']['net']:.2f}({rec['y1']['pf']}) | Y2=${rec['y2']['net']:.2f}({rec['y2']['pf']}) | Y3=${rec['y3']['net']:.2f}({rec['y3']['pf']})", flush=True)
    for k, sm in slot_summary.items():
        print(f"    SLOT {k:42s}: T={sm['t']:4d} ({sm['t_wk']}/wk) WR={sm['wr']}% PF={sm['pf']} Net=${sm['net']:.2f} DD={sm['dd']}%", flush=True)
    return rec


def main():
    out = [run_scenario("S3_RAW_FRICTION"), run_scenario("S2_STD_FRICTION")]
    with open("reports/stage_d_portfolio_3y.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
