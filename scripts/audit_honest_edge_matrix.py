#!/usr/bin/env python3
"""
Read-Only 3-Year Honest Edge Discovery Audit (Fast Single-Pass Signal Matrix)
=============================================================================
1. Step 2: Geometry stress test (G1/G2/G3/G4) on core strategies:
   - M5_VWAP_PULLBACK_M1_LIMIT (XAU/USD 5m, XAU/USD 15m, GBP/USD 15m)
   - SWARM_PDH_PDL_LIQ_RECLAIM (BTC/USD 15m, XAU/USD 15m, GBP/USD 15m)
2. Step 3: Full repo strategy sweep across compatible non-1m strategies
   on XAU/USD, BTC/USD, GBP/USD, EUR/USD (15m / 1h, plus XAU 5m) with G2 (1:1) & G3 (1.5R).
3. Step 4: Strict 4-gate filter (Trades>=120, PF>=1.20, Green Yrs=3/3, MaxDD<=20R)
   and real MT5BacktestEngine + 91-day real MT5 tick replay (2026-09-22 -> 2026-12-22) on Top 5.

SPEED ARCHITECTURE:
- Calls each strategy's real .evaluate() ONCE per (strategy, sym, tf) over the 3-year bars.
- Simulates G1/G2/G3/G4 in milliseconds with EXACT lookahead-free bar physics:
  * Limit fill: BUY when low+spread <= lim, SELL when high >= lim
  * NO same-bar TP allowed on fill bar (conservative SL only on fill bar)
  * SELL exits evaluated at Ask = Bid + spread; BUY exits at Bid
  * worst_case_sl_first=True, London+NY sessions, 3-SL daily lockout, max_open=1
- Top 5 candidates are then re-verified end-to-end through real MT5BacktestEngine + real ticks.
"""

from __future__ import annotations

import gc
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import MetaTrader5 as mt5
import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.data.forex_feeds import MT5ExnessProvider
from src.engine.backtest_engine import MT5BacktestEngine
from src.engine.session_manager import SessionManager
from src.strategies.streamer_playbook import MasterStreamerPlaybook
from scripts.verify_real_tick_spread_replay import replay_trade_on_ticks

REPORT_PATH = os.path.join(ROOT_DIR, "scripts", "honest_edge_matrix_report.json")
RISK_USD = 10.0

GEOMETRIES = {
    "G1_0.6R": {"sl_atr": 1.00, "tp1_atr": 0.60, "tp2_rr": 1.20, "tp1_pct": 1.00, "tp2_pct": 0.00},
    "G2_1.0R": {"sl_atr": 1.00, "tp1_atr": 1.00, "tp2_rr": 1.50, "tp1_pct": 1.00, "tp2_pct": 0.00},
    "G3_1.5R": {"sl_atr": 1.00, "tp1_atr": 1.50, "tp2_rr": 2.00, "tp1_pct": 1.00, "tp2_pct": 0.00},
    "G4_SPLIT": {"sl_atr": 1.00, "tp1_atr": 1.00, "tp2_rr": 2.00, "tp1_pct": 0.50, "tp2_pct": 0.50},
}

CORE_MATRIX = [
    ("M5_VWAP_PULLBACK_M1_LIMIT", "XAU/USD", "5m"),
    ("M5_VWAP_PULLBACK_M1_LIMIT", "XAU/USD", "15m"),
    ("M5_VWAP_PULLBACK_M1_LIMIT", "GBP/USD", "15m"),
    ("SWARM_PDH_PDL_LIQ_RECLAIM", "BTC/USD", "15m"),
    ("SWARM_PDH_PDL_LIQ_RECLAIM", "XAU/USD", "15m"),
    ("SWARM_PDH_PDL_LIQ_RECLAIM", "GBP/USD", "15m"),
]

SWEEP_SYMBOLS = ["XAU/USD", "BTC/USD", "GBP/USD", "EUR/USD"]

