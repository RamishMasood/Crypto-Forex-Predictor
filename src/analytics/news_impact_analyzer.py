"""
Standalone Read-Only News Expected-Move Analyzer & Post-News MT5 Validator
==========================================================================
Strictly isolated from ``autonomous_manager.py``, ``backtest_engine.py``,
``mt5_executor.py``, and all trading/blackout state files.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("NewsImpactAnalyzer")

_CACHE_LOCK = threading.Lock()
_ATR_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_VALIDATION_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_LIVE_PRE_NEWS_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_ATR_TTL_SECONDS = 300.0
_VALIDATION_TTL_SECONDS = 3600.0
_LIVE_TTL_SECONDS = 30.0


# ---------------------------------------------------------------------------
# 1. Numeric Parsing & Indicator Polarity / Tier Classification
# ---------------------------------------------------------------------------

_SUFFIX_MULT = {
    "K": 1e3,
    "M": 1e6,
    "B": 1e9,
    "T": 1e12,
}


def is_vote_split(raw: Any) -> bool:
    """Detect hyphenated central-bank vote splits such as '5-0-4', '9-0-0', '7-2'."""
    if raw is None:
        return False
    s = str(raw).strip()
    return bool(re.match(r"^\s*\d+(?:\s*-\s*\d+){1,2}\s*$", s))


def parse_numeric_value(raw: Any) -> Optional[float]:
    """Parse scalar forecast/previous strings such as '0.3%', '-15.2K', '1.4M', '-'."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s in {"-", "--", "N/A", "n/a", "None", "null"}:
        return None
    if is_vote_split(s):
        return None
    s_clean = s.replace(",", "").replace(" ", "").replace("%", "")
    mult = 1.0
    if s_clean and s_clean[-1].upper() in _SUFFIX_MULT:
        mult = _SUFFIX_MULT[s_clean[-1].upper()]
        s_clean = s_clean[:-1]
    m = re.search(r"[-+]?\d*\.?\d+", s_clean)
    if not m:
        return None
    try:
        return float(m.group(0)) * mult
    except (TypeError, ValueError):
        return None


_INVERTED_KEYWORDS = (
    "unemployment",
    "jobless",
    "claimant count",
)

_BULLISH_NUMERIC_KEYWORDS = (
    "gdp",
    "cpi",
    "core cpi",
    "ppi",
    "pce",
    "interest rate",
    "rate decision",
    "bank rate",
    "cash rate",
    "federal funds",
    "employment change",
    "non-farm",
    "nonfarm",
    "nfp",
    "payroll",
    "retail sales",
    "pmi",
    "manufacturing",
    "services",
    "consumer confidence",
    "consumer sentiment",
    "ifo business",
    "zew",
    "trade balance",
    "inflation expectations",
    "industrial production",
    "durable goods",
    "building permits",
    "housing starts",
    "average hourly earnings",
)

_QUALITATIVE_KEYWORDS = (
    "press conference",
    "speech",
    "speaks",
    "statement",
    "summit",
    "policy summary",
    "monetary policy summary",
    "minutes",
    "testimony",
    "symposium",
    "outlook report",
    "financial stability",
)

_TIER1_KEYWORDS = (
    "cpi",
    "core cpi",
    "nfp",
    "non-farm",
    "nonfarm",
    "payroll",
    "fomc",
    "interest rate",
    "rate decision",
    "bank rate",
    "cash rate",
    "federal funds",
    "pce",
    "gdp",
    "monetary policy statement",
)

_TIER2_KEYWORDS = (
    "employment",
    "unemployment",
    "jobless",
    "claimant",
    "retail sales",
    "pmi",
    "ppi",
    "policy summary",
    "minutes",
    "ifo",
    "zew",
    "trade balance",
    "consumer confidence",
    "consumer sentiment",
    "industrial production",
    "durable goods",
    "inflation expectations",
)


def classify_event(
    title: str,
    impact: str = "Low",
    forecast: Any = None,
    previous: Any = None,
) -> Dict[str, Any]:
    """Classify indicator polarity (higher=bullish/bearish/two-way) and volatility tier."""
    t_low = str(title or "").lower().strip()
    imp_u = str(impact or "Low").strip().capitalize()

    vote_split_flag = ("votes" in t_low) or is_vote_split(forecast) or is_vote_split(previous)
    is_qualitative = vote_split_flag or (
        any(k in t_low for k in _QUALITATIVE_KEYWORDS)
        and not any(k in t_low for k in ("rate decision", "interest rate", "bank rate", "cash rate", "federal funds"))
    )

    if vote_split_flag:
        higher_is_bullish: Optional[bool] = None
        polarity_label = "Vote-Split / Central Bank Policy (High Whipsaw / Two-Way)"
    elif any(k in t_low for k in _INVERTED_KEYWORDS):
        higher_is_bullish = False
        polarity_label = "Inverted (Higher = Bearish CCY)"
        is_qualitative = False
    elif is_qualitative:
        higher_is_bullish = None
        polarity_label = "TWO-WAY / VOLATILITY EVENT (Tone Driven)"
    elif any(k in t_low for k in _BULLISH_NUMERIC_KEYWORDS):
        higher_is_bullish = True
        polarity_label = "Normal (Higher = Bullish CCY)"
    else:
        higher_is_bullish = None
        polarity_label = "TWO-WAY / VOLATILITY EVENT"

    if any(k in t_low for k in _TIER1_KEYWORDS):
        tier = 1
        mult_range = (1.8, 3.2)
    elif imp_u in ("High", "Medium") or any(k in t_low for k in _TIER2_KEYWORDS):
        tier = 2
        mult_range = (1.1, 2.0)
    else:
        tier = 3
        mult_range = (0.4, 0.9)

    return {
        "higher_is_bullish_ccy": higher_is_bullish,
        "polarity_label": polarity_label,
        "is_qualitative": is_qualitative,
        "is_vote_split": vote_split_flag,
        "tier": tier,
        "atr15_mult_range": mult_range,
    }


# ---------------------------------------------------------------------------
# 2. Currency-to-Trading-Pairs Impact Map (Always includes XAU, BTC, USD/DXY)
# ---------------------------------------------------------------------------

