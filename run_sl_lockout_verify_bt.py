"""
Before-vs-After MT5 Verification: Per-Strategy 3-Consecutive-SL Daily Lockout
=============================================================================
Compares ``max_consecutive_sl_per_strategy_day = 0`` (Baseline / Disabled) vs
``max_consecutive_sl_per_strategy_day = 3`` (3-SL Daily Lockout Enabled) over
real MT5 historical data (``2026-10-25 -> 2026-12-16``) on the locked
"XAU + BTC Dual-Speed Sniper" configuration with:
  - batch_lot_size = 1.0
  - max_dollar_risk = 200.0
  - use_dynamic_risk_sizing = False
  - worst_case_sl_first = True

Does NOT mutate ``.backtest_engine_state.json`` or ``.autonomous_trader_state.json``.
"""

import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.config.preset_loader import get_backtest_default_settings
from src.engine.backtest_engine import MT5BacktestEngine


def _max_consec_losses_from_batches(batches):
    cur = 0
    best = 0
    for b in sorted(batches, key=lambda x: str(x.get("closed_at") or "")):
        pnl = float(b.get("profit", b.get("pnl", 0.0)) or 0.0)
        reason = str(b.get("exit_reason") or "").upper()
        if pnl < 0.0 and "BREAKEVEN" not in reason:
            cur += 1
            if cur > best:
                best = cur
        elif pnl > 0.0:
            cur = 0
    return best


def _summarize_run(label: str, res: dict) -> dict:
    batches = res.get("closed_batches") or []
    by_strat = defaultdict(list)
    for b in batches:
        by_strat[str(b.get("strategy_used") or "DEFAULT")].append(b)

    lockouts_map = res.get("strategy_daily_sl_lockouts_triggered") or {}
    days_map = res.get("strategy_daily_sl_lockout_days") or {}
    blocked_map = res.get("strategy_daily_sl_signals_blocked") or {}

    all_strats = sorted(
        set(by_strat.keys()) | set(lockouts_map.keys()) | set(blocked_map.keys())
        | {"BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"}
    )
    per_strategy = {}
    for sk in all_strats:
        sb = by_strat.get(sk, [])
        wins = [b for b in sb if float(b.get("profit", b.get("pnl", 0.0)) or 0.0) > 0.0]
        losses = [
            b for b in sb
            if float(b.get("profit", b.get("pnl", 0.0)) or 0.0) < 0.0
            and "BREAKEVEN" not in str(b.get("exit_reason") or "").upper()
        ]
        gp = sum(float(b.get("profit", b.get("pnl", 0.0)) or 0.0) for b in sb if float(b.get("profit", b.get("pnl", 0.0)) or 0.0) > 0.0)
        gl = abs(sum(float(b.get("profit", b.get("pnl", 0.0)) or 0.0) for b in sb if float(b.get("profit", b.get("pnl", 0.0)) or 0.0) < 0.0))
        net = sum(float(b.get("profit", b.get("pnl", 0.0)) or 0.0) for b in sb)
        decided = len(wins) + len(losses)
        wr = (len(wins) / decided * 100.0) if decided > 0 else 0.0
        pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
        per_strategy[sk] = {
            "trades": len(sb),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(wr, 2),
            "profit_factor": round(pf, 2),
            "net_pnl": round(net, 2),
            "max_consec_losses": _max_consec_losses_from_batches(sb),
            "lockouts_triggered": int(lockouts_map.get(sk, 0) or 0),
            "lockout_days": list(days_map.get(sk, [])),
            "signals_blocked": int(blocked_map.get(sk, 0) or 0),
        }

    return {
        "label": label,
        "max_consecutive_sl_per_strategy_day": int(res.get("max_consecutive_sl_per_strategy_day", 0) or 0),
        "is_synthetic_feed": bool(res.get("is_synthetic_feed", False)),
        "data_warnings": res.get("data_warnings") or [],
        "trades": int(res.get("total_trades", 0) or 0),
        "wins": int(res.get("wins", 0) or 0),
        "losses": int(res.get("losses", 0) or 0),
        "breakevens": int(res.get("breakevens", 0) or 0),
        "win_rate_pct": round(float(res.get("win_rate", 0.0) or 0.0), 2),
        "profit_factor": round(float(res.get("profit_factor", 0.0) or 0.0), 2),
        "net_pnl": round(float(res.get("net_profit", 0.0) or 0.0), 2),
        "roi_pct": round(float(res.get("roi_pct", 0.0) or 0.0), 2),
        "final_balance": round(float(res.get("final_balance", 0.0) or 0.0), 2),
        "max_drawdown_pct": round(float(res.get("max_drawdown_pct", 0.0) or 0.0), 2),
        "max_drawdown_usd": round(float(res.get("max_drawdown_usd", 0.0) or 0.0), 2),
        "max_consec_losses": int(res.get("max_cons_losses", 0) or 0),
        "total_lockouts_triggered": sum(int(v or 0) for v in lockouts_map.values()),
        "total_signals_blocked": sum(int(v or 0) for v in blocked_map.values()),
        "per_strategy": per_strategy,
    }


