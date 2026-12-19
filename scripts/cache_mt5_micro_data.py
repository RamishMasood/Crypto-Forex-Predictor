"""
MT5 Historical Data Prober & Local Parquet Cache Builder
========================================================
Probes exact earliest available Exness MT5 historical timestamps across
1m, 3m, 5m, 15m, and 1h timeframes and caches up to 3 years of OHLCV + spread + ATR
data locally in `data/mt5_cache/` in 30-day chunks (stitched & deduplicated).

Usage:
    python scripts/cache_mt5_micro_data.py --probe
    python scripts/cache_mt5_micro_data.py --download --years 3
    python scripts/cache_mt5_micro_data.py --probe --download --years 3
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import MetaTrader5 as mt5
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.data.forex_feeds import MT5ExnessProvider

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("MT5CacheBuilder")

DEFAULT_SYMBOLS = [
    "XAU/USD",
    "BTC/USD",
    "ETH/USD",
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
]

PROBE_TIMEFRAMES = ["1m", "3m", "5m", "15m", "1h"]
CACHE_TIMEFRAMES = ["1m", "5m", "15m", "1h"]

MT5_TF_MAP: Dict[str, int] = {
    "1m": mt5.TIMEFRAME_M1,
    "3m": mt5.TIMEFRAME_M3,
    "5m": mt5.TIMEFRAME_M5,
    "15m": mt5.TIMEFRAME_M15,
    "30m": mt5.TIMEFRAME_M30,
    "1h": mt5.TIMEFRAME_H1,
    "4h": mt5.TIMEFRAME_H4,
    "1d": mt5.TIMEFRAME_D1,
}

WEEKDAY_PROBES = [
    datetime(2022, 1, 3, tzinfo=timezone.utc),
    datetime(2023, 1, 3, tzinfo=timezone.utc),
    datetime(2024, 1, 3, tzinfo=timezone.utc),
    datetime(2025, 1, 3, tzinfo=timezone.utc),
    datetime(2026, 1, 5, tzinfo=timezone.utc),
]

DEFAULT_CACHE_DIR = ROOT_DIR / "data" / "mt5_cache"


def safe_symbol_name(symbol: str) -> str:
    """Normalize display symbol (e.g. 'XAU/USD') to filesystem-safe key ('XAUUSD')."""
    return symbol.replace("/", "").replace("-", "").replace("_", "").strip().upper()


def cache_file_path(symbol: str, timeframe: str, cache_dir: Path = DEFAULT_CACHE_DIR) -> Path:
    """Return the Parquet cache file path for a symbol and timeframe."""
    return cache_dir / f"{safe_symbol_name(symbol)}_{timeframe.lower().strip()}.parquet"


def resolve_broker_symbols(symbols: List[str]) -> Dict[str, Optional[str]]:
    """Resolve display symbols to Exness MT5 broker symbols."""
    provider = MT5ExnessProvider()
    resolved: Dict[str, Optional[str]] = {}
    for sym in symbols:
        resolved[sym] = provider.get_exness_symbol(sym)
    return resolved


def _has_bars_in_window(broker_sym: str, tf_code: int, start_dt: datetime, days: int = 7) -> Optional[datetime]:
    """Return the earliest bar timestamp in [start_dt, start_dt + days), or None."""
    end_dt = start_dt + timedelta(days=days)
    rates = mt5.copy_rates_range(broker_sym, tf_code, start_dt, end_dt)
    if rates is not None and len(rates) > 0:
        return datetime.fromtimestamp(int(rates[0]["time"]), tz=timezone.utc)
    return None


def probe_exact_earliest(
    broker_sym: str,
    tf_name: str,
    min_search_dt: datetime = datetime(2019, 1, 1, tzinfo=timezone.utc),
    now_dt: Optional[datetime] = None,
) -> Dict[str, object]:
    """
    Probe weekday checkpoints and binary-search for the exact earliest available
    MT5 bar timestamp for a broker symbol and timeframe.
    """
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    tf_code = MT5_TF_MAP[tf_name]

    # 1. Explicit weekday probes (3-day window from probe date to avoid single-day holiday gaps)
    weekday_hits: Dict[str, Optional[str]] = {}
    earliest_hit_dt: Optional[datetime] = None
    latest_miss_dt: Optional[datetime] = None

    for probe_dt in WEEKDAY_PROBES:
        if probe_dt > now_dt:
            continue
        hit_ts = _has_bars_in_window(broker_sym, tf_code, probe_dt, days=4)
        label = probe_dt.strftime("%Y-%m-%d")
        weekday_hits[label] = hit_ts.isoformat() if hit_ts else None
        if hit_ts is not None:
            if earliest_hit_dt is None or probe_dt < earliest_hit_dt:
                earliest_hit_dt = probe_dt
        else:
            if latest_miss_dt is None or probe_dt > latest_miss_dt:
                latest_miss_dt = probe_dt

    # 2. Binary search using 7-day windows to find exact earliest week
    lo = latest_miss_dt if latest_miss_dt is not None else min_search_dt
    hi = earliest_hit_dt if earliest_hit_dt is not None else now_dt

    # If even the earliest weekday probe hit, check further back to min_search_dt
    if latest_miss_dt is None:
        early_check = _has_bars_in_window(broker_sym, tf_code, min_search_dt, days=7)
        if early_check is not None:
            return {
                "earliest_utc": early_check.isoformat(),
                "weekday_probes": weekday_hits,
                "span_days": round((now_dt - early_check).total_seconds() / 86400.0, 2),
            }
        lo = min_search_dt

    # Binary search until [lo, hi] is <= 7 days wide
    while (hi - lo) > timedelta(days=7):
        mid = lo + (hi - lo) / 2
        mid = mid.replace(hour=0, minute=0, second=0, microsecond=0)
        if _has_bars_in_window(broker_sym, tf_code, mid, days=7) is not None:
            hi = mid
        else:
            lo = mid

    # Scan [lo - 7d, hi + 7d] to capture exact first bar
    scan_start = max(min_search_dt, lo - timedelta(days=7))
    scan_end = min(now_dt, hi + timedelta(days=7))
    rates = mt5.copy_rates_range(broker_sym, tf_code, scan_start, scan_end)
    exact_dt: Optional[datetime] = None
    if rates is not None and len(rates) > 0:
        exact_dt = datetime.fromtimestamp(int(rates[0]["time"]), tz=timezone.utc)
    else:
        # Fallback: copy_rates_from_pos
        rates_pos = mt5.copy_rates_from_pos(broker_sym, tf_code, 0, 100000)
        if rates_pos is not None and len(rates_pos) > 0:
            exact_dt = datetime.fromtimestamp(int(rates_pos[0]["time"]), tz=timezone.utc)

    span_days = round((now_dt - exact_dt).total_seconds() / 86400.0, 2) if exact_dt else 0.0
    return {
        "earliest_utc": exact_dt.isoformat() if exact_dt else None,
        "weekday_probes": weekday_hits,
        "span_days": span_days,
    }


def run_probe(
    symbols: List[str],
    timeframes: List[str],
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> Dict[str, Dict[str, Dict[str, object]]]:
    """Probe all symbols/timeframes and write probe_report.json."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    broker_map = resolve_broker_symbols(symbols)
    now_dt = datetime.now(timezone.utc)

    report: Dict[str, Dict[str, Dict[str, object]]] = {}
    logger.info("=== MT5 Historical Data Probe (UTC now: %s) ===", now_dt.strftime("%Y-%m-%d %H:%M:%S"))

    for sym in symbols:
        broker_sym = broker_map.get(sym)
        if not broker_sym:
            logger.warning("Symbol %s could not be resolved on Exness MT5!", sym)
            report[sym] = {"_error": {"msg": "Unresolved broker symbol"}}
            continue

        report[sym] = {"_broker_symbol": broker_sym}
        for tf in timeframes:
            res = probe_exact_earliest(broker_sym, tf, now_dt=now_dt)
            report[sym][tf] = res
            earliest_str = res["earliest_utc"] or "NONE"
            span_yrs = round(float(res["span_days"]) / 365.25, 2)
            probes_str = " ".join(
                f"{k}:{'Y' if v else 'N'}" for k, v in res["weekday_probes"].items()
            )
            logger.info(
                "%-8s (%-9s) | %-3s | earliest=%-25s | span=%6.1fd (~%.2fy) | %s",
                sym,
                broker_sym,
                tf,
                earliest_str,
                res["span_days"],
                span_yrs,
                probes_str,
            )

    report_path = cache_dir / "probe_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "probed_at_utc": now_dt.isoformat(),
                "results": report,
            },
            f,
            indent=2,
        )
    logger.info("Saved probe report to %s", report_path)
    return report


