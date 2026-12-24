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
    "cent_option1_safest": {
        "label": "🛡️ Preset 1: Cent Safest Core (BTC+XAU 5m VWAP)",
        "description": "3Y S2_STD Verified: VWAP_XAU_5m (74.6% WR, PF 1.46) + VWAP_BTC_5m (71.7% WR, PF 1.21) with 30-min News Guard ON (Post-News Sniper OFF by default)",
        "selected_symbols": ["BTC/USD", "XAU/USD"],
        "timeframes": ["5m"],
        "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"], ["XAU/USD", "5m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
            "XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
        },
        "active_sessions": ["London Session", "New York Session"],
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.55,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 65.0,
        "tp2_booking_pct": 20.0,
        "tp3_booking_pct": 15.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 50.0,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
    "cent_option2_highfreq": {
        "label": "⚡ Preset 2: Cent High-Freq (Portfolio A: + XAU 5m Micro)",
        "description": "3Y S2_STD Portfolio A (1,939T, 70.7% WR, PF 1.21, +$12,471, DD 13.1%): Preset 1 + NEXT_CANDLE_MICRO_3M5M (XAU/USD 5m ONLY)",
        "selected_symbols": ["BTC/USD", "XAU/USD"],
        "timeframes": ["5m"],
        "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT", "NEXT_CANDLE_MICRO_3M5M"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"], ["XAU/USD", "5m"]],
            "NEXT_CANDLE_MICRO_3M5M": [["XAU/USD", "5m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
            "XAU/USD::M5_VWAP_PULLBACK_M1_LIMIT": dict(_VERIFIED_VWAP_V2_OVERRIDE),
        },
        "active_sessions": ["London Session", "New York Session"],
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.55,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 65.0,
        "tp2_booking_pct": 20.0,
        "tp3_booking_pct": 15.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 50.0,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
    "swarm_raw_dual_regime": {
        "label": "🌐 Swarm Raw Spread Dual-Regime (BTC+XAU 15m)",
        "description": "3Y S3_RAW Gatekeeper Audited (1,381T, 68.9% WR, PF 1.33, +$13,709, DD 7.33%, 3/3 positive yrs): SWARM_PDH_PDL_LIQ_RECLAIM v3 (BTC 15m) + SWARM_GOLD_SESSION_PULLBACK_LIMIT (XAU 15m). TOM_HOUGAARD OFF.",
        "selected_symbols": ["BTC/USD", "XAU/USD"],
        "timeframes": ["15m"],
        "active_strategies": ["SWARM_PDH_PDL_LIQ_RECLAIM", "SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "SWARM_PDH_PDL_LIQ_RECLAIM": [["BTC/USD", "15m"]],
            "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
        },
        "symbol_strategy_overrides": {
            "BTC/USD::SWARM_PDH_PDL_LIQ_RECLAIM": {
                "wick_min_ratio": 0.55,
                "tp1_rr_mult": 0.60,
                "tp1_pct": 100.0,
            },
        },
        "active_sessions": ["24/7 (Any Session)"],
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.60,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 100.0,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
    "swarm_cent_gold_core": {
        "label": "🥇 Swarm Standard/Cent Gold Core (XAU 15m)",
        "description": "3Y S2_STD & S3_RAW Gatekeeper Audited (S2: 491T, 66.2% WR, PF 1.29, +$4,421, DD 8.35%, Blind Y3 PF 1.42!): SWARM_GOLD_SESSION_PULLBACK_LIMIT (XAU 15m). TOM_HOUGAARD OFF.",
        "selected_symbols": ["XAU/USD"],
        "timeframes": ["15m"],
        "active_strategies": ["SWARM_GOLD_SESSION_PULLBACK_LIMIT"],
        "isolated_news_sniper_enabled": False,
        "strategy_pair_whitelist": {
            "SWARM_GOLD_SESSION_PULLBACK_LIMIT": [["XAU/USD", "15m"]],
        },
        "symbol_strategy_overrides": {},
        "active_sessions": ["London Session", "New York Session"],
        "sl_atr_mult": 1.00,
        "tp1_atr_mult": 0.65,
        "tp2_rr_mult": 1.20,
        "tp3_rr_mult": 1.50,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "use_dynamic_risk_sizing": False,
        "max_dollar_risk": 50.0,
        "max_open_per_symbol": 1,
        "max_daily_loss_pct": 3.0,
        "max_consecutive_sl_per_strategy_day": 3,
        "news_filter_enabled": True,
        "worst_case_sl_first": True,
        "breakeven_mode": "tight",
        "tom_allow_all_assets": False,
    },
}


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