# High-signal non-1m strategies across all families
SWEEP_STRATEGIES = [
    "M5_VWAP_PULLBACK_M1_LIMIT",
    "SWARM_PDH_PDL_LIQ_RECLAIM",
    "SWARM_GOLD_SESSION_PULLBACK_LIMIT",
    "SWEEP_RECLAIM_LIMIT_3M5M",
    "ORB_BREAK_RETEST_LIMIT_5M",
    "CONNORS_MULTI_BAR_RSI2_5M",
    "SNIPER_LIQUIDITY_BOS_FVG",
    "H1_M5_EMA_STOPLIMIT_1TO1",
    "M5_BB_KC_SQUEEZE_INSIDE",
    "M5_RANGE_BB_RSI2_SNAPBACK",
    "NEXT_CANDLE_MICRO_3M5M",
    "APEX_VWAP_MICRO_PULLBACK",
    "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER",
    "SESSION_MICRO_ORB_BREAKOUT",
    "VELOCITY_EMA_RIBBON_SCALPER",
    "ICT",
    "TOM_HOUGAARD",
    "WAQAR_ASIM",
    "LINDA_RASCHKE",
    "TOBY_CRABEL",
    "BOB_VOLMAN",
    "AL_BROOKS",
    "ADAM_KHOO",
    "RAYNER_TEO",
    "MARK_MINERVINI",
    "KRISTJAN_QULLAMAGGIE",
    "RICHARD_DENNIS",
    "LARRY_WILLIAMS",
    "OLIVER_VELEZ",
    "BERND_SKORUPINSKI",
    "PAUL_FTMO",
    "VIVEK_YADAV",
    "TRADE_PRO",
    "ARIEL_ZWECHER",
    "NDEMAZEAH_GODLOVE",
    "STEVEN_HART",
    "ROSS_CAMERON",
    "NICOLAS_DARVAS",
]

D_FROM = datetime(2023, 12, 18, tzinfo=timezone.utc)
D_TO = datetime(2026, 12, 22, 23, 59, 59, tzinfo=timezone.utc)


def _norm_sym(sym: str) -> str:
    return sym.upper().replace("/", "").replace("_", "")


def _prepare_arrays(df: pd.DataFrame, spread_fallback: float) -> Dict[str, np.ndarray]:
    ts = pd.to_datetime(df["timestamp"], utc=True)
    return {
        "open": df["open"].to_numpy(dtype=np.float64),
        "high": df["high"].to_numpy(dtype=np.float64),
        "low": df["low"].to_numpy(dtype=np.float64),
        "close": df["close"].to_numpy(dtype=np.float64),
        "atr": df["atr"].to_numpy(dtype=np.float64),
        "spread": df["spread_price"].to_numpy(dtype=np.float64) if "spread_price" in df.columns else np.full(len(df), spread_fallback),
        "year": ts.dt.year.to_numpy(dtype=np.int32),
        "ordinal": ts.dt.date.apply(lambda d: d.toordinal()).to_numpy(dtype=np.int32),
        "hour": ts.dt.hour.to_numpy(dtype=np.int32),
        "ts_int": ts.dt.as_unit("ns").astype("int64").to_numpy(),
    }


