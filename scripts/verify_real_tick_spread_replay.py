#!/usr/bin/env python3
"""
Read-Only Hybrid Bar-to-Tick Real-Spread Validator
==================================================
Verifies the 3 production-verified presets of Crypto Forex Predictor against
REAL historical Bid/Ask ticks from the connected MetaTrader 5 terminal.

STRICT SAFETY GUARANTEES:
- 100% READ-ONLY: Only calls mt5.initialize, account_info, symbol_info,
  copy_rates_*, copy_ticks_range, symbol_info_tick, shutdown.
- ZERO live trading calls (never order_send / order_check).
- ZERO edits to any production file, settings, stats, or backtest state
  (skip_state_save=True).
- NEVER fabricates or synthesizes ticks for missing dates.
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import MetaTrader5 as mt5

from src.config.preset_loader import VERIFIED_CENT_PRESETS, apply_verified_cent_preset
from src.data.forex_feeds import MT5ExnessProvider
from src.engine.backtest_engine import MT5BacktestEngine

REPORT_PATH = os.path.join(ROOT_DIR, "scripts", "real_tick_replay_report.json")

TARGET_SYMBOLS = ["XAU/USD", "BTC/USD", "GBP/USD"]
TARGET_TIMEFRAMES = ["5m", "15m", "1h"]

RAW_COMMISSION_PER_LOT = {
    "XAU/USD": 7.0,
    "GBP/USD": 5.0,
    "BTC/USD": 5.0,
}

TF_MINUTES = {
    "1m": 1,
    "3m": 3,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "4h": 240,
    "1d": 1440,
}

PRESET_IDS = [
    "cent_gold_5m_safest",
    "raw_dual_xau5m_btc15m",
    "raw_trio_xau5m_gbp15m_btc15m",
]


def infer_account_type(server: str, broker_syms: Dict[str, str], live_spreads: Dict[str, float]) -> str:
    srv_l = (server or "").lower()
    suffixes = {s[-1] for s in broker_syms.values() if s and s[-1].isalpha()}
    if "cent" in srv_l or "c" in suffixes:
        return "Standard Cent"
    if "raw" in srv_l or "zero" in srv_l:
        return "Raw Spread / Zero"
    # Check live Gold spread heuristic: Exness Raw XAU is typically < $0.12, Standard is ~$0.16-$0.35
    xau_sp = live_spreads.get("XAU/USD")
    if xau_sp is not None and xau_sp > 0 and xau_sp <= 0.12:
        return "Raw Spread (inferred from tight XAU spread)"
    if "m" in suffixes:
        return "Standard (suffix 'm')"
    return "Unknown / Custom"


def probe_earliest_tick_date(broker_sym: str, end_dt: datetime, max_days_back: int = 210) -> Tuple[Optional[datetime], Optional[datetime]]:
    """
    Binary/step probe backward from end_dt to find the earliest and latest dates
    with real non-empty tick history in MT5.
    """
    latest_dt = None
    tk = mt5.symbol_info_tick(broker_sym)
    if tk and tk.time > 0:
        latest_dt = datetime.fromtimestamp(int(tk.time), tz=timezone.utc)

    def _has_ticks(day_dt: datetime) -> Tuple[bool, Optional[datetime]]:
        # Probe a compact 15-minute liquid London/NY window first (100x faster than 24h)
        for hr in (14, 10, 18):
            t0 = day_dt.replace(hour=hr, minute=0, second=0, microsecond=0)
            t1 = t0 + timedelta(minutes=15)
            ticks = mt5.copy_ticks_range(broker_sym, t0, t1, mt5.COPY_TICKS_ALL)
            if ticks is not None and len(ticks) > 0:
                first_msc = int(ticks[0]["time_msc"])
                return True, datetime.fromtimestamp(first_msc / 1000.0, tz=timezone.utc)
        return False, None

    # Step backward in 7-day increments (avoiding weekends by checking 2 consecutive weekdays if empty)
    earliest_good: Optional[datetime] = None
    first_bad: Optional[datetime] = None
    anchor = end_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    # Move anchor off weekend if needed
    while anchor.weekday() >= 5:
        anchor -= timedelta(days=1)

    for days_back in range(0, max_days_back + 1, 7):
        probe_d = anchor - timedelta(days=days_back)
        if probe_d.weekday() >= 5:
            probe_d -= timedelta(days=(probe_d.weekday() - 4))
        ok, first_ts = _has_ticks(probe_d)
        if not ok:
            # Try adjacent weekday in case of holiday (e.g. Dec 25)
            for shift in (-1, 1, -2):
                alt_d = probe_d + timedelta(days=shift)
                if alt_d.weekday() < 5:
                    ok, first_ts = _has_ticks(alt_d)
                    if ok:
                        probe_d = alt_d
                        break
        if ok:
            earliest_good = first_ts or probe_d
        else:
            first_bad = probe_d
            break

    if earliest_good is None:
        return None, latest_dt

    # Refine between first_bad and earliest_good by day
    if first_bad is not None:
        lo = first_bad
        hi = earliest_good.replace(hour=0, minute=0, second=0, microsecond=0)
        while (hi - lo).days > 1:
            mid = lo + timedelta(days=(hi - lo).days // 2)
            ok, first_ts = _has_ticks(mid)
            if ok:
                earliest_good = first_ts or mid
                hi = mid
            else:
                lo = mid

    return earliest_good, latest_dt


def _parse_utc(val: Any) -> Optional[datetime]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
    try:
        s = str(val).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _compute_metrics(trades: List[Dict[str, Any]], pnl_key: str, initial_balance: float = 1000.0) -> Dict[str, Any]:
    total = len(trades)
    filled = [t for t in trades if t.get("filled", True)]
    n_filled = len(filled)
    fill_pct = round((n_filled / total * 100.0), 1) if total > 0 else 0.0

    pnls = [float(t.get(pnl_key, 0.0)) for t in filled]
    wins = sum(1 for p in pnls if p > 0.005)
    losses = sum(1 for p in pnls if p < -0.005)
    bes = n_filled - wins - losses
    wr = round((wins / n_filled * 100.0), 1) if n_filled > 0 else 0.0

    gp = sum(p for p in pnls if p > 0)
    gl = sum(abs(p) for p in pnls if p < 0)
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    net_pnl = round(sum(pnls), 2)

    # Max DD ($ and R relative to mean risk_usd or $150 cap)
    bal = initial_balance
    peak = initial_balance
    max_dd = 0.0
    for t in sorted(filled, key=lambda x: str(x.get("close_time_sort") or x.get("entry_time") or "")):
        bal += float(t.get(pnl_key, 0.0))
        if bal > peak:
            peak = bal
        dd = peak - bal
        if dd > max_dd:
            max_dd = dd

    avg_risk = float(np.mean([float(t.get("risk_usd", 150.0) or 150.0) for t in filled])) if filled else 150.0
    max_dd_r = round(max_dd / avg_risk, 2) if avg_risk > 0 else 0.0
    worst_sl = round(min(pnls), 2) if pnls and min(pnls) < 0 else 0.0

    return {
        "total": total,
        "filled": n_filled,
        "fill_pct": fill_pct,
        "wins": wins,
        "losses": losses,
        "breakevens": bes,
        "win_rate": wr,
        "pf": pf,
        "net_pnl": net_pnl,
        "max_dd_usd": round(max_dd, 2),
        "max_dd_r": max_dd_r,
        "worst_sl_usd": worst_sl,
    }


def fetch_clean_ticks(broker_sym: str, start_utc: datetime, end_utc: datetime) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Fetch real MT5 ticks in [start_utc, end_utc] and remove corrupted ticks
    where bid <= 0, ask <= 0, or ask < bid.
    Returns (time_msc, bid, ask) numpy arrays.
    """
    ticks = mt5.copy_ticks_range(broker_sym, start_utc, end_utc, mt5.COPY_TICKS_ALL)
    if ticks is None or len(ticks) == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    bids = ticks["bid"].astype(np.float64)
    asks = ticks["ask"].astype(np.float64)
    tmsc = ticks["time_msc"].astype(np.int64)
    valid = (bids > 0.0) & (asks > 0.0) & (asks >= bids)
    return tmsc[valid], bids[valid], asks[valid]