def fetch_mt5_chunked(
    broker_sym: str,
    timeframe: str,
    date_from: datetime,
    date_to: datetime,
    chunk_days: int = 30,
) -> Optional[pd.DataFrame]:
    """
    Fetch MT5 historical bars in `chunk_days`-day chunks, stitch, deduplicate by
    timestamp, and compute spread_price and ATR(14) matching MT5BacktestEngine.
    """
    tf_code = MT5_TF_MAP[timeframe]
    all_chunks: List[pd.DataFrame] = []

    cur_dt = date_from
    while cur_dt < date_to:
        nxt_dt = min(cur_dt + timedelta(days=chunk_days), date_to)
        rates = mt5.copy_rates_range(broker_sym, tf_code, cur_dt, nxt_dt)
        if rates is not None and len(rates) > 0:
            all_chunks.append(pd.DataFrame(rates))
        cur_dt = nxt_dt

    if not all_chunks:
        return None

    raw_df = pd.concat(all_chunks, ignore_index=True)
    raw_df = raw_df.drop_duplicates(subset=["time"]).sort_values("time").reset_index(drop=True)

    s_info = mt5.symbol_info(broker_sym)
    spread_val = getattr(s_info, "spread", 0) if s_info else 0
    point_val = getattr(s_info, "point", 0.0001) if s_info else 0.0001

    df = raw_df.copy()
    df["timestamp"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df[(df["timestamp"] >= date_from) & (df["timestamp"] <= date_to)]
    if len(df) == 0:
        return None

    df = df.rename(columns={"tick_volume": "volume"})
    if "spread" in df.columns:
        df["spread_price"] = df["spread"].astype(float) * point_val
    else:
        df["spread"] = int(spread_val)
        df["spread_price"] = float(spread_val) * point_val

    df = df[["timestamp", "open", "high", "low", "close", "volume", "spread", "spread_price"]].copy()
    df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)

    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["atr"] = tr.rolling(window=14, min_periods=1).mean()
    df["atr"] = df["atr"].bfill().fillna(df["close"] * 0.002)

    return df


