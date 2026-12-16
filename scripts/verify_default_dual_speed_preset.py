"""
Zero-Override Default JSON Verification Script
================================================
Loads settings straight from `MT5BacktestEngine.load_settings()` (ZERO overrides)
and runs the Dual-Speed Sniper backtest over real Exness MT5 history (~55d window).
Backs up and restores `.backtest_engine_state.json` afterward so saved UI history
remains untouched. Saves verification summary to `reports/default_dual_speed_verify_report.json`.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.engine.backtest_engine import BACKTEST_STATE_FILE, MT5BacktestEngine


def _half_split_pf(closed: List[Dict[str, Any]], t0: pd.Timestamp, t1: pd.Timestamp) -> tuple[float, float]:
    mid = t0 + (t1 - t0) / 2
    h1_gp = h1_gl = h2_gp = h2_gl = 0.0
    for b in closed:
        pnl = float(b.get("profit", 0.0))
        try:
            tx = pd.Timestamp(b.get("executed_at"))
            if tx.tzinfo is None:
                tx = tx.tz_localize("UTC")
        except Exception:
            tx = t0
        if tx < mid:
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
    return h1_pf, h2_pf


def _summarize(batches: List[Dict[str, Any]], days: float) -> Dict[str, Any]:
    tr = len(batches)
    wins = [float(b.get("profit", 0.0)) for b in batches if float(b.get("profit", 0.0)) > 0]
    losses = [float(b.get("profit", 0.0)) for b in batches if float(b.get("profit", 0.0)) < 0]
    gp = sum(wins)
    gl = sum(abs(x) for x in losses)
    net = sum(float(b.get("profit", 0.0)) for b in batches)
    wr = round((len(wins) / tr) * 100.0, 1) if tr > 0 else 0.0
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    return {
        "trades": tr,
        "wins": len(wins),
        "losses": len(losses),
        "trades_day": round(tr / max(days, 1e-6), 2),
        "wr_pct": wr,
        "pf": pf,
        "net_pnl": round(net, 2),
    }


def main() -> None:
    t0_wall = time.time()
    state_backup = None
    if os.path.exists(BACKTEST_STATE_FILE):
        with open(BACKTEST_STATE_FILE, "rb") as f:
            state_backup = f.read()

    try:
        settings = MT5BacktestEngine.load_settings()
        print("=" * 96)
        print("ZERO-OVERRIDE DEFAULT PRESET BACKTEST VERIFICATION")
        print("=" * 96)
        print(f"Symbols    : {settings.get('selected_symbols')}")
        print(f"Timeframes : {settings.get('timeframes')}")
        print(f"Strategies : {settings.get('active_strategies')}")
        print(f"Whitelist  : {settings.get('strategy_pair_whitelist')}")
        print(f"Date Range : {settings.get('date_from')} -> {settings.get('date_to')} | WorstCase SL First: {settings.get('worst_case_sl_first')}")
        print(f"Risk Pct   : {settings.get('risk_pct_by_strategy')} | Max Dollar Risk: {settings.get('max_dollar_risk')} | Daily CB: {settings.get('max_daily_loss_pct')}%")
        print("-" * 96, flush=True)

        eng = MT5BacktestEngine()
        res = eng.run_backtest(settings=settings)
    finally:
        if state_backup is not None:
            with open(BACKTEST_STATE_FILE, "wb") as f:
                f.write(state_backup)
        elif os.path.exists(BACKTEST_STATE_FILE):
            os.remove(BACKTEST_STATE_FILE)

    elapsed = round(time.time() - t0_wall, 1)
    closed = res.get("closed_batches", [])
    init_bal = float(settings.get("initial_balance", 1000.0))
    net_pnl = float(res.get("net_profit", 0.0))
    max_dd = float(res.get("max_drawdown_pct", 0.0))
    max_cl = int(res.get("max_cons_losses", 0))

    exec_times = []
    for b in closed:
        try:
            tx = pd.Timestamp(b.get("executed_at"))
            if tx.tzinfo is None:
                tx = tx.tz_localize("UTC")
            exec_times.append(tx)
        except Exception:
            pass
    t_start = min(exec_times) if exec_times else pd.Timestamp(settings["date_from"], tz="UTC")
    t_end = max(exec_times) if exec_times else pd.Timestamp(settings["date_to"], tz="UTC")
    days = max(1.0, (t_end - t_start).total_seconds() / 86400.0)
    h1_pf, h2_pf = _half_split_pf(closed, t_start, t_end)
    ov = _summarize(closed, days)

    allowed_combos = {
        ("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD", "1m"),
        ("BOOK_1M_TURTLE_SOUP_SWEEP", "BTC/USD", "1m"),
        ("TOM_HOUGAARD", "XAU/USD", "30m"),
        ("TOM_HOUGAARD", "BTC/USD", "30m"),
    }
    observed_combos = {(str(b.get("strategy_used")), str(b.get("symbol")), str(b.get("timeframe")).lower()) for b in closed}
    leaks = observed_combos - allowed_combos
    if leaks:
        raise AssertionError(f"Unpinned combo leaks detected in default preset backtest: {leaks}")

    print(
        f"\nOVERALL ({days:.1f}d, {elapsed}s): Trades={ov['trades']} ({ov['trades_day']}/d) | "
        f"WR={ov['wr_pct']}% | PF={ov['pf']} | Net=${net_pnl:+.2f} ({(net_pnl / init_bal) * 100:+.2f}%) | "
        f"MaxDD={max_dd:.2f}% | MaxCL={max_cl} | H1 PF={h1_pf} | H2 PF={h2_pf} | Leaks={len(leaks)}"
    )

    print("\nBY STRATEGY:")
    by_strat: Dict[str, Any] = {}
    for sk in settings.get("active_strategies", []):
        sb = [b for b in closed if b.get("strategy_used") == sk]
        sm = _summarize(sb, days)
        by_strat[sk] = sm
        print(f"  {sk:28s}: Tr={sm['trades']:3d} ({sm['trades_day']:4.2f}/d) | WR={sm['wr_pct']:5.1f}% | PF={sm['pf']:5.2f} | Net=${sm['net_pnl']:+7.2f}")

    print("\nBY SYMBOL:")
    by_sym: Dict[str, Any] = {}
    for sym in settings.get("selected_symbols", []):
        sb = [b for b in closed if b.get("symbol") == sym]
        sm = _summarize(sb, days)
        by_sym[sym] = sm
        tags = sorted({f"{b.get('strategy_used')}[{b.get('timeframe')}]" for b in sb})
        print(f"  {sym:10s}: Tr={sm['trades']:3d} ({sm['trades_day']:4.2f}/d) | WR={sm['wr_pct']:5.1f}% | PF={sm['pf']:5.2f} | Net=${sm['net_pnl']:+7.2f} | Tags={tags}")

    print("\nWEEK-BY-WEEK CHRONOLOGICAL TABLE:")
    sorted_closed = sorted(closed, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    start_d = t_start.tz_convert("UTC").date()
    end_d = t_end.tz_convert("UTC").date()
    cur_mon = start_d - timedelta(days=start_d.weekday())
    eq = init_bal
    weekly_rows = []
    while cur_mon <= end_d:
        wk_end = cur_mon + timedelta(days=6)
        w0 = pd.Timestamp(datetime(cur_mon.year, cur_mon.month, cur_mon.day, 0, 0, tzinfo=timezone.utc))
        w1 = pd.Timestamp(datetime(wk_end.year, wk_end.month, wk_end.day, 23, 59, 59, tzinfo=timezone.utc))
        wb = []
        for b in sorted_closed:
            try:
                tc = pd.Timestamp(b.get("closed_at") or b.get("executed_at"))
                if tc.tzinfo is None:
                    tc = tc.tz_localize("UTC")
                if w0 <= tc <= w1:
                    wb.append(b)
            except Exception:
                pass
        wm = _summarize(wb, 7.0)
        eq = round(eq + wm["net_pnl"], 2)
        row = {
            "week": f"{cur_mon.isoformat()} -> {wk_end.isoformat()}",
            "trades": wm["trades"],
            "w_l": f"{wm['wins']}/{wm['losses']}",
            "wr_pct": wm["wr_pct"],
            "pf": wm["pf"],
            "net_pnl": wm["net_pnl"],
            "ending_equity": eq,
        }
        weekly_rows.append(row)
        print(f"  {row['week']} | Tr={row['trades']:3d} | W/L={row['w_l']:6s} | WR={row['wr_pct']:5.1f}% | PF={row['pf']:5.2f} | Net=${row['net_pnl']:+7.2f} | Eq=${row['ending_equity']:8.2f}")
        cur_mon += timedelta(days=7)

    report = {
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "settings_snapshot": settings,
        "window": {"start": str(t_start), "end": str(t_end), "days": round(days, 2)},
        "overall": {**ov, "net_pnl": round(net_pnl, 2), "roi_pct": round((net_pnl / init_bal) * 100.0, 2), "max_dd_pct": round(max_dd, 2), "max_cons_losses": max_cl, "h1_pf": h1_pf, "h2_pf": h2_pf},
        "observed_combos": [list(c) for c in sorted(observed_combos)],
        "by_strategy": by_strat,
        "by_symbol": by_sym,
        "weekly": weekly_rows,
    }
    os.makedirs(os.path.join(ROOT_DIR, "reports"), exist_ok=True)
    out_path = os.path.join(ROOT_DIR, "reports", "default_dual_speed_verify_report.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nSaved verification report to {out_path}")


if __name__ == "__main__":
    main()