def _collect_signals(
    strat_key: str,
    strat_cls: Any,
    sym: str,
    tf: str,
    df: pd.DataFrame,
    arr: Dict[str, np.ndarray],
    df_15m: Optional[pd.DataFrame],
    arr_15m: Optional[Dict[str, np.ndarray]],
    df_1h: Optional[pd.DataFrame],
    arr_1h: Optional[Dict[str, np.ndarray]],
    start_ord: int,
    spread_fallback: float,
    step_stride: int = 1,
) -> List[Dict[str, Any]]:
    n = len(df)
    if n < 80:
        return []
    asset_type = "crypto" if any(k in sym for k in ("BTC", "ETH")) else "forex"
    tf_mins = {"5m": 5, "15m": 15, "1h": 60}.get(tf, 15)
    tf_ns = tf_mins * 60_000_000_000
    signals: List[Dict[str, Any]] = []
    # Quick session window mask (London + NY roughly 07:00-22:00 UTC)
    hours = arr["hour"]
    ords = arr["ordinal"]
    ts_int = arr["ts_int"]
    atrs = arr["atr"]
    sps = arr["spread"]
    closes = arr["close"]

    for idx in range(60, n - 1, step_stride):
        if ords[idx] < start_ord:
            continue
        hr = int(hours[idx])
        if hr < 7 or hr >= 22:
            continue
        cur_sp = float(sps[idx]) if sps[idx] > 0 else spread_fallback
        cur_atr = float(atrs[idx])
        if cur_atr <= 0:
            continue
        cur_close = float(closes[idx])

        # Slice closed HTFs cleanly
        cur_close_ns = int(ts_int[idx]) + tf_ns
        s15 = None
        if df_15m is not None and arr_15m is not None and tf != "15m":
            pos15 = int(np.searchsorted(arr_15m["ts_int"], cur_close_ns - 15 * 60_000_000_000, side="right"))
            if pos15 >= 20:
                s15 = df_15m.iloc[max(0, pos15 - 80):pos15]
        s1h = None
        if df_1h is not None and arr_1h is not None and tf != "1h":
            pos1h = int(np.searchsorted(arr_1h["ts_int"], cur_close_ns - 60 * 60_000_000_000, side="right"))
            if pos1h >= 20:
                s1h = df_1h.iloc[max(0, pos1h - 100):pos1h]

        sl_df = df.iloc[max(0, idx - 200):idx + 1]
        try:
            res = strat_cls.evaluate(
                sl_df,
                atr=cur_atr,
                timeframe=tf,
                symbol=sym,
                df_15m=s15,
                df_1h=s1h,
                spread_price=cur_sp,
                orb_vol_regime_enabled=True,
                orb_vol_regime_mult=1.0,
            )
        except Exception:
            continue
        if not res:
            continue
        st = str(res.get("status", ""))
        if "ASSET_INCOMPATIBLE" in st or "TIMEFRAME_INCOMPATIBLE" in st:
            return []
        act = res.get("action")
        if act not in ("BUY", "SELL"):
            continue

        setup = res.get("trade_setup") or {}
        e_type = str(setup.get("entry_type", "MARKET")).upper().strip()
        lim_p = float(setup.get("limit_price", 0.0) or 0.0)
        is_lim = (e_type == "LIMIT" and lim_p > 0)
        entry_ref = lim_p if is_lim else ((cur_close + cur_sp) if act == "BUY" else cur_close)
        exp_bars = int(setup.get("limit_expiry_bars", 3) or 3) if is_lim else 0
        max_hold = int(setup.get("max_hold_bars", 24) or 24)
        signals.append({
            "idx": idx,
            "action": act,
            "is_lim": is_lim,
            "entry": entry_ref,
            "atr": cur_atr,
            "sp": cur_sp,
            "exp_bars": exp_bars,
            "max_hold": max_hold,
            "ord": int(ords[idx]),
            "year": int(arr["year"][idx]),
        })
    return signals


