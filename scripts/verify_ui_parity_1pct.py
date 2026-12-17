"""
Post-Fix UI Call-Path Verification (1% Risk Ratio: $10,000 / $100 Max Risk)
==========================================================================
Reproduces the exact ``app.py`` Backtesting UI call path over ``2026-10-23 -> 2026-12-16``
on real Exness MT5 data with:
  - initial_balance = $10,000.0
  - batch_lot_size = 1.0
  - max_dollar_risk = $100.0 (1.0% risk ratio)
  - use_dynamic_risk_sizing = False
  - max_daily_loss_pct = 3.0%
  - max_consecutive_sl_per_strategy_day = 3
  - worst_case_sl_first = True
  - breakeven_mode = 'smart_breathing_be' (matching UI Smart Solution ON)

Verifies 0 BREAKEVEN_SL exits & 0 SL-past-entry shifts on BOOK_1M_SCALPER_KEYS,
prints per-strategy, combined, H1/H2 PF, and week-by-week tables, and saves
to ``reports/ui_parity_1pct_verify_report.json``. Does NOT mutate state JSONs.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.config.preset_loader import get_backtest_default_settings
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.micro_scalp_strategies import BOOK_1M_SCALPER_KEYS


def _half_split_pf(closed, t0: pd.Timestamp, t1: pd.Timestamp):
    mid = t0 + (t1 - t0) / 2
    h1_gp = h1_gl = h2_gp = h2_gl = 0.0
    for b in closed:
        pnl = float(b.get("profit", 0.0) or 0.0)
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


def _max_consec_losses(batches):
    cur = best = 0
    for b in sorted(batches, key=lambda x: str(x.get("closed_at") or "")):
        p = float(b.get("profit", 0.0) or 0.0)
        r = str(b.get("exit_reason") or "").upper()
        if p < 0 and "BREAKEVEN" not in r:
            cur += 1
            best = max(best, cur)
        elif p > 0:
            cur = 0
    return best


def _summarize(batches, days: float, t0: pd.Timestamp, t1: pd.Timestamp):
    tr = len(batches)
    wins = [float(b.get("profit", 0.0) or 0.0) for b in batches if float(b.get("profit", 0.0) or 0.0) > 0]
    losses = [float(b.get("profit", 0.0) or 0.0) for b in batches if float(b.get("profit", 0.0) or 0.0) < 0]
    be_cnt = sum(1 for b in batches if str(b.get("exit_reason") or "").upper() == "BREAKEVEN_SL")
    gp = sum(wins)
    gl = sum(abs(x) for x in losses)
    net = sum(float(b.get("profit", 0.0) or 0.0) for b in batches)
    wr = round((len(wins) / tr) * 100.0, 1) if tr > 0 else 0.0
    pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)
    h1_pf, h2_pf = _half_split_pf(batches, t0, t1)
    return {
        "trades": tr,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven_sl_count": be_cnt,
        "trades_day": round(tr / max(days, 1e-6), 2),
        "wr_pct": wr,
        "pf": pf,
        "h1_pf": h1_pf,
        "h2_pf": h2_pf,
        "net_pnl": round(net, 2),
        "max_consec_losses": _max_consec_losses(batches),
    }


def main():
    # Exact app.py Run Backtest payload on top of loaded defaults
    bt_settings = get_backtest_default_settings()
    bt_settings["date_from"] = "2026-10-23"
    bt_settings["date_to"] = "2026-12-16"
    bt_settings["initial_balance"] = 10000.0
    bt_settings["batch_lot_size"] = 1.0
    bt_settings["max_dollar_risk"] = 100.0
    bt_settings["use_dynamic_risk_sizing"] = False
    bt_settings["max_daily_loss_pct"] = 3.0
    bt_settings["max_consecutive_sl_per_strategy_day"] = 3
    bt_settings["worst_case_sl_first"] = True
    bt_settings["smart_solution_enabled"] = True
    bt_settings["breakeven_mode"] = "smart_breathing_be"

    eng = MT5BacktestEngine()
    with patch.object(MT5BacktestEngine, "save_results"):
        res = eng.run_backtest(bt_settings)

    closed = res.get("closed_batches") or []
    t_start = pd.Timestamp("2026-10-23", tz="UTC")
    t_end = pd.Timestamp("2026-12-16 23:59:59", tz="UTC")
    days = (t_end - t_start).total_seconds() / 86400.0

    # Verify NO_EARLY_BE invariant on all BOOK_1M_SCALPER_KEYS trades
    scalp_be_exits = [b for b in closed if b.get("strategy_used") in BOOK_1M_SCALPER_KEYS and str(b.get("exit_reason") or "").upper() == "BREAKEVEN_SL"]
    sl_shifted_past_entry = []
    for b in closed:
        if b.get("strategy_used") in BOOK_1M_SCALPER_KEYS:
            ep = float(b.get("entry_price", 0.0))
            sp = float(b.get("sl_price", 0.0))
            act = str(b.get("action", "")).upper()
            if (act == "BUY" and sp >= ep) or (act == "SELL" and sp <= ep):
                sl_shifted_past_entry.append(b.get("batch_id"))

    ov = _summarize(closed, days, t_start, t_end)
    init_bal = float(bt_settings["initial_balance"])
    net_pnl = float(res.get("net_profit", 0.0) or 0.0)
    roi_pct = round((net_pnl / init_bal) * 100.0, 2)
    max_dd = float(res.get("max_drawdown_pct", 0.0) or 0.0)
    lockouts = sum(int(v or 0) for v in (res.get("strategy_daily_sl_lockouts_triggered") or {}).values())
    blocked_sigs = sum(int(v or 0) for v in (res.get("strategy_daily_sl_signals_blocked") or {}).values())

    print("=" * 104)
    print(f"UI CALL-PATH POST-FIX VERIFICATION (2026-10-23 -> 2026-12-16 | $10k | $100 Cap | Synthetic={res.get('is_synthetic_feed')})")
    print("=" * 104)
    print(
        f"COMBINED: Trades={ov['trades']} ({ov['trades_day']}/d) | WR={ov['wr_pct']}% | PF={ov['pf']} | "
        f"Net=${net_pnl:+.2f} (ROI={roi_pct:+.2f}%) | MaxDD={max_dd:.2f}% | MaxCL={ov['max_consec_losses']} | "
        f"H1_PF={ov['h1_pf']} | H2_PF={ov['h2_pf']} | BREAKEVEN_SL={ov['breakeven_sl_count']} | "
        f"3SL_Lockouts={lockouts} (Blocked={blocked_sigs})"
    )
    print(f"NO_EARLY_BE AUDIT: scalp_BREAKEVEN_SL={len(scalp_be_exits)} | scalp_SL_shifted_past_entry={len(sl_shifted_past_entry)}")

    print("\nPER-STRATEGY:")
    by_strat = {}
    for sk in bt_settings.get("active_strategies", []):
        sb = [b for b in closed if b.get("strategy_used") == sk]
        sm = _summarize(sb, days, t_start, t_end)
        by_strat[sk] = sm
        print(
            f"  {sk:28s}: Tr={sm['trades']:3d} ({sm['trades_day']:4.2f}/d) | WR={sm['wr_pct']:5.1f}% | "
            f"PF={sm['pf']:5.2f} | H1={sm['h1_pf']:5.2f} | H2={sm['h2_pf']:5.2f} | "
            f"Net=${sm['net_pnl']:+8.2f} | MaxCL={sm['max_consec_losses']} | BE_SL={sm['breakeven_sl_count']}"
        )

    print("\nWEEK-BY-WEEK BREAKDOWN:")
    sorted_closed = sorted(closed, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    cur_mon = t_start.date() - timedelta(days=t_start.date().weekday())
    end_d = t_end.date()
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
        wm = _summarize(wb, 7.0, w0, w1)
        eq = round(eq + wm["net_pnl"], 2)
        row = {
            "week": f"{cur_mon.isoformat()} -> {wk_end.isoformat()}",
            "trades": wm["trades"], "w_l": f"{wm['wins']}/{wm['losses']}",
            "wr_pct": wm["wr_pct"], "pf": wm["pf"], "net_pnl": wm["net_pnl"], "ending_equity": eq,
        }
        weekly_rows.append(row)
        print(f"  {row['week']} | Tr={row['trades']:3d} | W/L={row['w_l']:6s} | WR={row['wr_pct']:5.1f}% | PF={row['pf']:5.2f} | Net=${row['net_pnl']:+8.2f} | Eq=${row['ending_equity']:9.2f}")
        cur_mon += timedelta(days=7)

    out_path = os.path.join(ROOT_DIR, "reports", "ui_parity_1pct_verify_report.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "is_synthetic_feed": bool(res.get("is_synthetic_feed", False)),
            "combined": {**ov, "net_pnl": round(net_pnl, 2), "roi_pct": roi_pct, "max_dd_pct": round(max_dd, 2), "lockouts": lockouts, "blocked_signals": blocked_sigs},
            "no_early_be_audit": {"scalp_be_sl_count": len(scalp_be_exits), "sl_shifted_past_entry_count": len(sl_shifted_past_entry)},
            "by_strategy": by_strat,
            "weekly": weekly_rows,
        }, f, indent=2)
    print(f"\nSaved report to {out_path}")


if __name__ == "__main__":
    main()
