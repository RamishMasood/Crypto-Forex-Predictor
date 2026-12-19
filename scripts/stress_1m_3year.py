"""
Stage 3: Year-by-Year & Combined 3-Year Stress Test (1m Winners)
================================================================
- Tests the exact 3 locked Stage 2 `CONNORS_1M_MICRO_DIP_SNIPER | XAU/USD` configs
  (NO re-tuning!) across:
  - Year 1: 2023-12-18 -> 2024-12-17
  - Year 2: 2024-12-18 -> 2025-12-17
  - Year 3: 2025-12-18 -> 2026-12-18
  - Combined 3-Year: 2023-12-18 -> 2026-12-18
- Keeps `src/*` and `docs/STRATEGY_IMPROVEMENT_JOURNAL.md` untouched.
- Patches `MT5BacktestEngine.save_results` to a no-op and sets `skip_state_save=True`.
- Saves results to `reports/stress_1m_3year.json`.
"""

from __future__ import annotations

import os

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.streamer_playbook import MasterStreamerPlaybook

MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)

INITIAL_BALANCE = 10000.0
STRATEGY = "CONNORS_1M_MICRO_DIP_SNIPER"
SYMBOL = "XAU/USD"

WINDOWS: List[Tuple[str, str, str]] = [
    ("Year 1", "2023-12-18", "2024-12-17"),
    ("Year 2", "2024-12-18", "2025-12-17"),
    ("Year 3", "2025-12-18", "2026-12-18"),
    ("Combined 3-Year", "2023-12-18", "2026-12-18"),
]

CONFIGS: List[Dict[str, Any]] = [
    {
        "id": "Iter3_SL1.8_TP1.00_75_25",
        "cfg": {
            "sl_atr_mult": 1.80, "tp1_atr_mult": 1.00, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
            "tp1_booking_pct": 75.0, "tp2_booking_pct": 25.0, "tp3_booking_pct": 0.0,
            "pats_vol_regime_enabled": True,
        },
        "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.20, "utc_hours": (8, 19)},
    },
    {
        "id": "Iter3_SL1.5_TP0.85_85_15_Strict",
        "cfg": {
            "sl_atr_mult": 1.50, "tp1_atr_mult": 0.85, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
            "tp1_booking_pct": 85.0, "tp2_booking_pct": 15.0, "tp3_booking_pct": 0.0,
            "pats_vol_regime_enabled": True,
        },
        "gate": {"min_15m_adx": 24.0, "min_1h_vol_mult": 1.05, "max_sp_atr": 0.18, "utc_hours": (8, 18)},
    },
    {
        "id": "Iter2_Strict_100_0",
        "cfg": {
            "sl_atr_mult": 1.80, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.15, "tp3_rr_mult": 2.20,
            "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
            "pats_vol_regime_enabled": True,
        },
        "gate": {"min_15m_adx": 22.0, "min_1h_vol_mult": 1.00, "max_sp_atr": 0.22, "utc_hours": (8, 19)},
    },
]


def _adx_last(df_15m: pd.DataFrame, period: int = 14) -> float:
    if df_15m is None or len(df_15m) < period + 2:
        return 0.0
    h = df_15m["high"].to_numpy(dtype=float)
    l = df_15m["low"].to_numpy(dtype=float)
    c = df_15m["close"].to_numpy(dtype=float)
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    hl = h - l
    hc = np.abs(h - np.roll(c, 1))
    lc = np.abs(l - np.roll(c, 1))
    hc[0], lc[0] = hl[0], hl[0]
    tr = np.maximum(hl, np.maximum(hc, lc))
    tr_s = pd.Series(tr).rolling(period, min_periods=1).mean().to_numpy(dtype=float)
    p_di = 100.0 * pd.Series(plus_dm).rolling(period, min_periods=1).mean().to_numpy(dtype=float) / np.maximum(tr_s, 1e-12)
    m_di = 100.0 * pd.Series(minus_dm).rolling(period, min_periods=1).mean().to_numpy(dtype=float) / np.maximum(tr_s, 1e-12)
    dx = 100.0 * np.abs(p_di - m_di) / np.maximum(p_di + m_di, 1e-12)
    adx = pd.Series(dx).rolling(period, min_periods=1).mean().to_numpy(dtype=float)
    return float(adx[-1]) if len(adx) > 0 and np.isfinite(adx[-1]) else 0.0


