"""
Per-Strategy Daily Consecutive Stop-Loss Lockout Guardrail
===========================================================
Shared single-source-of-truth logic used identically by both:
  - ``MT5BacktestEngine`` (``src/engine/backtest_engine.py``)
  - ``AutonomousTraderEngine`` (``src/engine/autonomous_manager.py``)

Counting & Reset Invariants:
1. One closed batch = one event (never counts sub-tickets individually).
2. A Stop-Loss loss (``pnl < 0`` with an SL exit reason, excluding neutral BE
   and non-SL ``TIME_STOP`` exits) increments ``streaks[strategy_key]`` by 1.
3. Any winning close (``pnl > 0``, including TP, TP1, or profitable TIME_STOP)
   resets ``streaks[strategy_key]`` to 0 (for subsequent trades; an already
   locked strategy stays locked for the remainder of that UTC day).
4. Neutral / BE closes (``pnl == 0`` or ``BREAKEVEN``) and losing non-SL
   ``TIME_STOP`` / ``END_OF_TEST_PERIOD`` closes return ``"NEUTRAL"`` and do
   NOT increment the SL counter.
5. Rollover to a new UTC calendar day (``YYYY-MM-DD``) clears all streaks
   and unlocks all strategies automatically.
"""

from typing import Any, Dict, List, Set, Tuple


def classify_batch_sl_lockout_outcome(batch: Dict[str, Any]) -> str:
    """
    Classify a single closed trade/batch into ``"RESET"``, ``"SL"``, or ``"NEUTRAL"``.

    Strict Direct-SL-Only Rule:
    - Check ``tp1_hit`` FIRST (``tp1_hit == True``, ``tp1_hit_count > 0``, or any
      TP1/TP2/TP3 exit/status token). Once TP1 has been reached, ALWAYS return
      ``"RESET"`` — even if TP2/TP3 runners later close at breakeven, Smart
      Breathing-Room SL, or trailing SL, and even if runner slippage/fees make
      remaining tickets or net PnL <= 0.
    - Increment SL streak (``"SL"``) ONLY when TP1 was NEVER hit (pure direct SL).
    """
    pnl = float(batch.get("profit", batch.get("pnl", batch.get("realized_pnl", 0.0))) or 0.0)
    reason_u = str(batch.get("exit_reason") or "").upper().strip()
    status_u = str(batch.get("status") or "").upper().strip()
    try:
        tp1_count = int(batch.get("tp1_hit_count", 0) or 0)
    except Exception:
        tp1_count = 0
    tp1_hit = bool(
        batch.get("tp1_hit", False)
        or batch.get("tp2_hit", False)
        or tp1_count > 0
        or any(tok in reason_u for tok in ("TP1", "TP2", "TP3"))
        or ("TP1" in status_u)
    )

    # 1. Strict Direct-SL-Only guard: ANY trade that hit TP1 ALWAYS resets SL streak
    if tp1_hit:
        return "RESET"

    # 2. Neutral / BE exits or dust BE (with zero TPs hit) never count as SL
    is_explicit_be = ("BREAKEVEN" in reason_u) or ("BE_EXIT" in reason_u) or (status_u == "BREAKEVEN" and not reason_u)
    if is_explicit_be:
        if pnl > 0.05:
            return "RESET"
        return "NEUTRAL"

    # 3. Winning close (e.g., profitable TIME_STOP) resets consecutive SL streak
    if pnl > 0.0:
        return "RESET"

    # 4. Losing non-SL exits must NOT falsely increment the SL counter
    if any(tok in reason_u for tok in ("TIME_STOP", "END_OF_TEST", "USER_STOPPED", "STALE", "MANUAL", "PARTIAL_LOSS")):
        return "NEUTRAL"

    # 5. Pure direct Stop-Loss (TP1 was NEVER hit)
    has_sl_reason = ("SL" in reason_u) or ("STOP_LOSS" in reason_u)
    legacy_untagged_sl = (not reason_u) and (status_u == "LOSS")
    if pnl < 0.0 and (has_sl_reason or legacy_untagged_sl):
        return "SL"

    return "NEUTRAL"


def compute_daily_strategy_sl_state(
    closed_batches: List[Dict[str, Any]],
    utc_day: str,
    max_consecutive_sl: int = 3,
    persisted_lockout: Dict[str, Any] = None,
) -> Tuple[Dict[str, int], Set[str]]:
    """
    Compute per-strategy consecutive SL streaks and locked strategies for ``utc_day``
    (``YYYY-MM-DD``) chronologically from closed batches, reconciled with
    same-day ``persisted_lockout`` state (if ``persisted_lockout['utc_day'] == utc_day``).
    """
    streaks: Dict[str, int] = {}
    locked: Set[str] = set()
    limit = int(max_consecutive_sl or 0)
    if limit <= 0:
        return streaks, locked

    seen_ids = set()
    day_batches: List[Dict[str, Any]] = []
    for b in closed_batches or []:
        if not isinstance(b, dict):
            continue
        bid = b.get("batch_id")
        if bid is not None:
            bid_key = str(bid)
            if bid_key in seen_ids:
                continue
            seen_ids.add(bid_key)
        c_at = str(b.get("closed_at") or b.get("closed_time") or b.get("close_time") or "")
        if c_at.startswith(utc_day):
            day_batches.append(b)

    # Sort oldest -> newest chronologically
    day_batches.sort(key=lambda x: (str(x.get("closed_at") or ""), str(x.get("executed_at") or "")))

    for b in day_batches:
        sk = str(b.get("strategy_used") or "DEFAULT").strip() or "DEFAULT"
        outcome = classify_batch_sl_lockout_outcome(b)
        if outcome == "SL":
            streaks[sk] = streaks.get(sk, 0) + 1
            if streaks[sk] >= limit:
                locked.add(sk)
        elif outcome == "RESET":
            streaks[sk] = 0

    # Reconcile persisted same-day lockout state (e.g., if closed_batches history capped at 200 or restarted)
    if isinstance(persisted_lockout, dict) and str(persisted_lockout.get("utc_day") or "") == utc_day:
        p_streaks = persisted_lockout.get("streaks") or {}
        p_locked = persisted_lockout.get("locked_strategies") or []
        for sk_l in p_locked:
            locked.add(str(sk_l))
        for sk_s, p_val in p_streaks.items():
            if str(sk_s) not in streaks:
                try:
                    v = int(p_val or 0)
                    if v > 0:
                        streaks[str(sk_s)] = v
                        if v >= limit:
                            locked.add(str(sk_s))
                except Exception:
                    pass

    return streaks, locked