def replay_trade_on_ticks(
    trade: Dict[str, Any],
    broker_sym: str,
    worst_case_sl_first: bool = True,
) -> Dict[str, Any]:
    sym = trade["symbol"]
    tf = str(trade["timeframe"]).lower().strip()
    tf_mins = TF_MINUTES.get(tf, 15)
    action = str(trade["action"]).upper().strip()
    entry_type = str(trade.get("entry_type", "LIMIT")).upper().strip()
    is_limit = "LIMIT" in entry_type and "STOP" not in entry_type

    limit_price = float(trade.get("limit_price") or trade.get("entry_price") or 0.0)
    bar_entry_price = float(trade.get("entry_price") or limit_price)
    sl_price = float(trade.get("sl_price") or 0.0)
    tp1_price = float(trade.get("tp1_price") or 0.0)
    lots = float(trade.get("total_lots") or 0.0)
    contract_size = MT5BacktestEngine.compute_contract_size(sym)
    bar_pnl = float(trade.get("profit") or 0.0)
    bar_spread = float(trade.get("spread_applied") or 0.0)
    risk_usd = float(trade.get("risk_usd") or 150.0)
    exp_bars = int(trade.get("limit_expiry_bars") or 3)
    max_hold_bars = int(trade.get("max_hold_bars") or 12)
    comm_rate = RAW_COMMISSION_PER_LOT.get(sym, 5.0)
    comm_usd = round(comm_rate * lots, 2)

    sig_bar_open = _parse_utc(trade.get("entry_time"))
    bar_closed_at = _parse_utc(trade.get("closed_at"))
    if sig_bar_open is None:
        return {"has_ticks": False, "reason": "MISSING_ENTRY_TIME", "symbol": sym, "timeframe": tf, "action": action, "bar_pnl": bar_pnl}

    limit_placed_utc = sig_bar_open + timedelta(minutes=tf_mins)
    limit_expiry_utc = limit_placed_utc + timedelta(minutes=tf_mins * exp_bars)
    hold_duration = timedelta(minutes=tf_mins * max_hold_bars)
    fetch_start = limit_placed_utc - timedelta(seconds=60)
    fetch_end = max(
        (bar_closed_at + timedelta(minutes=15)) if bar_closed_at else (limit_expiry_utc + hold_duration),
        limit_expiry_utc + hold_duration + timedelta(minutes=10),
    )

    tmsc, bids, asks = fetch_clean_ticks(broker_sym, fetch_start, fetch_end)
    if len(tmsc) == 0:
        return {
            "has_ticks": False,
            "reason": "NO_TICKS_RETURNED",
            "batch_id": trade.get("batch_id"),
            "symbol": sym,
            "timeframe": tf,
            "action": action,
            "entry_time": sig_bar_open.isoformat(),
            "bar_pnl": bar_pnl,
            "bar_spread": bar_spread,
            "risk_usd": risk_usd,
        }

    placed_msc = int(limit_placed_utc.timestamp() * 1000)
    expiry_msc = int(limit_expiry_utc.timestamp() * 1000)
    spreads = asks - bids

    # Focus tick spreads on the active window [placed_msc, fetch_end]
    active_mask = tmsc >= placed_msc
    if not np.any(active_mask):
        return {
            "has_ticks": False,
            "reason": "NO_TICKS_AFTER_SIGNAL",
            "batch_id": trade.get("batch_id"),
            "symbol": sym,
            "timeframe": tf,
            "action": action,
            "entry_time": sig_bar_open.isoformat(),
            "bar_pnl": bar_pnl,
            "bar_spread": bar_spread,
            "risk_usd": risk_usd,
        }

    # Spread stats during trade lifespan (capped to expiry + hold)
    life_end_msc = int((limit_expiry_utc + hold_duration).timestamp() * 1000)
    life_mask = (tmsc >= placed_msc) & (tmsc <= life_end_msc)
    life_spreads = spreads[life_mask] if np.any(life_mask) else spreads[active_mask]

    # Step 1: Limit fill simulation
    filled = False
    fill_idx = -1
    fill_price = limit_price
    if is_limit:
        win_idx = np.where((tmsc >= placed_msc) & (tmsc <= expiry_msc))[0]
        if len(win_idx) > 0:
            if action == "BUY":
                hit_rel = np.where(asks[win_idx] <= limit_price)[0]
                if len(hit_rel) > 0:
                    fill_idx = int(win_idx[hit_rel[0]])
                    fill_price = float(min(limit_price, asks[fill_idx]))
                    filled = True
            else:
                hit_rel = np.where(bids[win_idx] >= limit_price)[0]
                if len(hit_rel) > 0:
                    fill_idx = int(win_idx[hit_rel[0]])
                    fill_price = float(max(limit_price, bids[fill_idx]))
                    filled = True
    else:
        win_idx = np.where(tmsc >= placed_msc)[0]
        if len(win_idx) > 0:
            fill_idx = int(win_idx[0])
            fill_price = float(asks[fill_idx] if action == "BUY" else bids[fill_idx])
            filled = True

    if not filled:
        return {
            "has_ticks": True,
            "batch_id": trade.get("batch_id"),
            "symbol": sym,
            "timeframe": tf,
            "strategy_used": trade.get("strategy_used"),
            "action": action,
            "entry_time": sig_bar_open.isoformat(),
            "filled": False,
            "exit_reason": "UNFILLED_EXPIRED",
            "bar_pnl": round(bar_pnl, 2),
            "bar_status": "WIN" if bar_pnl > 0.005 else ("LOSS" if bar_pnl < -0.005 else "BE"),
            "tick_pnl_pure": 0.0,
            "tick_pnl_comm": 0.0,
            "tick_pnl_exact_sl": 0.0,
            "tick_status": "UNFILLED",
            "bar_spread": round(bar_spread, 6),
            "tick_spread_median": float(np.median(life_spreads)),
            "tick_spread_p95": float(np.percentile(life_spreads, 95)),
            "tick_spread_max": float(np.max(life_spreads)),
            "tick_count": int(len(life_spreads)),
            "risk_usd": risk_usd,
            "lots": lots,
            "comm_usd": 0.0,
            "close_time_sort": limit_expiry_utc.isoformat(),
        }

    fill_msc = int(tmsc[fill_idx])
    ts_end_msc = fill_msc + int(hold_duration.total_seconds() * 1000)

    # Step 2: Tick-by-tick exit monitoring (start at fill_idx + 1 if available, else fill_idx)
    mon_idx = np.where((tmsc >= fill_msc) & (tmsc <= ts_end_msc))[0]
    exit_reason = "TIME_STOP"
    exit_price_gap = float(bids[mon_idx[-1]] if action == "BUY" else asks[mon_idx[-1]])
    exit_price_exact = exit_price_gap
    close_msc = int(tmsc[mon_idx[-1]])

    if len(mon_idx) > 0:
        b_slice = bids[mon_idx]
        a_slice = asks[mon_idx]
        if action == "BUY":
            sl_hits = np.where(b_slice <= sl_price)[0]
            tp_hits = np.where(b_slice >= tp1_price)[0]
        else:
            sl_hits = np.where(a_slice >= sl_price)[0]
            tp_hits = np.where(a_slice <= tp1_price)[0]

        first_sl = int(sl_hits[0]) if len(sl_hits) > 0 else 10**12
        first_tp = int(tp_hits[0]) if len(tp_hits) > 0 else 10**12

        if first_sl < 10**12 or first_tp < 10**12:
            if (first_sl < first_tp) or (first_sl == first_tp and worst_case_sl_first):
                hit_i = int(mon_idx[first_sl])
                exit_reason = "SL_HIT"
                exit_price_exact = sl_price
                exit_price_gap = float(bids[hit_i] if action == "BUY" else asks[hit_i])
                close_msc = int(tmsc[hit_i])
            else:
                hit_i = int(mon_idx[first_tp])
                exit_reason = "TP1_HIT"
                exit_price_exact = tp1_price
                exit_price_gap = float(tp1_price)
                close_msc = int(tmsc[hit_i])

    if action == "BUY":
        pnl_gap = (exit_price_gap - fill_price) * lots * contract_size
        pnl_exact = (exit_price_exact - fill_price) * lots * contract_size
    else:
        pnl_gap = (fill_price - exit_price_gap) * lots * contract_size
        pnl_exact = (fill_price - exit_price_exact) * lots * contract_size

    # Use realistic tick bid/ask gap fill for pure tick PnL
    pnl_gap_r = round(float(pnl_gap), 2)
    pnl_exact_r = round(float(pnl_exact), 2)
    pnl_comm_r = round(float(pnl_gap - comm_usd), 2)

    close_dt = datetime.fromtimestamp(close_msc / 1000.0, tz=timezone.utc)
    fill_dt = datetime.fromtimestamp(fill_msc / 1000.0, tz=timezone.utc)
    tick_status = "WIN" if pnl_gap_r > 0.005 else ("LOSS" if pnl_gap_r < -0.005 else "BE")
    bar_status = "WIN" if bar_pnl > 0.005 else ("LOSS" if bar_pnl < -0.005 else "BE")

    return {
        "has_ticks": True,
        "batch_id": trade.get("batch_id"),
        "symbol": sym,
        "timeframe": tf,
        "strategy_used": trade.get("strategy_used"),
        "action": action,
        "entry_time": sig_bar_open.isoformat(),
        "fill_time": fill_dt.isoformat(),
        "close_time_sort": close_dt.isoformat(),
        "filled": True,
        "entry_fill": round(fill_price, 5),
        "bar_entry": round(bar_entry_price, 5),
        "sl_price": round(sl_price, 5),
        "tp1_price": round(tp1_price, 5),
        "exit_price_gap": round(exit_price_gap, 5),
        "exit_price_exact": round(exit_price_exact, 5),
        "exit_reason": exit_reason,
        "bar_exit_reason": trade.get("exit_reason"),
        "bar_pnl": round(bar_pnl, 2),
        "bar_status": bar_status,
        "tick_pnl_pure": pnl_gap_r,
        "tick_pnl_exact_sl": pnl_exact_r,
        "tick_pnl_comm": pnl_comm_r,
        "tick_status": tick_status,
        "comm_usd": comm_usd,
        "lots": lots,
        "risk_usd": risk_usd,
        "bar_spread": round(bar_spread, 6),
        "tick_spread_median": float(np.median(life_spreads)),
        "tick_spread_p95": float(np.percentile(life_spreads, 95)),
        "tick_spread_max": float(np.max(life_spreads)),
        "tick_count": int(len(life_spreads)),
    }


