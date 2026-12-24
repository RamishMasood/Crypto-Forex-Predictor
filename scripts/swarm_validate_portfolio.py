"""Strict Gatekeeper & Blind Year-3 Validator for Swarm Scalping Portfolio.

Calls ONLY `MT5BacktestEngine.run_backtest()` using real cached Exness MT5 data
under BOTH `S2_STD_FRICTION` and `S3_RAW_FRICTION`.

Strict Walk-Forward Discipline:
  - `--mode y12` runs ONLY In-Sample Years 1-2 (2023-12-18 .. 2025-12-18).
  - `--mode y3` runs ONLY untouched Blind Year 3 Holdout (2025-12-19 .. 2026-12-18).
  - `--mode full3y` runs the full 3-Year window (2023-12-18 .. 2026-12-18).
  - `--mode full_audit` runs y12, y3, and full3y and writes `reports/swarm_scalping_audit.json`.

Usage:
    python scripts/swarm_validate_portfolio.py --config reports/candidate_portfolio.json --mode y12
    python scripts/swarm_validate_portfolio.py --config reports/candidate_portfolio.json --mode full_audit
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine

# Never overwrite the user's UI backtest state file from Gatekeeper validation runs
MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)

# ── Exact Repo Friction Profiles (matches scripts/run_expanded_fx_suite.py & stage_d_portfolio.py) ──
RAW_SPREAD_MAP: Dict[str, float] = {
    "BTC/USD": 1.50, "ETH/USD": 0.40, "USTEC": 0.70, "US30": 1.50,
    "XAU/USD": 0.12, "XAG/USD": 0.012,
    "EUR/USD": 0.00002, "GBP/USD": 0.00004, "USD/JPY": 0.003,
    "EUR/GBP": 0.00005, "USD/CHF": 0.00004, "EUR/CHF": 0.00006,
    "AUD/CAD": 0.00008, "AUD/NZD": 0.00010, "USD/CAD": 0.00005,
    "EUR/CAD": 0.00009, "GBP/CAD": 0.00012, "EUR/AUD": 0.00009,
    "GBP/JPY": 0.008, "EUR/JPY": 0.006, "AUD/JPY": 0.006,
    "AUD/USD": 0.00004, "NZD/USD": 0.00005,
}
RAW_COMM_MAP: Dict[str, float] = {
    sym: (4.00 if "BTC" in sym else (0.63 if sym == "USTEC" else 7.00))
    for sym in RAW_SPREAD_MAP
}
STD_SPREAD_FALLBACK: Dict[str, float] = {
    "BTC/USD": 6.40, "ETH/USD": 1.50, "USTEC": 1.12, "US30": 3.00,
    "XAU/USD": 0.24, "XAG/USD": 0.025,
    "EUR/USD": 0.00010, "GBP/USD": 0.00012, "USD/JPY": 0.012,
    "EUR/GBP": 0.00018, "USD/CHF": 0.00015, "EUR/CHF": 0.00018,
    "AUD/CAD": 0.00022, "AUD/NZD": 0.00025, "USD/CAD": 0.00016,
    "EUR/CAD": 0.00024, "GBP/CAD": 0.00030, "EUR/AUD": 0.00024,
    "GBP/JPY": 0.025, "EUR/JPY": 0.020, "AUD/JPY": 0.020,
    "AUD/USD": 0.00012, "NZD/USD": 0.00015,
}

# Strict Walk-Forward Window Boundaries
Y1_START, Y1_END = "2023-12-18", "2024-12-17"
Y2_START, Y2_END = "2024-12-18", "2025-12-18"
Y3_START, Y3_END = "2025-12-19", "2026-12-18"


def _maybe_register_swarm_strategies() -> List[str]:
    """Optionally register candidate classes from src.strategies.swarm_scalp_strategies in-memory only."""
    registered: List[str] = []
    try:
        from src.strategies import swarm_scalp_strategies as sss
        from src.strategies.streamer_playbook import MasterStreamerPlaybook
        from src.strategies import micro_scalp_strategies as mss
        import src.engine.backtest_engine as bte

        smap = getattr(sss, "SWARM_STRATEGY_MAP", None) or getattr(sss, "STRATEGY_MAP", {})
        for k, cls in smap.items():
            if k not in MasterStreamerPlaybook.STRATEGY_MAP:
                MasterStreamerPlaybook.STRATEGY_MAP[k] = cls
                registered.append(k)
            if k not in bte.AVAILABLE_STRATEGIES:
                bte.AVAILABLE_STRATEGIES[k] = getattr(cls, "NAME", k)
        # Do NOT mutate production files; only allow in-memory discovery for validation.
        swarm_micro = getattr(sss, "SWARM_SCALP_KEYS", None) or getattr(sss, "SWARM_MICRO_KEYS", [])
        if swarm_micro:
            for k in swarm_micro:
                if k not in mss.MICRO_SCALP_KEYS and isinstance(mss.MICRO_SCALP_KEYS, list):
                    mss.MICRO_SCALP_KEYS.append(k)
    except ImportError:
        pass
    except Exception as exc:
        print(f"[Gatekeeper] Warning loading swarm_scalp_strategies: {exc}", flush=True)
    return registered


def _apply_friction(df: pd.DataFrame, sym: str, scenario: str) -> pd.DataFrame:
    out = df.copy()
    if scenario == "S3_RAW_FRICTION":
        out["spread_price"] = float(RAW_SPREAD_MAP.get(sym, 0.00010))
    elif scenario == "S2_STD_FRICTION":
        if "spread_price" in out.columns and float(out["spread_price"].median()) > 0:
            out["spread_price"] = out["spread_price"].astype(float) * 1.35
        else:
            out["spread_price"] = float(STD_SPREAD_FALLBACK.get(sym, 0.00015)) * 1.35
    else:
        raise ValueError(f"Unknown friction scenario: {scenario}")
    return out


def _resample_tf(df_src: pd.DataFrame, sym: str, rule: str) -> pd.DataFrame:
    tmp = df_src.copy()
    tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], utc=True)
    agg: Dict[str, str] = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in tmp.columns:
        agg["volume"] = "sum"
    if "spread_price" in tmp.columns:
        agg["spread_price"] = "median"
    out = (
        tmp.set_index("timestamp")
        .sort_index()
        .resample(rule, label="left", closed="left")
        .agg(agg)
        .dropna(subset=["close"])
        .reset_index()
    )
    hl = out["high"] - out["low"]
    hc = (out["high"] - out["close"].shift()).abs()
    lc = (out["low"] - out["close"].shift()).abs()
    out["atr"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14, min_periods=1).mean().bfill()
    out.attrs["symbol"] = sym
    return out


def _load_portfolio_feeds(
    slots: List[Dict[str, Any]],
    date_from_str: str,
    date_to_str: str,
    scenario: str,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    d0 = datetime.fromisoformat(date_from_str).replace(tzinfo=timezone.utc) - timedelta(days=7)
    d1 = datetime.fromisoformat(date_to_str).replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)

    needed_sym_tfs: Dict[str, set] = {}
    for sl in slots:
        sym = sl["symbol"]
        tf = str(sl["timeframe"]).lower().strip()
        needed_sym_tfs.setdefault(sym, set()).add(tf)
        # Ensure HTF auxiliary feeds are present for confluence / ADX checks
        needed_sym_tfs[sym].update({"5m", "15m", "1h"})

    feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    bsyms: Dict[str, str] = {}
    spmaps: Dict[str, float] = {}
    warnings: List[Dict[str, Any]] = []

    for sym, tfs in sorted(needed_sym_tfs.items()):
        feeds[sym] = {}
        bsyms[sym] = sym.replace("/", "") + ("m" if scenario == "S2_STD_FRICTION" else "")
        for tf in sorted(tfs):
            df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
            if (df is None or len(df) == 0) and tf == "3m":
                df_1m = load_cached_mt5_data(sym, "1m", date_from=d0, date_to=d1)
                if df_1m is not None and len(df_1m) > 0:
                    df = _resample_tf(df_1m, sym, "3min")
            elif (df is None or len(df) == 0) and tf == "30m":
                df_5m = load_cached_mt5_data(sym, "5m", date_from=d0, date_to=d1)
                if df_5m is not None and len(df_5m) > 0:
                    df = _resample_tf(df_5m, sym, "30min")
            if df is not None and len(df) > 0:
                df = _apply_friction(df, sym, scenario)
                df.attrs["symbol"] = sym
                feeds[sym][tf] = df
                if tf in ("5m", "1m") and sym not in spmaps:
                    spmaps[sym] = float(df["spread_price"].median())
            else:
                warnings.append({"symbol": sym, "timeframe": tf, "message": "Missing cached Parquet data"})
    return {"data_feeds": feeds, "broker_symbols": bsyms, "spread_maps": spmaps}, warnings


def _compute_metrics(trades: List[Dict[str, Any]], initial_balance: float = 10000.0) -> Dict[str, Any]:
    if not trades:
        return {
            "trades": 0, "wins": 0, "losses": 0, "breakevens": 0,
            "wr_pct": 0.0, "pf": 0.0, "net_pnl": 0.0, "roi_pct": 0.0,
            "max_dd_usd": 0.0, "max_dd_pct": 0.0,
            "avg_win": 0.0, "avg_loss": 0.0, "expectancy": 0.0,
            "green_weeks": 0, "total_weeks": 0, "green_weeks_pct": 0.0,
            "worst_week": {"period": "", "pnl": 0.0}, "best_week": {"period": "", "pnl": 0.0},
            "green_months": 0, "total_months": 0, "green_months_pct": 0.0,
            "worst_month": {"period": "", "pnl": 0.0}, "best_month": {"period": "", "pnl": 0.0},
            "weekly": [], "monthly": [],
        }

    st = sorted(trades, key=lambda b: str(b.get("closed_at") or b.get("executed_at") or ""))
    wins_list, losses_list = [], []
    be_cnt = 0
    for b in st:
        p = float(b.get("profit", 0.0))
        status_u = str(b.get("status", "")).upper()
        if status_u == "WIN" or p > 0.15:
            wins_list.append(p)
        elif status_u == "BREAKEVEN" and abs(p) <= 0.15:
            be_cnt += 1
        elif p < -0.15:
            losses_list.append(p)
        else:
            be_cnt += 1

    gp = sum(float(b.get("profit", 0.0)) for b in st if float(b.get("profit", 0.0)) > 0)
    gl = sum(abs(float(b.get("profit", 0.0))) for b in st if float(b.get("profit", 0.0)) < 0)
    net = sum(float(b.get("profit", 0.0)) for b in st)
    pf = round(gp / gl, 3) if gl > 0 else (99.9 if gp > 0 else 0.0)

    eq = initial_balance
    pk = initial_balance
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    monthly_map: Dict[str, Dict[str, Any]] = {}
    weekly_map: Dict[str, Dict[str, Any]] = {}

    for b in st:
        p = float(b.get("profit", 0.0))
        eq += p
        if eq > pk:
            pk = eq
        dd_usd = pk - eq
        dd_pct = (dd_usd / pk * 100.0) if pk > 0 else 0.0
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

        dt_s = str(b.get("closed_at") or b.get("executed_at") or "")
        is_w = 1 if (str(b.get("status", "")).upper() == "WIN" or p > 0.15) else 0
        is_l = 1 if p < -0.15 else 0
        if len(dt_s) >= 10:
            ym = dt_s[:7]
            mr = monthly_map.setdefault(ym, {"period": ym, "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0})
            mr["trades"] += 1
            mr["wins"] += is_w
            mr["losses"] += is_l
            mr["pnl"] = round(mr["pnl"] + p, 2)
            try:
                iso = datetime.fromisoformat(dt_s[:10]).isocalendar()
                wk = f"{iso[0]}-W{iso[1]:02d}"
                wr = weekly_map.setdefault(wk, {"period": wk, "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0})
                wr["trades"] += 1
                wr["wins"] += is_w
                wr["losses"] += is_l
                wr["pnl"] = round(wr["pnl"] + p, 2)
            except Exception:
                pass

    weekly_rows = [weekly_map[k] for k in sorted(weekly_map)]
    cum = 0.0
    for r in weekly_rows:
        cum = round(cum + r["pnl"], 2)
        r["cum_pnl"] = cum
    monthly_rows = [monthly_map[k] for k in sorted(monthly_map)]
    cum = 0.0
    for r in monthly_rows:
        cum = round(cum + r["pnl"], 2)
        r["cum_pnl"] = cum

    gw = sum(1 for r in weekly_rows if r["pnl"] > 0)
    gm = sum(1 for r in monthly_rows if r["pnl"] > 0)
    worst_w = min(weekly_rows, key=lambda r: r["pnl"]) if weekly_rows else {"period": "", "pnl": 0.0}
    best_w = max(weekly_rows, key=lambda r: r["pnl"]) if weekly_rows else {"period": "", "pnl": 0.0}
    worst_m = min(monthly_rows, key=lambda r: r["pnl"]) if monthly_rows else {"period": "", "pnl": 0.0}
    best_m = max(monthly_rows, key=lambda r: r["pnl"]) if monthly_rows else {"period": "", "pnl": 0.0}

    return {
        "trades": len(st),
        "wins": len(wins_list),
        "losses": len(losses_list),
        "breakevens": be_cnt,
        "wr_pct": round(len(wins_list) / len(st) * 100.0, 2),
        "pf": pf,
        "net_pnl": round(net, 2),
        "roi_pct": round(net / initial_balance * 100.0, 2),
        "max_dd_usd": round(max_dd_usd, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "avg_win": round(sum(wins_list) / len(wins_list), 2) if wins_list else 0.0,
        "avg_loss": round(sum(losses_list) / len(losses_list), 2) if losses_list else 0.0,
        "expectancy": round(net / len(st), 2),
        "green_weeks": gw,
        "total_weeks": len(weekly_rows),
        "green_weeks_pct": round(gw / len(weekly_rows) * 100.0, 2) if weekly_rows else 0.0,
        "worst_week": {"period": worst_w["period"], "pnl": worst_w["pnl"]},
        "best_week": {"period": best_w["period"], "pnl": best_w["pnl"]},
        "green_months": gm,
        "total_months": len(monthly_rows),
        "green_months_pct": round(gm / len(monthly_rows) * 100.0, 2) if monthly_rows else 0.0,
        "worst_month": {"period": worst_m["period"], "pnl": worst_m["pnl"]},
        "best_month": {"period": best_m["period"], "pnl": best_m["pnl"]},
        "weekly": weekly_rows,
        "monthly": monthly_rows,
    }


def _evaluate_gates(
    y12: Optional[Dict[str, Any]],
    y3: Optional[Dict[str, Any]],
    full3y: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    ref = full3y or y12 or {}
    t1_wr = ref.get("wr_pct", 0.0) >= 70.0
    t1_gw = ref.get("green_weeks_pct", 0.0) >= 75.0
    t1_gw_stretch = ref.get("green_weeks_pct", 0.0) >= 85.0
    t1_ww = ref.get("worst_week", {}).get("pnl", -9999.0) >= -350.0

    t2_gm = ref.get("green_months_pct", 0.0) >= 85.0
    t2_gm_stretch = ref.get("green_months_pct", 0.0) >= 90.0
    t2_wm = ref.get("worst_month", {}).get("pnl", -9999.0) >= -500.0

    gates: Dict[str, Any] = {
        "tier1_weekly": {
            "pass": bool(t1_wr and t1_gw and t1_ww),
            "wr_ge_70": t1_wr,
            "green_weeks_ge_75": t1_gw,
            "green_weeks_ge_85_stretch": t1_gw_stretch,
            "worst_week_ge_neg350": t1_ww,
        },
        "tier2_monthly": {
            "pass": bool(t2_gm and t2_wm),
            "green_months_ge_85": t2_gm,
            "green_months_ge_90_stretch": t2_gm_stretch,
            "worst_month_ge_neg500": t2_wm,
        },
    }

    if full3y and "years" in full3y:
        ys = full3y["years"]
        y1_m = ys.get("year1", {})
        y2_m = ys.get("year2", {})
        y3_m = y3 or ys.get("year3_blind", {})
        t3_y1 = y1_m.get("net_pnl", 0.0) > 0.0
        t3_y2 = y2_m.get("net_pnl", 0.0) > 0.0
        t3_y3 = y3_m.get("net_pnl", 0.0) > 0.0
        t3_pf = full3y.get("pf", 0.0) >= 1.35
        t3_pf_yr = (
            y1_m.get("pf", 0.0) >= 1.25
            and y2_m.get("pf", 0.0) >= 1.25
            and y3_m.get("pf", 0.0) >= 1.25
        )
        t3_dd = full3y.get("max_dd_pct", 100.0) <= 12.0
        t3_y3_wr = y3_m.get("wr_pct", 0.0) >= 68.0
        t3_y3_pf = y3_m.get("pf", 0.0) >= 1.25
        gates["tier3_3year_blind"] = {
            "pass": bool(t3_y1 and t3_y2 and t3_y3 and t3_pf and t3_pf_yr and t3_dd and t3_y3_wr and t3_y3_pf),
            "year1_positive": t3_y1,
            "year2_positive": t3_y2,
            "year3_blind_positive": t3_y3,
            "pf_3y_ge_1_35": t3_pf,
            "pf_each_year_ge_1_25": t3_pf_yr,
            "max_dd_le_12pct": t3_dd,
            "year3_wr_ge_68": t3_y3_wr,
            "year3_pf_ge_1_25": t3_y3_pf,
        }
    return gates


def run_window(
    slots: List[Dict[str, Any]],
    date_from: str,
    date_to: str,
    scenario: str,
    extra_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    feeds, feed_warnings = _load_portfolio_feeds(slots, date_from, date_to, scenario)

    symbols = sorted({s["symbol"] for s in slots})
    timeframes = sorted({str(s["timeframe"]).lower().strip() for s in slots})
    strategies = sorted({s["strategy"] for s in slots})

    whitelist: Dict[str, List[List[str]]] = {}
    overrides: Dict[str, Dict[str, Any]] = {}
    for s in slots:
        sk = s["strategy"]
        sym = s["symbol"]
        tf = str(s["timeframe"]).lower().strip()
        whitelist.setdefault(sk, []).append([sym, tf])
        if s.get("overrides"):
            overrides[f"{sym}::{sk}"] = dict(s["overrides"])

    comm_map = {sym: RAW_COMM_MAP.get(sym, 7.0) for sym in symbols} if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0

    cfg: Dict[str, Any] = {
        "selected_symbols": symbols,
        "timeframes": timeframes,
        "active_strategies": strategies,
        "strategy_pair_whitelist": whitelist,
        "symbol_strategy_overrides": overrides,
        "date_from": date_from,
        "date_to": date_to,
        "sim_start_utc": f"{date_from}T00:00:00+00:00",
        "initial_balance": 10000.0,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 5.0,
        "max_dollar_risk": 100.0,
        "max_daily_loss_pct": 3.0,
        "enforce_daily_cb_all_strategies": True,
        "max_consecutive_sl_per_strategy_day": 3,
        "max_active_batches": max(5, len(slots)),
        "max_micro_concurrent": max(3, len(slots)),
        "max_open_per_symbol": 1,
        "worst_case_sl_first": True,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "smart_solution_enabled": False,
        "spread_model": "broker",
        "slippage_pips": slip,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "preloaded_feeds": feeds,
    }
    if extra_cfg:
        cfg.update(extra_cfg)

    res = MT5BacktestEngine().run_backtest(cfg)
    batches = res.get("closed_batches") or []

    metrics = _compute_metrics(batches, initial_balance=10000.0)
    by_slot: Dict[str, List[Dict[str, Any]]] = {}
    for b in batches:
        k = f"{b.get('symbol')}|{b.get('timeframe')}|{b.get('strategy_used')}"
        by_slot.setdefault(k, []).append(b)
    slot_metrics = {}
    for k, b_list in sorted(by_slot.items()):
        sm = _compute_metrics(b_list, initial_balance=10000.0)
        # Keep slot summaries compact (omit full weekly/monthly arrays per slot)
        sm.pop("weekly", None)
        sm.pop("monthly", None)
        slot_metrics[k] = sm

    y1 = [b for b in batches if Y1_START <= str(b.get("executed_at") or "")[:10] <= Y1_END]
    y2 = [b for b in batches if Y2_START <= str(b.get("executed_at") or "")[:10] <= Y2_END]
    y3 = [b for b in batches if Y3_START <= str(b.get("executed_at") or "")[:10] <= Y3_END]

    metrics["years"] = {
        "year1": {k: v for k, v in _compute_metrics(y1).items() if k not in ("weekly", "monthly")},
        "year2": {k: v for k, v in _compute_metrics(y2).items() if k not in ("weekly", "monthly")},
        "year3_blind": {k: v for k, v in _compute_metrics(y3).items() if k not in ("weekly", "monthly")},
    }
    metrics["slots"] = slot_metrics
    metrics["data_warnings"] = feed_warnings
    metrics["engine_stats"] = {
        "total_trades": res.get("total_trades", len(batches)),
        "news_blackout_blocks": res.get("news_blackout_blocks", 0),
        "strategy_daily_sl_lockouts": res.get("strategy_daily_sl_lockouts_triggered", {}),
    }
    return metrics


def _print_summary(label: str, m: Dict[str, Any]) -> None:
    print(
        f"[{label}] T={m['trades']} WR={m['wr_pct']:.1f}% PF={m['pf']:.2f} "
        f"Net=${m['net_pnl']:,.2f} DD={m['max_dd_pct']:.2f}% | "
        f"GW={m['green_weeks']}/{m['total_weeks']} ({m['green_weeks_pct']:.1f}%) WorstW=${m['worst_week']['pnl']:.2f} | "
        f"GM={m['green_months']}/{m['total_months']} ({m['green_months_pct']:.1f}%) WorstM=${m['worst_month']['pnl']:.2f}",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Gatekeeper MT5BacktestEngine Portfolio Validator")
    parser.add_argument("--config", required=True, help="Path to JSON portfolio config with 'slots' list")
    parser.add_argument("--mode", choices=["y12", "y3", "full3y", "full_audit"], default="y12")
    parser.add_argument("--scenarios", nargs="+", default=["S2_STD_FRICTION", "S3_RAW_FRICTION"])
    parser.add_argument("--output", default=os.path.join(ROOT_DIR, "reports", "swarm_scalping_audit.json"))
    parser.add_argument("--load-swarm-strategies", action="store_true")
    args = parser.parse_args()

    if args.load_swarm_strategies:
        reg = _maybe_register_swarm_strategies()
        if reg:
            print(f"[Gatekeeper] In-memory registered swarm strategies: {reg}", flush=True)

    with open(args.config, "r", encoding="utf-8") as f:
        portfolio_cfg = json.load(f)

    slots = portfolio_cfg.get("slots") or []
    extra_cfg = portfolio_cfg.get("extra_cfg") or {}
    if not slots:
        raise ValueError("Config JSON must contain a non-empty 'slots' list.")

    report: Dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": args.mode,
        "config_path": os.path.abspath(args.config),
        "portfolio_name": portfolio_cfg.get("name", "swarm_candidate"),
        "slots": slots,
        "risk_profile": {
            "initial_balance": 10000.0,
            "max_dollar_risk": 100.0,
            "max_daily_loss_pct": 3.0,
            "max_consecutive_sl_per_strategy_day": 3,
            "worst_case_sl_first": True,
            "news_filter_enabled": True,
            "smart_solution_enabled": False,
        },
        "scenarios": {},
    }

    for sc in args.scenarios:
        sc_out: Dict[str, Any] = {}
        print(f"\n=== SCENARIO: {sc} ===", flush=True)
        if args.mode in ("y12", "full_audit"):
            m_y12 = run_window(slots, Y1_START, Y2_END, sc, extra_cfg)
            sc_out["in_sample_y12"] = m_y12
            _print_summary(f"{sc} Y1-2", m_y12)
        if args.mode in ("y3", "full_audit"):
            m_y3 = run_window(slots, Y3_START, Y3_END, sc, extra_cfg)
            sc_out["blind_year3"] = m_y3
            _print_summary(f"{sc} Y3-BLIND", m_y3)
        if args.mode in ("full3y", "full_audit"):
            m_3y = run_window(slots, Y1_START, Y3_END, sc, extra_cfg)
            sc_out["full_3year"] = m_3y
            _print_summary(f"{sc} FULL-3Y", m_3y)
        sc_out["gates"] = _evaluate_gates(
            sc_out.get("in_sample_y12"),
            sc_out.get("blind_year3"),
            sc_out.get("full_3year"),
        )
        report["scenarios"][sc] = sc_out

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"\n[Gatekeeper] Saved report to {args.output}", flush=True)


if __name__ == "__main__":
    main()
