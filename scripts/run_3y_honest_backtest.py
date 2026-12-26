#!/usr/bin/env python3
"""
Read-Only 3-Year Honest Backtest (No Same-Bar Limit-Fill Lookahead)
====================================================================
Runs Preset 1, Preset 2, and Preset 3 directly against MT5 historical OHLCV bars
(ONLY required TFs — zero tick downloads), chunked year-by-year for low RAM usage.
"""

from __future__ import annotations

import gc
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import MetaTrader5 as mt5
import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.config.preset_loader import apply_verified_cent_preset
from src.data.forex_feeds import MT5ExnessProvider
from src.engine.backtest_engine import MT5BacktestEngine

REPORT_PATH = os.path.join(ROOT_DIR, "scripts", "honest_3y_backtest_report.json")
PRESET_IDS = [
    "cent_gold_5m_safest",
    "raw_dual_xau5m_btc15m",
    "raw_trio_xau5m_gbp15m_btc15m",
]

# Only fetch the exact timeframes each symbol needs (massive RAM & speed win)
REQUIRED_TFS = {
    "XAU/USD": ["5m", "15m", "1h"],
    "BTC/USD": ["15m", "1h"],
    "GBP/USD": ["15m", "1h"],
}

CHUNKS = [
    ("2023-12-18", "2024-12-18"),
    ("2024-12-18", "2025-12-18"),
    ("2025-12-18", "2026-12-22"),
]


def _summarize(trades: List[Dict[str, Any]], initial_balance: float = 1000.0) -> Dict[str, Any]:
    n = len(trades)
    pnls = [float(t.get("profit", 0.0)) for t in trades]
    wins = sum(1 for p in pnls if p > 0.05)
    losses = sum(1 for p in pnls if p < -0.05)
    wr = round(wins / n * 100.0, 1) if n > 0 else 0.0
    gp = sum(p for p in pnls if p > 0)
    gl = sum(abs(p) for p in pnls if p < 0)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    net = round(sum(pnls), 2)

    bal = initial_balance
    peak = initial_balance
    max_dd = 0.0
    by_year: Dict[str, float] = defaultdict(float)
    for t in sorted(trades, key=lambda x: str(x.get("closed_at") or x.get("executed_at") or "")):
        p = float(t.get("profit", 0.0))
        bal += p
        if bal > peak:
            peak = bal
        dd = peak - bal
        if dd > max_dd:
            max_dd = dd
        yr = str(t.get("closed_at") or t.get("executed_at") or "")[:4]
        if yr.isdigit():
            by_year[yr] += p

    avg_risk = float(np.mean([float(t.get("risk_usd", 150.0) or 150.0) for t in trades])) if trades else 150.0
    max_dd_r = round(max_dd / avg_risk, 2) if avg_risk > 0 else 0.0
    green_yrs = sum(1 for v in by_year.values() if v > 0)
    total_yrs = len(by_year)
    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "wr": wr,
        "pf": pf,
        "net_pnl": net,
        "max_dd_usd": round(max_dd, 2),
        "max_dd_r": max_dd_r,
        "green_years": f"{green_yrs}/{total_yrs}",
        "by_year": {k: round(v, 2) for k, v in sorted(by_year.items())},
    }