def _print_summary(title: str, s: dict):
    print(f"\n=== {title} ===")
    print(
        f"Synthetic={s['is_synthetic_feed']} | Trades={s['trades']} ({s['wins']}W/{s['losses']}L/{s['breakevens']}BE) | "
        f"WR={s['win_rate_pct']:.2f}% | PF={s['profit_factor']:.2f} | NetPnL=${s['net_pnl']:+.2f} | "
        f"ROI={s['roi_pct']:+.2f}% | MaxDD={s['max_drawdown_pct']:.2f}% (-${s['max_drawdown_usd']:.2f}) | "
        f"MaxCL={s['max_consec_losses']} | Lockouts={s['total_lockouts_triggered']} | BlockedSignals={s['total_signals_blocked']}"
    )
    if s["data_warnings"]:
        for dw in s["data_warnings"]:
            print(f"  DATA WARNING: {dw.get('message') if isinstance(dw, dict) else dw}")
    print(f"  {'Strategy':<30} {'Trades':>6} {'W/L':>8} {'WR%':>7} {'PF':>6} {'NetPnL$':>10} {'MaxCL':>6} {'Locks':>6} {'Blocked':>8}  Lockout Days")
    for sk, d in s["per_strategy"].items():
        wl_str = f"{d['wins']}/{d['losses']}"
        days_str = ",".join(d["lockout_days"]) if d["lockout_days"] else "-"
        print(
            f"  {sk:<30} {d['trades']:>6} {wl_str:>8} {d['win_rate_pct']:>6.2f}% {d['profit_factor']:>6.2f} "
            f"{d['net_pnl']:>+10.2f} {d['max_consec_losses']:>6} {d['lockouts_triggered']:>6} {d['signals_blocked']:>8}  {days_str}"
        )


def main():
    base_cfg = get_backtest_default_settings()
    base_cfg.update({
        "date_from": "2026-10-25",
        "date_to": "2026-12-16",
        "initial_balance": 1000.0,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 1.0,
        "max_dollar_risk": 200.0,
        "worst_case_sl_first": True,
    })

    eng = MT5BacktestEngine()
    with patch.object(MT5BacktestEngine, "save_results"):
        print("Running BEFORE (max_consecutive_sl_per_strategy_day = 0)...", flush=True)
        res_before = eng.run_backtest(dict(base_cfg, max_consecutive_sl_per_strategy_day=0))
        print("Running AFTER  (max_consecutive_sl_per_strategy_day = 3)...", flush=True)
        res_after = eng.run_backtest(dict(base_cfg, max_consecutive_sl_per_strategy_day=3))

    # Inspect per-strategy per-day SL streaks in BEFORE run to verify real-data lockout eligibility
    from src.engine.strategy_daily_lockout import classify_batch_sl_lockout_outcome
    day_strat_seq = defaultdict(list)
    for b in sorted(res_before.get("closed_batches") or [], key=lambda x: str(x.get("closed_at") or "")):
        day = str(b.get("closed_at") or "")[:10]
        sk = str(b.get("strategy_used") or "DEFAULT")
        cls = classify_batch_sl_lockout_outcome(b)
        day_strat_seq[(day, sk)].append((cls, round(float(b.get("profit", 0.0) or 0.0), 2), str(b.get("exit_reason") or "")))
    max_intraday_sl_streak = {}
    for (day, sk), seq in day_strat_seq.items():
        cur_s = 0
        best_s = 0
        for cls, _, _ in seq:
            if cls == "SL":
                cur_s += 1
                best_s = max(best_s, cur_s)
            elif cls == "RESET":
                cur_s = 0
        if best_s >= 2:
            max_intraday_sl_streak[f"{day}::{sk}"] = {"max_streak": best_s, "seq": seq}
    print(f"\nIntraday SL streaks >= 2 (with 3% Daily CB active, daily CB days={len(res_before.get('daily_cb_triggered_days') or [])}): {json.dumps(max_intraday_sl_streak)}")

    # Also test WITHOUT Daily CB masking (max_daily_loss_pct=0) on the same window to isolate 3-SL Lockout behavior!
    with patch.object(MT5BacktestEngine, "save_results"):
        print("\nRunning ISOLATION CHECK (max_daily_loss_pct = 0.0 -> 0 vs 3)...", flush=True)
        res_iso_0 = eng.run_backtest(dict(base_cfg, max_daily_loss_pct=0.0, enforce_daily_cb_all_strategies=False, max_consecutive_sl_per_strategy_day=0))
        res_iso_3 = eng.run_backtest(dict(base_cfg, max_daily_loss_pct=0.0, enforce_daily_cb_all_strategies=False, max_consecutive_sl_per_strategy_day=3))

    s_before = _summarize_run("BEFORE (Lockout Disabled = 0)", res_before)
    s_after = _summarize_run("AFTER (3-SL Daily Lockout = 3)", res_after)
    s_iso_0 = _summarize_run("ISOLATED BEFORE (Daily CB=Off, Lockout=0)", res_iso_0)
    s_iso_3 = _summarize_run("ISOLATED AFTER  (Daily CB=Off, Lockout=3)", res_iso_3)

    _print_summary("BEFORE: Default Settings (Daily CB=3.0%, SL Lockout=0)", s_before)
    _print_summary("AFTER:  Default Settings (Daily CB=3.0%, SL Lockout=3)", s_after)
    _print_summary("ISOLATED BEFORE: (Daily CB=Off, SL Lockout=0)", s_iso_0)
    _print_summary("ISOLATED AFTER:  (Daily CB=Off, SL Lockout=3)", s_iso_3)

    os.makedirs(os.path.join(ROOT_DIR, "reports"), exist_ok=True)
    out_path = os.path.join(ROOT_DIR, "reports", "sl_lockout_verify_report.json")
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "date_from": "2026-10-25",
        "date_to": "2026-12-16",
        "batch_lot_size": 1.0,
        "max_dollar_risk": 200.0,
        "worst_case_sl_first": True,
        "daily_cb_days_in_default_before": list(res_before.get("daily_cb_triggered_days") or []),
        "intraday_sl_streaks_ge2": max_intraday_sl_streak,
        "before": s_before,
        "after": s_after,
        "isolated_no_daily_cb_before": s_iso_0,
        "isolated_no_daily_cb_after": s_iso_3,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"\nSaved report to {out_path}")


if __name__ == "__main__":
    main()
