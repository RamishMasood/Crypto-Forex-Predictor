"""Read-Only Verification: GBP/USD 15m (M5_VWAP_PULLBACK_M1_LIMIT) at $150 Risk Cap & 60.0 Batch Lot Size.
Uses production MT5BacktestEngine.run_backtest() ONLY. Does not touch any live config or preset.
"""
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
OUT_PATH = os.path.join(ROOT_DIR, "reports", "verify_gbpusd_15m_read_only.json")

RAW_SPREAD = {"GBP/USD": 0.00002, "XAU/USD": 0.12, "BTC/USD": 1.50}
RAW_COMM = {"GBP/USD": 7.00, "XAU/USD": 7.00, "BTC/USD": 4.00}
STD_FB = {"GBP/USD": 0.00012, "XAU/USD": 0.24, "BTC/USD": 6.40}

TESTS = {
    "A_GBP_15m": {
        "symbols": ["GBP/USD"],
        "timeframes": ["15m"],
        "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
        "whitelist": {"M5_VWAP_PULLBACK_M1_LIMIT": [["GBP/USD", "15m"]]},
        "max_conc": 1,
    },
    "B_Preset2_2Pair": {
        "symbols": ["XAU/USD", "BTC/USD"],
        "timeframes": ["5m", "15m"],
        "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_PDH_PDL_LIQ_RECLAIM"],
        "whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
            "SWARM_PDH_PDL_LIQ_RECLAIM": [["BTC/USD", "15m"]],
        },
        "max_conc": 2,
    },
    "C_3Pair_Core": {
        "symbols": ["XAU/USD", "BTC/USD", "GBP/USD"],
        "timeframes": ["5m", "15m"],
        "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_PDH_PDL_LIQ_RECLAIM"],
        "whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"], ["GBP/USD", "15m"]],
            "SWARM_PDH_PDL_LIQ_RECLAIM": [["BTC/USD", "15m"]],
        },
        "max_conc": 3,
    },
}


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD[sym])
    else:
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_FB[sym]) * 1.35
    return out


def _metrics(trades, init_bal=1000.0, risk_cap=150.0):
    if not trades:
        return {"t": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "trough": init_bal, "dd_usd": 0.0, "dd_pct": 0.0, "dd_r": 0.0, "big_sl": 0.0, "max_cl": 0, "gy": "0/0", "gm_pct": 0.0}
    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins = sum(1 for b in st if float(b.get("profit", 0.0)) > 0.05)
    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    eq, pk, trough, max_dd = init_bal, init_bal, init_bal, 0.0
    max_dd_pct = 0.0
    big_sl = 0.0
    cur_cl = max_cl = 0
    yr_pnl = defaultdict(float)
    mo_pnl = defaultdict(float)
    for b in st:
        p = float(b.get("profit", 0.0))
        eq += p
        if eq > pk:
            pk = eq
        if eq < trough:
            trough = eq
        dd = pk - eq
        if dd > max_dd:
            max_dd = dd
        ddp = (dd / pk * 100.0) if pk > 0 else 0.0
        if ddp > max_dd_pct:
            max_dd_pct = ddp
        if p < -0.05:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)
            big_sl = max(big_sl, abs(p))
        elif p > 0.05:
            cur_cl = 0
        ds = str(b.get("closed_at") or b.get("executed_at") or "")
        if len(ds) >= 7:
            yr_pnl[ds[:4]] += p
            mo_pnl[ds[:7]] += p
    gy = f"{sum(1 for v in yr_pnl.values() if v > 0)}/{len(yr_pnl)}"
    gm_pct = round(100.0 * sum(1 for v in mo_pnl.values() if v > 0) / max(1, len(mo_pnl)), 1)
    return {
        "t": len(st),
        "wr": round(100.0 * wins / len(st), 1),
        "pf": pf,
        "net": round(net, 2),
        "trough": round(trough, 2),
        "dd_usd": round(max_dd, 2),
        "dd_pct": round(max_dd_pct, 1),
        "dd_r": round(max_dd / risk_cap, 2),
        "big_sl": round(big_sl, 2),
        "max_cl": max_cl,
        "gy": gy,
        "gm_pct": gm_pct,
        "years": {k: round(v, 2) for k, v in sorted(yr_pnl.items())},
    }