def _sim_geom(signals: List[Dict[str, Any]], arr: Dict[str, np.ndarray], geom: Dict[str, float]) -> Dict[str, Any]:
    if not signals:
        return {"trades": 0, "wr": 0.0, "pf": 0.0, "net_r": 0.0, "max_dd_r": 0.0, "y2024_r": 0.0, "y2025_r": 0.0, "y2026_r": 0.0, "green_yrs": "0/3", "passes_all_4": False}

    highs = arr["high"]
    lows = arr["low"]
    closes = arr["close"]
    years = arr["year"]
    ords = arr["ordinal"]
    n = len(closes)

    sl_m = geom["sl_atr"]
    tp1_m = geom["tp1_atr"]
    tp2_rr = geom["tp2_rr"]
    p1_pct = geom["tp1_pct"]
    p2_pct = geom["tp2_pct"]

    busy_until = -1
    cur_day = -1
    sl_streak = 0
    locked = False

    rs: List[float] = []
    by_yr = defaultdict(float)
    wins = losses = 0

    for s in signals:
        idx = s["idx"]
        if idx <= busy_until:
            continue
        day = s["ord"]
        if day != cur_day:
            cur_day = day
            sl_streak = 0
            locked = False
        if locked:
            continue

        act = s["action"]
        ep = s["entry"]
        atr = s["atr"]
        sp = s["sp"]
        sl_dist = sl_m * atr
        if sl_dist <= 0:
            continue
        # Enforce min_sl_spread_mult = 4.0
        if sp > 0 and sl_dist < 4.0 * sp:
            continue

        if act == "BUY":
            sl = ep - sl_dist
            tp1 = ep + tp1_m * atr
            tp2 = ep + tp2_rr * sl_dist
        else:
            sl = ep + sl_dist
            tp1 = ep - tp1_m * atr
            tp2 = ep - tp2_rr * sl_dist

        # Limit fill check (NO same-bar TP lookahead)
        fill_idx = idx
        if s["is_lim"]:
            filled = False
            end_f = min(n, idx + 1 + s["exp_bars"])
            for j in range(idx + 1, end_f):
                hit = (lows[j] + sp <= ep) if act == "BUY" else (highs[j] >= ep)
                if hit:
                    fill_idx = j
                    filled = True
                    break
            if not filled:
                continue
            # Conservative SL-only check on exact fill bar
            sl_fill = (lows[fill_idx] <= sl) if act == "BUY" else (highs[fill_idx] + sp >= sl)
            if sl_fill:
                r_res = -1.0
                rs.append(r_res)
                yr = int(years[fill_idx])
                by_yr[yr] += r_res
                losses += 1
                sl_streak += 1
                if sl_streak >= 3:
                    locked = True
                busy_until = fill_idx
                continue

        # Monitor exits starting on fill_idx + 1
        end_m = min(n, fill_idx + 1 + s["max_hold"])
        tp1_hit = False
        r_res = 0.0
        rem = 1.0
        exit_idx = end_m - 1
        if fill_idx + 1 >= n:
            continue

        for j in range(fill_idx + 1, end_m):
            exit_idx = j
            if act == "BUY":
                hit_sl = lows[j] <= sl
                hit_t1 = highs[j] >= tp1
                hit_t2 = highs[j] >= tp2
            else:
                hit_sl = (highs[j] + sp) >= sl
                hit_t1 = (lows[j] + sp) <= tp1
                hit_t2 = (lows[j] + sp) <= tp2

            if not tp1_hit:
                if hit_sl:
                    r_res -= rem * 1.0
                    rem = 0.0
                    break
                if hit_t1:
                    tp1_hit = True
                    r_res += p1_pct * (tp1_m / sl_m)
                    rem -= p1_pct
                    if rem <= 1e-6:
                        break
                    # Move SL to breakeven for runner
                    sl = ep
            else:
                if hit_sl:
                    # BE exit on runner
                    rem = 0.0
                    break
                if hit_t2 and p2_pct > 0:
                    r_res += rem * tp2_rr
                    rem = 0.0
                    break
        if rem > 1e-6:
            # Time stop
            px = closes[exit_idx] if act == "BUY" else (closes[exit_idx] + sp)
            delta = (px - ep) if act == "BUY" else (ep - px)
            r_res += rem * (delta / sl_dist)

        rs.append(r_res)
        yr = int(years[exit_idx])
        by_yr[yr] += r_res
        busy_until = exit_idx
        if r_res > 0.01:
            wins += 1
            sl_streak = 0
        elif r_res < -0.01:
            losses += 1
            sl_streak += 1
            if sl_streak >= 3:
                locked = True

    nt = len(rs)
    if nt == 0:
        return {"trades": 0, "wr": 0.0, "pf": 0.0, "net_r": 0.0, "max_dd_r": 0.0, "y2024_r": 0.0, "y2025_r": 0.0, "y2026_r": 0.0, "green_yrs": "0/3", "passes_all_4": False}

    gp = sum(x for x in rs if x > 0)
    gl = sum(abs(x) for x in rs if x < 0)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    wr = round(wins / nt * 100.0, 1)
    net_r = round(sum(rs), 1)
    eq = peak = dd = 0.0
    for x in rs:
        eq += x
        if eq > peak:
            peak = eq
        if peak - eq > dd:
            dd = peak - eq
    y24 = round(by_yr.get(2024, 0.0), 1)
    y25 = round(by_yr.get(2025, 0.0), 1)
    y26 = round(by_yr.get(2026, 0.0), 1)
    gy = sum(1 for v in (y24, y25, y26) if v > 0)
    passes = (nt >= 120) and (pf >= 1.20) and (gy == 3) and (dd <= 20.0)
    return {
        "trades": nt,
        "wr": wr,
        "pf": pf,
        "net_r": net_r,
        "max_dd_r": round(dd, 1),
        "y2024_r": y24,
        "y2025_r": y25,
        "y2026_r": y26,
        "green_yrs": f"{gy}/3",
        "passes_all_4": bool(passes),
    }