def run_download(
    symbols: List[str],
    timeframes: List[str],
    date_from: datetime,
    date_to: datetime,
    chunk_days: int = 30,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    probe_report: Optional[Dict[str, Dict[str, Dict[str, object]]]] = None,
    force: bool = False,
) -> Dict[str, object]:
    """Download and cache Parquet files for all requested symbols and timeframes."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    broker_map = resolve_broker_symbols(symbols)

    manifest_path = cache_dir / "manifest.json"
    manifest: Dict[str, object] = {}
    if manifest_path.exists():
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception:
            manifest = {}

    files_meta = manifest.get("files", {})
    if not isinstance(files_meta, dict):
        files_meta = {}

    for sym in symbols:
        broker_sym = broker_map.get(sym)
        if not broker_sym:
            logger.warning("Skipping %s: unresolved broker symbol", sym)
            continue

        for tf in timeframes:
            out_path = cache_file_path(sym, tf, cache_dir)
            key = f"{safe_symbol_name(sym)}_{tf}"

            # Clamp start date to probed earliest timestamp if available to avoid empty chunk loops
            eff_from = date_from
            if probe_report and sym in probe_report and tf in probe_report[sym]:
                earliest_iso = probe_report[sym][tf].get("earliest_utc")
                if earliest_iso:
                    earliest_dt = datetime.fromisoformat(str(earliest_iso))
                    if earliest_dt > eff_from:
                        eff_from = earliest_dt - timedelta(days=1)

            if out_path.exists() and not force:
                logger.info("Cache exists (skipping, use --force to overwrite): %s", out_path.name)
                continue

            t0 = time.time()
            logger.info(
                "Downloading %s (%s) [%s] from %s to %s in %d-day chunks...",
                sym,
                broker_sym,
                tf,
                eff_from.strftime("%Y-%m-%d"),
                date_to.strftime("%Y-%m-%d"),
                chunk_days,
            )
            df = fetch_mt5_chunked(broker_sym, tf, eff_from, date_to, chunk_days=chunk_days)
            if df is None or len(df) == 0:
                logger.warning("No bars returned for %s [%s]!", sym, tf)
                continue

            df.to_parquet(out_path, index=False, compression="snappy")
            size_bytes = out_path.stat().st_size
            elapsed = time.time() - t0

            meta = {
                "symbol": sym,
                "broker_symbol": broker_sym,
                "timeframe": tf,
                "file": out_path.name,
                "rows": int(len(df)),
                "earliest_utc": df["timestamp"].iloc[0].isoformat(),
                "latest_utc": df["timestamp"].iloc[-1].isoformat(),
                "size_bytes": int(size_bytes),
                "size_mb": round(size_bytes / (1024 * 1024), 3),
                "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            files_meta[key] = meta
            logger.info(
                "Cached %-18s | rows=%7d | %s -> %s | %.2f MB | %.1fs",
                out_path.name,
                meta["rows"],
                meta["earliest_utc"][:19],
                meta["latest_utc"][:19],
                meta["size_mb"],
                elapsed,
            )

    manifest["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["cache_dir"] = str(cache_dir)
    manifest["files"] = files_meta
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    logger.info("Updated cache manifest at %s", manifest_path)
    return manifest


def load_cached_mt5_data(
    symbol: str,
    timeframe: str,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> Optional[pd.DataFrame]:
    """
    Fast read-only loader for cached MT5 Parquet files.
    Returns DataFrame with columns:
    [timestamp, open, high, low, close, volume, spread, spread_price, atr]
    """
    path = cache_file_path(symbol, timeframe, cache_dir)
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        if date_from is not None:
            if date_from.tzinfo is None:
                date_from = date_from.replace(tzinfo=timezone.utc)
            df = df[df["timestamp"] >= date_from]
        if date_to is not None:
            if date_to.tzinfo is None:
                date_to = date_to.replace(tzinfo=timezone.utc)
            df = df[df["timestamp"] <= date_to]
        df = df.reset_index(drop=True)
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe & cache Exness MT5 historical OHLCV data.")
    parser.add_argument("--probe", action="store_true", help="Probe exact earliest available timestamps.")
    parser.add_argument("--download", action="store_true", help="Download and cache Parquet files.")
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS, help="Symbols to process.")
    parser.add_argument("--timeframes", nargs="+", default=None, help="Timeframes to process.")
    parser.add_argument("--years", type=float, default=3.0, help="Lookback years for download (default: 3.0).")
    parser.add_argument("--start", type=str, default=None, help="Explicit start date YYYY-MM-DD (UTC).")
    parser.add_argument("--end", type=str, default=None, help="Explicit end date YYYY-MM-DD (UTC).")
    parser.add_argument("--chunk-days", type=int, default=30, help="Chunk size in days (default: 30).")
    parser.add_argument("--cache-dir", type=str, default=str(DEFAULT_CACHE_DIR), help="Cache directory.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing cache files.")
    args = parser.parse_args()

    if not args.probe and not args.download:
        args.probe = True
        args.download = True

    if not mt5.initialize():
        logger.error("Failed to initialize MetaTrader5: %s", mt5.last_error())
        sys.exit(1)

    try:
        cache_dir = Path(args.cache_dir)
        probe_report = None

        if args.probe:
            probe_tfs = args.timeframes if args.timeframes else PROBE_TIMEFRAMES
            probe_report = run_probe(args.symbols, probe_tfs, cache_dir=cache_dir)

        if args.download:
            dl_tfs = args.timeframes if args.timeframes else CACHE_TIMEFRAMES
            now_dt = datetime.now(timezone.utc)
            date_to = (
                datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
                if args.end
                else now_dt
            )
            date_from = (
                datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if args.start
                else date_to - timedelta(days=int(round(args.years * 365.25)))
            )
            run_download(
                symbols=args.symbols,
                timeframes=dl_tfs,
                date_from=date_from,
                date_to=date_to,
                chunk_days=args.chunk_days,
                cache_dir=cache_dir,
                probe_report=probe_report,
                force=args.force,
            )
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
