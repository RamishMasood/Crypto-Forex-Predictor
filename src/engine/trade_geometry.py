"""Single source-of-truth UI geometry and leg-allocation helper.

Imported by BOTH MT5BacktestEngine and AutonomousTraderEngine / MT5TradeExecutor
so backtesting and live execution produce bit-for-bit identical SL, TP1, TP2, TP3
prices and multi-leg volume splits matching the user's exact UI settings.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple


def compute_ui_levels(
    action: str,
    entry_price: float,
    atr: float,
    sl_atr_mult: float = 1.00,
    tp1_atr_mult: float = 0.55,
    tp2_rr: float = 1.20,
    tp3_rr: float = 1.50,
    digits: int = 5,
) -> Dict[str, float]:
    """Compute SL, TP1, TP2, TP3 unconditionally from UI multipliers.

    - sl_dist  = abs(sl_atr_mult) * atr
    - tp1_dist = abs(tp1_atr_mult) * atr
    - tp2_dist = abs(tp2_rr) * sl_dist
    - tp3_dist = abs(tp3_rr) * sl_dist
    Enforces monotonic ordering (tp1_dist <= tp2_dist <= tp3_dist) and rounds to `digits`.
    """
    is_buy = "BUY" in str(action or "BUY").upper()
    entry = float(entry_price or 0.0)
    atr_v = abs(float(atr or 0.0))
    sl_m = abs(float(sl_atr_mult if sl_atr_mult is not None else 1.00))
    tp1_m = abs(float(tp1_atr_mult if tp1_atr_mult is not None else 0.55))
    tp2_m = abs(float(tp2_rr if tp2_rr is not None else 1.20))
    tp3_m = abs(float(tp3_rr if tp3_rr is not None else 1.50))

    sl_dist = sl_m * atr_v
    tp1_dist = tp1_m * atr_v
    tp2_dist = tp2_m * sl_dist
    tp3_dist = tp3_m * sl_dist

    # Monotonic TP ordering: TP1 <= TP2 <= TP3 distance
    if tp2_dist < tp1_dist:
        tp2_dist = tp1_dist
    if tp3_dist < tp2_dist:
        tp3_dist = tp2_dist

    d = max(0, int(digits if digits is not None else 5))
    if is_buy:
        sl = round(entry - sl_dist, d)
        tp1 = round(entry + tp1_dist, d)
        tp2 = round(entry + tp2_dist, d)
        tp3 = round(entry + tp3_dist, d)
    else:
        floor_p = entry * 0.001
        sl = round(entry + sl_dist, d)
        tp1 = round(max(floor_p, entry - tp1_dist), d)
        tp2 = round(max(floor_p, entry - tp2_dist), d)
        tp3 = round(max(floor_p, entry - tp3_dist), d)

    return {
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "sl_dist": sl_dist,
        "tp1_dist": tp1_dist,
        "tp2_dist": tp2_dist,
        "tp3_dist": tp3_dist,
        "tp1_rr": (tp1_dist / sl_dist) if sl_dist > 0 else 0.0,
    }


def compute_ui_leg_splits(
    total_lot: float,
    tp1_pct: float = 65.0,
    tp2_pct: float = 20.0,
    tp3_pct: float = 15.0,
    vol_min: float = 0.01,
    vol_step: float = 0.01,
) -> Tuple[float, float, float]:
    """Allocate `total_lot` across up to 3 legs matching user's exact UI percentages.

    - Normalizes non-negative percentages to sum to 100%.
    - If a leg's pct == 0, omits that leg cleanly (returns 0.0).
    - If `total_lot` is too small to fund all active legs at `vol_min`,
      prioritizes TP1 first, then TP2, then TP3 (never drops TP1 or replaces TP1 with TP2).
    """
    v_min = max(0.01, float(vol_min or 0.01))
    v_step = max(0.01, float(vol_step or 0.01))
    tot = max(0.0, float(total_lot or 0.0))

    total_steps = int(math.floor((tot + 1e-9) / v_step))
    min_steps = max(1, int(math.ceil((v_min - 1e-9) / v_step)))
    if total_steps < min_steps:
        return (0.0, 0.0, 0.0)

    p1 = max(0.0, float(tp1_pct if tp1_pct is not None else 0.0))
    p2 = max(0.0, float(tp2_pct if tp2_pct is not None else 0.0))
    p3 = max(0.0, float(tp3_pct if tp3_pct is not None else 0.0))
    p_sum = p1 + p2 + p3
    if p_sum <= 0:
        return (round(total_steps * v_step, 4), 0.0, 0.0)

    pcts = [p1 / p_sum, p2 / p_sum, p3 / p_sum]
    active_idx = [i for i, p in enumerate(pcts) if p > 0.0]

    # Single active leg (e.g., 100/0/0)
    if len(active_idx) == 1:
        res = [0.0, 0.0, 0.0]
        res[active_idx[0]] = round(total_steps * v_step, 4)
        return (res[0], res[1], res[2])

    # Determine how many legs can be funded at >= vol_min, prioritizing TP1 -> TP2 -> TP3
    max_fundable = max(1, total_steps // min_steps)
    funded_idx = active_idx[:max_fundable]
    if len(funded_idx) == 1:
        res = [0.0, 0.0, 0.0]
        res[funded_idx[0]] = round(total_steps * v_step, 4)
        return (res[0], res[1], res[2])

    f_sum = sum(pcts[i] for i in funded_idx)
    norm_f = {i: pcts[i] / f_sum for i in funded_idx}

    # Start each funded leg at min_steps, distribute remaining steps proportionally
    rem_steps = total_steps - (min_steps * len(funded_idx))
    alloc_steps = {i: min_steps for i in funded_idx}
    if rem_steps > 0:
        # Target total steps per leg; add extras via largest-remainder respecting min_steps floor
        raw_extra = {i: max(0.0, norm_f[i] * total_steps - min_steps) for i in funded_idx}
        raw_extra_sum = sum(raw_extra.values())
        if raw_extra_sum > 0:
            exact_extra = {i: (raw_extra[i] / raw_extra_sum) * rem_steps for i in funded_idx}
            floor_extra = {i: int(math.floor(exact_extra[i])) for i in funded_idx}
            leftover = rem_steps - sum(floor_extra.values())
            for i in funded_idx:
                alloc_steps[i] += floor_extra[i]
            # Assign leftover steps to highest fractional remainder (tie-break: TP1 -> TP2 -> TP3)
            order = sorted(funded_idx, key=lambda i: (-(exact_extra[i] - floor_extra[i]), i))
            for k in range(leftover):
                alloc_steps[order[k % len(order)]] += 1
        else:
            alloc_steps[funded_idx[0]] += rem_steps

    res = [0.0, 0.0, 0.0]
    for i in funded_idx:
        res[i] = round(alloc_steps[i] * v_step, 4)
    return (res[0], res[1], res[2])


def format_ui_config_log(settings: Dict[str, Any]) -> str:
    """Concise single-line telemetry proving exact UI settings applied."""
    sl_m = float(settings.get("sl_atr_mult", 1.80) or 1.80)
    tp1_m = float(settings.get("tp1_atr_mult", 0.55) or 0.55)
    tp2_r = float(settings.get("tp2_rr_mult", settings.get("tp2_rr", 1.15)) or 1.15)
    tp3_r = float(settings.get("tp3_rr_mult", settings.get("tp3_rr", 2.20)) or 2.20)
    bk1 = float(settings["tp1_booking_pct"]) if settings.get("tp1_booking_pct") is not None else 65.0
    bk2 = float(settings["tp2_booking_pct"]) if settings.get("tp2_booking_pct") is not None else 20.0
    bk3 = float(settings["tp3_booking_pct"]) if settings.get("tp3_booking_pct") is not None else 15.0
    sess = settings.get("active_sessions") or ["24/7"]
    risk = float(settings.get("max_dollar_risk", 0.0) or 0.0)
    mode = str(settings.get("execution_mode", "NATIVE") or "NATIVE").upper().strip()
    return (
        f"UI_CONFIG_APPLIED: SL={sl_m:.2f}xATR | TP1={tp1_m:.2f}xATR | "
        f"TP2={tp2_r:.2f}R | TP3={tp3_r:.2f}R | Split={bk1:.0f}/{bk2:.0f}/{bk3:.0f} | "
        f"Sessions={sess} | Risk=${risk:.2f} | Mode={mode}"
    )