def _verify_on_91d_ticks(
    engine: MT5BacktestEngine,
    broker_syms: Dict[str, str],
    spread_maps: Dict[str, float],
    strat: str,
    sym: str,
    tf: str,
    gname: str,
) -> Dict[str, Any]:
    g = GEOMETRIES[gname]
    d_from = datetime(2026, 9, 22, tzinfo=timezone.utc)
    d_to = datetime(2026, 12, 22, 23, 59, 59, tzinfo=timezone.utc)
    warmup = d_from - timedelta(days=14)
    p_feeds: Dict[str, Dict[str, pd.DataFrame]] = {sym: {}}
    for k_tf in {tf, "15m", "1h"}:
        df, _, sp = MT5BacktestEngine.fetch_mt5_data(sym, k_tf, warmup, d_to)
        if df is not None and len(df) >= 30:
            df.attrs["symbol"] = sym
            p_feeds[sym][k_tf] = df
            if sp:
                spread_maps[sym] = sp

    cfg = {
        "selected_symbols": [sym],
        "timeframes": [tf],
        "active_strategies": [strat],
        "strategy_pair_whitelist": {strat: [[sym, tf]]},
        "date_from": "2026-09-22",
        "date_to": "2026-12-22",
        "sim_start_utc": d_from.isoformat(),
        "initial_balance": 1000.0,
        "max_dollar_risk": RISK_USD,
        "batch_lot_size": 10.0,
        "max_active_batches": 1,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 0.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": g["sl_atr"],
        "tp1_atr_mult": g["tp1_atr"],
        "tp2_rr_mult": g["tp2_rr"],
        "tp3_rr_mult": g["tp2_rr"] + 0.5,
        "tp1_booking_pct": g["tp1_pct"] * 100.0,
        "tp2_booking_pct": g["tp2_pct"] * 100.0,
        "tp3_booking_pct": 0.0,
        "worst_case_sl_first": True,
        "min_sl_spread_mult": 4.0,
        "news_filter_enabled": False,
        "htf_filter_enabled": False,
        "smart_solution_enabled": False,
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
    }
    res = engine.run_backtest(cfg)
    closed = res.get("closed_batches", [])
    bs = broker_syms[sym]
    reps = [replay_trade_on_ticks(t, bs, True) for t in closed]
    cov = [r for r in reps if r.get("has_ticks")]
    filled = [r for r in cov if r.get("filled")]

    bar_r = round(sum(float(r["bar_pnl"]) for r in cov) / RISK_USD, 2) if cov else 0.0
    tp_r = round(sum(float(r["tick_pnl_pure"]) for r in filled) / RISK_USD, 2) if filled else 0.0
    tc_r = round(sum(float(r["tick_pnl_comm"]) for r in filled) / RISK_USD, 2) if filled else 0.0
    fill_pct = round(len(filled) / len(cov) * 100.0, 1) if cov else 0.0
    buys = [r for r in filled if r["action"] == "BUY"]
    sells = [r for r in filled if r["action"] == "SELL"]
    buy_wr = round(sum(1 for r in buys if r["tick_status"] == "WIN") / len(buys) * 100.0, 1) if buys else 0.0
    sell_wr = round(sum(1 for r in sells if r["tick_status"] == "WIN") / len(sells) * 100.0, 1) if sells else 0.0
    return {
        "strategy": strat, "symbol": sym, "tf": tf, "geom": gname,
        "trades_covered": len(cov), "filled": len(filled), "fill_pct": fill_pct,
        "bar_net_r": bar_r, "tick_pure_r": tp_r, "tick_comm_r": tc_r,
        "buy_wr": buy_wr, "buy_n": len(buys), "sell_wr": sell_wr, "sell_n": len(sells),
    }