def _load_window_feeds(d_from_str: str, d_to_str: str) -> Dict[str, Any]:
    sim_start_dt = datetime.strptime(d_from_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    warm_from_dt = max(
        datetime(2023, 12, 18, 0, 0, tzinfo=timezone.utc),
        sim_start_dt - timedelta(days=7),
    )
    end_dt = datetime.strptime(d_to_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)

    tfs: Dict[str, pd.DataFrame] = {}
    for tf in ("1m", "5m", "15m", "1h"):
        df = load_cached_mt5_data(SYMBOL, tf, date_from=warm_from_dt, date_to=end_dt)
        if df is None or len(df) < 30:
            raise RuntimeError(f"Cached MT5 data missing/insufficient for {SYMBOL} {tf} in {d_from_str}..{d_to_str}")
        df = df.copy()
        df.attrs["symbol"] = SYMBOL
        tfs[tf] = df
    med_spread = float(tfs["1m"]["spread_price"].median()) if "spread_price" in tfs["1m"].columns else 0.0
    return {
        "data_feeds": {SYMBOL: tfs},
        "broker_symbols": {SYMBOL: "XAUUSDm"},
        "spread_maps": {SYMBOL: med_spread},
    }


def _run_job(job: Tuple[Dict[str, Any], Tuple[str, str, str]]) -> Dict[str, Any]:
    MT5BacktestEngine.save_results = staticmethod(lambda *args, **kwargs: None)
    cfg_spec, (win_name, d_from, d_to) = job
    cid = cfg_spec["id"]
    gate = cfg_spec["gate"]
    t0 = time.time()

    preloaded = _load_window_feeds(d_from, d_to)
    orig_cls = MasterStreamerPlaybook.STRATEGY_MAP[STRATEGY]
    orig_eval = orig_cls.evaluate

    class _GatedWrapper:
        @classmethod
        def evaluate(cls, df: pd.DataFrame, atr: float = 0.0, timeframe: str = "1m", symbol: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
            if gate:
                if "utc_hours" in gate and "timestamp" in df.columns and len(df) > 0:
                    ts = pd.Timestamp(df["timestamp"].iloc[-1])
                    h_utc = ts.tz_convert("UTC").hour if ts.tzinfo else ts.hour
                    lo_h, hi_h = gate["utc_hours"]
                    if not (lo_h <= h_utc <= hi_h):
                        return {"action": "HOLD", "status": "HOLD", "reasons": ["UTC window gate"]}
                sp_p = float(kwargs.get("spread_price") or 0.0)
                max_sp = gate.get("max_sp_atr")
                if max_sp is not None and atr > 0 and (sp_p / atr) > float(max_sp):
                    return {"action": "HOLD", "status": "HOLD", "reasons": ["Sp/ATR gate"]}
                min_1h = gate.get("min_1h_vol_mult")
                if min_1h is not None and "htf_1h_atr14" in df.columns and "htf_1h_atr_sma50" in df.columns:
                    a1h = float(df["htf_1h_atr14"].iloc[-1])
                    s1h = float(df["htf_1h_atr_sma50"].iloc[-1])
                    if np.isfinite(a1h) and np.isfinite(s1h) and s1h > 0 and a1h < float(min_1h) * s1h:
                        return {"action": "HOLD", "status": "HOLD", "reasons": ["1H vol gate"]}

            res = orig_eval(df, atr=atr, timeframe=timeframe, symbol=symbol, **kwargs)
            if not res or res.get("action") not in ("BUY", "SELL"):
                return res

            min_adx = gate.get("min_15m_adx")
            if min_adx is not None:
                adx15 = _adx_last(kwargs.get("df_15m"), 14)
                if adx15 < float(min_adx):
                    return {"action": "HOLD", "status": "HOLD", "reasons": [f"15m ADX {adx15:.1f} < {min_adx}"]}
            return res

    MasterStreamerPlaybook.STRATEGY_MAP[STRATEGY] = _GatedWrapper
    try:
        cfg = MT5BacktestEngine.load_settings()
        ov_map = dict(cfg.get("symbol_strategy_overrides") or {})
        ov_map.pop(f"{SYMBOL}::{STRATEGY}", None)
        cfg.update({
            "selected_symbols": [SYMBOL],
            "timeframes": ["1m"],
            "active_strategies": [STRATEGY],
            "strategy_pair_whitelist": {STRATEGY: [[SYMBOL, "1m"]]},
            "symbol_strategy_overrides": ov_map,
            "date_from": d_from,
            "date_to": d_to,
            "sim_start_utc": f"{d_from}T00:00:00+00:00",
            "initial_balance": INITIAL_BALANCE,
            "use_dynamic_risk_sizing": True,
            "dynamic_risk_pct": 1.0,
            "micro_risk_pct": 1.0,
            "risk_pct_by_strategy": {},
            "max_dollar_risk": 100.0,
            "max_daily_loss_pct": 0.0,
            "enforce_daily_cb_all_strategies": False,
            "worst_case_sl_first": True,
            "news_filter_enabled": True,
            "max_consecutive_sl_per_strategy_day": 3,
            "spread_model": "broker",
            "skip_state_save": True,
            "fail_fast_synthetic": True,
            "preloaded_feeds": preloaded,
        })
        cfg.update(cfg_spec["cfg"])

        eng = MT5BacktestEngine()
        res = eng.run_backtest(settings=cfg)
    finally:
        MasterStreamerPlaybook.STRATEGY_MAP[STRATEGY] = orig_cls

    elapsed = round(time.time() - t0, 1)
    closed = res.get("closed_batches", [])
    pnls = [float(b.get("profit", 0.0)) for b in closed]
    n = len(pnls)
    wins = sum(1 for p in pnls if p > 0)
    gp = sum(p for p in pnls if p > 0)
    gl = sum(abs(p) for p in pnls if p < 0)
    pf = round(gp / gl, 2) if gl > 0 else (99.99 if gp > 0 else 0.0)
    wr = round(100.0 * wins / n, 1) if n > 0 else 0.0
    net_pnl = round(float(res.get("net_profit", sum(pnls))), 2)
    max_dd = round(float(res.get("max_drawdown_pct", 0.0)), 2)
    big_sl = round(min(pnls), 2) if pnls and min(pnls) < 0 else 0.0

    return {
        "config_id": cid,
        "window": win_name,
        "date_from": d_from,
        "date_to": d_to,
        "elapsed_sec": elapsed,
        "trades": n,
        "wr_pct": wr,
        "pf": pf,
        "net_pnl": net_pnl,
        "max_dd_pct": max_dd,
        "biggest_sl": big_sl,
    }


def main() -> None:
    t_all = time.time()
    jobs = [(c, w) for c in CONFIGS for w in WINDOWS]
    print(f"Starting Stage 3 (3-Year Stress Test) across {len(jobs)} runs with 8 workers...")
    results: List[Dict[str, Any]] = []

    with ProcessPoolExecutor(max_workers=8) as ex:
        fut_map = {ex.submit(_run_job, j): j for j in jobs}
        for fut in as_completed(fut_map):
            r = fut.result()
            results.append(r)
            print(
                f"  [DONE {r['elapsed_sec']:6.1f}s] {r['config_id']:30s} | {r['window']:15s} | "
                f"T={r['trades']:4d} | WR={r['wr_pct']:5.1f}% | PF={r['pf']:5.2f} | "
                f"Net=${r['net_pnl']:8.2f} | DD={r['max_dd_pct']:5.2f}% | BigSL=${r['biggest_sl']:7.2f}",
                flush=True,
            )

    order_idx = {(c["id"], w[0]): i for i, (c, w) in enumerate(jobs)}
    results.sort(key=lambda r: order_idx[(r["config_id"], r["window"])])

    os.makedirs(ROOT_DIR / "reports", exist_ok=True)
    out_path = ROOT_DIR / "reports" / "stress_1m_3year.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"stage": "Stage 3 - 1m 3-Year Stress Test", "total_elapsed_sec": round(time.time() - t_all, 1), "results": results}, f, indent=2)
    print(f"\nSaved Stage 3 report to {out_path} in {round(time.time() - t_all, 1)}s.")


if __name__ == "__main__":
    main()