def _run_one(task):
    test_name, scenario = task
    tc = TESTS[test_name]
    feeds, bsyms, smaps = {}, {}, {}
    for sym in tc["symbols"]:
        d = {}
        for tf in set(tc["timeframes"]) | {"1h"}:
            df = load_cached_mt5_data(sym, tf)
            if df is not None and not df.empty:
                d[tf] = _apply_friction(df, sym, scenario) if tf in tc["timeframes"] else df
        feeds[sym] = d
        bsyms[sym] = sym.replace("/", "") + ("m" if scenario == "S2_STD_FRICTION" else "")
        smaps[sym] = float(RAW_SPREAD[sym]) if scenario == "S3_RAW_FRICTION" else float(STD_FB[sym]) * 1.35

    cfg = {
        "selected_symbols": tc["symbols"],
        "timeframes": tc["timeframes"],
        "active_strategies": tc["strategies"],
        "strategy_pair_whitelist": tc["whitelist"],
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "NATIVE",
        "date_from": "2023-12-18",
        "date_to": "2026-12-18",
        "initial_balance": 1000.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 150.0,
        "batch_lot_size": 60.0,
        "max_concurrent_batches": tc["max_conc"],
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 100.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "worst_case_sl_first": True,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "smart_solution_enabled": False,
        "breakeven_mode": "tight",
        "allow_same_tf_trades": False,
        "allow_diff_strat_same_tf": False,
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.60,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "commission_per_lot": 0.0 if scenario == "S2_STD_FRICTION" else 7.0,
        "slippage_pips": 1.0 if scenario == "S3_RAW_FRICTION" else 1.5,
        "preloaded_feeds": {"data_feeds": feeds, "broker_symbols": bsyms, "spread_maps": smaps},
    }
    res = MT5BacktestEngine().run_backtest(cfg)
    trades = res.get("closed_batches") or []
    m = _metrics(trades, 1000.0, 150.0)
    by_combo = Counter((t.get("strategy_used"), t.get("symbol"), t.get("timeframe")) for t in trades)
    combo_pnl = defaultdict(float)
    lots_by_sym = defaultdict(list)
    for t in trades:
        k = f"{t.get('strategy_used')}|{t.get('symbol')}|{t.get('timeframe')}"
        combo_pnl[k] += float(t.get("profit", 0.0))
        lots_by_sym[t.get("symbol")].append(float(t.get("total_lots") or t.get("lot_tp1") or 0.0))
    leaks = 0
    for (sk, sym, tf), cnt in by_combo.items():
        allowed = tc["whitelist"].get(sk, [])
        if [sym, tf] not in allowed:
            leaks += cnt
    lot_stats = {}
    for sym, lts in lots_by_sym.items():
        lot_stats[sym] = {
            "min": round(min(lts), 2),
            "median": round(statistics.median(lts), 2),
            "max": round(max(lts), 2),
        }
    return {
        "test": test_name,
        "scenario": scenario,
        "metrics": m,
        "leaks": leaks,
        "by_combo": {f"{k[0]}|{k[1]}|{k[2]}": {"trades": v, "pnl": round(combo_pnl[f"{k[0]}|{k[1]}|{k[2]}"], 2)} for k, v in by_combo.items()},
        "lot_stats": lot_stats,
    }


def main():
    tasks = [(tn, sc) for tn in TESTS for sc in ("S2_STD_FRICTION", "S3_RAW_FRICTION")]
    out = []
    with ProcessPoolExecutor(max_workers=4) as ex:
        for f in as_completed([ex.submit(_run_one, t) for t in tasks]):
            r = f.result()
            out.append(r)
            m = r["metrics"]
            print(f"{r['test']:16s} | {r['scenario']:15s} | {m['t']:4d}T | WR={m['wr']:5.1f}% | PF={m['pf']:.2f} | Net=${m['net']:+9.2f} | Trough=${m['trough']:+8.2f} | DD=${m['dd_usd']:7.2f} ({m['dd_pct']:5.1f}%, {m['dd_r']:.2f}R) | BigSL=${m['big_sl']:6.2f} | MCL={m['max_cl']} | GY={m['gy']} | GM={m['gm_pct']}% | Leaks={r['leaks']}", flush=True)
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as fp:
        json.dump(out, fp, indent=2)
    print("SAVED:", OUT_PATH)


if __name__ == "__main__":
    main()