def main() -> int:
    if not mt5.initialize():
        print("ERROR: mt5.initialize() failed:", mt5.last_error())
        return 1

    try:
        ex = MT5ExnessProvider()
        broker_syms = {s: ex.get_exness_symbol(s) for s in SWEEP_SYMBOLS if ex.get_exness_symbol(s)}
        avail_syms = list(broker_syms.keys())
        warmup_from = D_FROM - timedelta(days=14)
        start_ord = D_FROM.date().toordinal()

        print(f"Fetching 3Y OHLCV bars ({D_FROM.strftime('%Y-%m-%d')} -> {D_TO.strftime('%Y-%m-%d')})...", flush=True)
        dfs: Dict[str, Dict[str, pd.DataFrame]] = {}
        arrs: Dict[str, Dict[str, Dict[str, np.ndarray]]] = {}
        spread_maps: Dict[str, float] = {}

        for sym in avail_syms:
            dfs[sym], arrs[sym] = {}, {}
            tfs = ["5m", "15m", "1h"] if sym == "XAU/USD" else ["15m", "1h"]
            for tf in tfs:
                df, _, sp = MT5BacktestEngine.fetch_mt5_data(sym, tf, warmup_from, D_TO)
                if df is not None and len(df) >= 80:
                    df.attrs["symbol"] = sym
                    sp_fb = sp if sp else MT5BacktestEngine.get_symbol_spread(sym)
                    spread_maps[sym] = sp_fb
                    dfs[sym][tf] = df
                    arrs[sym][tf] = _prepare_arrays(df, sp_fb)
                    print(f"  {sym:7s} {tf:3s}: {len(df):,} bars", flush=True)

        smap = MasterStreamerPlaybook.STRATEGY_MAP

        # STEP 2: Core Strategy Geometry Stress Test (G1..G4)
        print("\n=== STEP 2: CORE STRATEGY GEOMETRY STRESS TEST (G1/G2/G3/G4) ===", flush=True)
        core_results = []
        for strat, sym, tf in CORE_MATRIX:
            if strat not in smap or tf not in dfs.get(sym, {}):
                continue
            sp_fb = spread_maps[sym]
            sigs = _collect_signals(
                strat, smap[strat], sym, tf,
                dfs[sym][tf], arrs[sym][tf],
                dfs[sym].get("15m"), arrs[sym].get("15m"),
                dfs[sym].get("1h"), arrs[sym].get("1h"),
                start_ord, sp_fb,
            )
            for gname, gcfg in GEOMETRIES.items():
                sm = _sim_geom(sigs, arrs[sym][tf], gcfg)
                row = {"strategy": strat, "symbol": sym, "tf": tf, "geom": gname, **sm}
                core_results.append(row)
                print(
                    f"  {strat[:24]:24s} | {sym:7s} {tf:3s} | {gname:8s} | N={sm['trades']:4d} | WR={sm['wr']:4.1f}% | "
                    f"PF={sm['pf']:4.2f} | Net={sm['net_r']:+6.1f}R | DD={sm['max_dd_r']:5.1f}R | {sm['y2024_r']:+5.1f}/{sm['y2025_r']:+5.1f}/{sm['y2026_r']:+5.1f}",
                    flush=True,
                )

        # STEP 3: Full Repo Sweep (15m / 1h across all 4 symbols + XAU 5m for 5m-only)
        print("\n=== STEP 3: FULL REPO STRATEGY SWEEP (G2_1.0R & G3_1.5R) ===", flush=True)
        sweep_results = []
        core_done = {(s, sym, tf) for s, sym, tf in CORE_MATRIX}
        for strat in SWEEP_STRATEGIES:
            if strat not in smap:
                continue
            cls = smap[strat]
            allowed_syms = getattr(cls, "ALLOWED_SYMBOLS", set()) or set()
            allowed_tfs = {str(x).lower() for x in (getattr(cls, "ALLOWED_TIMEFRAMES", set()) or set())}
            for sym in avail_syms:
                if allowed_syms and _norm_sym(sym) not in allowed_syms:
                    continue
                cand_tfs = ["15m", "1h"]
                if sym == "XAU/USD" and "5m" in allowed_tfs and (not allowed_tfs or "15m" not in allowed_tfs):
                    cand_tfs.append("5m")
                for tf in cand_tfs:
                    if allowed_tfs and tf not in allowed_tfs:
                        continue
                    if tf not in dfs.get(sym, {}):
                        continue
                    if (strat, sym, tf) in core_done:
                        for r in core_results:
                            if r["strategy"] == strat and r["symbol"] == sym and r["tf"] == tf and r["geom"] in ("G2_1.0R", "G3_1.5R"):
                                sweep_results.append(r)
                        continue
                    sigs = _collect_signals(
                        strat, cls, sym, tf,
                        dfs[sym][tf], arrs[sym][tf],
                        dfs[sym].get("15m"), arrs[sym].get("15m"),
                        dfs[sym].get("1h"), arrs[sym].get("1h"),
                        start_ord, spread_maps[sym],
                    )
                    if len(sigs) < 25:
                        continue
                    for gname in ("G2_1.0R", "G3_1.5R"):
                        sm = _sim_geom(sigs, arrs[sym][tf], GEOMETRIES[gname])
                        if sm["trades"] >= 30:
                            row = {"strategy": strat, "symbol": sym, "tf": tf, "geom": gname, **sm}
                            sweep_results.append(row)
                            if sm["pf"] >= 1.10 and sm["trades"] >= 80:
                                print(
                                    f"  * {strat:32s} | {sym:7s} {tf:3s} | {gname:7s} | N={sm['trades']:4d} | WR={sm['wr']:4.1f}% | "
                                    f"PF={sm['pf']:4.2f} | Net={sm['net_r']:+6.1f}R | DD={sm['max_dd_r']:5.1f}R | Yrs={sm['green_yrs']}",
                                    flush=True,
                                )

        del dfs, arrs
        gc.collect()

        eligible = [r for r in sweep_results if r["trades"] >= 100]
        eligible.sort(key=lambda x: (x["passes_all_4"], x["pf"], x["net_r"]), reverse=True)
        top15 = eligible[:15]

        # STEP 4: Real MT5BacktestEngine + 91-Day Real MT5 Tick Verification on Top 5
        print("\n=== STEP 4: 91-DAY REAL-TICK VERIFICATION (TOP 5) ===", flush=True)
        engine = MT5BacktestEngine()
        tick_checks = []
        for cand in top15[:5]:
            tc = _verify_on_91d_ticks(engine, broker_syms, spread_maps, cand["strategy"], cand["symbol"], cand["tf"], cand["geom"])
            tick_checks.append(tc)
            print(
                f"  {tc['strategy']:30s} {tc['symbol']} {tc['tf']} {tc['geom']} | Bar={tc['bar_net_r']:+.1f}R | "
                f"Tick={tc['tick_pure_r']:+.1f}R | Tick+Comm={tc['tick_comm_r']:+.1f}R | Fill={tc['fill_pct']}% | "
                f"BUY={tc['buy_wr']}%({tc['buy_n']}) SELL={tc['sell_wr']}%({tc['sell_n']})",
                flush=True,
            )

        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "window": "2023-12-18 -> 2026-12-22",
            "core_geometry_matrix": core_results,
            "full_sweep_count": len(sweep_results),
            "top_15_min_100_trades": top15,
            "tick_checks_91d": tick_checks,
        }
        with open(REPORT_PATH, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"\nSaved -> {REPORT_PATH}", flush=True)

        print("\n### Table 1 - Current Core Geometry Sweep (G1 vs G2 vs G3 vs G4)")
        print("| Strategy | Pair/TF | Geometry | Trades | WR % | PF | Net (R) | Max DD (R) | 2024 / 2025 / 2026 (R) |")
        print("|----------|---------|----------|--------|------|----|---------|------------|------------------------|")
        for r in core_results:
            print(
                f"| `{r['strategy']}` | {r['symbol']} {r['tf']} | `{r['geom']}` | {r['trades']} | {r['wr']}% | {r['pf']} | "
                f"{r['net_r']:+.1f}R | {r['max_dd_r']:.1f}R | {r['y2024_r']:+.1f} / {r['y2025_r']:+.1f} / {r['y2026_r']:+.1f} |"
            )

        print("\n### Table 2 - Top 15 Overall Repo Combos (Ranked by PF, min 100 trades)")
        print("| Rank | Strategy | Pair | TF | Geom | Trades | WR % | PF | Net (R) | Max DD (R) | Green Yrs | Passes All 4 Gates? |")
        print("|------|----------|------|----|------|--------|------|----|---------|------------|-----------|---------------------|")
        for i, r in enumerate(top15, 1):
            print(
                f"| {i} | `{r['strategy']}` | {r['symbol']} | {r['tf']} | `{r['geom']}` | {r['trades']} | {r['wr']}% | {r['pf']} | "
                f"{r['net_r']:+.1f}R | {r['max_dd_r']:.1f}R | {r['green_yrs']} | {'YES' if r['passes_all_4'] else 'NO'} |"
            )

        print("\n### Table 3 - 91-Day Real-Tick Check on Top Candidates (2026-09-22 -> 2026-12-22)")
        print("| Strategy + Pair/TF + Geom | Bar Net (R) | Tick Pure Net (R) | Tick+Comm Net (R) | Fill % | BUY WR vs SELL WR |")
        print("|---------------------------|-------------|-------------------|-------------------|--------|-------------------|")
        for r in tick_checks:
            print(
                f"| `{r['strategy']}` {r['symbol']} {r['tf']} `{r['geom']}` | {r['bar_net_r']:+.1f}R | {r['tick_pure_r']:+.1f}R | "
                f"{r['tick_comm_r']:+.1f}R | {r['fill_pct']}% | BUY {r['buy_wr']}% ({r['buy_n']}) / SELL {r['sell_wr']}% ({r['sell_n']}) |"
            )
        return 0
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
