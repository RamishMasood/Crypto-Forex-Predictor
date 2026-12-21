"""3-Year A/B Test: NATIVE (LIMIT) vs MARKET (Instant Entry)
on M5_VWAP_PULLBACK_M1_LIMIT and NEXT_CANDLE_MICRO_3M5M (XAU/USD 5m & BTC/USD 5m)
under both S2_STD_FRICTION (Standard/Cent) and S3_RAW_FRICTION (Raw Spread).
"""
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from scripts.verify_custom_055_geometry_3year import (
    RAW_COMM_MAP,
    RAW_SPREAD_MAP,
    STD_FALLBACK,
    _apply_friction,
    _metrics_full,
)
from src.engine.backtest_engine import MT5BacktestEngine

MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
OUT_PATH = os.path.join(ROOT_DIR, "reports", "verify_market_vs_limit_3year.json")

SLOTS = [
    ("VWAP_XAU_5m", "M5_VWAP_PULLBACK_M1_LIMIT", "XAU/USD", "5m"),
    ("VWAP_BTC_5m", "M5_VWAP_PULLBACK_M1_LIMIT", "BTC/USD", "5m"),
    ("MICRO_XAU_5m", "NEXT_CANDLE_MICRO_3M5M", "XAU/USD", "5m"),
    ("MICRO_BTC_5m", "NEXT_CANDLE_MICRO_3M5M", "BTC/USD", "5m"),
]

SCENARIOS = ["S2_STD_FRICTION", "S3_RAW_FRICTION"]
MODES = ["NATIVE", "MARKET"]


def _run_one(task):
    slot_id, strat, sym, tf, scenario, mode = task
    feeds = {}
    for _tf in ("5m", "15m", "1h"):
        df = load_cached_mt5_data(sym, _tf)
        if df is not None and not df.empty:
            feeds[_tf] = _apply_friction(df, sym, scenario) if _tf == tf else df
    broker_sym = sym.replace("/", "") + ("m" if scenario == "S2_STD_FRICTION" else "")
    spread_fb = float(RAW_SPREAD_MAP[sym]) if scenario == "S3_RAW_FRICTION" else float(STD_FALLBACK[sym]) * 1.35
    comm = float(RAW_COMM_MAP[sym]) if scenario == "S3_RAW_FRICTION" else 0.0
    slip_pips = (1.0 if sym == "XAU/USD" else 10.0) if scenario == "S3_RAW_FRICTION" else (1.5 if sym == "XAU/USD" else 15.0)

    settings = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": mode,
        "date_from": "2023-12-18",
        "date_to": "2026-12-18",
        "initial_balance": 10000.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 100.0,
        "batch_lot_size": 10.0,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "worst_case_sl_first": True,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "breakeven_mode": "tight",
        "smart_solution_enabled": True,
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.55,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 65.0,
        "tp2_booking_pct": 20.0,
        "tp3_booking_pct": 15.0,
        "commission_per_lot": comm,
        "slippage_pips": slip_pips,
        "preloaded_feeds": {
            "data_feeds": {sym: feeds},
            "broker_symbols": {sym: broker_sym},
            "spread_maps": {sym: spread_fb},
        },
    }
    res = MT5BacktestEngine().run_backtest(settings)
    trades = res.get("trade_history") or res.get("closed_batches") or []
    y1 = [t for t in trades if str(t.get("closed_at") or t.get("executed_at") or "") < "2024-12-18"]
    y2 = [t for t in trades if "2024-12-18" <= str(t.get("closed_at") or t.get("executed_at") or "") < "2025-12-18"]
    y3 = [t for t in trades if str(t.get("closed_at") or t.get("executed_at") or "") >= "2025-12-18"]
    return {
        "slot": slot_id,
        "strategy": strat,
        "symbol": sym,
        "tf": tf,
        "scenario": scenario,
        "mode": mode,
        "y1": _metrics_full(y1),
        "y2": _metrics_full(y2),
        "y3": _metrics_full(y3),
        "all": _metrics_full(trades),
    }


def main():
    tasks = [(s[0], s[1], s[2], s[3], sc, m) for sc in SCENARIOS for s in SLOTS for m in MODES]
    rows = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_one, t) for t in tasks]
        for f in as_completed(futs):
            r = f.result()
            rows.append(r)
            a = r["all"]
            print(f"{r['scenario']} | {r['slot']:13s} | {r['mode']:6s} | Y1=${r['y1']['net']:+8.2f}({r['y1']['pf']:.2f}) | Y2=${r['y2']['net']:+8.2f}({r['y2']['pf']:.2f}) | Y3=${r['y3']['net']:+8.2f}({r['y3']['pf']:.2f}) | {a['t']:4d}T WR={a['wr']:5.1f}% PF={a['pf']:.2f} Net=${a['net']:+9.2f} DD={a['dd']:5.2f}% GM={a['gm']}/{a['tm']}", flush=True)
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as fp:
        json.dump(rows, fp, indent=2)
    print(f"SAVED: {OUT_PATH}")


if __name__ == "__main__":
    main()
