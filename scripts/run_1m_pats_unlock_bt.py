"""
Book-Synthesized 1m Scalper Research: PATS_H2L2 70-75%+ WR Unlock & Portfolio Audit
===================================================================================
- Uses strictly real Exness MT5 historical 1m/5m/15m data (fail-fast if unavailable).
- Enforces worst_case_sl_first = True on ALL runs (both bullish and bearish bars).
- Runs Part A (T0-T4 + Bonus Checks) in parallel across US30, USTEC, XAU/USD, BTC/USD.
- Runs Part B Combined Multi-Asset 1m Portfolio (separately for Exness_Standard & Exness_Raw)
  with strict qualification gating (PF >= 1.30, H1 PF >= 1.10, H2 PF >= 1.10, Max DD <= 7.0%)
  and prints full Per-Asset + Week-by-Week Chronological Breakdown.
- Zero writes to live settings/state files; saves results to reports/1m_pats_unlock_report.json.
"""

from __future__ import annotations

import os
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import json
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.engine.backtest_engine import MT5BacktestEngine


BROKER_PROFILES: Dict[str, Dict[str, Any]] = {
    "Exness_Standard": {
        "spreads": {"US30": 1.21, "USTEC": 1.12, "XAU/USD": 0.24, "BTC/USD": 6.40},
        "comms": {"US30": 0.0, "USTEC": 0.0, "XAU/USD": 0.0, "BTC/USD": 0.0},
    },
    "Exness_Raw": {
        "spreads": {"US30": 0.07, "USTEC": 0.06, "XAU/USD": 0.078, "BTC/USD": 0.95},
        "comms": {"US30": 0.63, "USTEC": 0.63, "XAU/USD": 7.0, "BTC/USD": 4.0},
    },
}

SYMBOLS_1M = ["US30", "USTEC", "XAU/USD", "BTC/USD"]
PATS_SYMBOLS = ["US30", "USTEC", "XAU/USD"]