def classify_stress_matrix(replayed: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts = {
        "bar_win_tick_win": 0,
        "bar_win_tick_loss": 0,
        "bar_win_unfilled": 0,
        "bar_loss_tick_loss": 0,
        "bar_loss_tick_win": 0,
        "bar_loss_unfilled": 0,
        "other": 0,
    }
    buy_filled = buy_wins = sell_filled = sell_wins = 0
    for r in replayed:
        if not r.get("has_ticks"):
            continue
        bs = r["bar_status"]
        ts = r["tick_status"]
        if bs == "WIN" and ts == "WIN":
            counts["bar_win_tick_win"] += 1
        elif bs == "WIN" and ts == "LOSS":
            counts["bar_win_tick_loss"] += 1
        elif bs == "WIN" and ts == "UNFILLED":
            counts["bar_win_unfilled"] += 1
        elif bs == "LOSS" and ts == "LOSS":
            counts["bar_loss_tick_loss"] += 1
        elif bs == "LOSS" and ts == "WIN":
            counts["bar_loss_tick_win"] += 1
        elif bs == "LOSS" and ts == "UNFILLED":
            counts["bar_loss_unfilled"] += 1
        else:
            counts["other"] += 1

        if r.get("filled"):
            if r["action"] == "BUY":
                buy_filled += 1
                if ts == "WIN":
                    buy_wins += 1
            else:
                sell_filled += 1
                if ts == "WIN":
                    sell_wins += 1

    counts["buy_filled"] = buy_filled
    counts["buy_wr"] = round(buy_wins / buy_filled * 100.0, 1) if buy_filled > 0 else 0.0
    counts["sell_filled"] = sell_filled
    counts["sell_wr"] = round(sell_wins / sell_filled * 100.0, 1) if sell_filled > 0 else 0.0
    return counts


def main() -> int:
    print("=" * 80)
    print("READ-ONLY HYBRID BAR-TO-TICK REAL-SPREAD VALIDATOR")
    print("=" * 80)

    if not mt5.initialize():
        print("ERROR: mt5.initialize() failed:", mt5.last_error())
        return 1

    try:
        acc = mt5.account_info()
        server = acc.server if acc else "UNKNOWN"
        currency = acc.currency if acc else "UNKNOWN"
        login = acc.login if acc else None

        ex = MT5ExnessProvider()
        broker_syms: Dict[str, str] = {}
        live_spreads: Dict[str, float] = {}
        symbol_meta: Dict[str, Dict[str, Any]] = {}

        for sym in TARGET_SYMBOLS:
            bs = ex.get_exness_symbol(sym)
            if not bs:
                print(f"ERROR: Could not map broker symbol for {sym}")
                return 1
            broker_syms[sym] = bs
            info = mt5.symbol_info(bs)
            sp_px = (info.spread * info.point) if info else 0.0
            live_spreads[sym] = sp_px
            symbol_meta[sym] = {
                "broker_sym": bs,
                "digits": info.digits if info else None,
                "point": info.point if info else None,
                "live_spread_pts": info.spread if info else None,
                "live_spread_px": round(sp_px, 6),
                "contract_size": info.trade_contract_size if info else None,
            }

        acc_type = infer_account_type(server, broker_syms, live_spreads)
        print(f"MT5 Server   : {server}")
        print(f"Account      : login={login} | currency={currency} | inferred_type={acc_type}")
        for sym in TARGET_SYMBOLS:
            m = symbol_meta[sym]
            print(f"  {sym:8s} -> {m['broker_sym']:10s} | live_spread={m['live_spread_px']} ({m['live_spread_pts']} pts) | contract={m['contract_size']}")

        # Step 1: Fast verified overlapping tick-window check (avoids slow 210d backward scan & Dec 23-26 gap)
        print("\nChecking real historical tick presence across candidate windows...")
        for sym in TARGET_SYMBOLS:
            mt5.symbol_select(broker_syms[sym], True)

        # Known MT5 depth from initial probe:
        #   XAUUSDm: earliest ~2026-09-21, latest 2026-12-24
        #   GBPUSDm: earliest ~2026-05-29, latest 2026-12-24
        #   BTCUSDm: confirmed 2026-09-27 .. 2026-12-19 (Dec 23-26 empty in terminal cache)
        def _quick_tick_ts(bs: str, d_str: str) -> Optional[datetime]:
            d0 = datetime.fromisoformat(d_str).replace(hour=12, minute=0, second=0, microsecond=0, tzinfo=timezone.utc)
            ticks = mt5.copy_ticks_range(bs, d0, d0 + timedelta(minutes=15), mt5.COPY_TICKS_ALL)
            if ticks is not None and len(ticks) > 0:
                return datetime.fromtimestamp(int(ticks[0]["time_msc"]) / 1000.0, tz=timezone.utc)
            return None

        start_candidates = ["2026-09-22", "2026-09-28", "2026-10-01", "2026-10-15", "2026-11-02"]
        end_candidates = ["2026-12-22", "2026-12-21", "2026-12-18", "2026-12-17", "2026-12-11"]

        tick_ranges: Dict[str, Dict[str, Any]] = {sym: {"earliest": None, "latest": None} for sym in TARGET_SYMBOLS}
        chosen_start: Optional[datetime] = None
        for ds in start_candidates:
            all_ok = True
            for sym in TARGET_SYMBOLS:
                ts_hit = _quick_tick_ts(broker_syms[sym], ds)
                if ts_hit is not None:
                    if tick_ranges[sym]["earliest"] is None:
                        tick_ranges[sym]["earliest"] = ts_hit.isoformat()
                else:
                    all_ok = False
            if all_ok and chosen_start is None:
                chosen_start = datetime.fromisoformat(ds).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=timezone.utc)
                break

        chosen_end: Optional[datetime] = None
        for de in end_candidates:
            all_ok = True
            for sym in TARGET_SYMBOLS:
                ts_hit = _quick_tick_ts(broker_syms[sym], de)
                if ts_hit is not None:
                    if tick_ranges[sym]["latest"] is None:
                        tick_ranges[sym]["latest"] = ts_hit.isoformat()
                else:
                    all_ok = False
            if all_ok and chosen_end is None:
                chosen_end = datetime.fromisoformat(de).replace(hour=23, minute=59, second=59, microsecond=0, tzinfo=timezone.utc)
                break

        for sym in TARGET_SYMBOLS:
            print(f"  {sym:8s} ({broker_syms[sym]}): earliest_verified={tick_ranges[sym]['earliest']} | latest_verified={tick_ranges[sym]['latest']}")

        if chosen_start is None or chosen_end is None or chosen_end <= chosen_start:
            print("ERROR: Could not confirm an overlapping real tick window for all 3 symbols.")
            return 1

        sim_start = chosen_start
        sim_end = chosen_end

        days_span = (sim_end - sim_start).days
        print(f"\nVerified overlapping REAL tick window: {sim_start.strftime('%Y-%m-%d')} -> {sim_end.strftime('%Y-%m-%d')} ({days_span} days)")

        # Step 2: Preload MT5 OHLCV feeds (with 14d warmup lookback so indicators/EMA/VWAP are warm on day 1)
        warmup_from = sim_start - timedelta(days=14)
        print(f"Fetching MT5 bars ({warmup_from.strftime('%Y-%m-%d')} -> {sim_end.strftime('%Y-%m-%d')})...")
        data_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
        spread_maps: Dict[str, float] = {}
        for sym in TARGET_SYMBOLS:
            data_feeds[sym] = {}
            for tf in TARGET_TIMEFRAMES:
                df, bs, sp_val = MT5BacktestEngine.fetch_mt5_data(sym, tf, warmup_from, sim_end)
                if df is not None and len(df) >= 30:
                    df.attrs["symbol"] = sym
                    data_feeds[sym][tf] = df
                    if sp_val:
                        spread_maps[sym] = sp_val
                    print(f"  {sym:8s} {tf:3s}: {len(df):,} bars")

        preloaded = {
            "data_feeds": data_feeds,
            "broker_symbols": broker_syms,
            "spread_maps": spread_maps,
        }

        engine = MT5BacktestEngine()
        preset_results: Dict[str, Any] = {}
        all_replayed_for_spread: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

        for pid in PRESET_IDS:
            print(f"\nRunning MT5BacktestEngine for preset: {pid} ...")
            cfg = apply_verified_cent_preset(pid, {}, is_autonomous=False)
            cfg.update({
                "date_from": sim_start.strftime("%Y-%m-%d"),
                "date_to": sim_end.strftime("%Y-%m-%d"),
                "sim_start_utc": sim_start.isoformat(),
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
                "preloaded_feeds": preloaded,
            })

            res = engine.run_backtest(cfg)
            closed_batches = res.get("closed_batches", [])
            print(f"  Bar Backtest: {len(closed_batches)} trades | WR={res.get('win_rate')}% | PF={res.get('profit_factor')} | Net=${res.get('net_profit'):+.2f}")

            # Step 3: Replay every trade tick-by-tick against REAL MT5 Bid/Ask ticks
            replayed: List[Dict[str, Any]] = []
            for t in closed_batches:
                bs = broker_syms[t["symbol"]]
                rep = replay_trade_on_ticks(t, bs, worst_case_sl_first=True)
                replayed.append(rep)
                if pid == "raw_trio_xau5m_gbp15m_btc15m" and rep.get("has_ticks"):
                    all_replayed_for_spread[t["symbol"]].append(rep)

            covered = [r for r in replayed if r.get("has_ticks")]
            missing = len(replayed) - len(covered)
            print(f"  Tick Replay : {len(covered)}/{len(replayed)} trades have real ticks (missing={missing})")

            # Build apples-to-apples Bar vs Tick metrics over covered trades ONLY
            bar_pseudo = [
                {
                    "filled": True,
                    "bar_pnl": r["bar_pnl"],
                    "risk_usd": r.get("risk_usd", 150.0),
                    "entry_time": r.get("entry_time"),
                    "close_time_sort": r.get("close_time_sort"),
                }
                for r in covered
            ]
            bar_metrics = _compute_metrics(bar_pseudo, "bar_pnl", 1000.0)
            tick_pure_metrics = _compute_metrics(covered, "tick_pnl_pure", 1000.0)
            tick_comm_metrics = _compute_metrics(covered, "tick_pnl_comm", 1000.0)
            stress = classify_stress_matrix(covered)

            # Per pair+tf stress breakdown
            pair_tf_stress: Dict[str, Any] = {}
            by_ptf: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for r in covered:
                by_ptf[f"{r['symbol']} {r['timeframe']}"].append(r)
            for ptf_k, ptf_list in sorted(by_ptf.items()):
                pair_tf_stress[ptf_k] = classify_stress_matrix(ptf_list)
                pair_tf_stress[ptf_k]["bar_metrics"] = _compute_metrics(
                    [{"filled": True, "bar_pnl": x["bar_pnl"], "risk_usd": x.get("risk_usd", 150.0), "close_time_sort": x.get("close_time_sort")} for x in ptf_list],
                    "bar_pnl",
                    1000.0,
                )
                pair_tf_stress[ptf_k]["tick_pure_metrics"] = _compute_metrics(ptf_list, "tick_pnl_pure", 1000.0)
                pair_tf_stress[ptf_k]["tick_comm_metrics"] = _compute_metrics(ptf_list, "tick_pnl_comm", 1000.0)

            preset_results[pid] = {
                "label": VERIFIED_CENT_PRESETS[pid]["label"],
                "total_bar_trades": len(closed_batches),
                "trades_with_real_ticks": len(covered),
                "trades_missing_ticks": missing,
                "tick_coverage_pct": round(len(covered) / len(closed_batches) * 100.0, 1) if closed_batches else 0.0,
                "bar_metrics_all": {
                    "total": res.get("total_trades"),
                    "wr": res.get("win_rate"),
                    "pf": res.get("profit_factor"),
                    "net_pnl": res.get("net_profit"),
                    "max_dd_usd": res.get("max_drawdown_usd"),
                    "worst_sl_usd": -abs(float(res.get("biggest_sl_loss") or 0.0)),
                },
                "bar_metrics_covered": bar_metrics,
                "tick_pure_metrics": tick_pure_metrics,
                "tick_comm_metrics": tick_comm_metrics,
                "stress_matrix": stress,
                "pair_tf_stress": pair_tf_stress,
            }

        # Spread Audit per pair
        spread_audit: Dict[str, Any] = {}
        for sym in TARGET_SYMBOLS:
            recs = all_replayed_for_spread.get(sym, [])
            candle_sps = [r["bar_spread"] for r in recs if r.get("bar_spread", 0) > 0]
            tick_meds = [r["tick_spread_median"] for r in recs]
            tick_p95s = [r["tick_spread_p95"] for r in recs]
            tick_maxs = [r["tick_spread_max"] for r in recs]
            c_med = float(np.median(candle_sps)) if candle_sps else 0.0
            t_med = float(np.median(tick_meds)) if tick_meds else 0.0
            t_p95 = float(np.percentile(tick_p95s, 95)) if tick_p95s else 0.0
            t_max = float(np.max(tick_maxs)) if tick_maxs else 0.0
            inflation = round(t_med / c_med, 2) if c_med > 0 else 0.0
            spread_audit[sym] = {
                "broker_symbol": broker_syms[sym],
                "tick_range_covered": f"{sim_start.strftime('%Y-%m-%d')} -> {sim_end.strftime('%Y-%m-%d')}",
                "trades_sampled": len(recs),
                "candle_min_spread_median": round(c_med, 5),
                "real_tick_spread_median": round(t_med, 5),
                "real_tick_spread_p95": round(t_p95, 5),
                "real_tick_spread_max": round(t_max, 5),
                "spread_inflation_factor": inflation,
            }

        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "account": {
                "server": server,
                "login": login,
                "currency": currency,
                "inferred_type": acc_type,
            },
            "symbols": symbol_meta,
            "tick_depth_probe": tick_ranges,
            "overlapping_window": {
                "start_utc": sim_start.isoformat(),
                "end_utc": sim_end.isoformat(),
                "days": days_span,
            },
            "spread_audit": spread_audit,
            "presets": preset_results,
        }

        with open(REPORT_PATH, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"\nSaved JSON report -> {REPORT_PATH}")

        # Pretty Markdown summary
        print("\n### MT5 Feed & Real Spread Audit Table")
        print("| Pair | Broker Symbol | Tick Range Covered | Candle Min-Spread (Median) | Real Tick Spread (Med / P95 / Max) | Inflation Factor |")
        print("|------|---------------|--------------------|----------------------------|------------------------------------|------------------|")
        for sym in TARGET_SYMBOLS:
            a = spread_audit[sym]
            print(
                f"| {sym} | `{a['broker_symbol']}` | {a['tick_range_covered']} | {a['candle_min_spread_median']} | "
                f"{a['real_tick_spread_median']} / {a['real_tick_spread_p95']} / {a['real_tick_spread_max']} | {a['spread_inflation_factor']}x |"
            )

        print("\n### Side-by-Side Reality Check Table (Covered Trades Only)")
        print("| Preset | Mode | Trades (Filled/Total, Fill%) | WR % | PF | Net PnL ($) | Max DD ($ / R) | Worst SL ($) | Phantom Bar Wins -> Loss / Missed |")
        print("|--------|------|------------------------------|------|----|-------------|----------------|--------------|-----------------------------------|")
        for pid in PRESET_IDS:
            p = preset_results[pid]
            sm = p["stress_matrix"]
            phantom = f"{sm['bar_win_tick_loss']} loss / {sm['bar_win_unfilled']} missed"
            for mode_lbl, m in [
                ("Bar", p["bar_metrics_covered"]),
                ("Tick Pure", p["tick_pure_metrics"]),
                ("Tick+Comm", p["tick_comm_metrics"]),
            ]:
                ph_col = phantom if mode_lbl == "Tick Pure" else "-"
                print(
                    f"| `{pid}` | {mode_lbl} | {m['filled']}/{m['total']} ({m['fill_pct']}%) | {m['win_rate']}% | {m['pf']} | "
                    f"${m['net_pnl']:+,.2f} | ${m['max_dd_usd']:,.2f} ({m['max_dd_r']}R) | ${m['worst_sl_usd']:,.2f} | {ph_col} |"
                )

        print("\n### Per-Pair & Direction Stress Breakdown (Preset 3: Trio)")
        print("| Pair / TF | Bar W -> Tick W | Bar W -> Tick L (Spread Kill) | Bar W -> Unfilled | Bar L -> Tick L | Bar L -> Unfilled | BUY WR% (n) | SELL WR% (n) |")
        print("|-----------|-----------------|-------------------------------|-------------------|-----------------|-------------------|-------------|--------------|")
        for ptf_k, st in sorted(preset_results["raw_trio_xau5m_gbp15m_btc15m"]["pair_tf_stress"].items()):
            print(
                f"| {ptf_k} | {st['bar_win_tick_win']} | {st['bar_win_tick_loss']} | {st['bar_win_unfilled']} | "
                f"{st['bar_loss_tick_loss']} | {st['bar_loss_unfilled']} | "
                f"{st['buy_wr']}% ({st['buy_filled']}) | {st['sell_wr']}% ({st['sell_filled']}) |"
            )

        return 0
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
