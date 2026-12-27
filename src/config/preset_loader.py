import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_PRESETS_PATH = os.path.join(ROOT_DIR, "config", "default_engine_presets.json")

_VERIFIED_VWAP_V2_OVERRIDE: Dict[str, Any] = {
    "min_adx_15m": 22.0,
    "vol_regime_mult": 1.0,
    "wick_min_ratio": 0.45,
    "limit_retrace": 0.6,
    "tp1_rr_mult": 0.65,
    "tp1_pct": 85.0,
}

VERIFIED_CENT_PRESETS: Dict[str, Dict[str, Any]] = {
    "cent_gold_5m_safest": {
        "label": "🛡️ Preset 1: Cent Safest Gold Core (XAU 5m VWAP)",
        "description": "Primary Standard / Cent / Demo Core: XAU/USD 5m M5_VWAP_PULLBACK_M1_LIMIT ONLY. London+NY, NATIVE (LIMIT), SL=1.00 / TP1=0.55 / TP2=1.20R / TP3=1.50R, 65/20/15 split, $10 (1%) risk.",
        "selected_symbols": ["XAU/USD"],
        "timeframes": ["5m"],
        "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
        },
        "symbol_strategy_overrides": {
            "XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
        },
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.60,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 10.0,
        "max_concurrent_batches": 1,
        "max_active_batches": 1,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "htf_confluence_filter": False,
        "smart_solution_enabled": False,
        "smart_solution": False,
        "loose_breakeven": False,
        "allow_same_tf_trades": False,
        "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False,
        "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
    "raw_dual_xau5m_btc15m": {
        "label": "🌐 Preset 2: Raw Dual-Core (XAU 5m VWAP + BTC 15m PDH/PDL)",
        "description": "Exness Raw Spread Accounts (6/6 yrs green 2021-2026): M5_VWAP_PULLBACK_M1_LIMIT (XAU/USD 5m ONLY) + SWARM_PDH_PDL_LIQ_RECLAIM (BTC/USD 15m ONLY). 100-0-0 split, $10 (1%) risk.",
        "selected_symbols": ["XAU/USD", "BTC/USD"],
        "timeframes": ["5m", "15m"],
        "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_PDH_PDL_LIQ_RECLAIM"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"]],
            "SWARM_PDH_PDL_LIQ_RECLAIM": [["BTC/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
        },
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.60,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 10.0,
        "max_concurrent_batches": 2,
        "max_active_batches": 2,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "htf_confluence_filter": False,
        "smart_solution_enabled": False,
        "smart_solution": False,
        "loose_breakeven": False,
        "allow_same_tf_trades": False,
        "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False,
        "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
    "raw_trio_xau5m_gbp15m_btc15m": {
        "label": "🚀 Preset 3: Raw Trio-Core (XAU 5m + GBP 15m VWAP + BTC 15m PDH/PDL)",
        "description": "Exness Raw Spread Accounts (3Y S3_RAW Verified: +$95,753.99, 76.2% WR, PF 1.69, +$812 trough, 54.9% DD, 0 leaks): M5_VWAP (XAU 5m & GBP 15m ONLY) + SWARM_PDH_PDL (BTC 15m ONLY).",
        "selected_symbols": ["XAU/USD", "BTC/USD", "GBP/USD"],
        "timeframes": ["5m", "15m"],
        "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "SWARM_PDH_PDL_LIQ_RECLAIM"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["XAU/USD", "5m"], ["GBP/USD", "15m"]],
            "SWARM_PDH_PDL_LIQ_RECLAIM": [["BTC/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
            "GBP/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
        },
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.60,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 150.0,
        "batch_lot_size": 60.0,
        "max_concurrent_batches": 3,
        "max_active_batches": 3,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "htf_filter_enabled": False,
        "htf_confluence_filter": False,
        "smart_solution_enabled": False,
        "smart_solution": False,
        "loose_breakeven": False,
        "allow_same_tf_trades": False,
        "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False,
        "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
    "b2_btc_15m_sniper": {
        "label": "P1 | BTC 15m Market Sniper",
        "description": "Zero-lookahead & 91d real-tick verified (6Y 5/6 green, 3Y PF 1.60, +46.6R, DD 10.0R, 91.7% plateau, worst tick SL -1.03R): BTC/USD 15m ONLY, London+NY 07-20 UTC, MARKET, fixed 2.0R TP, NO_EARLY_BE, 240m time-stop, SL>=6.5x spread, 1% risk, 3-SL daily lockout.",
        "selected_symbols": ["BTC/USD"],
        "timeframes": ["15m"],
        "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "B2_HTF_TREND_MICRO_PULLBACK": [["BTC/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0,
                "clv_min": 0.65,
                "vol_mult": 1.20,
                "tp_r": 2.0,
                "min_sl_spread_mult": 6.5,
                "max_hold_minutes": 240,
                "max_hold_bars": 16,
            },
        },
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "MARKET",
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 2.00,
        "tp2_rr_mult": 2.00,
        "tp3_rr_mult": 2.00,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": True,
        "risk_pct": 1.0,
        "micro_risk_pct": 1.0,
        "dynamic_risk_pct": 1.0,
        "risk_pct_by_strategy": {"B2_HTF_TREND_MICRO_PULLBACK": 1.0},
        "max_dollar_risk": 0.0,
        "max_concurrent_batches": 1,
        "max_active_batches": 1,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": False,
        "htf_filter_enabled": False,
        "htf_confluence_filter": False,
        "smart_solution_enabled": False,
        "smart_solution": False,
        "loose_breakeven": False,
        "allow_same_tf_trades": False,
        "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False,
        "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True,
        "breakeven_mode": "NO_EARLY_BE",
        "min_sl_spread_mult": 6.5,
        "max_hold_minutes": 240,
        "tp_r": 2.0,
        "tom_allow_all_assets": False,
    },
    "b2_btc_15m_limit500": {
        "label": "P1B | BTC 15m Limit 50% Sniper",
        "description": "Zero-lookahead & 91d real-tick verified (3Y N=82, WR 52.4%, PF_raw 1.92, +33.7R, DD 6.2R, 3/3 yrs, 10/10 ticks +2.4R, worst -1.06R): BTC/USD 15m ONLY, London+NY 07-20 UTC, passive 50% retrace LIMIT (TTL 3 bars / 45m), fixed 2.0R TP, NO_EARLY_BE, 240m hold from fill, SL>=6.5x spread, 1% risk, 3-SL daily lockout.",
        "selected_symbols": ["BTC/USD"],
        "timeframes": ["15m"],
        "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "B2_HTF_TREND_MICRO_PULLBACK": [["BTC/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0,
                "clv_min": 0.65,
                "vol_mult": 1.20,
                "tp_r": 2.0,
                "min_sl_spread_mult": 6.5,
                "max_hold_minutes": 240,
                "max_hold_bars": 16,
                "entry_mode": "LIMIT_500",
                "limit_retrace": 0.50,
                "limit_expiry_bars": 3,
                "allow_24h": False,
                "allow_xau": False,
            },
        },
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 2.00,
        "tp2_rr_mult": 2.00,
        "tp3_rr_mult": 2.00,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": True,
        "risk_pct": 1.0,
        "micro_risk_pct": 1.0,
        "dynamic_risk_pct": 1.0,
        "risk_pct_by_strategy": {"B2_HTF_TREND_MICRO_PULLBACK": 1.0},
        "max_dollar_risk": 0.0,
        "max_concurrent_batches": 1,
        "max_active_batches": 1,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": False,
        "htf_filter_enabled": False,
        "htf_confluence_filter": False,
        "smart_solution_enabled": False,
        "smart_solution": False,
        "loose_breakeven": False,
        "allow_same_tf_trades": False,
        "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False,
        "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True,
        "breakeven_mode": "NO_EARLY_BE",
        "min_sl_spread_mult": 6.5,
        "max_hold_minutes": 240,
        "limit_expiry_bars": 3,
        "limit_expiry_minutes": 45,
        "tp_r": 2.0,
        "tom_allow_all_assets": False,
    },
    "b2_p2b_btc_lim500_xau_24h": {
        "label": "P2B | Hybrid: BTC Limit50% + Gold 15m",
        "description": "Zero-lookahead & 91d real-tick verified (3Y N=402, 0.37/d, PF_raw 1.31, +64.5R, DD 12.1R, 1%+CB +84.2%/11.7% DD; note XAU 2024 -3.5R): BTC/USD 15m passive 50% LIMIT (LDN+NY 07-20 UTC, TTL 3b/45m) + XAU/USD 15m MARKET (24H UTC, rollover skipped by SL>=6.5x spread). Fixed 2.0R TP, NO_EARLY_BE, 240m hold, 1% risk, max 2 open (1/sym), 3-SL lockout.",
        "selected_symbols": ["BTC/USD", "XAU/USD"],
        "timeframes": ["15m"],
        "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "B2_HTF_TREND_MICRO_PULLBACK": [["BTC/USD", "15m"], ["XAU/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0,
                "clv_min": 0.65,
                "vol_mult": 1.20,
                "tp_r": 2.0,
                "min_sl_spread_mult": 6.5,
                "max_hold_minutes": 240,
                "max_hold_bars": 16,
                "entry_mode": "LIMIT_500",
                "limit_retrace": 0.50,
                "limit_expiry_bars": 3,
                "allow_24h": False,
                "allow_xau": False,
            },
            "XAU/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0,
                "clv_min": 0.65,
                "vol_mult": 1.20,
                "tp_r": 2.0,
                "min_sl_spread_mult": 6.5,
                "max_hold_minutes": 240,
                "max_hold_bars": 16,
                "entry_mode": "MARKET",
                "allow_24h": True,
                "allow_xau": True,
            },
        },
        "active_sessions": ["24/7 (Any Session)"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 2.00,
        "tp2_rr_mult": 2.00,
        "tp3_rr_mult": 2.00,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": True,
        "risk_pct": 1.0,
        "micro_risk_pct": 1.0,
        "dynamic_risk_pct": 1.0,
        "risk_pct_by_strategy": {"B2_HTF_TREND_MICRO_PULLBACK": 1.0},
        "max_dollar_risk": 0.0,
        "max_concurrent_batches": 2,
        "max_active_batches": 2,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": False,
        "htf_filter_enabled": False,
        "htf_confluence_filter": False,
        "smart_solution_enabled": False,
        "smart_solution": False,
        "loose_breakeven": False,
        "allow_same_tf_trades": False,
        "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False,
        "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True,
        "breakeven_mode": "NO_EARLY_BE",
        "min_sl_spread_mult": 6.5,
        "max_hold_minutes": 240,
        "limit_expiry_bars": 3,
        "limit_expiry_minutes": 45,
        "tp_r": 2.0,
        "tom_allow_all_assets": False,
    },
    "b2_p2_btc_mkt_xau_24h": {
        "label": "P2 | Market Combo: BTC 15m + Gold 15m",
        "description": "Zero-lookahead & 91d real-tick verified (3Y N=479, WR 43.6%, PF_r 1.32, +76.69R, DD 18.45R/12.35%, MTM 12.43%, 3/3 yrs; 91d ticks 41/41 +9.64R Raw, W->L=0, worst -1.028R): BTC/USD 15m MARKET (LDN+NY 07-20 UTC) + XAU/USD 15m MARKET (24H UTC, SL>=6.5x spread skips rollover). Fixed 2.0R TP, NO_EARLY_BE, 240m hold, 1% risk, max 2 open (1/sym), 3-SL daily lockout.",
        "selected_symbols": ["BTC/USD", "XAU/USD"],
        "timeframes": ["15m"],
        "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "B2_HTF_TREND_MICRO_PULLBACK": [["BTC/USD", "15m"], ["XAU/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0, "clv_min": 0.65, "vol_mult": 1.20, "tp_r": 2.0,
                "min_sl_spread_mult": 6.5, "max_hold_minutes": 240, "max_hold_bars": 16,
                "entry_mode": "MARKET", "allow_24h": False, "allow_xau": False,
            },
            "XAU/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0, "clv_min": 0.65, "vol_mult": 1.20, "tp_r": 2.0,
                "min_sl_spread_mult": 6.5, "max_hold_minutes": 240, "max_hold_bars": 16,
                "entry_mode": "MARKET", "allow_24h": True, "allow_xau": True,
            },
        },
        "active_sessions": ["24/7 (Any Session)"],
        "execution_mode": "MARKET",
        "sl_atr_mult": 1.00, "tp1_atr_mult": 2.00, "tp2_rr_mult": 2.00, "tp3_rr_mult": 2.00,
        "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": True, "risk_pct": 1.0, "micro_risk_pct": 1.0,
        "dynamic_risk_pct": 1.0, "risk_pct_by_strategy": {"B2_HTF_TREND_MICRO_PULLBACK": 1.0},
        "max_dollar_risk": 0.0, "max_concurrent_batches": 2, "max_active_batches": 2,
        "max_open_per_symbol": 1, "max_daily_loss_pct": 3.0, "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": False, "htf_filter_enabled": False, "htf_confluence_filter": False,
        "smart_solution_enabled": False, "smart_solution": False, "loose_breakeven": False,
        "allow_same_tf_trades": False, "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False, "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True, "breakeven_mode": "NO_EARLY_BE",
        "min_sl_spread_mult": 6.5, "max_hold_minutes": 240, "tp_r": 2.0, "tom_allow_all_assets": False,
    },
    "b2_xau_1h_ldny_sniper": {
        "label": "R3 | Gold 1H Sniper (XAU 1H + 4H Gate)",
        "description": "Round-3 verified (3Y N=73, WR 56.2%, PF_r 2.19, +32.07R, DD 7.32R/7.50%, MTM 7.97%, IS 1.18 / OOS 3.97, 2/3 yrs [2024 -3.12R]; 91d ticks 2/2 +0.15R Raw, W->L=0): XAU/USD 1H ONLY with strictly closed 4H trend gate (ADX>=22 & EMA50/200), London+NY 07-20 UTC, MARKET, fixed 2.0R TP, NO_EARLY_BE, 960m hold, SL>=6.5x spread, 1% risk, max 1 open, 3-SL daily lockout.",
        "selected_symbols": ["XAU/USD"],
        "timeframes": ["1h"],
        "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "B2_HTF_TREND_MICRO_PULLBACK": [["XAU/USD", "1h"]],
        },
        "symbol_strategy_overrides": {
            "XAU/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_htf": 22.0, "clv_min": 0.65, "vol_mult": 1.20, "tp_r": 2.0,
                "min_sl_spread_mult": 6.5, "max_hold_bars": 16, "max_hold_minutes": 960,
                "entry_mode": "MARKET", "allow_24h": False, "allow_xau": True, "allow_1h": True,
            },
        },
        "active_sessions": ["London Session", "New York Session"],
        "execution_mode": "MARKET",
        "sl_atr_mult": 1.00, "tp1_atr_mult": 2.00, "tp2_rr_mult": 2.00, "tp3_rr_mult": 2.00,
        "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": True, "risk_pct": 1.0, "micro_risk_pct": 1.0,
        "dynamic_risk_pct": 1.0, "risk_pct_by_strategy": {"B2_HTF_TREND_MICRO_PULLBACK": 1.0},
        "max_dollar_risk": 0.0, "max_concurrent_batches": 1, "max_active_batches": 1,
        "max_open_per_symbol": 1, "max_daily_loss_pct": 3.0, "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": False, "htf_filter_enabled": False, "htf_confluence_filter": False,
        "smart_solution_enabled": False, "smart_solution": False, "loose_breakeven": False,
        "allow_same_tf_trades": False, "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False, "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True, "breakeven_mode": "NO_EARLY_BE",
        "min_sl_spread_mult": 6.5, "max_hold_minutes": 960, "tp_r": 2.0, "tom_allow_all_assets": False,
    },
    "master_all_verified_profitable": {
        "label": "ALL-STAR | Master Combo (All Verified: BTC + Gold)",
        "description": "All 3Y + 91d real-tick verified legs (3Y N=571, WR 46.4%, PF_r 1.37, +103.41R, DD 21.07R/13.63%, MTM 14.03%, IS 1.16 / OOS 1.60, 3/3 yrs; note TOM_HOUGAARD standalone 70T PF 0.99 -0.50R): BTC 15m B2 MKT (LDN+NY, 2R), Gold 15m B2 MKT (24H, 2R), Gold 1H B2 MKT (4H gate, LDN+NY, 2R), Gold 30m TOM_HOUGAARD (1:1 fixed, NO_EARLY_BE). 0.75% risk, max 1 open/sym (max 2 total), 3-SL daily lockout.",
        "selected_symbols": ["BTC/USD", "XAU/USD"],
        "timeframes": ["15m", "30m", "1h"],
        "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK", "TOM_HOUGAARD"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "B2_HTF_TREND_MICRO_PULLBACK": [["BTC/USD", "15m"], ["XAU/USD", "15m"], ["XAU/USD", "1h"]],
            "TOM_HOUGAARD": [["XAU/USD", "30m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0, "clv_min": 0.65, "vol_mult": 1.20, "tp_r": 2.0,
                "min_sl_spread_mult": 6.5, "max_hold_bars": 16, "max_hold_minutes": 240,
                "entry_mode": "MARKET", "allow_24h": False, "allow_xau": False,
            },
            "XAU/USD::B2_HTF_TREND_MICRO_PULLBACK": {
                "adx_min_1h": 22.0, "adx_min_htf": 22.0, "clv_min": 0.65, "vol_mult": 1.20, "tp_r": 2.0,
                "min_sl_spread_mult": 6.5, "max_hold_bars": 16,
                "entry_mode": "MARKET", "allow_24h": True, "allow_24h_1h": False, "allow_xau": True, "allow_1h": True,
            },
            "XAU/USD::TOM_HOUGAARD": {
                "tom_allow_all_assets": False, "tom_allowed_tfs": ["30m"],
                "override_sl_atr_mult": 1.50, "override_tp_r": 1.0,
                "override_be_mode": "NO_EARLY_BE",
            },
        },
        "active_sessions": ["24/7 (Any Session)"],
        "execution_mode": "MARKET",
        "sl_atr_mult": 1.00, "tp1_atr_mult": 2.00, "tp2_rr_mult": 2.00, "tp3_rr_mult": 2.00,
        "tp1_booking_pct": 100.0, "tp2_booking_pct": 0.0, "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": True, "risk_pct": 0.75, "micro_risk_pct": 0.75,
        "dynamic_risk_pct": 0.75,
        "risk_pct_by_strategy": {"B2_HTF_TREND_MICRO_PULLBACK": 0.75, "TOM_HOUGAARD": 0.75},
        "max_dollar_risk": 0.0, "max_concurrent_batches": 2, "max_active_batches": 2,
        "max_open_per_symbol": 1, "max_daily_loss_pct": 3.0, "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": False, "htf_filter_enabled": False, "htf_confluence_filter": False,
        "smart_solution_enabled": False, "smart_solution": False, "loose_breakeven": False,
        "allow_same_tf_trades": False, "allow_multi_trades_same_tf": False,
        "allow_diff_strat_same_tf": False, "allow_diff_strats_same_tf": False,
        "worst_case_sl_first": True, "breakeven_mode": "NO_EARLY_BE",
        "min_sl_spread_mult": 6.5, "max_hold_minutes": 240, "tp_r": 2.0, "tom_allow_all_assets": False,
    },
}


