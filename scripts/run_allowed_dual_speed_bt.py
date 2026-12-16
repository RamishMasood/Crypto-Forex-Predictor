"""
Allowed-Assets-Only Dual-Speed Discovery (NO Indices / NO Oil)
================================================================
Strictly 9 Approved Exness Symbols:
- Metals: XAU/USD, XAG/USD
- Crypto: BTC/USD, ETH/USD
- Forex:  GBP/USD, EUR/USD, USD/JPY, GBP/JPY, GBP/AUD

All simulations strictly enforce:
- Real Exness MT5 historical bars & symbol specs (fail_fast_synthetic = True)
- worst_case_sl_first = True (forces SL-first on all ambiguous candles)
- Bar-by-bar USD conversion via real USD/JPY and AUD/USD reference series
- Zero modification to live settings/state files (skip_state_save = True)
- Output saved to reports/allowed_dual_speed_report.json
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

ALLOWED_9 = [
    "XAU/USD", "XAG/USD",
    "BTC/USD", "ETH/USD",
    "GBP/USD", "EUR/USD", "USD/JPY", "GBP/JPY", "GBP/AUD",
]

B2_SYMBOLS = ["XAU/USD", "GBP/AUD", "GBP/JPY", "USD/JPY", "XAG/USD", "ETH/USD"]

RAW_SPREADS = {
    "XAU/USD": 0.078,
    "XAG/USD": 0.010,
    "BTC/USD": 0.95,
    "ETH/USD": 0.30,
    "GBP/USD": 0.00001,
    "EUR/USD": 0.00001,
    "USD/JPY": 0.002,
    "GBP/JPY": 0.006,
    "GBP/AUD": 0.00007,
}

RAW_COMMS = {
    "XAU/USD": 7.0,
    "XAG/USD": 7.0,
    "BTC/USD": 4.0,
    "ETH/USD": 0.80,
    "GBP/USD": 7.0,
    "EUR/USD": 7.0,
    "USD/JPY": 7.0,
    "GBP/JPY": 7.0,
    "GBP/AUD": 7.0,
}

FALLBACK_STD_SPREADS = {
    "XAU/USD": 0.20,
    "XAG/USD": 0.017,
    "BTC/USD": 6.40,
    "ETH/USD": 1.00,
    "GBP/USD": 0.00008,
    "EUR/USD": 0.00006,
    "USD/JPY": 0.010,
    "GBP/JPY": 0.020,
    "GBP/AUD": 0.00021,
}

_WORKER_DATA: Dict[str, Any] = {}


def _init_worker(cache_path: str) -> None:
    with open(cache_path, "rb") as f:
        _WORKER_DATA.update(pickle.load(f))


def _resample_htf(df_src: pd.DataFrame, rule: str) -> pd.DataFrame:
    tmp = df_src[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
    tmp = tmp.set_index("timestamp").sort_index()
    res = tmp.resample(rule, label="left", closed="left").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }).dropna(subset=["close"]).reset_index()
    h, l, c = res["high"], res["low"], res["close"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    res["atr"] = tr.rolling(14, min_periods=1).mean().bfill().fillna(c * 0.002)
    res["spread"] = 0.0
    res["spread_price"] = 0.0
    return res


def fetch_all_data() -> Dict[str, Any]:
    d1y_from = datetime(2025, 12, 16, 0, 0, tzinfo=timezone.utc)
    d_to = datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc)
    d55_warm_from = datetime(2026, 10, 15, 0, 0, tzinfo=timezone.utc)
    d55_sim_start = pd.Timestamp("2026-10-22 01:53:00+00:00")

    import MetaTrader5 as mt5
    from src.data.forex_feeds import MT5ExnessProvider
    provider = MT5ExnessProvider()
    if not provider.is_connected:
        raise RuntimeError("FAIL_FAST: Exness MT5 terminal is not connected.")

    std_spreads: Dict[str, float] = {}
    broker_syms: Dict[str, str] = {}
    specs: Dict[str, Dict[str, Any]] = {}

    print("1. Verifying Live Exness MT5 Symbol Specs for 9 Allowed Assets + AUD/USD...")
    for s in ALLOWED_9 + ["AUD/USD"]:
        bs = provider.get_exness_symbol(s)
        if not bs:
            raise RuntimeError(f"FAIL_FAST: MT5 symbol unavailable for {s}")
        info = mt5.symbol_info(bs)
        sp_price = float(getattr(info, "spread", 0) or 0) * float(getattr(info, "point", 0) or 0)
        if sp_price <= 0:
            sp_price = FALLBACK_STD_SPREADS.get(s, 0.0001)
        broker_syms[s] = bs
        if s in ALLOWED_9:
            std_spreads[s] = round(sp_price, 6)
        specs[s] = {
            "broker_symbol": bs,
            "contract_size": float(getattr(info, "trade_contract_size", 0) or 0),
            "volume_min": float(getattr(info, "volume_min", 0) or 0),
            "volume_step": float(getattr(info, "volume_step", 0) or 0),
            "point": float(getattr(info, "point", 0) or 0),
            "tick_value": float(getattr(info, "trade_tick_value", 0) or 0),
            "tick_size": float(getattr(info, "trade_tick_size", 0) or 0),
            "live_spread_price": round(sp_price, 6),
        }
        print(f"  {s:8s} -> {bs:8s} | csize={specs[s]['contract_size']:8.1f} | vmin={specs[s]['volume_min']:.2f} | tickv={specs[s]['tick_value']:.5f} | sp={specs[s]['live_spread_price']:.5f}")

    # Track A 1y 15m/30m feeds (+ AUD/USD 30m ref)
    print("\n2. Fetching 1-Year (2025-12-16 -> 2026-12-16) 15m & 30m MT5 Feeds...")
    track_a_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    ref_1y: Dict[str, pd.DataFrame] = {}
    for s in ALLOWED_9 + ["AUD/USD"]:
        d15, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "15m", d1y_from, d_to)
        d30, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "30m", d1y_from, d_to)
        if d15 is None or len(d15) < 500 or d30 is None or len(d30) < 300:
            raise RuntimeError(f"FAIL_FAST: 1y 15m/30m feed unavailable for {s}")
        if s in ("USD/JPY", "AUD/USD"):
            ref_1y[s] = d15[["timestamp", "close"]].copy()
        if s in ALLOWED_9:
            track_a_feeds[s] = {"15m": d15, "30m": d30}
            print(f"  {s:8s}: 15m={len(d15):5d} ({str(d15['timestamp'].iloc[0])[:10]} -> {str(d15['timestamp'].iloc[-1])[:10]}) | 30m={len(d30):5d}")

    # Track B/C ~55-day 1m + HTF feeds (+ AUD/USD 1m ref)
    print("\n3. Fetching Overlapping 1m (+ 5m/15m/30m/1h HTF Warmup) MT5 Feeds (~55d Target)...")
    raw_b: Dict[str, Dict[str, pd.DataFrame]] = {}
    for s in ALLOWED_9 + ["AUD/USD"]:
        d1, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "1m", d55_warm_from, d_to)
        if d1 is None or len(d1) < 10000:
            raise RuntimeError(f"FAIL_FAST: 1m feed unavailable for {s}")
        d5, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "5m", d55_warm_from, d_to)
        d15, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "15m", d55_warm_from, d_to)
        d30, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "30m", d55_warm_from, d_to)
        d1h, _, _ = MT5BacktestEngine.fetch_mt5_data(s, "1h", d1y_from, d_to)
        if d5 is None or len(d5) < 500:
            d5 = _resample_htf(d1, "5min")
        if d15 is None or len(d15) < 200:
            d15 = _resample_htf(d1, "15min")
        if d30 is None or len(d30) < 100:
            d30 = _resample_htf(d1, "30min")
        if d1h is None or len(d1h) < 100:
            d1h = _resample_htf(d1, "1h")
        raw_b[s] = {"1m": d1, "5m": d5, "15m": d15, "30m": d30, "1h": d1h}

    overlap_start = max(d55_sim_start, max(pd.Timestamp(raw_b[s]["1m"]["timestamp"].iloc[0]) for s in ALLOWED_9))
    overlap_end = min(pd.Timestamp(raw_b[s]["1m"]["timestamp"].iloc[-1]) for s in ALLOWED_9)
    overlap_days = round((overlap_end - overlap_start).total_seconds() / 86400.0, 2)

    track_b_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    ref_55d: Dict[str, pd.DataFrame] = {}
    for s in ALLOWED_9 + ["AUD/USD"]:
        d1 = raw_b[s]["1m"]
        d1_trim = d1[(d1["timestamp"] >= overlap_start) & (d1["timestamp"] <= overlap_end)].reset_index(drop=True)
        if s in ("USD/JPY", "AUD/USD"):
            ref_55d[s] = d1_trim[["timestamp", "close"]].copy()
        if s in ALLOWED_9:
            track_b_feeds[s] = {
                "1m": d1_trim,
                "5m": raw_b[s]["5m"][raw_b[s]["5m"]["timestamp"] <= overlap_end].reset_index(drop=True),
                "15m": raw_b[s]["15m"][raw_b[s]["15m"]["timestamp"] <= overlap_end].reset_index(drop=True),
                "30m": track_a_feeds[s]["30m"][track_a_feeds[s]["30m"]["timestamp"] <= overlap_end].reset_index(drop=True),
                "1h": raw_b[s]["1h"][raw_b[s]["1h"]["timestamp"] <= overlap_end].reset_index(drop=True),
            }

    print(
        f"  Overlapping 1m Window: {overlap_start} -> {overlap_end} ({overlap_days:.2f} days)\n"
        + ", ".join(f"{s}: {len(track_b_feeds[s]['1m'])}" for s in ALLOWED_9),
        flush=True,
    )

    init_refs = {
        "USD/JPY": float(ref_1y["USD/JPY"]["close"].iloc[-1]),
        "AUD/USD": float(ref_1y["AUD/USD"]["close"].iloc[-1]),
    }

    return {
        "specs": specs,
        "std_spreads": std_spreads,
        "broker_syms": broker_syms,
        "track_a_feeds": track_a_feeds,
        "track_b_feeds": track_b_feeds,
        "ref_1y": ref_1y,
        "ref_55d": ref_55d,
        "init_refs": init_refs,
        "a_start": pd.Timestamp("2025-12-16 00:00:00+00:00"),
        "a_end": min(pd.Timestamp(track_a_feeds[s]["30m"]["timestamp"].iloc[-1]) for s in ALLOWED_9),
        "b_start": overlap_start,
        "b_end": overlap_end,
        "b_days": overlap_days,
    }


def _compute_metrics(
    closed: List[Dict[str, Any]],
    net_profit: float,
    max_dd_pct: float,
    max_cons_losses: int,
    t_start: pd.Timestamp,
    t_end: pd.Timestamp,
    days: float,
    ref_rates: Dict[str, float],
    initial_balance: float = 1000.0,
) -> Dict[str, Any]:
    trades = len(closed)
    trades_day = round(trades / max(days, 1e-6), 2)
    win_pnls = [float(b.get("profit", 0.0)) for b in closed if float(b.get("profit", 0.0)) > 0.0]
    loss_pnls = [float(b.get("profit", 0.0)) for b in closed if float(b.get("profit", 0.0)) < 0.0]
    wins, losses = len(win_pnls), len(loss_pnls)
    wr_pct = round((wins / trades) * 100.0, 1) if trades > 0 else 0.0
    gp = sum(win_pnls)
    gl = sum(abs(x) for x in loss_pnls)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    avg_win = round(gp / wins, 2) if wins > 0 else 0.0
    avg_loss = round(-gl / losses, 2) if losses > 0 else 0.0

    holds: List[float] = []
    tp_c = sl_c = ts_c = ambig_c = 0
    total_fees_usd = 0.0
    monthly_pnl: Dict[str, float] = {}

    for b in closed:
        try:
            t0 = pd.Timestamp(b.get("executed_at"))
            t1 = pd.Timestamp(b.get("closed_at"))
            holds.append(max(0.0, (t1 - t0).total_seconds() / 60.0))
            mk = (t1.tz_convert("UTC") if t1.tzinfo else t1).strftime("%Y-%m")
            monthly_pnl[mk] = monthly_pnl.get(mk, 0.0) + float(b.get("profit", 0.0))
        except Exception:
            pass
        er = str(b.get("exit_reason", "")).upper()
        if "TP" in er:
            tp_c += 1
        elif "SL" in er:
            sl_c += 1
        elif "TIME_STOP" in er or "END_OF_TEST" in er:
            ts_c += 1
        if b.get("ambiguous_same_bar_sl_tp"):
            ambig_c += 1

        sym_b = str(b.get("symbol", ""))
        csize = MT5BacktestEngine.compute_contract_size(sym_b)
        sp_usd = MT5BacktestEngine.convert_delta_to_usd(
            float(b.get("spread_applied", 0.0)),
            sym_b,
            float(b.get("entry_price", 0.0)),
            csize,
            float(b.get("total_lots", 0.0)),
            ref_rates,
        )
        total_fees_usd += (abs(sp_usd) + float(b.get("costs_usd", 0.0)))

    prof_months = sum(1 for v in monthly_pnl.values() if v > 0)
    tot_months = len(monthly_pnl)
    avg_hold_min = round(sum(holds) / len(holds), 1) if holds else 0.0
    tp_pct = round(100.0 * tp_c / trades, 1) if trades > 0 else 0.0
    sl_pct = round(100.0 * sl_c / trades, 1) if trades > 0 else 0.0
    ts_pct = round(100.0 * ts_c / trades, 1) if trades > 0 else 0.0
    fees_pct_gp = round((total_fees_usd / gp) * 100.0, 1) if gp > 0 else 0.0

    mid_dt = t_start + (t_end - t_start) / 2
    h1_gp = h1_gl = h2_gp = h2_gl = 0.0
    for b in closed:
        pnl = float(b.get("profit", 0.0))
        try:
            t_ex = pd.Timestamp(b.get("executed_at"))
            if t_ex.tzinfo is None:
                t_ex = t_ex.tz_localize("UTC")
        except Exception:
            t_ex = t_start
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
        "roi_pct": round((net_profit / initial_balance) * 100.0, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "max_cons_losses": int(max_cons_losses),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "avg_hold_min": avg_hold_min,
        "tp_pct": tp_pct,
        "sl_pct": sl_pct,
        "ts_pct": ts_pct,
        "ambig_sl_tp_count": ambig_c,
        "total_fees_usd": round(total_fees_usd, 2),
        "fees_pct_gp": fees_pct_gp,
        "prof_months": f"{prof_months}/{tot_months}",
        "h1_pf": h1_pf,
        "h2_pf": h2_pf,
    }


def _run_track_a_job(task: Dict[str, Any]) -> Dict[str, Any]:
    sym = task["symbol"]
    tf = task["tf"]
    sp_val = float(_WORKER_DATA["std_spreads"][sym])
    df_tf = _WORKER_DATA["track_a_feeds"][sym][tf].copy()
    df_tf["spread_price"] = sp_val

    a_start = pd.Timestamp(_WORKER_DATA["a_start"])
    a_end = pd.Timestamp(_WORKER_DATA["a_end"])
    days = (a_end - a_start).total_seconds() / 86400.0

    t0 = time.time()
    eng = MT5BacktestEngine()
    res = eng.run_backtest(
        settings={
            "selected_symbols": [sym],
            "timeframes": [tf],
            "active_strategies": ["TOM_HOUGAARD"],
            "date_from": a_start.strftime("%Y-%m-%d"),
            "date_to": (a_end + timedelta(days=1)).strftime("%Y-%m-%d"),
            "initial_balance": 1000.0,
            "risk_pct_by_strategy": {"TOM_HOUGAARD": 1.0},
            "max_dollar_risk": 0.0,
            "batch_lot_size": 0.01,
            "tp1_booking_pct": 65.0,
            "tp2_booking_pct": 20.0,
            "tp3_booking_pct": 15.0,
            "max_active_batches": 2,
            "max_open_per_symbol": 1,
            "max_daily_loss_pct": 3.0,
            "enforce_daily_cb_all_strategies": True,
            "htf_filter_enabled": False,
            "regime_filter_enabled": True,
            "news_filter_enabled": True,
            "enable_swaps": False,
            "slippage_pips": 0.0,
            "worst_case_sl_first": True,
            "fail_fast_synthetic": True,
            "commission_per_lot": 0.0,
            "tom_allow_all_assets": True,
            "tom_allowed_tfs": [tf],
            "initial_ref_prices": _WORKER_DATA["init_refs"],
            "ref_price_feeds": _WORKER_DATA["ref_1y"],
            "skip_state_save": True,
            "preloaded_feeds": {
                "data_feeds": {sym: {tf: df_tf}},
                "broker_symbols": {sym: _WORKER_DATA["broker_syms"][sym]},
                "spread_maps": {sym: sp_val},
            },
        }
    )
    elapsed = round(time.time() - t0, 1)
    m = _compute_metrics(
        res.get("closed_batches", []),
        float(res.get("net_profit", 0.0)),
        float(res.get("max_drawdown_pct", 0.0)),
        int(res.get("max_cons_losses", 0)),
        a_start,
        a_end,
        days,
        _WORKER_DATA["init_refs"],
    )
    anchor_pass = (
        m["trades"] >= 25
        and m["pf"] >= 1.75
        and m["h1_pf"] >= 1.30
        and m["h2_pf"] >= 1.30
        and m["max_dd_pct"] <= 6.0
    )
    return {
        "strategy": "TOM_HOUGAARD",
        "symbol": sym,
        "tf": tf,
        "spread_used": sp_val,
        "anchor_pass": anchor_pass,
        "elapsed_s": elapsed,
        **m,
    }


def _run_track_b_job(task: Dict[str, Any]) -> Dict[str, Any]:
    sym = task["symbol"]
    prof_name = task["profile"]
    sp_val = float(_WORKER_DATA["std_spreads"][sym]) if prof_name == "Exness_Standard" else float(RAW_SPREADS[sym])
    comm_val = 0.0 if prof_name == "Exness_Standard" else float(RAW_COMMS[sym])

    feeds_sym = _WORKER_DATA["track_b_feeds"][sym]
    df1 = feeds_sym["1m"].copy()
    df1["spread_price"] = sp_val

    pre_sym: Dict[str, pd.DataFrame] = {
        "1m": df1,
        "5m": feeds_sym["5m"],
        "15m": feeds_sym["15m"],
    }
    if task.get("pats_vol_regime_enabled"):
        pre_sym["1h"] = feeds_sym["1h"]

    b_start = pd.Timestamp(_WORKER_DATA["b_start"])
    b_end = pd.Timestamp(_WORKER_DATA["b_end"])
    b_days = float(_WORKER_DATA["b_days"])

    t0 = time.time()
    eng = MT5BacktestEngine()
    res = eng.run_backtest(
        settings={
            "selected_symbols": [sym],
            "timeframes": ["1m"],
            "active_strategies": [task["strategy"]],
            "date_from": b_start.strftime("%Y-%m-%d"),
            "date_to": (b_end + timedelta(days=1)).strftime("%Y-%m-%d"),
            "initial_balance": 1000.0,
            "micro_risk_pct": 0.75,
            "max_dollar_risk": 0.0,
            "batch_lot_size": 0.01,
            "tp1_booking_pct": 100.0,
            "tp2_booking_pct": 0.0,
            "tp3_booking_pct": 0.0,
            "max_active_batches": 3,
            "max_micro_concurrent": 3,
            "max_open_per_symbol": 1,
            "max_daily_loss_pct": 3.0,
            "enforce_daily_cb_all_strategies": True,
            "htf_filter_enabled": False,
            "regime_filter_enabled": False,
            "news_filter_enabled": True,
            "enable_swaps": False,
            "slippage_pips": 0.0,
            "worst_case_sl_first": True,
            "fail_fast_synthetic": True,
            "scalp_exit_mode": "PATS_HIGH_WR",
            "commission_per_lot": comm_val,
            "max_hold_bars": task["max_hold_bars"],
            "tp_atr_mult": 2.2,
            "pats_min_15m_adx": task.get("pats_min_15m_adx", 0.0),
            "pats_vol_regime_enabled": bool(task.get("pats_vol_regime_enabled", False)),
            "pats_vol_regime_mult": 0.90,
            "initial_ref_prices": _WORKER_DATA["init_refs"],
            "ref_price_feeds": _WORKER_DATA["ref_55d"],
            "skip_state_save": True,
            "preloaded_feeds": {
                "data_feeds": {sym: pre_sym},
                "broker_symbols": {sym: _WORKER_DATA["broker_syms"][sym]},
                "spread_maps": {sym: sp_val},
            },
        }
    )
    elapsed = round(time.time() - t0, 1)
    m = _compute_metrics(
        res.get("closed_batches", []),
        float(res.get("net_profit", 0.0)),
        float(res.get("max_drawdown_pct", 0.0)),
        int(res.get("max_cons_losses", 0)),
        b_start,
        b_end,
        b_days,
        _WORKER_DATA["init_refs"],
    )
    return {
        "subtrack": task["subtrack"],
        "strategy": task["strategy"],
        "variant": task["variant"],
        "symbol": sym,
        "profile": prof_name,
        "max_hold_bars": task["max_hold_bars"],
        "pats_min_15m_adx": task.get("pats_min_15m_adx", 0.0),
        "pats_vol_regime_enabled": bool(task.get("pats_vol_regime_enabled", False)),
        "elapsed_s": elapsed,
        **m,
    }


def _run_track_c_job(task: Dict[str, Any]) -> Dict[str, Any]:
    prof_name = task["profile"]
    anchor_combos = task["anchor_combos"]
    fast_combos = task["fast_combos"]

    b_start = pd.Timestamp(_WORKER_DATA["b_start"])
    b_end = pd.Timestamp(_WORKER_DATA["b_end"])
    b_days = float(_WORKER_DATA["b_days"])

    pair_wl: Dict[str, List[Tuple[str, str]]] = {}
    overrides: Dict[str, Dict[str, Any]] = {}
    syms_set = set()
    tfs_set = set()
    active_strats = set()

    for ac in anchor_combos:
        s, tf = ac["symbol"], ac["tf"]
        syms_set.add(s)
        tfs_set.add(tf)
        active_strats.add("TOM_HOUGAARD")
        pair_wl.setdefault("TOM_HOUGAARD", []).append((s, tf))
        overrides[f"{s}::TOM_HOUGAARD"] = {
            "tom_allow_all_assets": True,
            "tom_allowed_tfs": [c["tf"] for c in anchor_combos if c["symbol"] == s],
        }

    for fc in fast_combos:
        s, sk = fc["symbol"], fc["strategy"]
        syms_set.add(s)
        tfs_set.add("1m")
        active_strats.add(sk)
        pair_wl.setdefault(sk, []).append((s, "1m"))
        overrides[f"{s}::{sk}"] = {
            "scalp_exit_mode": "PATS_HIGH_WR",
            "max_hold_bars": fc["max_hold_bars"],
            "tp_atr_mult": 2.2,
            "pats_min_15m_adx": fc.get("pats_min_15m_adx", 0.0),
            "pats_vol_regime_enabled": bool(fc.get("pats_vol_regime_enabled", False)),
            "pats_vol_regime_mult": 0.90,
        }

    syms = sorted(syms_set)
    tfs = sorted(tfs_set)
    pre_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    spread_maps: Dict[str, float] = {}
    comm_map: Dict[str, float] = {}

    for s in syms:
        sp = float(_WORKER_DATA["std_spreads"][s]) if prof_name == "Exness_Standard" else float(RAW_SPREADS[s])
        comm = 0.0 if prof_name == "Exness_Standard" else float(RAW_COMMS[s])
        spread_maps[s] = sp
        comm_map[s] = comm

        sym_src = _WORKER_DATA["track_b_feeds"][s]
        d1 = sym_src["1m"].copy()
        d1["spread_price"] = sp
        d5 = sym_src["5m"].copy()
        d15 = sym_src["15m"].copy()
        d30 = sym_src["30m"].copy()
        d30["spread_price"] = sp
        d15["spread_price"] = sp
        pre_feeds[s] = {"1m": d1, "5m": d5, "15m": d15, "30m": d30, "1h": sym_src["1h"]}

    risk_by_strat = {
        "TOM_HOUGAARD": 0.75,
        "BOOK_1M_TURTLE_SOUP_SWEEP": 0.50,
        "BOOK_1M_PATS_H2L2_SCALPER": 0.50,
    }

    t0 = time.time()
    eng = MT5BacktestEngine()
    res = eng.run_backtest(
        settings={
            "selected_symbols": syms,
            "timeframes": tfs,
            "active_strategies": sorted(active_strats),
            "date_from": b_start.strftime("%Y-%m-%d"),
            "date_to": (b_end + timedelta(days=1)).strftime("%Y-%m-%d"),
            "sim_start_utc": b_start.isoformat(),
            "initial_balance": 1000.0,
            "micro_risk_pct": 0.50,
            "risk_pct_by_strategy": risk_by_strat,
            "max_dollar_risk": 0.0,
            "batch_lot_size": 0.01,
            "tp1_booking_pct": 65.0,
            "tp2_booking_pct": 20.0,
            "tp3_booking_pct": 15.0,
            "max_active_batches": 3,
            "max_micro_concurrent": 3,
            "max_open_per_symbol": 1,
            "max_daily_loss_pct": 3.0,
            "enforce_daily_cb_all_strategies": True,
            "htf_filter_enabled": False,
            "regime_filter_enabled": True,
            "news_filter_enabled": True,
            "enable_swaps": False,
            "slippage_pips": 0.0,
            "worst_case_sl_first": True,
            "fail_fast_synthetic": True,
            "commission_per_lot": 0.0,
            "commission_by_symbol": comm_map,
            "strategy_pair_whitelist": pair_wl,
            "symbol_strategy_overrides": overrides,
            "initial_ref_prices": _WORKER_DATA["init_refs"],
            "ref_price_feeds": _WORKER_DATA["ref_55d"],
            "skip_state_save": True,
            "preloaded_feeds": {
                "data_feeds": pre_feeds,
                "broker_symbols": {s: _WORKER_DATA["broker_syms"][s] for s in syms},
                "spread_maps": spread_maps,
            },
        }
    )
    elapsed = round(time.time() - t0, 1)
    closed = res.get("closed_batches", [])
    overall = _compute_metrics(
        closed,
        float(res.get("net_profit", 0.0)),
        float(res.get("max_drawdown_pct", 0.0)),
        int(res.get("max_cons_losses", 0)),
        b_start,
        b_end,
        b_days,
        _WORKER_DATA["init_refs"],
    )
    overall["final_equity"] = round(float(res.get("final_balance", 1000.0)), 2)

    by_engine: Dict[str, Any] = {}
    for sk in sorted(active_strats):
        eb = [b for b in closed if b.get("strategy_used") == sk]
        e_net = sum(float(b.get("profit", 0.0)) for b in eb)
        by_engine[sk] = _compute_metrics(eb, e_net, 0.0, 0, b_start, b_end, b_days, _WORKER_DATA["init_refs"])

    by_asset: Dict[str, Any] = {}
    for s in syms:
        sb = [b for b in closed if b.get("symbol") == s]
        s_net = sum(float(b.get("profit", 0.0)) for b in sb)
        s_strats = sorted({f"{b.get('strategy_used')}[{b.get('timeframe')}]" for b in sb})
        by_asset[s] = {
            "active_tags": s_strats,
            **_compute_metrics(sb, s_net, 0.0, 0, b_start, b_end, b_days, _WORKER_DATA["init_refs"]),
        }

    # Weekly Chronological Breakdown
    sorted_closed = sorted(closed, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    start_day = b_start.tz_convert("UTC").date()
    end_day = b_end.tz_convert("UTC").date()
    cur_monday = start_day - timedelta(days=start_day.weekday())
    weekly: List[Dict[str, Any]] = []
    running_eq = 1000.0
    while cur_monday <= end_day:
        wk_end = cur_monday + timedelta(days=6)
        w0 = pd.Timestamp(datetime(cur_monday.year, cur_monday.month, cur_monday.day, 0, 0, tzinfo=timezone.utc))
        w1 = pd.Timestamp(datetime(wk_end.year, wk_end.month, wk_end.day, 23, 59, 59, tzinfo=timezone.utc))
        wb = []
        for b in sorted_closed:
            try:
                ct = pd.Timestamp(b.get("closed_at") or b.get("executed_at"))
                if ct.tzinfo is None:
                    ct = ct.tz_localize("UTC")
                if w0 <= ct <= w1:
                    wb.append(b)
            except Exception:
                pass
        w_tr = len(wb)
        w_wins = sum(1 for b in wb if float(b.get("profit", 0.0)) > 0.0)
        w_losses = sum(1 for b in wb if float(b.get("profit", 0.0)) < 0.0)
        w_gp = sum(float(b.get("profit", 0.0)) for b in wb if float(b.get("profit", 0.0)) > 0.0)
        w_gl = sum(abs(float(b.get("profit", 0.0))) for b in wb if float(b.get("profit", 0.0)) < 0.0)
        w_net = round(sum(float(b.get("profit", 0.0)) for b in wb), 2)
        running_eq = round(running_eq + w_net, 2)
        w_wr = round((w_wins / w_tr) * 100.0, 1) if w_tr > 0 else 0.0
        w_pf = round(w_gp / w_gl, 2) if w_gl > 0 else (99.9 if w_gp > 0 else 0.0)
        weekly.append({
            "week": f"{cur_monday.strftime('%Y-%m-%d')}..{wk_end.strftime('%m-%d')}",
            "trades": w_tr,
            "wins": w_wins,
            "losses": w_losses,
            "wr_pct": w_wr,
            "pf": w_pf,
            "net_pnl": w_net,
            "ending_equity": running_eq,
        })
        cur_monday += timedelta(days=7)

    return {
        "profile": prof_name,
        "elapsed_s": elapsed,
        "pinned_anchor": [{"symbol": c["symbol"], "tf": c["tf"], "pf_1y": c["pf"], "dd_1y": c["max_dd_pct"]} for c in anchor_combos],
        "pinned_fast": [{"strategy": c["strategy"], "symbol": c["symbol"], "variant": c["variant"], "pf_55d": c["pf"], "dd_55d": c["max_dd_pct"]} for c in fast_combos],
        "overall": overall,
        "by_engine": by_engine,
        "by_asset": by_asset,
        "weekly": weekly,
    }


def main() -> None:
    t_start = time.time()
    bundle = fetch_all_data()

    os.makedirs(os.path.join(ROOT_DIR, "scratch"), exist_ok=True)
    cache_path = os.path.join(ROOT_DIR, "scratch", "allowed_dual_feeds.pkl")
    with open(cache_path, "wb") as f_c:
        pickle.dump(bundle, f_c)

    track_a_tasks = [{"symbol": s, "tf": tf} for s in ALLOWED_9 for tf in ("15m", "30m")]

    track_b_tasks: List[Dict[str, Any]] = []
    for sym in ALLOWED_9:
        for var_name, hold_b in (("Hold45", 45), ("Hold25", 25)):
            for prof in ("Exness_Standard", "Exness_Raw"):
                track_b_tasks.append({
                    "subtrack": "B1_TURTLE",
                    "strategy": "BOOK_1M_TURTLE_SOUP_SWEEP",
                    "variant": var_name,
                    "symbol": sym,
                    "profile": prof,
                    "max_hold_bars": hold_b,
                    "pats_min_15m_adx": 0.0,
                    "pats_vol_regime_enabled": False,
                })
    b2_specs = [
        ("P1_Hold25_ADX20", 25, 20.0, False),
        ("P2_Hold30_ADX22", 30, 22.0, False),
        ("P3_Hold30_ADX20_VolGate", 30, 20.0, True),
    ]
    for sym in B2_SYMBOLS:
        for var_name, hold_b, adx_min, vg in b2_specs:
            for prof in ("Exness_Standard", "Exness_Raw"):
                track_b_tasks.append({
                    "subtrack": "B2_PATS",
                    "strategy": "BOOK_1M_PATS_H2L2_SCALPER",
                    "variant": var_name,
                    "symbol": sym,
                    "profile": prof,
                    "max_hold_bars": hold_b,
                    "pats_min_15m_adx": adx_min,
                    "pats_vol_regime_enabled": vg,
                })

    max_workers = min(8, os.cpu_count() or 4)
    track_a_rows: List[Dict[str, Any]] = []
    track_b_rows: List[Dict[str, Any]] = []
    track_c_results: Dict[str, Any] = {}

    try:
        with ProcessPoolExecutor(max_workers=max_workers, initializer=_init_worker, initargs=(cache_path,)) as pool:
            print(f"\nRunning Track A ({len(track_a_tasks)} 1-Year TOM_HOUGAARD runs across {max_workers} workers)...", flush=True)
            futs_a = [pool.submit(_run_track_a_job, t) for t in track_a_tasks]
            for i, f in enumerate(as_completed(futs_a), 1):
                r = f.result()
                track_a_rows.append(r)
                tag = "PASS" if r["anchor_pass"] else "FAIL"
                print(
                    f"  [A {i:2d}/{len(track_a_tasks)}] {r['symbol']:8s} {r['tf']:3s} -> "
                    f"Tr={r['trades']:3d} WR={r['wr_pct']:5.1f}% PF={r['pf']:5.2f} Net=${r['net_pnl']:+7.2f} DD={r['max_dd_pct']:5.2f}% Amb={r['ambig_sl_tp_count']:2d} [{tag}] ({r['elapsed_s']}s)",
                    flush=True,
                )

            print(f"\nRunning Track B ({len(track_b_tasks)} 55d 1m runs across {max_workers} workers)...", flush=True)
            futs_b = [pool.submit(_run_track_b_job, t) for t in track_b_tasks]
            for i, f in enumerate(as_completed(futs_b), 1):
                r = f.result()
                track_b_rows.append(r)
                print(
                    f"  [B {i:2d}/{len(track_b_tasks)}] {r['subtrack']:9s} {r['variant']:23s} {r['symbol']:8s} {r['profile']:15s} -> "
                    f"Tr={r['trades']:3d} WR={r['wr_pct']:5.1f}% PF={r['pf']:4.2f} Net=${r['net_pnl']:+7.2f} DD={r['max_dd_pct']:5.2f}% ({r['elapsed_s']}s)",
                    flush=True,
                )

            anchor_passing = [r for r in track_a_rows if r["anchor_pass"]]
            track_c_tasks = []
            for prof in ("Exness_Standard", "Exness_Raw"):
                fast_qual = [
                    r for r in track_b_rows
                    if r["profile"] == prof
                    and r["pf"] >= 1.30
                    and r["h1_pf"] >= 1.10
                    and r["h2_pf"] >= 1.10
                    and r["max_dd_pct"] <= 6.5
                ]
                best_fast: Dict[Tuple[str, str], Dict[str, Any]] = {}
                for r in fast_qual:
                    k = (r["strategy"], r["symbol"])
                    cur = best_fast.get(k)
                    if cur is None or (r["pf"], r["net_pnl"], r["wr_pct"]) > (cur["pf"], cur["net_pnl"], cur["wr_pct"]):
                        best_fast[k] = r
                fast_list = list(best_fast.values())
                if not anchor_passing and not fast_list:
                    print(f"\n[Track C - {prof}] No qualifying combos in Anchor or Fast layer.")
                    track_c_results[prof] = None
                    continue
                track_c_tasks.append({
                    "profile": prof,
                    "anchor_combos": anchor_passing,
                    "fast_combos": fast_list,
                })

            if track_c_tasks:
                print(f"\nRunning Track C Combined Dual-Speed Portfolios ({len(track_c_tasks)} profiles in parallel)...", flush=True)
                futs_c = [pool.submit(_run_track_c_job, t) for t in track_c_tasks]
                for f in as_completed(futs_c):
                    res_c = f.result()
                    track_c_results[res_c["profile"]] = res_c
    finally:
        try:
            if os.path.exists(cache_path):
                os.remove(cache_path)
        except Exception:
            pass

    # ── Print Formatted Tables ───────────────────────────────────────────────
    track_a_rows.sort(key=lambda r: (r["anchor_pass"], r["pf"], r["net_pnl"]), reverse=True)
    print(f"\n{'=' * 145}")
    print(f"TRACK A - 1-YEAR TOM_HOUGAARD AUDIT ({bundle['a_start'].strftime('%Y-%m-%d')} -> {bundle['a_end'].strftime('%Y-%m-%d')}, worst_case_sl_first=True, Trades >= 20)")
    print(f"{'=' * 145}")
    hdr_a = (
        f"{'Symbol':8s} | {'TF':3s} | {'Tr':>3s} | {'WR%':>5s} | {'PF':>5s} | {'Net($)':>8s} | {'ROI%':>6s} | {'DD%':>5s} | "
        f"{'MCL':>3s} | {'AvgW/AvgL':>14s} | {'AmbSL+TP':>8s} | {'Fee%':>5s} | {'ProfMo':>6s} | {'H1':>5s} | {'H2':>5s} | {'Gate':4s}"
    )
    print(hdr_a)
    print("-" * len(hdr_a))
    for r in track_a_rows:
        if r["trades"] < 20:
            continue
        wl = f"{r['avg_win']:+.2f}/{r['avg_loss']:+.2f}"
        gt = "PASS" if r["anchor_pass"] else "FAIL"
        print(
            f"{r['symbol']:8s} | {r['tf']:3s} | {r['trades']:3d} | {r['wr_pct']:5.1f} | {r['pf']:5.2f} | {r['net_pnl']:+8.2f} | "
            f"{r['roi_pct']:+6.2f} | {r['max_dd_pct']:5.2f} | {r['max_cons_losses']:3d} | {wl:>14s} | "
            f"{r['ambig_sl_tp_count']:8d} | {r['fees_pct_gp']:5.1f} | {r['prof_months']:>6s} | {r['h1_pf']:5.2f} | {r['h2_pf']:5.2f} | {gt:4s}"
        )
    low_tr = [f"{r['symbol']}({r['tf']}):{r['trades']}T" for r in track_a_rows if r["trades"] < 20]
    if low_tr:
        print(f"Below 20 trades omitted from table: {', '.join(low_tr)}")

    track_b_rows.sort(key=lambda r: (r["profile"], r["pf"], r["net_pnl"]), reverse=True)
    for prof in ("Exness_Standard", "Exness_Raw"):
        print(f"\n{'=' * 145}")
        print(f"TRACK B RANKED TABLE - {prof} ({bundle['b_days']:.2f} Days, worst_case_sl_first=True)")
        print(f"{'=' * 145}")
        hdr_b = (
            f"{'Strategy':26s} | {'Variant':23s} | {'Symbol':8s} | {'Tr':>4s} | {'Tr/d':>5s} | {'WR%':>5s} | {'PF':>5s} | "
            f"{'Net($)':>8s} | {'ROI%':>6s} | {'DD%':>5s} | {'AvgW/AvgL':>14s} | {'TP/SL/TS%':>13s} | {'Fee%':>5s} | {'H1':>5s} | {'H2':>5s}"
        )
        print(hdr_b)
        print("-" * len(hdr_b))
        for r in [x for x in track_b_rows if x["profile"] == prof]:
            wl = f"{r['avg_win']:+.2f}/{r['avg_loss']:+.2f}"
            mix = f"{r['tp_pct']:.0f}/{r['sl_pct']:.0f}/{r['ts_pct']:.0f}"
            print(
                f"{r['strategy']:26s} | {r['variant']:23s} | {r['symbol']:8s} | {r['trades']:4d} | {r['trades_day']:5.2f} | {r['wr_pct']:5.1f} | {r['pf']:5.2f} | "
                f"{r['net_pnl']:+8.2f} | {r['roi_pct']:+6.2f} | {r['max_dd_pct']:5.2f} | {wl:>14s} | {mix:>13s} | {r['fees_pct_gp']:5.1f} | {r['h1_pf']:5.2f} | {r['h2_pf']:5.2f}"
            )

    for prof in ("Exness_Standard", "Exness_Raw"):
        rc = track_c_results.get(prof)
        if not rc:
            continue
        ov = rc["overall"]
        print(f"\n{'=' * 115}")
        print(f"TRACK C COMBINED ALLOWED-ONLY DUAL-SPEED PORTFOLIO - {prof} (Max 1/Sym, Max 3 Concurrent, worst_case_sl_first=True)")
        print(f"{'=' * 115}")
        print("Pinned Anchor Layer (0.75% risk):", rc["pinned_anchor"])
        print("Pinned Fast 1m Layer (0.50% risk):", rc["pinned_fast"])
        print(
            f"\nOverall Dual-Speed Summary: Trades={ov['trades']} ({ov['trades_day']:.2f}/d) | WR={ov['wr_pct']:.1f}% | "
            f"PF={ov['pf']:.2f} | Net=${ov['net_pnl']:+.2f} ({ov['roi_pct']:+.2f}%) | MaxDD={ov['max_dd_pct']:.2f}% | "
            f"MaxCL={ov['max_cons_losses']} | Fees={ov['fees_pct_gp']:.1f}% of GP | H1={ov['h1_pf']:.2f} | H2={ov['h2_pf']:.2f} | FinalEq=${ov['final_equity']:.2f}"
        )
        print("\nPer-Engine Contribution:")
        for sk, em in rc["by_engine"].items():
            print(f"  {sk:28s}: Tr={em['trades']:3d} | WR={em['wr_pct']:5.1f}% | PF={em['pf']:5.2f} | Net=${em['net_pnl']:+7.2f} | Fees=${em['total_fees_usd']:.2f} | H1={em['h1_pf']:.2f}, H2={em['h2_pf']:.2f}")
        print("\nPer-Asset Contribution:")
        for sym, am in rc["by_asset"].items():
            print(f"  {sym:8s} ({', '.join(am['active_tags'])}): Tr={am['trades']:3d} | WR={am['wr_pct']:5.1f}% | PF={am['pf']:5.2f} | Net=${am['net_pnl']:+7.2f} | Fees=${am['total_fees_usd']:.2f} | H1={am['h1_pf']:.2f}, H2={am['h2_pf']:.2f}")
        print("\nWeek-by-Week Chronological Table:")
        print(f"  {'Calendar Week':20s} | {'Tr':>4s} | {'W/L':>7s} | {'WR%':>5s} | {'PF':>5s} | {'Net($)':>8s} | {'EndEq($)':>9s}")
        print("  " + "-" * 72)
        for wk in rc["weekly"]:
            wl = f"{wk['wins']}/{wk['losses']}"
            print(f"  {wk['week']:20s} | {wk['trades']:4d} | {wl:>7s} | {wk['wr_pct']:5.1f} | {wk['pf']:5.2f} | {wk['net_pnl']:+8.2f} | {wk['ending_equity']:9.2f}")

    os.makedirs(os.path.join(ROOT_DIR, "reports"), exist_ok=True)
    out_path = os.path.join(ROOT_DIR, "reports", "allowed_dual_speed_report.json")
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_total_s": round(time.time() - t_start, 1),
        "allowed_symbols": ALLOWED_9,
        "worst_case_sl_first": True,
        "mt5_specs": bundle["specs"],
        "track_a_window": {"start": bundle["a_start"].isoformat(), "end": bundle["a_end"].isoformat()},
        "track_b_window": {"start": bundle["b_start"].isoformat(), "end": bundle["b_end"].isoformat(), "days": bundle["b_days"]},
        "track_a": track_a_rows,
        "track_b": track_b_rows,
        "track_c": track_c_results,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"\nSaved structured report to {out_path} in {payload['elapsed_total_s']}s.")


if __name__ == "__main__":
    main()