def main() -> int:
    if not mt5.initialize():
        print("ERROR: mt5.initialize() failed:", mt5.last_error())
        return 1

    try:
        ex = MT5ExnessProvider()
        broker_syms = {sym: ex.get_exness_symbol(sym) for sym in REQUIRED_TFS}
        engine = MT5BacktestEngine()

        all_trades: Dict[str, List[Dict[str, Any]]] = {pid: [] for pid in PRESET_IDS}

        for c_start_s, c_end_s in CHUNKS:
            d_from = datetime.fromisoformat(c_start_s).replace(tzinfo=timezone.utc)
            d_to = datetime.fromisoformat(c_end_s).replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
            warmup_from = d_from - timedelta(days=14)
            print(f"\n--- Chunk {c_start_s} -> {c_end_s} ---")

            data_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
            spread_maps: Dict[str, float] = {}
            for sym, tfs in REQUIRED_TFS.items():
                data_feeds[sym] = {}
                for tf in tfs:
                    df, _, sp_val = MT5BacktestEngine.fetch_mt5_data(sym, tf, warmup_from, d_to)
                    if df is not None and len(df) >= 30:
                        df.attrs["symbol"] = sym
                        data_feeds[sym][tf] = df
                        if sp_val:
                            spread_maps[sym] = sp_val

            for pid in PRESET_IDS:
                cfg = apply_verified_cent_preset(pid, {}, is_autonomous=False)
                p_syms = list(cfg["selected_symbols"])
                p_feeds = {s: data_feeds[s] for s in p_syms if s in data_feeds}
                cfg.update({
                    "date_from": c_start_s,
                    "date_to": c_end_s,
                    "sim_start_utc": d_from.isoformat(),
                    "initial_balance": 1000.0,
                    "max_dollar_risk": 150.0,
                    "batch_lot_size": 60.0,
                    "sl_atr_mult": 1.00,
                    "tp1_atr_mult": 0.60,
                    "tp2_rr_mult": 1.20,
                    "tp3_rr_mult": 1.50,
                    "tp1_booking_pct": 100.0,
                    "tp2_booking_pct": 0.0,
                    "tp3_booking_pct": 0.0,
                    "execution_mode": "NATIVE",
                    "active_sessions": ["London Session", "New York Session"],
                    "worst_case_sl_first": True,
                    "min_sl_spread_mult": 4.0,
                    "max_consecutive_sl_per_strategy_day": 3,
                    "commission_per_lot": 0.0,
                    "slippage_pips": 0.0,
                    "enable_swaps": False,
                    "skip_state_save": True,
                    "fail_fast_synthetic": True,
                    "preloaded_feeds": {
                        "data_feeds": p_feeds,
                        "broker_symbols": broker_syms,
                        "spread_maps": spread_maps,
                    },
                })
                res = engine.run_backtest(cfg)
                cb = res.get("closed_batches", [])
                all_trades[pid].extend(cb)
                print(f"  {pid:30s}: {len(cb):4d} trades | WR={res.get('win_rate')}% | Net=${res.get('net_profit'):+,.2f}")

            del data_feeds
            gc.collect()

        results: Dict[str, Any] = {"window": "2023-12-18 -> 2026-12-22", "presets": {}}
        print("\n### 3-Year Honest Multi-Year Summary (No Lookahead, Bar Spread + $0 Comm)")
        print("| Preset | Trades | WR % | PF | Net PnL ($) | Max DD ($ / R) | Green Years | Yearly PnL |")
        print("|--------|--------|------|----|-------------|----------------|-------------|------------|")
        for pid in PRESET_IDS:
            sm = _summarize(all_trades[pid], 1000.0)
            results["presets"][pid] = sm
            yr_str = " | ".join(f"{y}: ${v:+,.0f}" for y, v in sm["by_year"].items())
            print(
                f"| `{pid}` | {sm['trades']} | {sm['wr']}% | {sm['pf']} | "
                f"${sm['net_pnl']:+,.2f} | ${sm['max_dd_usd']:,.2f} ({sm['max_dd_r']}R) | {sm['green_years']} | {yr_str} |"
            )

        print("\n### Per-Pair & Direction Breakdown (Preset 3: Trio, No Lookahead)")
        print("| Pair / TF | Side | Trades | WR % | PF | Net PnL ($) |")
        print("|-----------|------|--------|------|----|-------------|")
        groups: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
        for t in all_trades["raw_trio_xau5m_gbp15m_btc15m"]:
            groups[(f"{t['symbol']} {t['timeframe']}", str(t["action"]).upper())].append(t)
        breakdown = {}
        for (ptf, side) in sorted(groups.keys()):
            st = _summarize(groups[(ptf, side)], 1000.0)
            breakdown[f"{ptf} {side}"] = st
            print(f"| {ptf} | {side} | {st['trades']} | {st['wr']}% | {st['pf']} | ${st['net_pnl']:+,.2f} |")
        results["pair_direction_breakdown"] = breakdown

        with open(REPORT_PATH, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        print(f"\nSaved -> {REPORT_PATH}")
        return 0
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