def _norm_canon_sym(symbol: Optional[str]) -> str:
    if not symbol:
        return ""
    s = str(symbol).upper().strip().replace("/", "").replace("_", "").replace("-", "").replace(" ", "")
    for suffix in ("PRO", "RAW", "ECN"):
        if len(s) > 6 + len(suffix) and s.endswith(suffix):
            s = s[:-len(suffix)]
    if len(s) > 6 and s[-1] in ("M", "C", "P"):
        s = s[:-1]
    return s


def _norm_tf(tf: Optional[str]) -> str:
    return str(tf or "").lower().strip()


def detect_preset_overrides(settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Single source of truth detecting user edits on top of an active verified preset.

    Golden contract:
    - Untouched preset -> exact preset whitelist & zero override flags (100% 3Y parity).
    - Adding symbols -> relaxes whitelist for added symbols & sets user_symbol_override=True.
    - Adding timeframes -> relaxes whitelist for added TFs & sets user_tf_override=True.
    - Changing strategies -> clears whitelist completely & sets user_strat_override=True.
    - Changing sessions -> sets user_session_override=True.
    - Removing symbols/TFs only -> does NOT expand remaining preset pairs.
    """
    cfg = settings or {}
    pid = cfg.get("preset_id")
    preset = VERIFIED_CENT_PRESETS.get(pid) if pid else None

    cur_syms = list(cfg.get("selected_symbols") or [])
    cur_tfs = list(cfg.get("timeframes") or [])
    cur_strats = list(cfg.get("active_strategies") or [])
    cur_sess = set(cfg.get("active_sessions") or [])
    raw_wl = cfg.get("strategy_pair_whitelist") or {}

    added_symbols: list = []
    added_tfs: list = []
    user_symbol_override = bool(cfg.get("user_symbol_override", False))
    user_tf_override = bool(cfg.get("user_tf_override", False))
    user_strat_override = False
    user_session_override = bool(cfg.get("user_session_override", False))
    user_dynamic_risk_override = bool(cfg.get("user_dynamic_risk_override", False))
    user_risk_cap_override = False

    if preset is not None:
        preset_sym_set = {_norm_canon_sym(s) for s in (preset.get("selected_symbols") or [])}
        preset_tf_set = {_norm_tf(t) for t in (preset.get("timeframes") or [])}
        added_symbols = [s for s in cur_syms if _norm_canon_sym(s) not in preset_sym_set]
        added_tfs = [t for t in cur_tfs if _norm_tf(t) not in preset_tf_set]
        if added_symbols:
            user_symbol_override = True
        if added_tfs:
            user_tf_override = True
        if sorted(cur_strats) != sorted(preset.get("active_strategies") or []):
            user_strat_override = True
        if cur_sess and cur_sess != set(preset.get("active_sessions") or []):
            user_session_override = True
        elif not cur_sess and preset.get("active_sessions"):
            user_session_override = True
        if abs(float(cfg.get("max_dollar_risk", 0.0) or 0.0) - float(preset.get("max_dollar_risk", 0.0) or 0.0)) > 1e-4:
            user_risk_cap_override = True

    effective_use_dynamic_risk = bool(cfg.get("use_dynamic_risk_sizing", False))
    if user_risk_cap_override and not user_dynamic_risk_override:
        effective_use_dynamic_risk = False

    relax_symbol_cap = bool(
        cfg.get("allow_same_tf_trades", False)
        or cfg.get("allow_diff_strat_same_tf", False)
        or (
            preset is not None
            and int(cfg.get("max_active_batches", 1) or 1) > int(preset.get("max_active_batches", 1) or 1)
        )
    )

    if user_strat_override:
        eff_wl: Dict[str, Any] = {}
    elif not raw_wl:
        eff_wl = {}
    else:
        eff_wl = {}
        cur_tfs_norm = [_norm_tf(t) for t in cur_tfs if _norm_tf(t)]
        for sk, pairs in raw_wl.items():
            seen = set()
            merged = []
            for item in (pairs or []):
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    p_sym = str(item[0]).strip()
                    p_tf = _norm_tf(item[1])
                    key = (_norm_canon_sym(p_sym), p_tf)
                    if key not in seen:
                        seen.add(key)
                        merged.append([p_sym, p_tf])
            if added_symbols:
                target_tfs = cur_tfs_norm or sorted({p[1] for p in merged})
                for asym in added_symbols:
                    for tf in target_tfs:
                        key = (_norm_canon_sym(asym), tf)
                        if key not in seen:
                            seen.add(key)
                            merged.append([asym, tf])
            if added_tfs:
                target_syms = cur_syms or sorted({p[0] for p in merged})
                for sym in target_syms:
                    for atf in added_tfs:
                        atf_n = _norm_tf(atf)
                        key = (_norm_canon_sym(sym), atf_n)
                        if key not in seen:
                            seen.add(key)
                            merged.append([sym, atf_n])
            eff_wl[str(sk)] = merged

    return {
        "has_preset": preset is not None,
        "preset_id": pid if preset is not None else None,
        "added_symbols": added_symbols,
        "added_tfs": [_norm_tf(t) for t in added_tfs],
        "user_symbol_override": user_symbol_override,
        "user_tf_override": user_tf_override,
        "user_strat_override": user_strat_override,
        "user_session_override": user_session_override,
        "user_dynamic_risk_override": user_dynamic_risk_override,
        "user_risk_cap_override": user_risk_cap_override,
        "effective_use_dynamic_risk": effective_use_dynamic_risk,
        "relax_symbol_cap": relax_symbol_cap,
        "effective_whitelist": eff_wl,
    }


def clear_preset_lock(settings: Dict[str, Any], reset_b2_be: bool = True) -> Dict[str, Any]:
    """Clear preset pinning when user clicks a strategy quick-select button."""
    prev_pid = settings.get("preset_id")
    prev_preset = VERIFIED_CENT_PRESETS.get(prev_pid) if prev_pid else None
    settings["preset_id"] = None
    settings["strategy_pair_whitelist"] = {}
    settings["symbol_strategy_overrides"] = {}
    settings["user_symbol_override"] = False
    settings["user_tf_override"] = False
    settings["user_session_override"] = False
    settings["user_dynamic_risk_override"] = False
    settings["user_scan_delay_override"] = False
    if reset_b2_be and str(settings.get("breakeven_mode", "")).upper().strip() == "NO_EARLY_BE":
        settings["breakeven_mode"] = "loose" if bool(settings.get("loose_breakeven", False)) else "tight"
    if prev_preset is not None and bool(prev_preset.get("use_dynamic_risk_sizing", False)):
        settings["use_dynamic_risk_sizing"] = False
        settings["dynamic_risk_pct"] = 0.0
        settings["risk_pct_by_strategy"] = {}
    return settings


def apply_verified_cent_preset(
    preset_id: str,
    current_settings: Optional[Dict[str, Any]] = None,
    is_autonomous: bool = False,
) -> Dict[str, Any]:
    """Return a new settings dict with the verified Cent preset applied.

    Never enables autonomous live trading (preserves existing `enabled` state,
    defaulting to False). Deep-copies mutable containers to prevent aliasing.
    """
    if preset_id not in VERIFIED_CENT_PRESETS:
        raise KeyError(f"Unknown preset_id: {preset_id}")
    preset = VERIFIED_CENT_PRESETS[preset_id]
    out = dict(current_settings or {})
    prev_enabled = bool(out.get("enabled", False)) if is_autonomous else False
    out["preset_id"] = preset_id
    out["user_symbol_override"] = False
    out["user_tf_override"] = False
    out["user_session_override"] = False
    out["user_dynamic_risk_override"] = False
    out["user_scan_delay_override"] = False

    for k, v in preset.items():
        if k in ("label", "description"):
            continue
        if isinstance(v, list):
            out[k] = list(v)
        elif isinstance(v, dict):
            out[k] = json.loads(json.dumps(v))
        else:
            out[k] = v

    if is_autonomous:
        out["enabled"] = prev_enabled
        out["manual_selected_symbols"] = list(out["selected_symbols"])
        out["manual_timeframes"] = list(out["timeframes"])
        out["active_strategy_mode"] = out["active_strategies"][0]
    return out


def load_default_presets(path: Optional[str] = None) -> Dict[str, Any]:
    """Load the single-source-of-truth default presets JSON."""
    target = path or DEFAULT_PRESETS_PATH
    with open(target, "r", encoding="utf-8") as f:
        return json.load(f)


def get_autonomous_default_settings(path: Optional[str] = None) -> Dict[str, Any]:
    """Map autonomous_engine section of default_engine_presets.json to AutonomousTraderEngine settings keys."""
    presets = load_default_presets(path)
    auto = presets.get("autonomous_engine", {})
    risk = auto.get("risk_controls", {})
    filters = auto.get("high_probability_filters", {})
    geom = auto.get("geometry_and_targets", {})
    alloc = auto.get("target_volume_allocation_pct", {})

    syms = list(auto.get("selected_symbols", ["XAU/USD", "BTC/USD"]))
    tfs = list(auto.get("selected_timeframes", ["1m", "30m"]))
    strats = list(auto.get("active_strategies", ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"]))
    max_risk_enabled = bool(risk.get("max_dollar_risk_enabled", True))
    max_dollar_risk = float(risk.get("max_dollar_risk_usd", 200.0)) if max_risk_enabled else 0.0

    return {
        "enabled": bool(auto.get("auto_start", False)),
        "selected_symbols": syms,
        "manual_selected_symbols": list(syms),
        "timeframes": tfs,
        "manual_timeframes": list(tfs),
        "use_dynamic_risk_sizing": bool(risk.get("use_dynamic_risk_sizing", False)),
        "risk_pct": float(risk.get("risk_per_trade_pct", 0.60)),
        "micro_risk_pct": float(risk.get("risk_per_trade_pct", 0.60)),
        "risk_pct_by_strategy": dict(risk.get("risk_pct_by_strategy", {})),
        "scan_interval_sec": 15,
        "target_trades_per_symbol": 0,
        "max_active_batches": int(risk.get("max_concurrent_positions", 3)),
        "max_micro_concurrent": int(risk.get("max_micro_concurrent", risk.get("max_concurrent_positions", 3))),
        "max_open_per_symbol": int(risk.get("max_open_trades_per_symbol", 1)),
        "max_dollar_risk": max_dollar_risk,
        "min_pillars_required": 5,
        "batch_lot_size": float(risk.get("batch_lot_size", risk.get("fallback_fixed_lot", 0.03))),
        "allow_same_tf_trades": False,
        "allow_diff_strat_same_tf": True,
        "breakeven_mode": str(geom.get("breakeven_mode", "tight")),
        "active_sessions": ["London Session", "New York Session"],
        "htf_filter_enabled": bool(filters.get("enforce_global_htf_override", False)),
        "recommended_mode": False,
        "active_strategy_mode": strats[0] if strats else "BOOK_1M_PATS_H2L2_SCALPER",
        "active_strategies": strats,
        "strategy_pair_whitelist": dict(auto.get("strategy_pair_whitelist", {})),
        "symbol_strategy_overrides": dict(auto.get("symbol_strategy_overrides", {})),
        "smart_solution_enabled": True,
        "max_daily_loss_pct": float(risk.get("max_daily_loss_pct", 3.0)),
        "enforce_daily_cb_all_strategies": bool(risk.get("enforce_daily_cb_all_strategies", True)),
        "max_consecutive_sl_per_strategy_day": int(risk.get("max_consecutive_sl_per_strategy_day", 3)),
        "commission_per_lot": float(filters.get("commission_per_lot", 0.0)),
        "sl_atr_mult": float(geom.get("sl_atr_multiplier", 1.80)),
        "tp1_atr_mult": float(geom.get("tp1_r_multiple", 0.55)),
        "tp2_rr_mult": float(geom.get("tp2_r_multiple", 1.15)),
        "tp3_rr_mult": float(geom.get("tp3_r_multiple", 2.20)),
        "tp1_booking_pct": float(alloc.get("tp1_pct", 65.0)),
        "tp2_booking_pct": float(alloc.get("tp2_pct", 20.0)),
        "tp3_booking_pct": float(alloc.get("tp3_pct", 15.0)),
        "orb_vol_regime_enabled": bool(filters.get("orb_vol_regime_enabled", True)),
        "orb_vol_regime_mult": float(filters.get("orb_vol_regime_mult", 0.90)),
        "pats_vol_regime_enabled": bool(filters.get("pats_vol_regime_enabled", True)),
        "pats_vol_regime_mult": float(filters.get("pats_vol_regime_mult", 0.90)),
        "pats_min_15m_adx": float(filters.get("pats_min_15m_adx", 20.0)),
        "scalp_exit_mode": str(filters.get("scalp_exit_mode", "PATS_HIGH_WR")),
        "tom_allow_all_assets": bool(filters.get("tom_allow_all_assets", True)),
        "tom_allowed_tfs": list(filters.get("tom_allowed_tfs", ["30m"])),
    }


def get_backtest_default_settings(path: Optional[str] = None) -> Dict[str, Any]:
    """Map backtesting_engine section of default_engine_presets.json to MT5BacktestEngine settings keys."""
    presets = load_default_presets(path)
    bt = presets.get("backtesting_engine", {})
    risk = bt.get("risk_controls", {})
    filters = bt.get("high_probability_filters", {})
    geom = bt.get("geometry_and_targets", {})
    alloc = bt.get("target_volume_allocation_pct", {})

    sim_days = int(bt.get("default_simulation_days", 55))
    now = datetime.now(timezone.utc)
    start_dt = now - timedelta(days=sim_days)

    max_risk_enabled = bool(risk.get("max_dollar_risk_enabled", True))
    max_dollar_risk = float(risk.get("max_dollar_risk_usd", 200.0)) if max_risk_enabled else 0.0

    return {
        "selected_symbols": list(bt.get("selected_symbols", ["XAU/USD", "BTC/USD"])),
        "timeframes": list(bt.get("selected_timeframes", ["1m", "30m"])),
        "active_strategies": list(bt.get("selected_strategies", ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"])),
        "strategy_pair_whitelist": dict(bt.get("strategy_pair_whitelist", {})),
        "symbol_strategy_overrides": dict(bt.get("symbol_strategy_overrides", {})),
        "date_from": start_dt.strftime("%Y-%m-%d"),
        "date_to": now.strftime("%Y-%m-%d"),
        "initial_balance": float(bt.get("initial_balance_usd", 1000.0)),
        "target_trades_per_symbol": 0,
        "scan_delay_mins": 0.25,
        "use_dynamic_risk_sizing": bool(risk.get("use_dynamic_risk_sizing", False)),
        "batch_lot_size": float(risk.get("batch_lot_size", risk.get("fallback_fixed_lot", 0.03))),
        "max_active_batches": int(risk.get("max_concurrent_positions", 3)),
        "max_micro_concurrent": int(risk.get("max_micro_concurrent", risk.get("max_concurrent_positions", 3))),
        "max_open_per_symbol": int(risk.get("max_open_trades_per_symbol", 1)),
        "max_dollar_risk": max_dollar_risk,
        "min_pillars_required": 5,
        "allow_same_tf_trades": False,
        "allow_diff_strat_same_tf": True,
        "breakeven_mode": str(geom.get("breakeven_mode", "tight")),
        "active_sessions": ["London Session", "New York Session"],
        "htf_filter_enabled": bool(filters.get("enforce_global_htf_override", False)),
        "regime_filter_enabled": bool(filters.get("regime_filter_enabled", True)),
        "smart_solution_enabled": True,
        "news_filter_enabled": bool(filters.get("news_blackout_enabled", True)),
        "spread_model": "broker",
        "commission_per_lot": float(filters.get("commission_per_lot", 0.0)),
        "slippage_pips": 0.0,
        "enable_swaps": bool(filters.get("enable_swaps", False)),
        "worst_case_sl_first": bool(filters.get("worst_case_sl_first", True)),
        "sl_atr_mult": float(geom.get("sl_atr_multiplier", 1.80)),
        "tp1_atr_mult": float(geom.get("tp1_r_multiple", 0.55)),
        "tp2_rr_mult": float(geom.get("tp2_r_multiple", 1.15)),
        "tp3_rr_mult": float(geom.get("tp3_r_multiple", 2.20)),
        "tp1_booking_pct": float(alloc.get("tp1_pct", 65.0)),
        "tp2_booking_pct": float(alloc.get("tp2_pct", 20.0)),
        "tp3_booking_pct": float(alloc.get("tp3_pct", 15.0)),
        "max_daily_loss_pct": float(risk.get("max_daily_loss_pct", 3.0)),
        "enforce_daily_cb_all_strategies": bool(risk.get("enforce_daily_cb_all_strategies", True)),
        "max_consecutive_sl_per_strategy_day": int(risk.get("max_consecutive_sl_per_strategy_day", 3)),
        "micro_risk_pct": float(risk.get("risk_per_trade_pct", 0.60)),
        "risk_pct_by_strategy": dict(risk.get("risk_pct_by_strategy", {})),
        "orb_vol_regime_enabled": bool(filters.get("orb_vol_regime_enabled", True)),
        "orb_vol_regime_mult": float(filters.get("orb_vol_regime_mult", 0.90)),
        "pats_vol_regime_enabled": bool(filters.get("pats_vol_regime_enabled", True)),
        "pats_vol_regime_mult": float(filters.get("pats_vol_regime_mult", 0.90)),
        "pats_min_15m_adx": float(filters.get("pats_min_15m_adx", 20.0)),
        "scalp_exit_mode": str(filters.get("scalp_exit_mode", "PATS_HIGH_WR")),
        "tom_allow_all_assets": bool(filters.get("tom_allow_all_assets", True)),
        "tom_allowed_tfs": list(filters.get("tom_allowed_tfs", ["30m"])),
    }


def save_current_as_default_presets(
    auto_settings: Optional[Dict[str, Any]] = None,
    bt_settings: Optional[Dict[str, Any]] = None,
    path: Optional[str] = None,
) -> Dict[str, Any]:
    """Update config/default_engine_presets.json from current autonomous and/or backtest settings."""
    target = path or DEFAULT_PRESETS_PATH
    presets = load_default_presets(target)

    if auto_settings:
        a = presets.setdefault("autonomous_engine", {})
        a["auto_start"] = False  # Safety: never auto-start live trading on boot
        a["active_strategies"] = list(auto_settings.get("active_strategies", a.get("active_strategies", [])))
        a["selected_symbols"] = list(auto_settings.get("selected_symbols", a.get("selected_symbols", [])))
        a["selected_timeframes"] = list(auto_settings.get("timeframes", a.get("selected_timeframes", [])))
        r = a.setdefault("risk_controls", {})
        r["use_dynamic_risk_sizing"] = bool(auto_settings.get("use_dynamic_risk_sizing", False))
        r["risk_per_trade_pct"] = float(auto_settings.get("micro_risk_pct", r.get("risk_per_trade_pct", 0.75)))
        mdr = float(auto_settings.get("max_dollar_risk", 0.0))
        r["max_dollar_risk_enabled"] = mdr > 0.0
        r["max_dollar_risk_usd"] = mdr
        r["fallback_fixed_lot"] = float(auto_settings.get("batch_lot_size", r.get("fallback_fixed_lot", 0.01)))
        r["max_concurrent_positions"] = int(auto_settings.get("max_active_batches", r.get("max_concurrent_positions", 2)))
        r["max_daily_loss_pct"] = float(auto_settings.get("max_daily_loss_pct", r.get("max_daily_loss_pct", 3.0)))
        r["max_consecutive_sl_per_strategy_day"] = int(auto_settings.get("max_consecutive_sl_per_strategy_day", r.get("max_consecutive_sl_per_strategy_day", 3)))
        f = a.setdefault("high_probability_filters", {})
        f["enforce_global_htf_override"] = bool(auto_settings.get("htf_filter_enabled", False))
        g = a.setdefault("geometry_and_targets", {})
        g["sl_atr_multiplier"] = float(auto_settings.get("sl_atr_mult", g.get("sl_atr_multiplier", 1.5)))
        g["tp1_r_multiple"] = float(auto_settings.get("tp1_atr_mult", g.get("tp1_r_multiple", 1.5)))
        g["tp2_r_multiple"] = float(auto_settings.get("tp2_rr_mult", g.get("tp2_r_multiple", 2.5)))
        g["tp3_r_multiple"] = float(auto_settings.get("tp3_rr_mult", g.get("tp3_r_multiple", 3.0)))
        alloc = a.setdefault("target_volume_allocation_pct", {})
        alloc["tp1_pct"] = float(auto_settings.get("tp1_booking_pct", alloc.get("tp1_pct", 60.0)))
        alloc["tp2_pct"] = float(auto_settings.get("tp2_booking_pct", alloc.get("tp2_pct", 40.0)))
        alloc["tp3_pct"] = float(auto_settings.get("tp3_booking_pct", alloc.get("tp3_pct", 0.0)))

    if bt_settings:
        b = presets.setdefault("backtesting_engine", {})
        b["initial_balance_usd"] = float(bt_settings.get("initial_balance", b.get("initial_balance_usd", 1000.0)))
        b["selected_strategies"] = list(bt_settings.get("active_strategies", b.get("selected_strategies", [])))
        b["selected_symbols"] = list(bt_settings.get("selected_symbols", b.get("selected_symbols", [])))
        b["selected_timeframes"] = list(bt_settings.get("timeframes", b.get("selected_timeframes", [])))
        r = b.setdefault("risk_controls", {})
        r["use_dynamic_risk_sizing"] = bool(bt_settings.get("use_dynamic_risk_sizing", False))
        r["risk_per_trade_pct"] = float(bt_settings.get("micro_risk_pct", r.get("risk_per_trade_pct", 0.75)))
        b_mdr = float(bt_settings.get("max_dollar_risk", r.get("max_dollar_risk_usd", 200.0)))
        r["max_dollar_risk_enabled"] = b_mdr > 0.0
        r["max_dollar_risk_usd"] = b_mdr
        r["fallback_fixed_lot"] = float(bt_settings.get("batch_lot_size", r.get("fallback_fixed_lot", 0.03)))
        r["max_concurrent_positions"] = int(bt_settings.get("max_active_batches", r.get("max_concurrent_positions", 2)))
        r["max_daily_loss_pct"] = float(bt_settings.get("max_daily_loss_pct", r.get("max_daily_loss_pct", 3.0)))
        r["max_consecutive_sl_per_strategy_day"] = int(bt_settings.get("max_consecutive_sl_per_strategy_day", r.get("max_consecutive_sl_per_strategy_day", 3)))
        f = b.setdefault("high_probability_filters", {})
        f["enforce_global_htf_override"] = bool(bt_settings.get("htf_filter_enabled", False))
        f["news_blackout_enabled"] = bool(bt_settings.get("news_filter_enabled", True))
        g = b.setdefault("geometry_and_targets", {})
        g["sl_atr_multiplier"] = float(bt_settings.get("sl_atr_mult", g.get("sl_atr_multiplier", 1.5)))
        g["tp1_r_multiple"] = float(bt_settings.get("tp1_atr_mult", g.get("tp1_r_multiple", 1.5)))
        g["tp2_r_multiple"] = float(bt_settings.get("tp2_rr_mult", g.get("tp2_r_multiple", 2.5)))
        g["tp3_r_multiple"] = float(bt_settings.get("tp3_rr_mult", g.get("tp3_r_multiple", 3.0)))
        alloc = b.setdefault("target_volume_allocation_pct", {})
        alloc["tp1_pct"] = float(bt_settings.get("tp1_booking_pct", alloc.get("tp1_pct", 60.0)))
        alloc["tp2_pct"] = float(bt_settings.get("tp2_booking_pct", alloc.get("tp2_pct", 40.0)))
        alloc["tp3_pct"] = float(bt_settings.get("tp3_booking_pct", alloc.get("tp3_pct", 0.0)))

    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(presets, f, indent=2)
    os.replace(tmp, target)
    return presets