def _resample_htf(df_1m: pd.DataFrame, rule: str) -> pd.DataFrame:
    tmp = df_1m[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
    tmp = tmp.set_index("timestamp").sort_index()
    res = tmp.resample(rule, label="left", closed="left").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }).dropna(subset=["close"]).reset_index()
    h = res["high"]
    l = res["low"]
    c = res["close"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    res["atr"] = tr.rolling(14, min_periods=1).mean().bfill().fillna(c * 0.002)
    res["spread"] = 0.0
    res["spread_price"] = 0.0
    return res


def fetch_overlapping_mt5_feeds(lookback_days: int = 90) -> Tuple[Dict[str, Dict[str, pd.DataFrame]], Dict[str, str], pd.Timestamp, pd.Timestamp, float]:
    now_dt = datetime.now(timezone.utc)
    d_from = now_dt - timedelta(days=lookback_days)
    raw: Dict[str, Dict[str, pd.DataFrame]] = {}
    broker_syms: Dict[str, str] = {}

    print(f"Fetching MT5 historical feeds ({lookback_days}d window up to {now_dt.isoformat()})...")
    for sym in SYMBOLS_1M:
        df1, bsym, _ = MT5BacktestEngine.fetch_mt5_data(sym, "1m", d_from, now_dt)
        if df1 is None or len(df1) < 1000:
            raise RuntimeError(f"FAIL_FAST: MT5 1m data unavailable for {sym} (got {0 if df1 is None else len(df1)} bars).")
        df5, _, _ = MT5BacktestEngine.fetch_mt5_data(sym, "5m", d_from, now_dt)
        df15, _, _ = MT5BacktestEngine.fetch_mt5_data(sym, "15m", d_from, now_dt)
        if df5 is None or len(df5) < 200:
            df5 = _resample_htf(df1, "5min")
        if df15 is None or len(df15) < 100:
            df15 = _resample_htf(df1, "15min")
        raw[sym] = {"1m": df1, "5m": df5, "15m": df15}
        broker_syms[sym] = bsym or sym
        print(
            f"  {sym:8s} ({broker_syms[sym]:7s}): "
            f"1m={len(df1):6d} ({df1['timestamp'].iloc[0]} -> {df1['timestamp'].iloc[-1]}) | "
            f"5m={len(df5):5d} | 15m={len(df15):4d}"
        )

    overlap_start = max(pd.Timestamp(raw[s]["1m"]["timestamp"].iloc[0]) for s in SYMBOLS_1M)
    overlap_end = min(pd.Timestamp(raw[s]["1m"]["timestamp"].iloc[-1]) for s in SYMBOLS_1M)
    overlap_days = round((overlap_end - overlap_start).total_seconds() / 86400.0, 2)

    feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    for sym in SYMBOLS_1M:
        df1 = raw[sym]["1m"]
        df1 = df1[(df1["timestamp"] >= overlap_start) & (df1["timestamp"] <= overlap_end)].reset_index(drop=True)
        df5 = raw[sym]["5m"]
        df5 = df5[df5["timestamp"] <= overlap_end].reset_index(drop=True)
        df15 = raw[sym]["15m"]
        df15 = df15[df15["timestamp"] <= overlap_end].reset_index(drop=True)
        feeds[sym] = {"1m": df1, "5m": df5, "15m": df15}

    print(
        f"\nOverlapping 1m Window: {overlap_start} -> {overlap_end} ({overlap_days:.2f} days)\n"
        + ", ".join(f"{s}: {len(feeds[s]['1m'])} bars" for s in SYMBOLS_1M)
    )
    return feeds, broker_syms, overlap_start, overlap_end, overlap_days


def _compute_metrics(
    closed: List[Dict[str, Any]],
    net_profit: float,
    max_dd_pct: float,
    overlap_start: pd.Timestamp,
    overlap_end: pd.Timestamp,
    overlap_days: float,
) -> Dict[str, Any]:
    trades = len(closed)
    trades_day = round(trades / max(overlap_days, 1e-6), 2)
    win_pnls = [float(b.get("profit", 0.0)) for b in closed if float(b.get("profit", 0.0)) > 0.0]
    loss_pnls = [float(b.get("profit", 0.0)) for b in closed if float(b.get("profit", 0.0)) < 0.0]
    wins = len(win_pnls)
    losses = len(loss_pnls)
    wr_pct = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
    gp = sum(win_pnls)
    gl = sum(abs(x) for x in loss_pnls)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    avg_win = round(gp / wins, 2) if wins > 0 else 0.0
    avg_loss = round(-gl / losses, 2) if losses > 0 else 0.0
    payoff = round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else 0.0

    holds: List[float] = []
    tp_c = sl_c = ts_c = 0
    total_fees_usd = 0.0
    for b in closed:
        try:
            t0 = pd.Timestamp(b.get("executed_at"))
            t1 = pd.Timestamp(b.get("closed_at"))
            holds.append(max(0.0, (t1 - t0).total_seconds() / 60.0))
        except Exception:
            pass
        er = str(b.get("exit_reason", "")).upper()
        if "TP" in er:
            tp_c += 1
        elif "SL" in er:
            sl_c += 1
        elif "TIME_STOP" in er or "END_OF_TEST" in er:
            ts_c += 1

        csize = MT5BacktestEngine.compute_contract_size(str(b.get("symbol", "")))
        sp_cost = float(b.get("spread_applied", 0.0)) * float(b.get("total_lots", 0.0)) * csize
        extra_cost = float(b.get("costs_usd", 0.0))
        total_fees_usd += (sp_cost + extra_cost)

    avg_hold_min = round(sum(holds) / len(holds), 1) if holds else 0.0
    tp_pct = round(100.0 * tp_c / trades, 1) if trades > 0 else 0.0
    sl_pct = round(100.0 * sl_c / trades, 1) if trades > 0 else 0.0
    ts_pct = round(100.0 * ts_c / trades, 1) if trades > 0 else 0.0
    fees_pct_gp = round((total_fees_usd / gp) * 100.0, 1) if gp > 0 else 0.0

    mid_dt = overlap_start + (overlap_end - overlap_start) / 2
    h1_gp = h1_gl = h2_gp = h2_gl = 0.0
    for b in closed:
        pnl = float(b.get("profit", 0.0))
        try:
            t_ex = pd.Timestamp(b.get("executed_at"))
            if t_ex.tzinfo is None:
                t_ex = t_ex.tz_localize("UTC")
        except Exception:
            t_ex = overlap_start
        if t_ex < mid_dt:
            if pnl > 0:
                h1_gp += pnl
            elif pnl < 0:
                h1_gl += abs(pnl)
        else:
            if pnl > 0:
                h2_gp += pnl
            elif pnl < 0:
                h2_gl += abs(pnl)

    h1_pf = round(h1_gp / h1_gl, 2) if h1_gl > 0 else (99.9 if h1_gp > 0 else 0.0)
    h2_pf = round(h2_gp / h2_gl, 2) if h2_gl > 0 else (99.9 if h2_gp > 0 else 0.0)

    return {
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "trades_day": trades_day,
        "wr_pct": wr_pct,
        "pf": pf,
        "net_pnl": round(net_profit, 2),
        "roi_pct": round((net_profit / 1000.0) * 100.0, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "payoff_ratio": payoff,
        "avg_hold_min": avg_hold_min,
        "tp_pct": tp_pct,
        "sl_pct": sl_pct,
        "ts_pct": ts_pct,
        "total_fees_usd": round(total_fees_usd, 2),
        "fees_pct_gp": fees_pct_gp,
        "h1_pf": h1_pf,
        "h2_pf": h2_pf,
    }


_WORKER_STATE: Dict[str, Any] = {}


def _init_worker(cache_path: str) -> None:
    with open(cache_path, "rb") as f:
        data = pickle.load(f)
    _WORKER_STATE["feeds"] = data["feeds"]
    _WORKER_STATE["broker_syms"] = data["broker_syms"]
    _WORKER_STATE["overlap_start"] = pd.Timestamp(data["overlap_start"])
    _WORKER_STATE["overlap_end"] = pd.Timestamp(data["overlap_end"])
    _WORKER_STATE["overlap_days"] = float(data["overlap_days"])


def _run_single_job(task: Dict[str, Any]) -> Dict[str, Any]:
    sym = task["symbol"]
    profile_name = task["profile"]
    prof = BROKER_PROFILES[profile_name]
    sp_val = float(prof["spreads"][sym])
    comm_val = float(prof["comms"][sym])

    feeds = _WORKER_STATE["feeds"]
    broker_syms = _WORKER_STATE["broker_syms"]
    df1 = feeds[sym]["1m"].copy()
    df1["spread_price"] = sp_val
    df5 = feeds[sym]["5m"]
    df15 = feeds[sym]["15m"]
    overlap_start = _WORKER_STATE["overlap_start"]
    overlap_end = _WORKER_STATE["overlap_end"]
    overlap_days = _WORKER_STATE["overlap_days"]

    t0 = time.time()
    eng = MT5BacktestEngine()
    res = eng.run_backtest(
        settings={
            "selected_symbols": [sym],
            "timeframes": ["1m"],
            "active_strategies": [task["strategy"]],
            "date_from": overlap_start.strftime("%Y-%m-%d"),
            "date_to": (overlap_end + timedelta(days=1)).strftime("%Y-%m-%d"),
            "initial_balance": 1000.0,
            "micro_risk_pct": 0.75,
            "max_dollar_risk": 0.0,
            "batch_lot_size": 0.01,
            "tp1_booking_pct": 100.0,
            "tp2_booking_pct": 0.0,
            "tp3_booking_pct": 0.0,
            "max_active_batches": 3,
            "max_micro_concurrent": 3,
            "max_daily_loss_pct": 3.0,
            "htf_filter_enabled": False,
            "regime_filter_enabled": False,
            "news_filter_enabled": True,
            "enable_swaps": False,
            "slippage_pips": 0.0,
            "worst_case_sl_first": True,
            "fail_fast_synthetic": True,
            "scalp_exit_mode": task["exit_mode"],
            "commission_per_lot": comm_val,
            "max_hold_bars": task["max_hold_bars"],
            "tp_atr_mult": task["tp_atr_mult"],
            "pats_min_15m_adx": task["pats_min_15m_adx"],
            "preloaded_feeds": {
                "data_feeds": {sym: {"1m": df1, "5m": df5, "15m": df15}},
                "broker_symbols": {sym: broker_syms[sym]},
                "spread_maps": {sym: sp_val},
            },
        }
    )
    elapsed = round(time.time() - t0, 1)
    m = _compute_metrics(
        res.get("closed_batches", []),
        float(res.get("net_profit", 0.0)),
        float(res.get("max_drawdown_pct", 0.0)),
        overlap_start,
        overlap_end,
        overlap_days,
    )
    return {
        "variant": task["variant"],
        "strategy": task["strategy"],
        "symbol": sym,
        "profile": profile_name,
        "exit_mode": task["exit_mode"],
        "max_hold_bars": task["max_hold_bars"],
        "tp_atr_mult": task["tp_atr_mult"],
        "pats_min_15m_adx": task["pats_min_15m_adx"],
        "elapsed_s": elapsed,
        **m,
    }


def _run_portfolio_job(task: Dict[str, Any]) -> Dict[str, Any]:
    profile_name = task["profile"]
    prof = BROKER_PROFILES[profile_name]
    qual_rows = task["qual_rows"]
    feeds = _WORKER_STATE["feeds"]
    broker_syms = _WORKER_STATE["broker_syms"]
    overlap_start = _WORKER_STATE["overlap_start"]
    overlap_end = _WORKER_STATE["overlap_end"]
    overlap_days = _WORKER_STATE["overlap_days"]

    syms = sorted({r["symbol"] for r in qual_rows})
    strats = sorted({r["strategy"] for r in qual_rows})
    whitelist: Dict[str, List[str]] = {}
    overrides: Dict[str, Dict[str, Any]] = {}
    for r in qual_rows:
        whitelist.setdefault(r["strategy"], []).append(r["symbol"])
        overrides[f"{r['symbol']}::{r['strategy']}"] = {
            "scalp_exit_mode": r["exit_mode"],
            "max_hold_bars": r["max_hold_bars"],
            "tp_atr_mult": r["tp_atr_mult"],
            "pats_min_15m_adx": r["pats_min_15m_adx"],
        }

    pre_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    spread_maps: Dict[str, float] = {}
    comm_map: Dict[str, float] = {}
    for s in syms:
        sp = float(prof["spreads"][s])
        df1 = feeds[s]["1m"].copy()
        df1["spread_price"] = sp
        pre_feeds[s] = {"1m": df1, "5m": feeds[s]["5m"], "15m": feeds[s]["15m"]}
        spread_maps[s] = sp
        comm_map[s] = float(prof["comms"][s])

    t0 = time.time()
    eng = MT5BacktestEngine()
    res = eng.run_backtest(
        settings={
            "selected_symbols": syms,
            "timeframes": ["1m"],
            "active_strategies": strats,
            "date_from": overlap_start.strftime("%Y-%m-%d"),
            "date_to": (overlap_end + timedelta(days=1)).strftime("%Y-%m-%d"),
            "initial_balance": 1000.0,
            "micro_risk_pct": 0.75,
            "max_dollar_risk": 0.0,
            "batch_lot_size": 0.01,
            "tp1_booking_pct": 100.0,
            "tp2_booking_pct": 0.0,
            "tp3_booking_pct": 0.0,
            "max_active_batches": 3,
            "max_micro_concurrent": 3,
            "max_daily_loss_pct": 3.0,
            "htf_filter_enabled": False,
            "regime_filter_enabled": False,
            "news_filter_enabled": True,
            "enable_swaps": False,
            "slippage_pips": 0.0,
            "worst_case_sl_first": True,
            "fail_fast_synthetic": True,
            "commission_per_lot": 0.0,
            "commission_by_symbol": comm_map,
            "strategy_symbol_whitelist": whitelist,
            "symbol_strategy_overrides": overrides,
            "preloaded_feeds": {
                "data_feeds": pre_feeds,
                "broker_symbols": {s: broker_syms[s] for s in syms},
                "spread_maps": spread_maps,
            },
        }
    )
    elapsed = round(time.time() - t0, 1)
    closed = res.get("closed_batches", [])
    m = _compute_metrics(
        closed,
        float(res.get("net_profit", 0.0)),
        float(res.get("max_drawdown_pct", 0.0)),
        overlap_start,
        overlap_end,
        overlap_days,
    )

    # Per-asset contribution
    per_asset: Dict[str, Any] = {}
    for s in syms:
        sb = [b for b in closed if b.get("symbol") == s]
        s_net = sum(float(b.get("profit", 0.0)) for b in sb)
        per_asset[s] = {
            "strategies": whitelist_for_sym(qual_rows, s),
            **_compute_metrics(sb, s_net, 0.0, overlap_start, overlap_end, overlap_days),
        }

    # Week-by-week chronological breakdown across all calendar weeks (Mon..Sun)
    sorted_closed = sorted(closed, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    start_day = overlap_start.tz_convert("UTC").date()
    end_day = overlap_end.tz_convert("UTC").date()
    cur_monday = start_day - timedelta(days=start_day.weekday())
    weekly_rows: List[Dict[str, Any]] = []
    running_eq = 1000.0
    while cur_monday <= end_day:
        wk_end = cur_monday + timedelta(days=6)
        w_start_dt = pd.Timestamp(datetime(cur_monday.year, cur_monday.month, cur_monday.day, 0, 0, tzinfo=timezone.utc))
        w_end_dt = pd.Timestamp(datetime(wk_end.year, wk_end.month, wk_end.day, 23, 59, 59, tzinfo=timezone.utc))
        wb = []
        for b in sorted_closed:
            try:
                ct = pd.Timestamp(b.get("closed_at") or b.get("executed_at"))
                if ct.tzinfo is None:
                    ct = ct.tz_localize("UTC")
                if w_start_dt <= ct <= w_end_dt:
                    wb.append(b)
            except Exception:
                pass
        w_trades = len(wb)
        w_wins = sum(1 for b in wb if float(b.get("profit", 0.0)) > 0.0)
        w_losses = sum(1 for b in wb if float(b.get("profit", 0.0)) < 0.0)
        w_gp = sum(float(b.get("profit", 0.0)) for b in wb if float(b.get("profit", 0.0)) > 0.0)
        w_gl = sum(abs(float(b.get("profit", 0.0))) for b in wb if float(b.get("profit", 0.0)) < 0.0)
        w_net = round(sum(float(b.get("profit", 0.0)) for b in wb), 2)
        running_eq = round(running_eq + w_net, 2)
        w_wr = round((w_wins / w_trades) * 100.0, 1) if w_trades > 0 else 0.0
        w_pf = round(w_gp / w_gl, 2) if w_gl > 0 else (99.9 if w_gp > 0 else 0.0)
        weekly_rows.append({
            "week_label": f"{cur_monday.strftime('%Y-%m-%d')}..{wk_end.strftime('%m-%d')}",
            "trades": w_trades,
            "wins": w_wins,
            "losses": w_losses,
            "wr_pct": w_wr,
            "pf": w_pf,
            "net_pnl": w_net,
            "ending_equity": running_eq,
        })
        cur_monday += timedelta(days=7)

    return {
        "profile": profile_name,
        "qualifying_combos": [
            {
                "strategy": r["strategy"],
                "symbol": r["symbol"],
                "variant": r["variant"],
                "exit_mode": r["exit_mode"],
                "max_hold_bars": r["max_hold_bars"],
                "tp_atr_mult": r["tp_atr_mult"],
                "pats_min_15m_adx": r["pats_min_15m_adx"],
                "standalone_pf": r["pf"],
                "standalone_wr": r["wr_pct"],
            }
            for r in qual_rows
        ],
        "whitelist": whitelist,
        "elapsed_s": elapsed,
        "summary": {
            **m,
            "max_cons_losses": int(res.get("max_cons_losses", 0)),
            "final_equity": round(float(res.get("final_balance", 1000.0)), 2),
        },
        "per_asset": per_asset,
        "weekly": weekly_rows,
    }


def whitelist_for_sym(qual_rows: List[Dict[str, Any]], sym: str) -> List[str]:
    return sorted({f"{r['strategy']} ({r['variant']})" for r in qual_rows if r["symbol"] == sym})


def _print_part_a_table(title: str, rows: List[Dict[str, Any]]) -> None:
    print(f"\n{'=' * 142}")
    print(title)
    print(f"{'=' * 142}")
    hdr = (
        f"{'Variant':22s} | {'Sym':7s} | {'Profile':15s} | {'Tr':>4s} | {'Tr/d':>5s} | "
        f"{'WR%':>5s} | {'PF':>5s} | {'Net($)':>8s} | {'ROI%':>6s} | {'DD%':>5s} | "
        f"{'AvgW/AvgL':>14s} | {'Hold':>5s} | {'TP/SL/TS%':>15s} | {'Fee%':>5s} | {'H1':>5s} | {'H2':>5s}"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        wl_str = f"{r['avg_win']:+.2f}/{r['avg_loss']:+.2f}"
        mix_str = f"{r['tp_pct']:.0f}/{r['sl_pct']:.0f}/{r['ts_pct']:.0f}"
        print(
            f"{r['variant']:22s} | {r['symbol']:7s} | {r['profile']:15s} | {r['trades']:4d} | {r['trades_day']:5.2f} | "
            f"{r['wr_pct']:5.1f} | {r['pf']:5.2f} | {r['net_pnl']:+8.2f} | {r['roi_pct']:+6.2f} | {r['max_dd_pct']:5.2f} | "
            f"{wl_str:>14s} | {r['avg_hold_min']:5.1f} | {mix_str:>15s} | {r['fees_pct_gp']:5.1f} | {r['h1_pf']:5.2f} | {r['h2_pf']:5.2f}"
        )


def main() -> None:
    t_start = time.time()
    feeds, broker_syms, overlap_start, overlap_end, overlap_days = fetch_overlapping_mt5_feeds(lookback_days=90)

    os.makedirs(os.path.join(ROOT_DIR, "scratch"), exist_ok=True)
    cache_path = os.path.join(ROOT_DIR, "scratch", "1m_pats_unlock_feeds.pkl")
    with open(cache_path, "wb") as f_cache:
        pickle.dump({
            "feeds": feeds,
            "broker_syms": broker_syms,
            "overlap_start": overlap_start.isoformat(),
            "overlap_end": overlap_end.isoformat(),
            "overlap_days": overlap_days,
        }, f_cache)

    stage1_specs = [
        ("T0_Baseline_20m", "BOOK_1M_PATS_H2L2_SCALPER", PATS_SYMBOLS, "PATS_HIGH_WR", 20, 2.2, 0.0),
        ("T1_Hold_45m", "BOOK_1M_PATS_H2L2_SCALPER", PATS_SYMBOLS, "PATS_HIGH_WR", 45, 2.2, 0.0),
        ("T2_Hold_60m", "BOOK_1M_PATS_H2L2_SCALPER", PATS_SYMBOLS, "PATS_HIGH_WR", 60, 2.2, 0.0),
        ("T3_Fast_18ATR_Hold45", "BOOK_1M_PATS_H2L2_SCALPER", PATS_SYMBOLS, "PATS_HIGH_WR", 45, 1.8, 0.0),
        ("Bonus_US30_Volman_45", "BOOK_1M_PATS_H2L2_SCALPER", ["US30"], "VOLMAN_1TO1", 45, 2.2, 0.0),
        ("Bonus_BTC_Turtle_45", "BOOK_1M_TURTLE_SOUP_SWEEP", ["BTC/USD"], "PATS_HIGH_WR", 45, 2.2, 0.0),
    ]

    stage1_tasks: List[Dict[str, Any]] = []
    for var_name, strat_key, syms, ex_mode, hold_b, tp_m, adx_min in stage1_specs:
        for sym in syms:
            for prof_name in ("Exness_Standard", "Exness_Raw"):
                stage1_tasks.append({
                    "variant": var_name,
                    "strategy": strat_key,
                    "symbol": sym,
                    "profile": prof_name,
                    "exit_mode": ex_mode,
                    "max_hold_bars": hold_b,
                    "tp_atr_mult": tp_m,
                    "pats_min_15m_adx": adx_min,
                })

    max_workers = min(8, os.cpu_count() or 4)
    print(f"\nRunning Part A Stage 1 ({len(stage1_tasks)} runs across {max_workers} parallel workers, worst_case_sl_first=True)...", flush=True)
    part_a_rows: List[Dict[str, Any]] = []
    portfolios: Dict[str, Any] = {}
    best_t_name = "T1_Hold_45m"
    best_hold_b, best_tp_m = 45, 2.2
    try:
        with ProcessPoolExecutor(max_workers=max_workers, initializer=_init_worker, initargs=(cache_path,)) as pool:
            futs = [pool.submit(_run_single_job, t) for t in stage1_tasks]
            done_c = 0
            for fut in as_completed(futs):
                done_c += 1
                res_row = fut.result()
                part_a_rows.append(res_row)
                print(
                    f"  [{done_c:2d}/{len(stage1_tasks)}] {res_row['variant']:21s} {res_row['symbol']:7s} {res_row['profile']:15s} "
                    f"-> Tr={res_row['trades']:3d} WR={res_row['wr_pct']:5.1f}% PF={res_row['pf']:4.2f} Net=${res_row['net_pnl']:+7.2f} ({res_row['elapsed_s']}s)",
                    flush=True,
                )

            # Pick best variant among T1, T2, T3 based on qualification pass count + avg PF + sum Net PnL
            candidates_t1_t3 = {
                "T1_Hold_45m": (45, 2.2),
                "T2_Hold_60m": (60, 2.2),
                "T3_Fast_18ATR_Hold45": (45, 1.8),
            }
            best_score = (-1e9, -1e9, -1e9)
            print("\nSelecting best base variant from T1-T3 for T4_Trend_Gate_ADX18:")
            for vname in candidates_t1_t3:
                vrows = [r for r in part_a_rows if r["variant"] == vname]
                avg_pf = sum(r["pf"] for r in vrows) / max(len(vrows), 1)
                tot_net = sum(r["net_pnl"] for r in vrows)
                avg_wr = sum(r["wr_pct"] for r in vrows) / max(len(vrows), 1)
                pass_cnt = sum(1 for r in vrows if r["pf"] >= 1.30 and r["h1_pf"] >= 1.10 and r["h2_pf"] >= 1.10 and r["max_dd_pct"] <= 7.0)
                sc = (pass_cnt, round(avg_pf, 3), round(tot_net, 2))
                print(f"  {vname:22s}: passes={pass_cnt}/6 | avg_PF={avg_pf:.2f} | avg_WR={avg_wr:.1f}% | sum_Net=${tot_net:+.2f}")
                if sc > best_score:
                    best_score = sc
                    best_t_name = vname

            best_hold_b, best_tp_m = candidates_t1_t3[best_t_name]
            print(f"  -> Selected base for T4_Trend_Gate_ADX18: {best_t_name} (max_hold_bars={best_hold_b}, tp_atr_mult={best_tp_m}, pats_min_15m_adx=18.0)", flush=True)

            stage2_tasks: List[Dict[str, Any]] = []
            for sym in PATS_SYMBOLS:
                for prof_name in ("Exness_Standard", "Exness_Raw"):
                    stage2_tasks.append({
                        "variant": "T4_Trend_Gate_ADX18",
                        "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
                        "symbol": sym,
                        "profile": prof_name,
                        "exit_mode": "PATS_HIGH_WR",
                        "max_hold_bars": best_hold_b,
                        "tp_atr_mult": best_tp_m,
                        "pats_min_15m_adx": 18.0,
                    })

            print(f"\nRunning Part A Stage 2 ({len(stage2_tasks)} runs in parallel)...", flush=True)
            futs2 = [pool.submit(_run_single_job, t) for t in stage2_tasks]
            for idx_s2, fut in enumerate(as_completed(futs2), 1):
                res_row = fut.result()
                part_a_rows.append(res_row)
                print(
                    f"  [{idx_s2}/{len(stage2_tasks)}] {res_row['variant']:21s} {res_row['symbol']:7s} {res_row['profile']:15s} "
                    f"-> Tr={res_row['trades']:3d} WR={res_row['wr_pct']:5.1f}% PF={res_row['pf']:4.2f} Net=${res_row['net_pnl']:+7.2f} ({res_row['elapsed_s']}s)",
                    flush=True,
                )

            var_order = {
                "T0_Baseline_20m": 0,
                "T1_Hold_45m": 1,
                "T2_Hold_60m": 2,
                "T3_Fast_18ATR_Hold45": 3,
                "T4_Trend_Gate_ADX18": 4,
                "Bonus_US30_Volman_45": 5,
                "Bonus_BTC_Turtle_45": 6,
            }
            sym_order = {"US30": 0, "USTEC": 1, "XAU/USD": 2, "BTC/USD": 3}
            part_a_rows.sort(key=lambda r: (r["profile"], sym_order.get(r["symbol"], 9), var_order.get(r["variant"], 9)))

            for prof_name in ("Exness_Standard", "Exness_Raw"):
                _print_part_a_table(
                    f"PART A - {prof_name} ({overlap_days:.2f} Days, worst_case_sl_first=True)",
                    [r for r in part_a_rows if r["profile"] == prof_name],
                )

            # Part B — Qualification & Combined Multi-Asset Portfolio
            portfolio_tasks: List[Dict[str, Any]] = []
            for prof_name in ("Exness_Standard", "Exness_Raw"):
                passing = [
                    r for r in part_a_rows
                    if r["profile"] == prof_name
                    and r["pf"] >= 1.30
                    and r["h1_pf"] >= 1.10
                    and r["h2_pf"] >= 1.10
                    and r["max_dd_pct"] <= 7.0
                    and not (r["strategy"] == "BOOK_1M_PATS_H2L2_SCALPER" and r["symbol"] == "BTC/USD")
                ]
                best_by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
                for r in passing:
                    key = (r["strategy"], r["symbol"])
                    cur = best_by_pair.get(key)
                    if cur is None or (r["pf"], r["net_pnl"], r["wr_pct"]) > (cur["pf"], cur["net_pnl"], cur["wr_pct"]):
                        best_by_pair[key] = r

                qual_rows = list(best_by_pair.values())
                if not qual_rows:
                    print(f"\n[Part B - {prof_name}] No (Strategy, Symbol) met all qualification gates (PF>=1.30, H1/H2>=1.10, DD<=7.0%).")
                    portfolios[prof_name] = {"qualifying_combos": [], "summary": None, "per_asset": {}, "weekly": []}
                    continue

                portfolio_tasks.append({
                    "profile": prof_name,
                    "qual_rows": qual_rows,
                })

            if portfolio_tasks:
                print(f"\nRunning Part B Combined Multi-Asset Portfolios ({len(portfolio_tasks)} profiles in parallel)...", flush=True)
                futs_p = [pool.submit(_run_portfolio_job, t) for t in portfolio_tasks]
                for fut in as_completed(futs_p):
                    p_res = fut.result()
                    portfolios[p_res["profile"]] = p_res
    finally:
        try:
            if os.path.exists(cache_path):
                os.remove(cache_path)
        except Exception:
            pass

    for prof_name in ("Exness_Standard", "Exness_Raw"):
        p_res = portfolios.get(prof_name) or {}
        if not p_res.get("summary"):
            continue
        s = p_res["summary"]
        print(f"\n{'=' * 110}")
        print(f"PART B COMBINED 1m PORTFOLIO - {prof_name} (worst_case_sl_first=True, Max 3 Concurrent, Max 1/Symbol)")
        print(f"{'=' * 110}")
        print("Qualifying Combos:")
        for qc in p_res["qualifying_combos"]:
            print(
                f"  * {qc['strategy']:26s} | {qc['symbol']:7s} | {qc['variant']} "
                f"(exit={qc['exit_mode']}, hold={qc['max_hold_bars']}m, tp={qc['tp_atr_mult']}ATR, adx15>={qc['pats_min_15m_adx']}) "
                f"-> Standalone PF={qc['standalone_pf']:.2f}, WR={qc['standalone_wr']:.1f}%"
            )
        print(
            f"\nOverall Summary: Trades={s['trades']} ({s['trades_day']:.2f}/d) | WR={s['wr_pct']:.1f}% | "
            f"PF={s['pf']:.2f} | Net=${s['net_pnl']:+.2f} ({s['roi_pct']:+.2f}%) | MaxDD={s['max_dd_pct']:.2f}% | "
            f"MaxConsLoss={s['max_cons_losses']} | Fees={s['fees_pct_gp']:.1f}% of GP | H1 PF={s['h1_pf']:.2f} | H2 PF={s['h2_pf']:.2f} | FinalEq=${s['final_equity']:.2f}"
        )
        print("\nPer-Asset Contribution:")
        for sym, am in p_res["per_asset"].items():
            print(
                f"  {sym:8s} ({', '.join(am['strategies'])}): "
                f"Tr={am['trades']:3d} ({am['trades_day']:.2f}/d) | WR={am['wr_pct']:5.1f}% | PF={am['pf']:4.2f} | "
                f"Net=${am['net_pnl']:+7.2f} | Fees=${am['total_fees_usd']:.2f} ({am['fees_pct_gp']:.1f}% of GP) | "
                f"H1={am['h1_pf']:.2f}, H2={am['h2_pf']:.2f}"
            )
        print("\nWeek-by-Week Chronological Breakdown:")
        print(f"  {'Calendar Week':20s} | {'Tr':>4s} | {'W/L':>7s} | {'WR%':>5s} | {'PF':>5s} | {'Net($)':>8s} | {'EndEq($)':>9s}")
        print("  " + "-" * 72)
        for wk in p_res["weekly"]:
            wl = f"{wk['wins']}/{wk['losses']}"
            print(
                f"  {wk['week_label']:20s} | {wk['trades']:4d} | {wl:>7s} | {wk['wr_pct']:5.1f} | "
                f"{wk['pf']:5.2f} | {wk['net_pnl']:+8.2f} | {wk['ending_equity']:9.2f}"
            )

    os.makedirs(os.path.join(ROOT_DIR, "reports"), exist_ok=True)
    out_path = os.path.join(ROOT_DIR, "reports", "1m_pats_unlock_report.json")
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_total_s": round(time.time() - t_start, 1),
        "overlap_start_utc": overlap_start.isoformat(),
        "overlap_end_utc": overlap_end.isoformat(),
        "overlap_days": overlap_days,
        "worst_case_sl_first": True,
        "selected_t4_base": {"variant": best_t_name, "max_hold_bars": best_hold_b, "tp_atr_mult": best_tp_m},
        "feed_stats": {
            s: {
                "broker_symbol": broker_syms[s],
                "1m_bars": len(feeds[s]["1m"]),
                "5m_bars": len(feeds[s]["5m"]),
                "15m_bars": len(feeds[s]["15m"]),
                "1m_start": str(feeds[s]["1m"]["timestamp"].iloc[0]),
                "1m_end": str(feeds[s]["1m"]["timestamp"].iloc[-1]),
            }
            for s in SYMBOLS_1M
        },
        "part_a": part_a_rows,
        "part_b": portfolios,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"\nSaved full structured report to {out_path} in {payload['elapsed_total_s']}s.")


if __name__ == "__main__":
    main()