_CURRENCY_PAIR_MAP: Dict[str, List[Dict[str, Any]]] = {
    "USD": [
        {"pair": "USD/DXY", "relevance": "Direct", "corr_sign": 1, "note": "Primary USD index benchmark"},
        {"pair": "XAU/USD", "relevance": "Direct", "corr_sign": -1, "note": "Strong inverse sensitivity to USD yields & CPI/NFP"},
        {"pair": "BTC/USD", "relevance": "Direct", "corr_sign": -1, "note": "Hawkish inflation/rates tighten liquidity (risk-off)"},
        {"pair": "EUR/USD", "relevance": "Direct", "corr_sign": -1, "note": "Most liquid USD FX counterpart"},
        {"pair": "GBP/USD", "relevance": "Direct", "corr_sign": -1, "note": "Direct Cable USD repricing"},
        {"pair": "USD/JPY", "relevance": "Direct", "corr_sign": 1, "note": "Tracks US 10Y yield & USD strength directly"},
        {"pair": "AUD/USD", "relevance": "Direct", "corr_sign": -1, "note": "High-beta USD & risk sentiment pair"},
    ],
    "EUR": [
        {"pair": "EUR/USD", "relevance": "Direct", "corr_sign": 1, "note": "Primary Euro benchmark pair"},
        {"pair": "EUR/GBP", "relevance": "Direct", "corr_sign": 1, "note": "Pure European rate differential cross"},
        {"pair": "EUR/JPY", "relevance": "Direct", "corr_sign": 1, "note": "High-beta Euro momentum cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "EUR is ~57.6% of DXY basket"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Strong EUR softens DXY -> mild Gold lift"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Mild DXY / global liquidity spillover"},
    ],
    "GBP": [
        {"pair": "GBP/USD", "relevance": "Direct", "corr_sign": 1, "note": "Primary Sterling benchmark pair"},
        {"pair": "EUR/GBP", "relevance": "Direct", "corr_sign": -1, "note": "Inverse GBP cross vs Euro"},
        {"pair": "GBP/JPY", "relevance": "Direct", "corr_sign": 1, "note": "High-volatility Sterling cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "GBP is ~11.9% of DXY basket"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "BOE/UK yield surprises spill into sovereign yields & Gold"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Mild risk/DXY liquidity spillover"},
    ],
    "JPY": [
        {"pair": "USD/JPY", "relevance": "Direct", "corr_sign": -1, "note": "Primary Yen & BOJ yield pair"},
        {"pair": "EUR/JPY", "relevance": "Direct", "corr_sign": -1, "note": "Carry-trade risk barometer"},
        {"pair": "GBP/JPY", "relevance": "Direct", "corr_sign": -1, "note": "High-ATR Yen cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "JPY is ~13.6% of DXY; Yen strength softens USD/JPY"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "BOJ hawkishness/carry unwind can pressure risk & metals"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "Yen carry unwinds trigger crypto de-risking"},
    ],
    "AUD": [
        {"pair": "AUD/USD", "relevance": "Direct", "corr_sign": 1, "note": "Primary Aussie commodity FX pair"},
        {"pair": "AUD/JPY", "relevance": "Direct", "corr_sign": 1, "note": "Risk-on / China-linked carry cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "Subtle USD commodity-FX correlation"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Australia is a major gold producer; mild commodity spillover"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Subtle Asia-session risk appetite spillover"},
    ],
    "NZD": [
        {"pair": "NZD/USD", "relevance": "Direct", "corr_sign": 1, "note": "Primary Kiwi benchmark pair"},
        {"pair": "NZD/JPY", "relevance": "Direct", "corr_sign": 1, "note": "High-beta Oceania carry cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "Subtle USD risk-FX spillover"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Mild commodity/USD spillover"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Subtle risk-sentiment spillover"},
    ],
    "CHF": [
        {"pair": "USD/CHF", "relevance": "Direct", "corr_sign": -1, "note": "Primary Swissy benchmark pair"},
        {"pair": "EUR/CHF", "relevance": "Direct", "corr_sign": -1, "note": "SNB policy & European safe-haven cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "CHF is ~3.6% of DXY basket"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Safe-haven alignment with Gold"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Subtle global liquidity spillover"},
    ],
    "CAD": [
        {"pair": "USD/CAD", "relevance": "Direct", "corr_sign": -1, "note": "Primary Loonie benchmark pair"},
        {"pair": "CAD/JPY", "relevance": "Direct", "corr_sign": 1, "note": "Oil-linked North American carry cross"},
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "CAD is ~9.1% of DXY basket"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Mild North American commodity spillover"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Subtle NY-session liquidity spillover"},
    ],
}


def get_impacted_instruments(ccy: str) -> List[Dict[str, Any]]:
    """Return impacted instruments for an event currency (always including XAU/USD, BTC/USD, USD/DXY)."""
    c = str(ccy or "USD").upper().strip()
    if c in _CURRENCY_PAIR_MAP:
        return [dict(item) for item in _CURRENCY_PAIR_MAP[c]]
    return [
        {"pair": "USD/DXY", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Broad macro risk spillover"},
        {"pair": "XAU/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Global macro / safe-haven spillover"},
        {"pair": "BTC/USD", "relevance": "Indirect Spillover", "corr_sign": 1, "note": "Global liquidity / risk spillover"},
        {"pair": "EUR/USD", "relevance": "Indirect Spillover", "corr_sign": -1, "note": "Major FX spillover"},
    ]


# ---------------------------------------------------------------------------
# 3. Read-Only MT5 ATR & Baseline Volatility Engine (TTL Cached)
# ---------------------------------------------------------------------------

_FALLBACK_SPECS: Dict[str, Dict[str, float]] = {
    "XAU/USD": {"atr15": 10.0, "atr1h": 18.0, "price": 4000.0, "pip_size": 0.1},
    "BTC/USD": {"atr15": 450.0, "atr1h": 850.0, "price": 85000.0, "pip_size": 1.0},
    "USD/DXY": {"atr15": 0.15, "atr1h": 0.28, "price": 104.0, "pip_size": 0.01},
    "EUR/USD": {"atr15": 0.0022, "atr1h": 0.0038, "price": 1.0800, "pip_size": 0.0001},
    "GBP/USD": {"atr15": 0.0028, "atr1h": 0.0048, "price": 1.2700, "pip_size": 0.0001},
    "USD/JPY": {"atr15": 0.28, "atr1h": 0.48, "price": 152.00, "pip_size": 0.01},
    "AUD/USD": {"atr15": 0.0020, "atr1h": 0.0035, "price": 0.6500, "pip_size": 0.0001},
    "NZD/USD": {"atr15": 0.0019, "atr1h": 0.0033, "price": 0.6000, "pip_size": 0.0001},
    "USD/CHF": {"atr15": 0.0020, "atr1h": 0.0035, "price": 0.8800, "pip_size": 0.0001},
    "USD/CAD": {"atr15": 0.0022, "atr1h": 0.0038, "price": 1.3900, "pip_size": 0.0001},
    "EUR/GBP": {"atr15": 0.0014, "atr1h": 0.0024, "price": 0.8500, "pip_size": 0.0001},
    "EUR/JPY": {"atr15": 0.30, "atr1h": 0.52, "price": 164.00, "pip_size": 0.01},
    "GBP/JPY": {"atr15": 0.38, "atr1h": 0.65, "price": 193.00, "pip_size": 0.01},
    "AUD/JPY": {"atr15": 0.22, "atr1h": 0.38, "price": 99.00, "pip_size": 0.01},
    "NZD/JPY": {"atr15": 0.20, "atr1h": 0.35, "price": 91.00, "pip_size": 0.01},
    "EUR/CHF": {"atr15": 0.0015, "atr1h": 0.0026, "price": 0.9400, "pip_size": 0.0001},
    "CAD/JPY": {"atr15": 0.22, "atr1h": 0.38, "price": 109.00, "pip_size": 0.01},
}


def _pip_size_for_pair(pair: str) -> float:
    p = pair.upper()
    if "JPY" in p:
        return 0.01
    if "XAU" in p:
        return 0.1
    if "BTC" in p:
        return 1.0
    if "DXY" in p:
        return 0.01
    return 0.0001


def _resolve_mt5_symbol(mt5: Any, pair: str) -> Optional[str]:
    base = pair.replace("/", "").upper()
    candidates = [base, f"{base}m", f"{base}c"]
    if base == "USDDXY":
        candidates = ["DXY", "DXYm", "USDX", "USDXm"]
    for cand in candidates:
        try:
            info = mt5.symbol_info(cand)
            if info is not None:
                return cand
        except Exception:
            continue
    return None


def _compute_atr_from_rates(rates: Any, period: int = 14) -> Optional[Tuple[float, float]]:
    if rates is None or len(rates) < period + 1:
        return None
    highs = np.array([float(r["high"]) for r in rates], dtype=float)
    lows = np.array([float(r["low"]) for r in rates], dtype=float)
    closes = np.array([float(r["close"]) for r in rates], dtype=float)
    hl = highs - lows
    hc = np.abs(highs - np.roll(closes, 1))
    lc = np.abs(lows - np.roll(closes, 1))
    hc[0], lc[0] = hl[0], hl[0]
    tr = np.maximum(hl, np.maximum(hc, lc))
    atr = float(np.mean(tr[-period:]))
    last_close = float(closes[-1])
    if not np.isfinite(atr) or atr <= 0 or last_close <= 0:
        return None
    return atr, last_close


def get_pair_volatility_snapshot(
    pair: str,
    atr_fetcher: Optional[Callable[[str], Optional[Dict[str, float]]]] = None,
) -> Dict[str, Any]:
    """Return cached (300s) MT5 15m/1h ATR + reference price, falling back cleanly if unavailable."""
    now_ts = time.time()
    if atr_fetcher is None:
        with _CACHE_LOCK:
            cached = _ATR_CACHE.get(pair)
            if cached and (now_ts - cached[0]) < _ATR_TTL_SECONDS:
                return dict(cached[1])

    fb = _FALLBACK_SPECS.get(pair, {"atr15": 0.0020, "atr1h": 0.0035, "price": 1.0, "pip_size": _pip_size_for_pair(pair)})
    snap = {
        "pair": pair,
        "atr15": float(fb["atr15"]),
        "atr1h": float(fb["atr1h"]),
        "price": float(fb["price"]),
        "pip_size": float(fb.get("pip_size", _pip_size_for_pair(pair))),
        "source": "fallback",
    }

    if atr_fetcher is not None:
        try:
            custom = atr_fetcher(pair)
            if custom and float(custom.get("atr15", 0.0) or 0.0) > 0:
                snap["atr15"] = float(custom["atr15"])
                snap["atr1h"] = float(custom.get("atr1h") or snap["atr15"] * 1.75)
                snap["price"] = float(custom.get("price") or snap["price"])
                snap["source"] = "custom"
        except Exception:
            pass
    else:
        try:
            import MetaTrader5 as mt5

            if mt5.initialize():
                msym = _resolve_mt5_symbol(mt5, pair)
                if msym:
                    r15 = mt5.copy_rates_from_pos(msym, mt5.TIMEFRAME_M15, 0, 30)
                    r1h = mt5.copy_rates_from_pos(msym, mt5.TIMEFRAME_H1, 0, 30)
                    a15 = _compute_atr_from_rates(r15, 14)
                    a1h = _compute_atr_from_rates(r1h, 14)
                    if a15 is not None:
                        snap["atr15"] = a15[0]
                        snap["price"] = a15[1]
                        snap["atr1h"] = a1h[0] if a1h is not None else a15[0] * 1.75
                        snap["source"] = f"mt5:{msym}"
        except Exception:
            pass

    if atr_fetcher is None:
        with _CACHE_LOCK:
            _ATR_CACHE[pair] = (now_ts, dict(snap))
    return snap


def format_move_range(pair: str, low_abs: float, high_abs: float, ref_price: float) -> str:
    """Format expected move range cleanly in $/pips and %."""
    p = pair.upper()
    pct_lo = (low_abs / max(ref_price, 1e-9)) * 100.0
    pct_hi = (high_abs / max(ref_price, 1e-9)) * 100.0
    if p in ("XAU/USD", "BTC/USD"):
        decimals = 0 if p == "BTC/USD" or high_abs >= 10 else 1
        return f"±${low_abs:,.{decimals}f} – ${high_abs:,.{decimals}f} (±{pct_lo:.2f}% – {pct_hi:.2f}%)"
    if p == "USD/DXY":
        return f"±{pct_lo:.2f}% – {pct_hi:.2f}%"
    pip = _pip_size_for_pair(p)
    pips_lo = int(round(low_abs / pip))
    pips_hi = int(round(high_abs / pip))
    return f"±{pips_lo} – {pips_hi} pips (±{pct_lo:.2f}% – {pct_hi:.2f}%)"


def format_concise_move(pair: str, low_abs: float, high_abs: float, ref_price: float) -> str:
    """Compact move string for table cell."""
    p = pair.upper()
    if p in ("XAU/USD", "BTC/USD"):
        return f"±${low_abs:,.0f}-${high_abs:,.0f}"
    if p == "USD/DXY":
        pct_lo = (low_abs / max(ref_price, 1e-9)) * 100.0
        pct_hi = (high_abs / max(ref_price, 1e-9)) * 100.0
        return f"±{pct_lo:.2f}%-{pct_hi:.2f}%"
    pip = _pip_size_for_pair(p)
    return f"±{int(round(low_abs / pip))}-{int(round(high_abs / pip))}p"


def format_signed_move(pair: str, delta_abs: float, ref_price: float) -> str:
    p = pair.upper()
    sign = "+" if delta_abs >= 0 else "-"
    abs_v = abs(delta_abs)
    if p in ("XAU/USD", "BTC/USD"):
        return f"{sign}${abs_v:,.1f}" if p == "XAU/USD" else f"{sign}${abs_v:,.0f}"
    if p == "USD/DXY":
        pct = (abs_v / max(ref_price, 1e-9)) * 100.0
        return f"{sign}{pct:.2f}%"
    pip = _pip_size_for_pair(p)
    return f"{sign}{abs_v / pip:.0f}p"


# ---------------------------------------------------------------------------
# 4. Post-News MT5 Validation (TTL Cached 3600s)
# ---------------------------------------------------------------------------

def _fetch_mt5_event_bars(pair: str, event_dt: datetime) -> Optional[List[Dict[str, float]]]:
    try:
        import MetaTrader5 as mt5

        if not mt5.initialize():
            return None
        msym = _resolve_mt5_symbol(mt5, pair)
        if not msym:
            return None
        t0 = event_dt - timedelta(minutes=5)
        t1 = event_dt + timedelta(minutes=31)
        rates = mt5.copy_rates_range(msym, mt5.TIMEFRAME_M1, t0, t1)
        if rates is None or len(rates) < 5:
            rates = mt5.copy_rates_range(msym, mt5.TIMEFRAME_M5, t0, t1)
        if rates is None or len(rates) < 3:
            return None
        out = []
        for r in rates:
            out.append({
                "time": int(r["time"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
            })
        return out
    except Exception:
        return None


def validate_completed_event(
    event_key: str,
    pair: str,
    event_dt: datetime,
    expected_dir: str,
    expected_low_abs: float,
    now_utc: Optional[datetime] = None,
    bars_fetcher: Optional[Callable[[str, datetime], Optional[List[Dict[str, float]]]]] = None,
) -> Dict[str, Any]:
    """Validate actual MT5 1m/5m price action over [T-5m, T+30m] against expected bias & range."""
    now_ref = now_utc or datetime.now(timezone.utc)
    if event_dt.tzinfo is None:
        event_dt = event_dt.replace(tzinfo=timezone.utc)
    mins_since = (now_ref - event_dt).total_seconds() / 60.0

    if mins_since < 0:
        return {"status": "UPCOMING", "badge": "⏳ Pending", "summary": "Event has not released yet."}
    if mins_since < 15.0:
        return {"status": "IN_PROGRESS", "badge": "🔴 Live Window", "summary": "Post-news 15m window still forming."}

    cache_k = (event_key, pair)
    if bars_fetcher is None:
        with _CACHE_LOCK:
            cached = _VALIDATION_CACHE.get(cache_k)
            if cached and (time.time() - cached[0]) < _VALIDATION_TTL_SECONDS:
                return dict(cached[1])

    bars = bars_fetcher(pair, event_dt) if bars_fetcher is not None else _fetch_mt5_event_bars(pair, event_dt)
    if not bars:
        res = {"status": "NA", "badge": "⚪ N/A", "summary": f"MT5 bars unavailable for {pair}."}
        return res

    ev_epoch = int(event_dt.timestamp())
    pre_bars = [b for b in bars if int(b["time"]) < ev_epoch]
    post_bars = [b for b in bars if ev_epoch <= int(b["time"]) <= ev_epoch + 1800]
    if not pre_bars or not post_bars:
        return {"status": "NA", "badge": "⚪ N/A", "summary": f"Insufficient pre/post bars for {pair}."}

    pre_price = float(pre_bars[-1]["close"])
    max_high = max(float(b["high"]) for b in post_bars)
    min_low = min(float(b["low"]) for b in post_bars)
    max_up = max(0.0, max_high - pre_price)
    max_down = max(0.0, pre_price - min_low)

    bars_15m = [b for b in post_bars if int(b["time"]) <= ev_epoch + 900]
    net_15m = float(bars_15m[-1]["close"]) - pre_price if bars_15m else 0.0
    net_30m = float(post_bars[-1]["close"]) - pre_price

    # Dominant excursion & direction
    thresh = max(expected_low_abs * 0.40, pre_price * 0.0005)
    both_spiked = (max_up >= thresh) and (max_down >= thresh)
    if both_spiked and abs(net_30m) < max(max_up, max_down) * 0.45:
        actual_dir = "WHIPSAW"
    elif net_30m > thresh * 0.45:
        actual_dir = "UP"
    elif net_30m < -thresh * 0.45:
        actual_dir = "DOWN"
    elif abs(net_15m) > thresh * 0.45:
        actual_dir = "UP" if net_15m > 0 else "DOWN"
    else:
        actual_dir = "FLAT"

    move_str = format_signed_move(pair, net_30m, pre_price)
    short_pair = pair.replace("/USD", "") if pair.endswith("/USD") and pair != "XAU/USD" else pair

    if actual_dir == "WHIPSAW":
        badge = f"🔄 Whipsaw ({short_pair})"
        status = "WHIPSAW"
    elif expected_dir in ("UP", "DOWN"):
        if actual_dir == expected_dir and max(max_up if expected_dir == "UP" else max_down, abs(net_30m)) >= thresh:
            badge = f"✅ {move_str} ({pair})"
            status = "VALIDATED"
        elif actual_dir == expected_dir or max(max_up, max_down) >= thresh * 0.6:
            if actual_dir in ("UP", "DOWN") and actual_dir != expected_dir and abs(net_30m) >= thresh:
                badge = f"❌ {move_str} ({pair})"
                status = "MISSED"
            else:
                badge = f"🟡 {move_str} ({pair})"
                status = "PARTIAL"
        else:
            badge = f"🟡 {move_str} ({pair})"
            status = "PARTIAL"
    else:
        # TWO-WAY / Surprise-driven event
        if max(max_up, max_down) >= thresh:
            badge = f"🟡 {move_str} ({pair})"
            status = "PARTIAL"
        else:
            badge = f"🟡 Flat ({pair})"
            status = "PARTIAL"

    max_up_s = format_signed_move(pair, max_up, pre_price)
    max_dn_s = format_signed_move(pair, -max_down, pre_price)
    if actual_dir == "WHIPSAW":
        verdict_tail = "choppy whipsaw in both directions."
    elif actual_dir == "FLAT":
        verdict_tail = "mostly flat / choppy."
    elif status == "VALIDATED":
        verdict_tail = "matched the expected direction."
    elif status == "MISSED":
        verdict_tail = "moved opposite to forecast expectations."
    else:
        verdict_tail = "moderate post-news follow-through."
    plain_verdict = (
        f"On {pair}, price pushed {max_up_s} up and {max_dn_s} down after release, "
        f"then settled {move_str} after 30 minutes — {verdict_tail}"
    )

    res = {
        "status": status,
        "badge": badge,
        "pair": pair,
        "pre_price": round(pre_price, 5),
        "max_up_move": round(max_up, 5),
        "max_down_move": round(max_down, 5),
        "max_up_fmt": max_up_s,
        "max_down_fmt": max_dn_s,
        "net_15m": round(net_15m, 5),
        "net_15m_fmt": format_signed_move(pair, net_15m, pre_price),
        "net_30m": round(net_30m, 5),
        "net_30m_fmt": move_str,
        "actual_direction": actual_dir,
        "plain_verdict": plain_verdict,
        "summary": (
            f"Pre={pre_price:g} | MaxUp={max_up_s} | "
            f"MaxDn={max_dn_s} | T+15m={format_signed_move(pair, net_15m, pre_price)} | "
            f"T+30m={move_str}"
        ),
    }

    if bars_fetcher is None:
        with _CACHE_LOCK:
            _VALIDATION_CACHE[cache_k] = (time.time(), dict(res))
    return res


# ---------------------------------------------------------------------------
# 5. Full Event Enrichment & Advisory Trade Playbook
# ---------------------------------------------------------------------------

_BASELINE_SPREADS: Dict[str, float] = {
    "XAU/USD": 0.30,
    "BTC/USD": 25.0,
    "EUR/USD": 0.00018,
    "GBP/USD": 0.00022,
    "USD/JPY": 0.022,
    "AUD/USD": 0.00020,
    "NZD/USD": 0.00022,
    "USD/CHF": 0.00022,
    "USD/CAD": 0.00022,
    "EUR/GBP": 0.00020,
    "EUR/JPY": 0.028,
    "GBP/JPY": 0.035,
    "AUD/JPY": 0.028,
    "NZD/JPY": 0.030,
    "EUR/CHF": 0.00022,
    "CAD/JPY": 0.028,
}


def _ema_trend_from_rates(rates: Any) -> Tuple[int, Optional[float], Optional[float]]:
    """Compute EMA20 vs EMA50 + 3-bar momentum (+1 bullish, -1 bearish, 0 flat), ATR14, recent 2-bar range."""
    if rates is None or len(rates) < 52:
        return 0, None, None
    closes = np.array([float(r["close"]) for r in rates], dtype=float)
    highs = np.array([float(r["high"]) for r in rates], dtype=float)
    lows = np.array([float(r["low"]) for r in rates], dtype=float)

    def _ema_last(arr: np.ndarray, span: int) -> float:
        alpha = 2.0 / (span + 1.0)
        val = float(arr[0])
        for x in arr[1:]:
            val = alpha * float(x) + (1.0 - alpha) * val
        return val

    e20 = _ema_last(closes, 20)
    e50 = _ema_last(closes, 50)
    mom3 = float(closes[-1]) - float(closes[-4]) if len(closes) >= 4 else 0.0
    trend = 0
    if e20 > e50 and mom3 >= 0:
        trend = 1
    elif e20 < e50 and mom3 <= 0:
        trend = -1

    a14 = _compute_atr_from_rates(rates, 14)
    atr_val = a14[0] if a14 is not None else None
    recent_rng = float(np.max(highs[-2:]) - np.min(lows[-2:])) if len(highs) >= 2 else None
    return trend, atr_val, recent_rng


def get_live_pre_news_snapshot(
    pair: str,
    live_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Read-only TTL-cached (30s) live MT5 snapshot for T-1m pre-news checks."""
    now_ts = time.time()
    if live_fetcher is None:
        with _CACHE_LOCK:
            cached = _LIVE_PRE_NEWS_CACHE.get(pair)
            if cached and (now_ts - cached[0]) < _LIVE_TTL_SECONDS:
                return dict(cached[1])

    snap: Dict[str, Any] = {
        "pair": pair,
        "mt5_connected": False,
        "trend_15m": 0,
        "trend_1h": 0,
        "exhaustion_ratio": None,
        "spread_ratio": None,
    }

    if live_fetcher is not None:
        try:
            custom = live_fetcher(pair)
            if isinstance(custom, dict):
                snap.update(custom)
                snap.setdefault("mt5_connected", True)
        except Exception:
            pass
    else:
        try:
            import MetaTrader5 as mt5

            if mt5.initialize():
                msym = _resolve_mt5_symbol(mt5, pair)
                if msym:
                    r15 = mt5.copy_rates_from_pos(msym, mt5.TIMEFRAME_M15, 0, 70)
                    r1h = mt5.copy_rates_from_pos(msym, mt5.TIMEFRAME_H1, 0, 70)
                    t15, atr15, rng_rec = _ema_trend_from_rates(r15)
                    t1h, _, _ = _ema_trend_from_rates(r1h)
                    tick = mt5.symbol_info_tick(msym)
                    sp_ratio = None
                    if tick is not None and getattr(tick, "ask", 0.0) and getattr(tick, "bid", 0.0):
                        live_sp = max(0.0, float(tick.ask) - float(tick.bid))
                        base_sp = float(_BASELINE_SPREADS.get(pair, 0.00025))
                        if base_sp > 0:
                            sp_ratio = round(live_sp / base_sp, 2)
                    ex_ratio = round(rng_rec / atr15, 2) if (rng_rec is not None and atr15 and atr15 > 0) else None
                    snap.update({
                        "mt5_connected": True,
                        "trend_15m": t15,
                        "trend_1h": t1h,
                        "exhaustion_ratio": ex_ratio,
                        "spread_ratio": sp_ratio,
                    })
        except Exception:
            pass

    if live_fetcher is None:
        with _CACHE_LOCK:
            _LIVE_PRE_NEWS_CACHE[pair] = (now_ts, dict(snap))
    return snap


def build_pre_news_1m_decision(
    ev: Dict[str, Any],
    all_events: Optional[List[Dict[str, Any]]],
    classification: Dict[str, Any],
    asset_rows: List[Dict[str, Any]],
    ev_dt: datetime,
    ccy_bias_sign: int,
    fc_num: Optional[float],
    pr_num: Optional[float],
    live_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """
    Compute T-1m Pre-News Decision (CAUTIOUS GO / WAIT / SKIP) and transparent
    0-75% confidence score using 5 live checks (never exceeds 75%).
    """
    ccy = str(ev.get("country") or "USD").upper().strip()
    imp = str(ev.get("impact") or "Low").capitalize()
    is_qual = bool(classification.get("is_qualitative", False))
    is_vs = bool(classification.get("is_vote_split", False))

    primary = next(
        (r for r in asset_rows if r["pair"] != "USD/DXY" and r["relevance"] == "Direct"),
        asset_rows[0] if asset_rows else {"pair": "XAU/USD", "corr_sign": -1, "expected_low_abs": 10.0, "expected_high_abs": 20.0},
    )
    pair = primary["pair"]
    short_pair = pair.replace("/USD", "") if pair in ("XAU/USD", "BTC/USD") else pair
    proj_sign = int(ccy_bias_sign) * int(primary.get("corr_sign", 1))
    side_str = "BUY" if proj_sign > 0 else ("SELL" if proj_sign < 0 else "NEUTRAL")

    # 1. Simultaneous High-Impact Event Clash Check (+-5m, same CCY or USD)
    clash_count = 0
    for other in (all_events or []):
        o_imp = str(other.get("impact") or "Low").capitalize()
        o_ccy = str(other.get("country") or "").upper().strip()
        if o_imp != "High":
            continue
        if o_ccy not in (ccy, "USD"):
            continue
        o_dt = _parse_event_utc(other, fallback_now=ev_dt)
        if abs((o_dt - ev_dt).total_seconds()) <= 300.0:
            clash_count += 1
    simultaneous_clash = (clash_count >= 2)

    # 2. Event Type & Forecast Clarity Check (0 or +25)
    has_clear_fc = (
        imp in ("High", "Medium")
        and not is_qual
        and not is_vs
        and fc_num is not None
        and pr_num is not None
        and ccy_bias_sign != 0
    )
    pts_fc = 25 if has_clear_fc else 0

    # 3. Live MT5 Snapshot (15m/1H trend, exhaustion, spread)
    live = get_live_pre_news_snapshot(pair, live_fetcher=live_fetcher)
    mt5_ok = bool(live.get("mt5_connected", False))
    t15 = int(live.get("trend_15m", 0) or 0)
    t1h = int(live.get("trend_1h", 0) or 0)
    ex_ratio = live.get("exhaustion_ratio")
    sp_ratio = live.get("spread_ratio")

    trend_conflict = False
    if proj_sign != 0 and mt5_ok:
        if t15 == proj_sign and t1h == proj_sign:
            pts_trend = 25
            trend_msg = f"✅ 15m & 1H Live Trend Align with {side_str} {pair}: +25%"
        elif (t15 == -proj_sign and t1h != proj_sign) or (t1h == -proj_sign and t15 != proj_sign):
            pts_trend = 0
            trend_conflict = True
            trend_msg = f"❌ Live Trend Fights Forecast on {pair} (Fakeout Risk): +0%"
        else:
            pts_trend = 10
            trend_msg = f"🟡 Mixed / Ranging Live Trend on {pair}: +10%"
    elif not mt5_ok:
        pts_trend = 5
        trend_msg = "🟡 MT5 Offline — Live Trend Unavailable: +5%"
    else:
        pts_trend = 0
        trend_msg = "⚠️ No Clear Forecast Direction for Trend Check: +0%"

    # 4. Pre-News Exhaustion / Compression (0, +5, or +10)
    already_priced_in = False
    if ex_ratio is not None:
        if float(ex_ratio) < 0.8:
            pts_ex = 10
            ex_msg = f"✅ Coiled Pre-News Range ({float(ex_ratio):.2f}x ATR — Room to Move): +10%"
        elif float(ex_ratio) > 1.3:
            pts_ex = 0
            already_priced_in = True
            ex_msg = f"❌ Already Spiked Before News ({float(ex_ratio):.2f}x ATR — Snapback Risk): +0%"
        else:
            pts_ex = 5
            ex_msg = f"🟡 Normal Pre-News Range ({float(ex_ratio):.2f}x ATR): +5%"
    else:
        pts_ex = 5
        ex_msg = "🟡 Pre-News Range Estimate Unavailable: +5%"

    # 5. Live Spread Safety (0, +5, or +15)
    spread_widened = False
    if sp_ratio is not None:
        if float(sp_ratio) < 1.8:
            pts_sp = 15
            sp_msg = f"✅ Live Spread Normal ({float(sp_ratio):.2f}x baseline): +15%"
        else:
            pts_sp = 0
            spread_widened = True
            sp_msg = f"❌ Broker Spread Widened ({float(sp_ratio):.2f}x baseline): +0%"
    else:
        pts_sp = 5
        sp_msg = "🟡 Live Spread Unavailable (MT5 Offline): +5%"

    raw_score = min(75, pts_fc + pts_trend + pts_ex + pts_sp)

    score_reasons: List[str] = []
    if has_clear_fc:
        score_reasons.append(f"✅ Clear Forecast vs Previous: +{pts_fc}%")
    else:
        reason_lbl = "Vote-Split Policy Event" if is_vs else ("Speech / Tone Event" if is_qual else ("Low Impact" if imp == "Low" else "Missing or Flat Forecast"))
        score_reasons.append(f"❌ {reason_lbl} (No Clear Pre-News Edge): +0%")
    if simultaneous_clash:
        score_reasons.append(f"❌ {clash_count} High-Impact {ccy}/USD News at Same Minute (Choppy Trap)")
    score_reasons.extend([trend_msg, ex_msg, sp_msg])

    # Hard Skip / Wait Caps
    hard_skip = (imp == "Low") or is_qual or is_vs or (fc_num is None) or (pr_num is None) or simultaneous_clash
    hard_wait = spread_widened or trend_conflict

    t_m1_pkt, _ = format_pkt_and_utc(ev_dt - timedelta(minutes=1))
    _, ev_utc_s = format_pkt_and_utc(ev_dt)
    ev_pkt_s, _ = format_pkt_and_utc(ev_dt)
    sl_plain = format_plain_single_move(pair, float(primary.get("expected_low_abs", 10.0)) * 0.75)
    tp_plain = format_plain_single_move(pair, float(primary.get("expected_high_abs", 20.0)) * 0.90)

    if hard_skip:
        confidence = min(raw_score, 30)
        tier = "SKIP"
        verdict = "🔴 DO NOT ENTER AT T-1m (CHOPPY / HIGH TRAP RISK)"
        verdict_color = "#ef4444"
        t1m_pill = f"🔴 Skip/Choppy ({confidence}%)"
        why_parts = []
        if simultaneous_clash:
            why_parts.append(f"{clash_count} High-Impact {ccy}/USD events release at {ev_pkt_s} together — price usually spikes both ways and hits SLs.")
        if is_vs:
            why_parts.append("Vote-split policy releases often cause violent two-way whipsaws before settling.")
        elif is_qual:
            why_parts.append("Speeches/summits have no numeric forecast; tone flips cause sudden reversals.")
        elif fc_num is None or pr_num is None:
            why_parts.append("Forecast or Previous number is missing, so there is no pre-news directional edge.")
        elif imp == "Low":
            why_parts.append("Low-impact news rarely moves enough to clear broker spread.")
        action_line = f"Do NOT enter 1 min before this release. {' '.join(why_parts)}"
    elif hard_wait:
        confidence = min(raw_score, 40)
        tier = "WAIT"
        verdict = "🟡 WAIT — DO NOT ENTER BEFORE NEWS"
        verdict_color = "#f59e0b"
        t1m_pill = f"🟡 Wait T+3m ({confidence}%)"
        reasons_w = []
        if trend_conflict:
            reasons_w.append(f"live {pair} trend is fighting the forecast")
        if spread_widened:
            reasons_w.append("broker spread is already wide")
        action_line = (
            f"Better to wait until 3 minutes after release ({ev_pkt_s} / {ev_utc_s}): "
            f"{' and '.join(reasons_w)}. Entering 1 min early carries high fakeout/cost risk."
        )
    else:
        confidence = raw_score
        if confidence >= 60 and side_str in ("BUY", "SELL"):
            tier = "GO"
            verdict = f"🟢 CAUTIOUS GO (T-1m Lean: {side_str} {pair})"
            verdict_color = "#10b981"
            t1m_pill = f"🟢 {side_str} {short_pair} ({confidence}%)"
            action_line = (
                f"If entering 30–60 sec before news ({t_m1_pkt}): Focus ONLY on {pair} ({side_str}). "
                f"Suggested Stop-Loss: ~{sl_plain}, Target: ~{tp_plain}. "
                f"Confidence is {confidence}% based on forecast + live trend; if Actual surprises the opposite way, price can reverse fast."
            )
        elif confidence >= 40:
            tier = "WAIT"
            verdict = "🟡 WEAK / MIXED (Better to Wait Until T+3m)"
            verdict_color = "#f59e0b"
            t1m_pill = f"🟡 Wait T+3m ({confidence}%)"
            extra = " (big pre-news spike already happened)" if already_priced_in else ""
            action_line = (
                f"Signals are mixed{extra}. Better to wait 3 minutes after {ev_pkt_s} so spreads normalize and a 1m candle confirms direction."
            )
        else:
            tier = "SKIP"
            verdict = "🔴 SKIP T-1m ENTRY (LIKELY CHOPPY / WHIPSAW)"
            verdict_color = "#ef4444"
            t1m_pill = f"🔴 Skip/Choppy ({confidence}%)"
            action_line = "No clear pre-news edge — stay out until after release."

    return {
        "tier": tier,
        "verdict": verdict,
        "verdict_color": verdict_color,
        "confidence_pct": int(confidence),
        "max_confidence_pct": 75,
        "primary_pair": pair,
        "lean_side": side_str,
        "t1m_pill": t1m_pill,
        "action_line": action_line,
        "score_reasons": score_reasons,
        "flags": {
            "simultaneous_clash": simultaneous_clash,
            "clash_count": clash_count,
            "trend_conflict": trend_conflict,
            "already_priced_in": already_priced_in,
            "spread_widened": spread_widened,
            "is_vote_split": is_vs,
        },
    }


def _side_arrow(sign: int) -> str:
    return "▲ UP (BUY)" if sign > 0 else ("▼ DOWN (SELL)" if sign < 0 else "↔ TWO-WAY")


def _parse_event_utc(ev: Dict[str, Any], fallback_now: Optional[datetime] = None) -> datetime:
    """Strictly parse event timestamp as timezone-aware UTC without double-shifting."""
    now_u = fallback_now or datetime.now(timezone.utc)
    raw_dt = ev.get("datetime_utc")
    if raw_dt:
        try:
            dt = datetime.fromisoformat(str(raw_dt).strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            return dt
        except Exception:
            pass
    raw_time_utc = str(ev.get("time_utc") or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})\s*UTC$", raw_time_utc, re.IGNORECASE)
    if m:
        return now_u.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return now_u


def format_pkt_and_utc(dt_utc: datetime) -> Tuple[str, str]:
    """Convert timezone-aware UTC datetime strictly once: PKT = UTC + 5h."""
    dt_u = dt_utc.astimezone(timezone.utc) if dt_utc.tzinfo is not None else dt_utc.replace(tzinfo=timezone.utc)
    pkt_dt = dt_u + timedelta(hours=5)
    return pkt_dt.strftime("%I:%M %p PKT"), dt_u.strftime("%H:%M UTC")


def format_plain_move_range(pair: str, low_abs: float, high_abs: float) -> str:
    """Human-friendly move range in dollars or pips (no ATR jargon)."""
    p = pair.upper()
    if p in ("XAU/USD", "BTC/USD"):
        return f"${low_abs:,.0f} to ${high_abs:,.0f}"
    if p == "USD/DXY":
        return f"{low_abs:.2f} to {high_abs:.2f} index pts"
    pip = _pip_size_for_pair(p)
    return f"{int(round(low_abs / pip))} to {int(round(high_abs / pip))} pips"


def format_plain_single_move(pair: str, val_abs: float) -> str:
    p = pair.upper()
    if p in ("XAU/USD", "BTC/USD"):
        return f"${val_abs:,.0f}"
    if p == "USD/DXY":
        return f"{val_abs:.2f} pts"
    pip = _pip_size_for_pair(p)
    return f"{int(round(val_abs / pip))} pips"


def build_trade_playbook(
    event: Dict[str, Any],
    classification: Dict[str, Any],
    asset_rows: List[Dict[str, Any]],
    event_dt: datetime,
    ccy_bias_sign: int = 0,
) -> Dict[str, Any]:
    """Generate plain-English trader guide + structured advisory playbook."""
    ccy = str(event.get("country") or "USD").upper().strip()
    imp = str(event.get("impact") or "Low").capitalize()
    is_qual = bool(classification.get("is_qualitative", False))
    pol = classification.get("higher_is_bullish_ccy")
    tier = int(classification.get("tier", 2))

    event_dt_u = event_dt.astimezone(timezone.utc) if event_dt.tzinfo is not None else event_dt.replace(tzinfo=timezone.utc)
    t_watch0 = event_dt_u - timedelta(minutes=15)
    t_watch1 = event_dt_u - timedelta(minutes=3)
    t_danger0 = event_dt_u - timedelta(minutes=2)
    t_danger1 = event_dt_u + timedelta(minutes=2)
    t_entry0 = event_dt_u + timedelta(minutes=3)
    t_entry1 = event_dt_u + timedelta(minutes=10)

    def _fmt_both(dt_u: datetime) -> str:
        pkt_s, utc_s = format_pkt_and_utc(dt_u)
        return f"{pkt_s} ({utc_s})"

    timing_windows = {
        "pre_watch": f"{_fmt_both(t_watch0)} to {_fmt_both(t_watch1)}",
        "danger_blackout": f"{_fmt_both(t_danger0)} to {_fmt_both(t_danger1)}",
        "confirmation_entry": f"{_fmt_both(t_entry0)} to {_fmt_both(t_entry1)}",
    }

    primary = next((r for r in asset_rows if r["pair"] != "USD/DXY" and r["relevance"] == "Direct"), asset_rows[0] if asset_rows else None)
    xau_row = next((r for r in asset_rows if r["pair"] == "XAU/USD"), None)
    btc_row = next((r for r in asset_rows if r["pair"] == "BTC/USD"), None)

    primary_move_plain = format_plain_move_range(primary["pair"], primary["expected_low_abs"], primary["expected_high_abs"]) if primary else "10 to 20 pips"
    xau_move_plain = format_plain_move_range("XAU/USD", xau_row["expected_low_abs"], xau_row["expected_high_abs"]) if xau_row else "$8 to $15"

    # 1. Plain-English Verdict Badge
    if imp == "Low" or tier == 3:
        verdict_badge = "🚫 SKIP THIS NEWS"
        verdict_color = "#94a3b8"
        verdict_text = f"Move is too small ({primary_move_plain} on {primary['pair'] if primary else 'FX'}) and market will likely stay choppy. Not worth the spread."
        strategy_type = "Skip / Stay Out (Small Move)"
    elif is_qual or pol is None:
        verdict_badge = "⚠️ HIGH RISK (CHOPPY / TWO-WAY)"
        verdict_color = "#f59e0b"
        verdict_text = "Price can spike both up and down fast because there is no single forecast number. Wait 3–5 minutes after release before doing anything."
        strategy_type = "Wait 3–5 Minutes After Release (Two-Way Risk)"
    elif imp == "High" or tier == 1:
        verdict_badge = "⚡ BIG MOVE EXPECTED"
        verdict_color = "#ef4444"
        verdict_text = "Do NOT jump in right at release time. Wait 3 minutes for spread to settle, then follow the direction below."
        strategy_type = "Wait 3 Minutes, Then Follow Confirmed Direction"
    else:
        verdict_badge = "📊 MODERATE MOVE EXPECTED"
        verdict_color = "#38bdf8"
        verdict_text = "Wait 3 minutes after release for spreads to calm down, then only trade if the 1m candle shows a clear push."
        strategy_type = "Wait 3 Minutes & Confirm Direction"

    # 2. Which Pairs Actually Matter?
    direct_fx = [r["pair"] for r in asset_rows if r["relevance"] == "Direct" and r["pair"] not in ("USD/DXY", "XAU/USD", "BTC/USD")]
    if ccy == "USD":
        which_pairs_matter = (
            "Main assets that will move: Gold (XAU/USD), Bitcoin (BTC/USD), and USD Forex pairs "
            "(EUR/USD, GBP/USD, USD/JPY). US news moves Gold and Bitcoin directly."
        )
    else:
        main_str = " and ".join(direct_fx[:2]) if direct_fx else (primary["pair"] if primary else f"{ccy}/USD")
        which_pairs_matter = (
            f"Main pairs that will move: {main_str}. Gold (XAU/USD) and Bitcoin (BTC/USD) "
            f"will only feel a small side-effect (~{xau_move_plain} on Gold) unless the surprise is huge."
        )

    # 3. Simple BUY / SELL Plan (No Jargon)
    focus_rows = []
    if ccy == "USD":
        for p in ("XAU/USD", "BTC/USD", "EUR/USD", "USD/JPY"):
            found = next((r for r in asset_rows if r["pair"] == p), None)
            if found:
                focus_rows.append(found)
    else:
        for r in asset_rows:
            if r["relevance"] == "Direct" and r["pair"] != "USD/DXY":
                focus_rows.append(r)
            if len(focus_rows) >= 2:
                break
        if xau_row:
            focus_rows.append(xau_row)

    def _plain_action(r: Dict[str, Any], is_higher: bool) -> str:
        s = int(r["corr_sign"])
        if pol is None:
            # Hawkish/Positive surprise = +1 CCY, Dovish = -1 CCY
            eff = s if is_higher else -s
        else:
            ccy_move = (1 if pol else -1) if is_higher else (-1 if pol else 1)
            eff = ccy_move * s
        side = "BUY" if eff > 0 else "SELL"
        name = "Gold (XAU/USD)" if r["pair"] == "XAU/USD" else ("Bitcoin (BTC/USD)" if r["pair"] == "BTC/USD" else r["pair"])
        tag = " (small side-effect)" if r["relevance"] != "Direct" else ""
        return f"{side} {name}{tag}"

    if_higher_txt = " | ".join(_plain_action(r, True) for r in focus_rows)
    if_lower_txt = " | ".join(_plain_action(r, False) for r in focus_rows)
    if ccy == "USD":
        if pol is True:
            if_higher_txt += " — US Dollar gets stronger"
            if_lower_txt += " — US Dollar gets weaker"
        elif pol is False:
            if_higher_txt += " — US Dollar gets weaker (higher unemployment/claims)"
            if_lower_txt += " — US Dollar gets stronger (lower unemployment/claims)"

    buy_sell_plan = {
        "if_higher_label": "If actual number comes out HIGHER than forecast (or Hawkish):" if pol is not False else "If actual number comes out HIGHER than forecast (Bad for CCY):",
        "if_higher": if_higher_txt,
        "if_lower_label": "If actual number comes out LOWER than forecast (or Dovish):" if pol is not False else "If actual number comes out LOWER than forecast (Good for CCY):",
        "if_lower": if_lower_txt,
        "if_inline": "Market usually spikes both ways (choppy) and traps early traders. Best to stay out.",
    }

    # 4. Simple Move Size & Stop-Loss / Target in Real Dollars & Pips
    parts_move = []
    if xau_row:
        x_sl = format_plain_single_move("XAU/USD", xau_row["expected_low_abs"] * 0.75)
        x_tp = format_plain_single_move("XAU/USD", xau_row["expected_high_abs"] * 0.90)
        parts_move.append(f"Gold (XAU/USD): expected move {xau_move_plain} (Stop-Loss ~{x_sl}, Take-Profit ~{x_tp})")
    if primary and primary["pair"] not in ("XAU/USD", "BTC/USD", "USD/DXY"):
        p_sl = format_plain_single_move(primary["pair"], primary["expected_low_abs"] * 0.75)
        p_tp = format_plain_single_move(primary["pair"], primary["expected_high_abs"] * 0.90)
        parts_move.append(f"{primary['pair']}: expected move {primary_move_plain} (Stop-Loss ~{p_sl}, Take-Profit ~{p_tp})")
    if btc_row and ccy == "USD":
        b_move = format_plain_move_range("BTC/USD", btc_row["expected_low_abs"], btc_row["expected_high_abs"])
        b_sl = format_plain_single_move("BTC/USD", btc_row["expected_low_abs"] * 0.75)
        b_tp = format_plain_single_move("BTC/USD", btc_row["expected_high_abs"] * 0.90)
        parts_move.append(f"Bitcoin (BTC/USD): expected move {b_move} (Stop-Loss ~{b_sl}, Take-Profit ~{b_tp})")

    move_and_levels_plain = " | ".join(parts_move) if parts_move else f"Expected move: {primary_move_plain}."

    return {
        "strategy_type": strategy_type,
        "timing_windows": timing_windows,
        "simple_guide": {
            "verdict_badge": verdict_badge,
            "verdict_color": verdict_color,
            "verdict_text": verdict_text,
            "which_pairs_matter": which_pairs_matter,
            "buy_sell_plan": buy_sell_plan,
            "timing_pkt": {
                "before_news": f"{timing_windows['pre_watch']} — Watch only, don't guess the direction early.",
                "danger_zone": f"{timing_windows['danger_blackout']} — Do NOT enter here; broker spread widens and whipsaws hit both SLs.",
                "best_entry": f"{timing_windows['confirmation_entry']} — Enter here only after a clean 1m candle confirms the direction.",
            },
            "move_and_levels_plain": move_and_levels_plain,
        },
        "advisory_notice": "Advisory guide only (read-only) — does not modify Autonomous or Backtest engines.",
    }


def analyze_event(
    ev: Dict[str, Any],
    now_utc: Optional[datetime] = None,
    atr_fetcher: Optional[Callable[[str], Optional[Dict[str, float]]]] = None,
    bars_fetcher: Optional[Callable[[str, datetime], Optional[List[Dict[str, float]]]]] = None,
    all_events: Optional[List[Dict[str, Any]]] = None,
    live_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Produce full expected-move analysis, T-1m decision, multi-asset table, playbook, and validation for 1 event."""
    title = str(ev.get("title") or "-")
    ccy = str(ev.get("country") or "USD").upper().strip()
    impact = str(ev.get("impact") or "Low").capitalize()
    fc_raw = ev.get("forecast", "-")
    pr_raw = ev.get("previous", "-")

    cls_info = classify_event(title, impact, forecast=fc_raw, previous=pr_raw)
    pol = cls_info["higher_is_bullish_ccy"]
    fc_num = parse_numeric_value(fc_raw)
    pr_num = parse_numeric_value(pr_raw)

    # Pre-release consensus bias on event currency (+1 bullish, -1 bearish, 0 two-way/neutral)
    ccy_bias_sign = 0
    if pol is not None and fc_num is not None and pr_num is not None:
        if fc_num > pr_num + 1e-12:
            ccy_bias_sign = 1 if pol else -1
        elif fc_num < pr_num - 1e-12:
            ccy_bias_sign = -1 if pol else 1

    if ccy_bias_sign > 0:
        ccy_bias_label = f"▲ {ccy} Bullish"
    elif ccy_bias_sign < 0:
        ccy_bias_label = f"▼ {ccy} Bearish"
    elif pol is not None and fc_num is not None and pr_num is not None:
        ccy_bias_label = f"↔ {ccy} In-Line (Surprise Driven)"
    else:
        ccy_bias_label = "↔ Two-Way Volatility"

    instruments = get_impacted_instruments(ccy)
    mult_lo, mult_hi = cls_info["atr15_mult_range"]

    asset_rows: List[Dict[str, Any]] = []
    for inst in instruments:
        pair = inst["pair"]
        rel = inst["relevance"]
        corr_sign = int(inst["corr_sign"])
        rel_scale = 1.0 if rel == "Direct" else 0.45

        vol = get_pair_volatility_snapshot(pair, atr_fetcher=atr_fetcher)
        low_abs = vol["atr15"] * mult_lo * rel_scale
        high_abs = vol["atr15"] * mult_hi * rel_scale

        proj_sign = ccy_bias_sign * corr_sign
        if proj_sign > 0:
            cons_bias = "▲ UP"
        elif proj_sign < 0:
            cons_bias = "▼ DOWN"
        else:
            cons_bias = "↔ TWO-WAY"

        if pol is None:
            beat_dir = f"Hawkish -> {_side_arrow(corr_sign)}"
            miss_dir = f"Dovish -> {_side_arrow(-corr_sign)}"
        else:
            ccy_beat = 1 if pol else -1
            beat_dir = _side_arrow(ccy_beat * corr_sign)
            miss_dir = _side_arrow(-ccy_beat * corr_sign)

        asset_rows.append({
            "pair": pair,
            "relevance": rel,
            "corr_sign": corr_sign,
            "consensus_bias": cons_bias,
            "expected_low_abs": low_abs,
            "expected_high_abs": high_abs,
            "ref_price": vol["price"],
            "atr_source": vol["source"],
            "expected_move_fmt": format_move_range(pair, low_abs, high_abs, vol["price"]),
            "expected_move_short": format_concise_move(pair, low_abs, high_abs, vol["price"]),
            "if_beat": beat_dir,
            "if_miss": miss_dir,
            "note": inst["note"],
        })

    # Choose primary pair for table summary & validation (first FX/Direct asset != USD/DXY, else XAU/USD)
    primary_row = next((r for r in asset_rows if r["pair"] != "USD/DXY" and r["relevance"] == "Direct"), asset_rows[0])
    xau_row = next((r for r in asset_rows if r["pair"] == "XAU/USD"), None)

    concise_bias = ccy_bias_label
    if xau_row and ccy != "USD":
        xau_tag = "XAU ~Neutral" if ccy_bias_sign == 0 else f"XAU {xau_row['consensus_bias']}"
        concise_bias = f"{ccy_bias_label} | {xau_tag}"
    elif xau_row and ccy == "USD":
        concise_bias = f"{ccy_bias_label} | XAU {xau_row['consensus_bias']}"

    if xau_row and primary_row["pair"] != "XAU/USD":
        concise_move = f"{primary_row['pair']} {primary_row['expected_move_short']} | XAU {xau_row['expected_move_short']}"
    else:
        concise_move = f"{primary_row['pair']} {primary_row['expected_move_short']}"

    # Build compact affected pairs tags prioritizing XAU, BTC, and top Direct FX pairs
    tag_pairs = []
    for special in ("XAU/USD", "BTC/USD"):
        if any(r["pair"] == special for r in asset_rows):
            tag_pairs.append(special.replace("/USD", ""))
    for r in asset_rows:
        if r["pair"] not in ("XAU/USD", "BTC/USD", "USD/DXY") and r["relevance"] == "Direct":
            tag_pairs.append(r["pair"])
        if len(tag_pairs) >= 4:
            break
    if len(tag_pairs) < 4 and any(r["pair"] == "USD/DXY" for r in asset_rows):
        tag_pairs.append("USD/DXY")
    affected_tags = ", ".join(tag_pairs)

    # Parse event UTC timestamp strictly once (no double-shift)
    ev_dt = _parse_event_utc(ev, fallback_now=now_utc)
    pkt_str, utc_str = format_pkt_and_utc(ev_dt)

    event_key = f"{ccy}|{title}|{utc_str}"
    exp_dir = "UP" if (ccy_bias_sign * primary_row["corr_sign"]) > 0 else ("DOWN" if (ccy_bias_sign * primary_row["corr_sign"]) < 0 else "TWO_WAY")
    validation = validate_completed_event(
        event_key=event_key,
        pair=primary_row["pair"],
        event_dt=ev_dt,
        expected_dir=exp_dir,
        expected_low_abs=primary_row["expected_low_abs"],
        now_utc=now_utc,
        bars_fetcher=bars_fetcher,
    )

    playbook = build_trade_playbook(ev, cls_info, asset_rows, ev_dt, ccy_bias_sign=ccy_bias_sign)
    pre_news_1m = build_pre_news_1m_decision(
        ev=ev,
        all_events=all_events,
        classification=cls_info,
        asset_rows=asset_rows,
        ev_dt=ev_dt,
        ccy_bias_sign=ccy_bias_sign,
        fc_num=fc_num,
        pr_num=pr_num,
        live_fetcher=live_fetcher,
    )

    enriched = dict(ev)
    enriched.update({
        "time_pkt": pkt_str,
        "time_utc": utc_str,
        "datetime_utc": ev_dt.isoformat(),
        "event_key": event_key,
        "classification": cls_info,
        "expected_bias_summary": concise_bias,
        "expected_move_summary": concise_move,
        "affected_pairs_summary": affected_tags,
        "validation": validation,
        "validation_badge": validation["badge"],
        "asset_rows": asset_rows,
        "playbook": playbook,
        "pre_news_1m": pre_news_1m,
        "t1m_pill": pre_news_1m["t1m_pill"],
    })
    return enriched


def analyze_todays_events(
    events: List[Dict[str, Any]],
    now_utc: Optional[datetime] = None,
    atr_fetcher: Optional[Callable[[str], Optional[Dict[str, float]]]] = None,
    bars_fetcher: Optional[Callable[[str, datetime], Optional[List[Dict[str, float]]]]] = None,
    live_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """Enrich all events from EconomicCalendarManager.get_todays_events() cleanly."""
    ev_list = list(events or [])
    return [
        analyze_event(
            ev,
            now_utc=now_utc,
            atr_fetcher=atr_fetcher,
            bars_fetcher=bars_fetcher,
            all_events=ev_list,
            live_fetcher=live_fetcher,
        )
        for ev in ev_list
    ]
