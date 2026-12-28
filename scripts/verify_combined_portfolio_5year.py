"""Official 5-Year Head-to-Head & Combined Multi-TF Backtest via MT5BacktestEngine.

Strictly read-only verification (`2021-12-18` -> `2026-12-18`):
- ZERO custom simulation loops (every run executes through `MT5BacktestEngine.run_backtest()`).
- ZERO edits to strategy logic, engine realism, or `.autonomous_trader_settings.json`.
- Backfills missing `2021-12-01` -> `2023-12-12` real Exness MT5 bars into `data/mt5_cache/`.
- Saves full machine-readable results incrementally to `reports/combined_portfolio_5year_backtest.json`.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.cache_mt5_micro_data import (
    DEFAULT_CACHE_DIR,
    MT5_TF_MAP,
    cache_file_path,
    load_cached_mt5_data,
)
from scripts.swarm_validate_portfolio import (
    RAW_COMM_MAP,
    _apply_friction,
)
from src.config.preset_loader import _VERIFIED_VWAP_V2_OVERRIDE
from src.engine.backtest_engine import MT5BacktestEngine

# Never overwrite the user's UI backtest state file
MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)

START_DATE = "2021-12-18"
END_DATE = "2026-12-18"
WARMUP_START = datetime(2021, 12, 1, 0, 0, tzinfo=timezone.utc)
REPORT_PATH = ROOT_DIR / "reports" / "combined_portfolio_5year_backtest.json"

YEAR_WINDOWS = [
    ("Y1_2022", "2021-12-18", "2022-12-31"),
    ("Y2_2023", "2023-01-01", "2023-12-31"),
    ("Y3_2024", "2024-01-01", "2024-12-31"),
    ("Y4_2025", "2025-01-01", "2025-12-31"),
    ("Y5_2026", "2026-01-01", "2026-12-18"),
]


def _rates_to_df(rates, point: float, sym: str) -> pd.DataFrame:
    df = pd.DataFrame(rates)
    df["timestamp"] = pd.to_datetime(df["time"], unit="s", utc=True)
    vol_col = "tick_volume" if "tick_volume" in df.columns else ("real_volume" if "real_volume" in df.columns else "volume")
    out = pd.DataFrame({
        "timestamp": df["timestamp"],
        "open": df["open"].astype(float),
        "high": df["high"].astype(float),
        "low": df["low"].astype(float),
        "close": df["close"].astype(float),
        "volume": df[vol_col].astype(float) if vol_col in df.columns else 0.0,
        "spread_price": (df["spread"].astype(float) * point) if "spread" in df.columns else 0.0,
    })
    hl = out["high"] - out["low"]
    hc = (out["high"] - out["close"].shift()).abs()
    lc = (out["low"] - out["close"].shift()).abs()
    out["atr"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14, min_periods=1).mean().bfill()
    out.attrs["symbol"] = sym
    return out


def backfill_mt5_cache_to_2021() -> Dict[str, Dict[str, Any]]:
    """Backfill real Exness MT5 bars from 2021-12-01 into local Parquet cache if missing."""
    targets = [
        ("XAU/USD", ["XAUUSDm", "XAUUSD", "XAUUSDc"], ["5m", "15m", "1h"]),
        ("BTC/USD", ["BTCUSDm", "BTCUSD", "BTCUSDc"], ["5m", "15m", "1h"]),
    ]
    coverage: Dict[str, Dict[str, Any]] = {}
    need_mt5 = False
    for sym, _, tfs in targets:
        for tf in tfs:
            p = cache_file_path(sym, tf, DEFAULT_CACHE_DIR)
            if not p.exists():
                need_mt5 = True
            else:
                df_head = pd.read_parquet(p, columns=["timestamp"])
                ts_min = pd.to_datetime(df_head["timestamp"], utc=True).min()
                if ts_min > datetime(2021, 12, 2, tzinfo=timezone.utc):
                    need_mt5 = True

    if need_mt5:
        import MetaTrader5 as mt5
        if not mt5.initialize():
            print(f"[Step0] WARNING: MT5 init failed ({mt5.last_error()}); using existing cache.", flush=True)
        else:
            try:
                for sym, cands, tfs in targets:
                    bsym = next((c for c in cands if mt5.symbol_info(c) is not None), None)
                    if not bsym:
                        print(f"[Step0] WARNING: No broker symbol found for {sym}", flush=True)
                        continue
                    mt5.symbol_select(bsym, True)
                    sinfo = mt5.symbol_info(bsym)
                    point = float(getattr(sinfo, "point", 0.01) or 0.01)
                    for tf in tfs:
                        p = cache_file_path(sym, tf, DEFAULT_CACHE_DIR)
                        existing = pd.read_parquet(p) if p.exists() else None
                        if existing is not None and len(existing) > 0:
                            existing["timestamp"] = pd.to_datetime(existing["timestamp"], utc=True)
                            ts_min = existing["timestamp"].min()
                        else:
                            ts_min = datetime(2026, 12, 19, tzinfo=timezone.utc)
                        if ts_min <= datetime(2021, 12, 2, tzinfo=timezone.utc):
                            continue

                        end_fetch = ts_min + timedelta(days=2)
                        cur = WARMUP_START
                        chunks: List[pd.DataFrame] = []
                        print(f"[Step0] Backfilling {sym} ({bsym}) {tf}: {cur.date()} -> {end_fetch.date()}...", flush=True)
                        while cur < end_fetch:
                            nxt = min(cur + timedelta(days=30), end_fetch)
                            rates = mt5.copy_rates_range(bsym, MT5_TF_MAP[tf], cur, nxt)
                            if rates is not None and len(rates) > 0:
                                chunks.append(_rates_to_df(rates, point, sym))
                            cur = nxt
                        if chunks:
                            if existing is not None and len(existing) > 0:
                                # Keep exact schema columns shared
                                common = [c for c in existing.columns if c in chunks[0].columns]
                                merged = pd.concat([*[c[common] for c in chunks], existing[common]], ignore_index=True)
                            else:
                                merged = pd.concat(chunks, ignore_index=True)
                            merged["timestamp"] = pd.to_datetime(merged["timestamp"], utc=True)
                            merged = merged.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)
                            # Recompute atr cleanly across stitch seam
                            hl = merged["high"] - merged["low"]
                            hc = (merged["high"] - merged["close"].shift()).abs()
                            lc = (merged["low"] - merged["close"].shift()).abs()
                            merged["atr"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14, min_periods=1).mean().bfill()
                            DEFAULT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                            merged.to_parquet(p, index=False)
                            print(f"[Step0] Saved {p.name}: {len(merged):,} bars ({merged['timestamp'].min()} -> {merged['timestamp'].max()})", flush=True)
            finally:
                mt5.shutdown()

    print("\n=== STEP 0: 5-YEAR DATA COVERAGE AUDIT ===", flush=True)
    for sym, _, tfs in targets:
        coverage[sym] = {}
        for tf in tfs:
            p = cache_file_path(sym, tf, DEFAULT_CACHE_DIR)
            if p.exists():
                df = pd.read_parquet(p, columns=["timestamp"])
                ts = pd.to_datetime(df["timestamp"], utc=True)
                info = {
                    "earliest_bar": str(ts.min()),
                    "latest_bar": str(ts.max()),
                    "total_bars": int(len(df)),
                }
            else:
                info = {"earliest_bar": None, "latest_bar": None, "total_bars": 0}
            coverage[sym][tf] = info
            print(f"  {sym:7s} {tf:3s}: {info['earliest_bar']} -> {info['latest_bar']} ({info['total_bars']:,} bars)", flush=True)

    cal_path = ROOT_DIR / "src" / "data" / "cache" / "economic_calendar_cache.json"
    cal_info: Dict[str, Any] = {"events": 0, "min": None, "max": None}
    if cal_path.exists():
        raw = json.load(open(cal_path, encoding="utf-8"))
        evs = raw if isinstance(raw, list) else raw.get("events", [])
        dts = sorted(str(e.get("datetime_utc") or e.get("date") or "") for e in evs if e.get("datetime_utc") or e.get("date"))
        cal_info = {"events": len(evs), "min": dts[0] if dts else None, "max": dts[-1] if dts else None}
    print(f"  Calendar    : {cal_info['events']} events | {cal_info['min']} -> {cal_info['max']}\n", flush=True)
    return {"mt5": coverage, "calendar": cal_info}


def _load_feeds(symbols: List[str], timeframes: List[str], scenario: str) -> Dict[str, Any]:
    d0 = WARMUP_START
    d1 = datetime.fromisoformat(END_DATE).replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
    feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
    bsyms: Dict[str, str] = {}
    spmaps: Dict[str, float] = {}
    load_tfs = sorted(set(timeframes) | {"5m", "15m", "1h"})
    for sym in sorted(set(symbols)):
        feeds[sym] = {}
        bsyms[sym] = sym.replace("/", "") + ("m" if scenario == "S2_STD_FRICTION" else "")
        for tf in load_tfs:
            df = load_cached_mt5_data(sym, tf, date_from=d0, date_to=d1)
            if df is not None and len(df) > 0:
                df = _apply_friction(df, sym, scenario)
                df.attrs["symbol"] = sym
                feeds[sym][tf] = df
                if tf in ("5m", "15m") and sym not in spmaps:
                    spmaps[sym] = float(df["spread_price"].median())
    return {"data_feeds": feeds, "broker_symbols": bsyms, "spread_maps": spmaps}


def _summarize_trades(trades: List[Dict[str, Any]], initial_balance: float = 10000.0) -> Dict[str, Any]:
    if not trades:
        return {
            "trades": 0, "trades_per_wk": 0.0, "wr_pct": 0.0, "pf": 0.0,
            "net_pnl": 0.0, "max_dd_pct": 0.0, "return_dd": 0.0,
            "green_weeks": 0, "total_weeks": 0, "green_weeks_pct": 0.0, "worst_week": 0.0,
            "green_months": 0, "total_months": 0, "green_months_pct": 0.0, "worst_month": 0.0,
            "yearly": {k: {"trades": 0, "wr_pct": 0.0, "pf": 0.0, "net_pnl": 0.0} for k, _, _ in YEAR_WINDOWS},
            "by_slot": {},
            "weekly_pnl": {},
            "monthly_pnl": {},
            "tf_leaks": {},
        }

    df = pd.DataFrame(trades)
    pnl_col = "net_pnl" if "net_pnl" in df.columns else ("pnl_usd" if "pnl_usd" in df.columns else ("pnl" if "pnl" in df.columns else "profit"))
    ts_col = "closed_at" if "closed_at" in df.columns else ("executed_at" if "executed_at" in df.columns else ("close_time" if "close_time" in df.columns else "entry_time"))
    strat_col = "strategy_used" if "strategy_used" in df.columns else "strategy"
    df["_pnl"] = pd.to_numeric(df[pnl_col], errors="coerce").fillna(0.0)
    df["_ts"] = pd.to_datetime(df[ts_col], utc=True, errors="coerce")
    df = df.dropna(subset=["_ts"]).sort_values("_ts").reset_index(drop=True)

    n = len(df)
    wins = df[df["_pnl"] > 0]
    losses = df[df["_pnl"] < 0]
    gp = float(wins["_pnl"].sum())
    gl = float(abs(losses["_pnl"].sum()))
    net = float(df["_pnl"].sum())
    pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    wr = (len(wins) / n * 100.0) if n > 0 else 0.0

    # Equity curve Max DD %
    eq = initial_balance + df["_pnl"].cumsum()
    peak = eq.cummax().clip(lower=initial_balance)
    dd_pct = float(((peak - eq) / peak * 100.0).max()) if len(eq) > 0 else 0.0
    ret_dd = (net / (initial_balance * dd_pct / 100.0)) if dd_pct > 0 else 0.0

    # Weekly & Monthly buckets
    iso = df["_ts"].dt.isocalendar()
    df["_wk"] = iso.year.astype(str) + "-W" + iso.week.astype(str).str.zfill(2)
    df["_mo"] = df["_ts"].dt.strftime("%Y-%m")
    wk_s = df.groupby("_wk")["_pnl"].sum()
    mo_s = df.groupby("_mo")["_pnl"].sum()
    gw = int((wk_s > 0).sum())
    tw = int(len(wk_s))
    gm = int((mo_s > 0).sum())
    tm = int(len(mo_s))
    ww = float(wk_s.min()) if tw > 0 else 0.0
    wm = float(mo_s.min()) if tm > 0 else 0.0

    # Yearly breakdown (Y1:2022 .. Blind Y5:2026)
    yearly: Dict[str, Any] = {}
    for yk, ys, ye in YEAR_WINDOWS:
        yd0 = pd.Timestamp(ys, tz="UTC")
        yd1 = pd.Timestamp(ye + " 23:59:59", tz="UTC")
        sub = df[(df["_ts"] >= yd0) & (df["_ts"] <= yd1)]
        if len(sub) == 0:
            yearly[yk] = {"trades": 0, "wr_pct": 0.0, "pf": 0.0, "net_pnl": 0.0}
        else:
            sgp = float(sub[sub["_pnl"] > 0]["_pnl"].sum())
            sgl = float(abs(sub[sub["_pnl"] < 0]["_pnl"].sum()))
            yearly[yk] = {
                "trades": int(len(sub)),
                "wr_pct": round(float((sub["_pnl"] > 0).sum() / len(sub) * 100.0), 2),
                "pf": round((sgp / sgl) if sgl > 0 else (99.0 if sgp > 0 else 0.0), 3),
                "net_pnl": round(float(sub["_pnl"].sum()), 2),
            }

    # Per-slot counts & TF leak check
    by_slot: Dict[str, Any] = {}
    tf_leaks: Dict[str, int] = {"vwap_on_15m": 0, "swarm_on_5m": 0}
    if strat_col in df.columns and "symbol" in df.columns and "timeframe" in df.columns:
        for (st, sy, tf), grp in df.groupby([strat_col, "symbol", "timeframe"]):
            key = f"{st}|{sy}|{tf}"
            sgp = float(grp[grp["_pnl"] > 0]["_pnl"].sum())
            sgl = float(abs(grp[grp["_pnl"] < 0]["_pnl"].sum()))
            by_slot[key] = {
                "trades": int(len(grp)),
                "wr_pct": round(float((grp["_pnl"] > 0).sum() / len(grp) * 100.0), 2),
                "pf": round((sgp / sgl) if sgl > 0 else (99.0 if sgp > 0 else 0.0), 3),
                "net_pnl": round(float(grp["_pnl"].sum()), 2),
            }
            if st == "M5_VWAP_PULLBACK_M1_LIMIT" and str(tf).lower() == "15m":
                tf_leaks["vwap_on_15m"] += int(len(grp))
            if st.startswith("SWARM_") and str(tf).lower() == "5m":
                tf_leaks["swarm_on_5m"] += int(len(grp))

    return {
        "trades": int(n),
        "trades_per_wk": round(n / 260.0, 2),
        "wr_pct": round(wr, 2),
        "pf": round(pf, 3),
        "net_pnl": round(net, 2),
        "max_dd_pct": round(dd_pct, 2),
        "return_dd": round(ret_dd, 2),
        "green_weeks": gw,
        "total_weeks": tw,
        "green_weeks_pct": round(gw / tw * 100.0, 1) if tw else 0.0,
        "worst_week": round(ww, 2),
        "green_months": gm,
        "total_months": tm,
        "green_months_pct": round(gm / tm * 100.0, 1) if tm else 0.0,
        "worst_month": round(wm, 2),
        "yearly": yearly,
        "by_slot": by_slot,
        "weekly_pnl": {str(k): round(float(v), 2) for k, v in wk_s.items()},
        "monthly_pnl": {str(k): round(float(v), 2) for k, v in mo_s.items()},
        "tf_leaks": tf_leaks,
    }


def _build_jobs() -> List[Dict[str, Any]]:
    vwap_ov = dict(_VERIFIED_VWAP_V2_OVERRIDE)
    swarm_btc_ov = {"wick_min_ratio": 0.55, "tp1_rr_mult": 0.60, "tp1_pct": 100.0}
    return [
        # 1. Solo A: VWAP XAU 5m (Preset 1 Gold Core)
        {
            "id": "Solo_A_VWAP_XAU_5m",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["XAU/USD"],
            "timeframes": ["5m"],
            "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
            "whitelist": {"M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]]},
            "overrides": {"XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov},
            "split": (65.0, 20.0, 15.0),
            "tp1_atr": 0.55,
            "max_open_per_symbol": 1,
        },
        # 2. Solo B: SWARM XAU 15m (swarm_cent_gold_core)
        {
            "id": "Solo_B_SWARM_XAU_15m",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["XAU/USD"],
            "timeframes": ["15m"],
            "strategies": ["SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
            "whitelist": {"SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]]},
            "overrides": {},
            "split": (100.0, 0.0, 0.0),
            "tp1_atr": 0.65,
            "max_open_per_symbol": 1,
        },
        # 3a. Combined Gold Multi-TF (5m + 15m, Split 65/20/15, mo=1)
        {
            "id": "Comb_Gold_65_20_15_mo1",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["XAU/USD"],
            "timeframes": ["5m", "15m"],
            "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
            "whitelist": {
                "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
                "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
            },
            "overrides": {"XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov},
            "split": (65.0, 20.0, 15.0),
            "tp1_atr": 0.55,
            "max_open_per_symbol": 1,
        },
        # 3b. Combined Gold Multi-TF (5m + 15m, Split 65/20/15, mo=2)
        {
            "id": "Comb_Gold_65_20_15_mo2",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["XAU/USD"],
            "timeframes": ["5m", "15m"],
            "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
            "whitelist": {
                "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
                "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
            },
            "overrides": {"XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov},
            "split": (65.0, 20.0, 15.0),
            "tp1_atr": 0.55,
            "max_open_per_symbol": 2,
        },
        # 4a. Combined Gold Multi-TF (5m + 15m, Split 100/0/0, mo=1)
        {
            "id": "Comb_Gold_100_0_0_mo1",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["XAU/USD"],
            "timeframes": ["5m", "15m"],
            "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
            "whitelist": {
                "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
                "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
            },
            "overrides": {"XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov},
            "split": (100.0, 0.0, 0.0),
            "tp1_atr": 0.55,
            "max_open_per_symbol": 1,
        },
        # 4b. Combined Gold Multi-TF (5m + 15m, Split 100/0/0, mo=2)
        {
            "id": "Comb_Gold_100_0_0_mo2",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["XAU/USD"],
            "timeframes": ["5m", "15m"],
            "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
            "whitelist": {
                "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
                "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
            },
            "overrides": {"XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov},
            "split": (100.0, 0.0, 0.0),
            "tp1_atr": 0.55,
            "max_open_per_symbol": 2,
        },
        # 5a. Dual-Asset Reference: swarm_raw_dual_regime (BTC 15m + XAU 15m)
        {
            "id": "Ref_SWARM_Dual_15m",
            "scenarios": ["S3_RAW_FRICTION"],
            "symbols": ["BTC/USD", "XAU/USD"],
            "timeframes": ["15m"],
            "strategies": ["SWARM_PDH_PDL_LIQ_RECLAIM", "SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
            "whitelist": {
                "SWARM_PDH_PDL_LIQ_RECLAIM": [["BTC/USD", "15m"]],
                "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
            },
            "overrides": {"BTC/USD::SWARM_PDH_PDL_LIQ_RECLAIM": swarm_btc_ov},
            "split": (100.0, 0.0, 0.0),
            "tp1_atr": 0.60,
            "max_open_per_symbol": 1,
        },
        # 5b. Dual-Asset Reference: VWAP 5m (XAU + BTC, Preset 1 Cent Safest)
        {
            "id": "Ref_VWAP_5m_XAU_BTC",
            "scenarios": ["S2_STD_FRICTION", "S3_RAW_FRICTION"],
            "symbols": ["BTC/USD", "XAU/USD"],
            "timeframes": ["5m"],
            "strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
            "whitelist": {"M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"], ["XAU/USD", "5m"]]},
            "overrides": {
                "BTC/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov,
                "XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": vwap_ov,
            },
            "split": (65.0, 20.0, 15.0),
            "tp1_atr": 0.55,
            "max_open_per_symbol": 1,
        },
    ]


def _run_single(job: Dict[str, Any], scenario: str, feed_cache: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.time()
    syms = job["symbols"]
    tfs = job["timeframes"]
    # Build filtered feed bundle sharing the exact preloaded DataFrames (read-only)
    sub_feeds = {s: {tf: feed_cache["data_feeds"][s][tf] for tf in set(tfs) | {"5m", "15m", "1h"} if tf in feed_cache["data_feeds"].get(s, {})} for s in syms}
    sub_bsyms = {s: s.replace("/", "") + ("m" if scenario == "S2_STD_FRICTION" else "") for s in syms}
    sub_spmaps = {s: feed_cache["spread_maps"][s] for s in syms if s in feed_cache["spread_maps"]}

    comm_map = {s: RAW_COMM_MAP.get(s, 7.0) for s in syms} if scenario == "S3_RAW_FRICTION" else {}
    slip = 2.0 if scenario == "S3_RAW_FRICTION" else 6.0

    eng = MT5BacktestEngine()
    tp1_p, tp2_p, tp3_p = job["split"]
    print(
        f"[UI_CONFIG_APPLIED] job={job['id']} scenario={scenario} "
        f"symbols={syms} tfs={tfs} strategies={job['strategies']} "
        f"SL=1.00xATR TP1={job['tp1_atr']:.2f}xATR TP2=1.20R TP3=1.50R "
        f"Split={tp1_p:.0f}/{tp2_p:.0f}/{tp3_p:.0f} max_open_per_symbol={job['max_open_per_symbol']} "
        f"max_dollar_risk=100.0 slip={slip} comm_map={comm_map} worst_case_sl_first=True NO_EARLY_BE=True",
        flush=True,
    )

    cfg: Dict[str, Any] = {
        "selected_symbols": syms,
        "timeframes": tfs,
        "active_strategies": job["strategies"],
        "strategy_pair_whitelist": job["whitelist"],
        "symbol_strategy_overrides": job["overrides"],
        "active_sessions": ["London Session", "New York Session"],
        "date_from": START_DATE,
        "date_to": END_DATE,
        "sim_start_utc": f"{START_DATE}T00:00:00+00:00",
        "initial_balance": 10000.0,
        "use_dynamic_risk_sizing": False,
        "batch_lot_size": 5.0,
        "max_dollar_risk": 100.0,
        "max_daily_loss_pct": 3.0,
        "enforce_daily_cb_all_strategies": True,
        "max_consecutive_sl_per_strategy_day": 3,
        "max_active_batches": max(5, len(syms) * job["max_open_per_symbol"]),
        "max_micro_concurrent": max(3, len(syms) * job["max_open_per_symbol"]),
        "max_open_per_symbol": job["max_open_per_symbol"],
        "worst_case_sl_first": True,
        "news_filter_enabled": True,
        "isolated_news_sniper_enabled": False,
        "htf_filter_enabled": False,
        "smart_solution_enabled": False,
        "execution_mode": "NATIVE",
        "spread_model": "broker",
        "slippage_pips": slip,
        "commission_per_lot": 0.0,
        "commission_by_symbol": comm_map,
        "enable_swaps": False,
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": job["tp1_atr"],
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": tp1_p,
        "tp2_booking_pct": tp2_p,
        "tp3_booking_pct": tp3_p,
        "breakeven_mode": "tight",
        "min_sl_spread_mult": 4.0,
        "tom_allow_all_assets": False,
        "preloaded_feeds": {"data_feeds": sub_feeds, "broker_symbols": sub_bsyms, "spread_maps": sub_spmaps},
    }
    res = eng.run_backtest(cfg)
    trades = res.get("closed_batches") or res.get("closed_trades") or []
    summary = _summarize_trades(trades, initial_balance=10000.0)
    summary["elapsed_sec"] = round(time.time() - t0, 1)
    summary["ui_config"] = {
        "symbols": syms, "timeframes": tfs, "strategies": job["strategies"],
        "split": list(job["split"]), "tp1_atr": job["tp1_atr"],
        "max_open_per_symbol": job["max_open_per_symbol"], "slippage_pips": slip,
        "commission_by_symbol": comm_map,
    }
    print(
        f"  -> DONE {job['id']} [{scenario}] ({summary['elapsed_sec']}s): "
        f"T={summary['trades']} WR={summary['wr_pct']}% PF={summary['pf']} "
        f"Net=${summary['net_pnl']:+,.2f} DD={summary['max_dd_pct']}% "
        f"Ret/DD={summary['return_dd']} GW={summary['green_weeks_pct']}% GM={summary['green_months_pct']}% "
        f"Leaks={summary['tf_leaks']}",
        flush=True,
    )
    return summary


def _print_table(title: str, scenario: str, results: Dict[str, Any]) -> None:
    print(f"\n=== {title} ===")
    hdr = (
        f"{'Config':<25} | {'Y1(22)':>9} | {'Y2(23)':>9} | {'Y3(24)':>9} | {'Y4(25)':>9} | {'Y5(26)':>9} | "
        f"{'5Y T(T/w)':>12} | {'WR%':>5} | {'PF':>5} | {'Net($)':>10} | {'DD%':>5} | {'R/DD':>5} | "
        f"{'GW%':>6} | {'WW($)':>8} | {'GM%':>6} | {'WM($)':>8}"
    )
    print(hdr)
    print("-" * len(hdr))
    for jid, smap in results.items():
        if scenario not in smap:
            continue
        r = smap[scenario]
        y = r["yearly"]
        print(
            f"{jid:<25} | {y['Y1_2022']['net_pnl']:>+9.0f} | {y['Y2_2023']['net_pnl']:>+9.0f} | "
            f"{y['Y3_2024']['net_pnl']:>+9.0f} | {y['Y4_2025']['net_pnl']:>+9.0f} | {y['Y5_2026']['net_pnl']:>+9.0f} | "
            f"{r['trades']:>5}({r['trades_per_wk']:>4.1f}) | {r['wr_pct']:>5.1f} | {r['pf']:>5.2f} | "
            f"{r['net_pnl']:>+10.2f} | {r['max_dd_pct']:>5.2f} | {r['return_dd']:>5.2f} | "
            f"{r['green_weeks_pct']:>5.1f}% | {r['worst_week']:>+8.0f} | {r['green_months_pct']:>5.1f}% | {r['worst_month']:>+8.0f}"
        )


def _worker_run_job(args: Tuple[Dict[str, Any], str]) -> Tuple[str, str, Dict[str, Any]]:
    job, scenario = args
    job_file = ROOT_DIR / "reports" / "5y_jobs" / f"{job['id']}__{scenario}.json"
    if job_file.exists():
        try:
            data = json.load(open(job_file, encoding="utf-8"))
            print(f"  [Skip] Cached: {job['id']} [{scenario}]", flush=True)
            return job["id"], scenario, data
        except Exception:
            pass
    # Prevent worker subprocess from overwriting UI state
    MT5BacktestEngine.save_results = classmethod(lambda cls, results: None)
    feed_cache = _load_feeds(job["symbols"], job["timeframes"], scenario)
    summary = _run_single(job, scenario, feed_cache)
    job_file.parent.mkdir(parents=True, exist_ok=True)
    with open(job_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    return job["id"], scenario, summary


def main() -> None:
    import argparse
    from concurrent.futures import ProcessPoolExecutor, as_completed

    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    coverage = backfill_mt5_cache_to_2021()
    jobs = _build_jobs()
    # Order fastest (15m) jobs first so results land quickly
    priority = {
        "Solo_B_SWARM_XAU_15m": 0,
        "Ref_SWARM_Dual_15m": 1,
        "Solo_A_VWAP_XAU_5m": 2,
        "Comb_Gold_65_20_15_mo1": 3,
        "Comb_Gold_65_20_15_mo2": 4,
        "Comb_Gold_100_0_0_mo1": 5,
        "Comb_Gold_100_0_0_mo2": 6,
        "Ref_VWAP_5m_XAU_BTC": 7,
    }
    jobs = sorted(jobs, key=lambda j: priority.get(j["id"], 99))

    out_data: Dict[str, Any] = {
        "meta": {
            "start_date": START_DATE,
            "end_date": END_DATE,
            "initial_balance": 10000.0,
            "max_dollar_risk": 100.0,
            "coverage": coverage,
        },
        "results": {},
    }

    tasks: List[Tuple[Dict[str, Any], str]] = []
    jobs_dir = ROOT_DIR / "reports" / "5y_jobs"
    for job in jobs:
        for scenario in job["scenarios"]:
            jf = jobs_dir / f"{job['id']}__{scenario}.json"
            if jf.exists():
                try:
                    out_data["results"].setdefault(job["id"], {})[scenario] = json.load(open(jf, encoding="utf-8"))
                    print(f"  [Cached] {job['id']} [{scenario}]", flush=True)
                    continue
                except Exception:
                    pass
            tasks.append((job, scenario))

    print(f"\n[Runner] Executing {len(tasks)} pending 5Y jobs with --workers {args.workers}...\n", flush=True)
    if tasks:
        if args.workers <= 1:
            for t in tasks:
                jid, sc, summ = _worker_run_job(t)
                out_data["results"].setdefault(jid, {})[sc] = summ
                REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
                with open(REPORT_PATH, "w", encoding="utf-8") as f:
                    json.dump(out_data, f, indent=2)
        else:
            with ProcessPoolExecutor(max_workers=args.workers) as ex:
                futs = [ex.submit(_worker_run_job, t) for t in tasks]
                for fut in as_completed(futs):
                    jid, sc, summ = fut.result()
                    out_data["results"].setdefault(jid, {})[sc] = summ
                    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
                    with open(REPORT_PATH, "w", encoding="utf-8") as f:
                        json.dump(out_data, f, indent=2)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(out_data, f, indent=2)

    _print_table("TABLE 1: S2_STD_FRICTION (Standard / Standard Cent)", "S2_STD_FRICTION", out_data["results"])
    _print_table("TABLE 2: S3_RAW_FRICTION (Raw Spread)", "S3_RAW_FRICTION", out_data["results"])
    print(f"\nSaved full 5-year audit JSON to {REPORT_PATH}", flush=True)


if __name__ == "__main__":
    main()
