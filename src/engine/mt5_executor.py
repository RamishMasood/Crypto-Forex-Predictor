"""
MetaTrader 5 (Exness) Automated Trade Execution & Multi-Target Position Manager.
Provides institutional-grade order routing:
  - Exact lot size calculation based on balance, stop distance, contract size, and broker tick rules.
  - Multi-target order splitting (TP1, TP2, TP3) with native broker server take-profits.
  - Automated Breakeven (BE) shifting upon TP1 fulfillment.
  - Live open position tracking, PnL monitoring, and history reporting.
"""

import os
import math
import time
import pandas as pd
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone, timedelta

class MT5TradeExecutor:
    """
    Handles live order execution, risk-based lot sizing, multi-target scaling,
    and position tracking directly on MetaTrader 5 (Exness).
    """
    MAGIC_NUMBER = 999888  # Unique identifier for Quant Terminal trades

    def __init__(self):
        self._ensure_connection()

    def _ensure_connection(self) -> bool:
        try:
            import MetaTrader5 as mt5
            term_info = mt5.terminal_info()
            if term_info is not None and getattr(term_info, 'connected', False):
                return True
            exness_path = r"C:\Program Files\MetaTrader 5 EXNESS\terminal64.exe"
            default_path = r"C:\Program Files\MetaTrader 5\terminal64.exe"
            path = exness_path if os.path.exists(exness_path) else default_path
            if os.path.exists(path):
                ok = mt5.initialize(path=path)
            else:
                ok = mt5.initialize()
            return bool(ok)
        except Exception:
            return False

    def get_symbol_trade_specs(self, broker_symbol: str) -> Optional[Dict[str, Any]]:
        """
        Fetch contract size, volume limits, point value, digits, and filling modes.
        """
        if not self._ensure_connection():
            return None
        try:
            import MetaTrader5 as mt5
            s_info = mt5.symbol_info(broker_symbol)
            if s_info is None:
                mt5.symbol_select(broker_symbol, True)
                s_info = mt5.symbol_info(broker_symbol)
                if s_info is None:
                    return None

            raw_v_min = float(s_info.volume_min) if s_info.volume_min is not None else 0.01
            raw_v_max = float(s_info.volume_max) if s_info.volume_max is not None else 100.0
            raw_v_step = float(s_info.volume_step) if s_info.volume_step is not None else 0.01

            # MT5 returns 1e-08 or 0.0 for untradeable/uninitialized symbols
            vol_min = raw_v_min if raw_v_min >= 0.01 else 0.01
            vol_step = raw_v_step if raw_v_step >= 0.01 else 0.01
            vol_max = raw_v_max if raw_v_max >= vol_min else max(100.0, vol_min)

            raw_stop_level = int(getattr(s_info, 'trade_stops_level', 0) or 0)
            spread_pts     = int(s_info.spread)
            point_val      = float(s_info.point)
            # Effective minimum stop distance = max(broker stop_level, spread) in price units
            # This prevents "Invalid stops (Code: 10016)" caused by SL/TP being inside the spread
            effective_min_stops_pts = max(raw_stop_level, spread_pts, 1)
            min_stop_distance_price = round(effective_min_stops_pts * point_val, int(s_info.digits) + 2)

            return {
                'symbol': broker_symbol,
                'digits': int(s_info.digits),
                'point': point_val,
                'contract_size': float(s_info.trade_contract_size if s_info.trade_contract_size > 0 else 100000.0),
                'volume_min': vol_min,
                'volume_max': vol_max,
                'volume_step': vol_step,
                'trade_tick_value': float(s_info.trade_tick_value if s_info.trade_tick_value > 0 else 1.0),
                'trade_tick_size': float(s_info.trade_tick_size if s_info.trade_tick_size > 0 else point_val),
                'spread': spread_pts,
                'stop_level_pts': raw_stop_level,
                'min_stop_distance_price': min_stop_distance_price,
                'filling_mode': int(s_info.filling_mode),
                'currency': getattr(s_info, 'currency_profit', 'USD')
            }
        except Exception:
            return None

    def get_symbol_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Resolve an abstract pair (e.g. 'XAU/USD') to its Exness symbol and return live trade specs (spread, point, etc.)."""
        try:
            from ..data.forex_feeds import MT5ExnessProvider
            broker_sym = MT5ExnessProvider().get_exness_symbol(symbol) or symbol.replace('/', '').upper()
        except Exception:
            broker_sym = symbol.replace('/', '').upper()
        specs = self.get_symbol_trade_specs(broker_sym)
        if specs is None and not broker_sym.endswith(('m', 'c')):
            specs = self.get_symbol_trade_specs(broker_sym + 'm') or self.get_symbol_trade_specs(broker_sym + 'c')
        return specs

    @staticmethod
    def compute_safe_partial_close_lots(
        total_lots: float,
        tp1_ratio: float = 0.60,
        volume_min: float = 0.01,
        volume_step: float = 0.01,
    ) -> Tuple[float, float, bool]:
        """
        Prevents MT5 TRADE_RETCODE_INVALID_VOLUME (10014) on small/Cent accounts.
        If tp1_close_lot < volume_min OR remaining_lot < volume_min (e.g. 0.01 lot),
        falls back to 100% close at TP1 (is_partial=False).
        Returns: (tp1_close_lot, remaining_lot, is_partial)
        """
        tot = round(float(total_lots), 4)
        vmin = max(1e-4, float(volume_min or 0.01))
        vstep = max(1e-4, float(volume_step or 0.01))
        if tot < round(2.0 * vmin, 4):
            return tot, 0.0, False
        raw_tp1 = tot * float(tp1_ratio)
        steps1 = int(round(raw_tp1 / vstep))
        tp1_lot = round(steps1 * vstep, 4)
        rem_lot = round(tot - tp1_lot, 4)
        if tp1_lot < vmin or rem_lot < vmin:
            return tot, 0.0, False
        return tp1_lot, rem_lot, True

    def calculate_lot_and_risk(
        self,
        broker_symbol: str,
        entry_price: float,
        stop_loss_price: float,
        balance_usd: float,
        risk_pct: float = 1.5,
        tp1_pct: float = 50.0,
        tp2_pct: float = 30.0,
        tp3_pct: float = 20.0,
        tp1_price: Optional[float] = None,
        tp2_price: Optional[float] = None,
        tp3_price: Optional[float] = None,
        custom_lots: Optional[Dict[str, float]] = None,
        total_volume_lots: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Calculates exact volume (lots), risk in dollars, risk in %, margin required,
        splits volume across TP1, TP2, and TP3 according to broker constraints (or direct custom lots / total volume override),
        and computes expected reward in dollars ($) for each target.
        """
        specs = self.get_symbol_trade_specs(broker_symbol)
        if not specs:
            # Fallback when MT5 IPC is disconnected or terminal is offline
            upper_bsym = broker_symbol.upper()
            is_gold = 'XAU' in upper_bsym or 'GOLD' in upper_bsym
            is_btc = 'BTC' in upper_bsym
            is_eth = 'ETH' in upper_bsym
            is_idx = any(k in upper_bsym for k in ('USTEC', 'US30', 'US500', 'NAS100', 'US100', 'DJ30'))
            is_cent = broker_symbol.lower().endswith('c')

            if is_gold:
                contract_size = 1.0 if is_cent else 100.0
                point_val = 0.01
                digits_val = 2
            elif is_btc or is_eth or is_idx:
                contract_size = 1.0
                point_val = 0.1 if 'US30' in upper_bsym else 0.01
                digits_val = 1 if 'US30' in upper_bsym else 2
            else:
                contract_size = 1000.0 if is_cent else 100000.0
                point_val = 0.0001
                digits_val = 5

            specs = {
                'contract_size': contract_size,
                'volume_min': 0.01,
                'volume_step': 0.01,
                'volume_max': 100.0,
                'point': point_val,
                'digits': digits_val,
                'trade_tick_size': point_val,
                'trade_tick_value': point_val * contract_size,
            }

        sl_distance = abs(entry_price - stop_loss_price)
        if sl_distance <= 0 or entry_price <= 0:
            return {'error': 'Invalid entry or stop loss price'}

        target_risk_usd = balance_usd * (risk_pct / 100.0)
        contract_size = specs['contract_size']
        vol_min = float(specs.get('volume_min', 0.01))
        if vol_min < 0.01:
            vol_min = 0.01
        vol_step = float(specs.get('volume_step', 0.01))
        if vol_step < 0.01:
            vol_step = 0.01
        vol_max = float(specs.get('volume_max', 100.0))
        if vol_max < vol_min:
            vol_max = max(100.0, vol_min)

        # Risk per 1.0 standard lot in USD:
        # Use broker's official order_calc_profit if MT5 is available, with tick formula fallback.
        # This handles cross-currency crypto/forex pairs (e.g. ETH/BTC where profit is in BTC, not USD)
        # without blowing up the lot size to 99.99!
        risk_per_one_lot = None
        try:
            import MetaTrader5 as mt5
            calc_val = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, broker_symbol, 1.0, entry_price, stop_loss_price)
            if calc_val is not None and abs(float(calc_val)) > 0:
                risk_per_one_lot = abs(float(calc_val))
        except Exception:
            pass

        if risk_per_one_lot is None or risk_per_one_lot <= 0:
            tick_size = float(specs.get('trade_tick_size') or specs.get('point', 0.0001))
            tick_val = float(specs.get('trade_tick_value') or 1.0)
            if tick_size > 0 and tick_val > 0:
                risk_per_one_lot = (sl_distance / tick_size) * tick_val
            else:
                risk_per_one_lot = sl_distance * contract_size

        if risk_per_one_lot <= 0:
            return {'error': 'Cannot calculate risk per lot'}

        # Minimum required balance to afford this stop loss at minimum lot
        min_lot_risk_usd = vol_min * risk_per_one_lot

        if custom_lots and any(custom_lots.values()):
            # Direct manual lots specified by user for each TP
            l1 = max(0.0, round(custom_lots.get('tp1_lots', 0.0), 2))
            l2 = max(0.0, round(custom_lots.get('tp2_lots', 0.0), 2))
            l3 = max(0.0, round(custom_lots.get('tp3_lots', 0.0), 2))
            
            # Clamp to volume step
            lot1 = round(round(l1 / vol_step) * vol_step, 4)
            lot2 = round(round(l2 / vol_step) * vol_step, 4)
            lot3 = round(round(l3 / vol_step) * vol_step, 4)

            total_lots = round(lot1 + lot2 + lot3, 4)
            if total_lots < vol_min:
                total_lots = vol_min
                lot1 = vol_min
                lot2 = 0.0
                lot3 = 0.0

            actual_risk_usd = total_lots * risk_per_one_lot
            actual_risk_pct = (actual_risk_usd / balance_usd * 100.0) if balance_usd > 0 else 0.0

            tp1_pct = round((lot1 / total_lots * 100.0), 1) if total_lots > 0 else 0.0
            tp2_pct = round((lot2 / total_lots * 100.0), 1) if total_lots > 0 else 0.0
            tp3_pct = round((lot3 / total_lots * 100.0), 1) if total_lots > 0 else 0.0
        else:
            auto_adjusted_min = False
            if total_volume_lots is not None and total_volume_lots > 0:
                if total_volume_lots < vol_min:
                    auto_adjusted_min = True
                    total_lots = vol_min
                else:
                    # Floor strictly to broker volume_step so scaled lots never exceed a risk cap or break step rules
                    steps = math.floor((float(total_volume_lots) + 1e-9) / vol_step)
                    total_lots = max(vol_min, min(vol_max, steps * vol_step))
                total_lots = round(total_lots, 4)
            else:
                raw_lots = target_risk_usd / risk_per_one_lot
                steps = round(raw_lots / vol_step)
                total_lots = max(vol_min, min(vol_max, steps * vol_step))
                total_lots = round(total_lots, 4)

            # Recalculate actual risk with rounded lots
            actual_risk_usd = total_lots * risk_per_one_lot
            actual_risk_pct = (actual_risk_usd / balance_usd * 100.0) if balance_usd > 0 else risk_pct

            # Target volume allocation across TP1 / TP2 / TP3 (matching BacktestEngine parity)
            norm_sum = (tp1_pct + tp2_pct + tp3_pct) if (tp1_pct + tp2_pct + tp3_pct) > 0 else 100.0
            p1_ratio = max(0.0, tp1_pct) / norm_sum
            p2_ratio = max(0.0, tp2_pct) / norm_sum
            p3_ratio = max(0.0, tp3_pct) / norm_sum

            if p1_ratio >= 0.999 and p2_ratio <= 0.001 and p3_ratio <= 0.001:
                lot1, lot2, lot3 = round(total_lots, 4), 0.0, 0.0
            elif p2_ratio >= 0.999 and p1_ratio <= 0.001 and p3_ratio <= 0.001:
                lot1, lot2, lot3 = 0.0, round(total_lots, 4), 0.0
            elif p3_ratio >= 0.999 and p1_ratio <= 0.001 and p2_ratio <= 0.001:
                lot1, lot2, lot3 = 0.0, 0.0, round(total_lots, 4)
            elif abs(total_lots - round(vol_min, 4)) < 1e-5 or total_lots < round(2 * vol_min, 4):
                if p1_ratio >= p2_ratio and p1_ratio >= p3_ratio:
                    lot1, lot2, lot3 = round(total_lots, 4), 0.0, 0.0
                elif p2_ratio >= p3_ratio:
                    lot1, lot2, lot3 = 0.0, round(total_lots, 4), 0.0
                else:
                    lot1, lot2, lot3 = 0.0, 0.0, round(total_lots, 4)
            elif abs(total_lots - round(2 * vol_min, 4)) < 1e-5:
                if p1_ratio <= 0.001:
                    lot1, lot2, lot3 = 0.0, round(vol_min, 4), round(vol_min, 4)
                elif p2_ratio <= 0.001:
                    lot1, lot2, lot3 = round(vol_min, 4), 0.0, round(vol_min, 4)
                else:
                    lot1, lot2, lot3 = round(vol_min, 4), round(vol_min, 4), 0.0
            elif abs(total_lots - round(3 * vol_min, 4)) < 1e-5:
                if p1_ratio <= 0.001:
                    if p2_ratio >= 0.55:
                        lot1, lot2, lot3 = 0.0, round(2 * vol_min, 4), round(vol_min, 4)
                    else:
                        lot1, lot2, lot3 = 0.0, round(vol_min, 4), round(2 * vol_min, 4)
                elif p2_ratio <= 0.001:
                    if p1_ratio >= 0.55:
                        lot1, lot2, lot3 = round(2 * vol_min, 4), 0.0, round(vol_min, 4)
                    else:
                        lot1, lot2, lot3 = round(vol_min, 4), 0.0, round(2 * vol_min, 4)
                elif p3_ratio < 0.15:
                    if p2_ratio >= 0.55:
                        lot1, lot2, lot3 = round(vol_min, 4), round(2 * vol_min, 4), 0.0
                    else:
                        lot1, lot2, lot3 = round(2 * vol_min, 4), round(vol_min, 4), 0.0
                else:
                    lot1, lot2, lot3 = round(vol_min, 4), round(vol_min, 4), round(vol_min, 4)
            elif total_lots > round(3 * vol_min, 4):
                total_steps = int(round(total_lots / vol_step))
                min_step = max(1, int(round(vol_min / vol_step)))

                if p1_ratio <= 0.001:
                    lot1 = 0.0
                else:
                    other_active = (1 if p2_ratio > 0.001 else 0) + (1 if p3_ratio > 0.001 else 0)
                    max_steps1 = max(min_step, total_steps - other_active * min_step)
                    raw_steps1 = int(round(total_steps * p1_ratio))
                    steps1 = max(min_step, min(max_steps1, raw_steps1))
                    lot1 = round(steps1 * vol_step, 4)

                remaining = round(total_lots - lot1, 4)
                rem_steps = max(0, int(round(remaining / vol_step)))
                if rem_steps == 0:
                    lot2, lot3 = 0.0, 0.0
                elif p3_ratio <= 0.001:
                    lot2, lot3 = remaining, 0.0
                elif p2_ratio <= 0.001:
                    lot2, lot3 = 0.0, remaining
                else:
                    p2_of_rem = p2_ratio / (p2_ratio + p3_ratio) if (p2_ratio + p3_ratio) > 0 else 0.60
                    max_steps2 = max(min_step, rem_steps - min_step)
                    raw_steps2 = int(round(rem_steps * p2_of_rem))
                    steps2 = max(min_step, min(max_steps2, raw_steps2))
                    lot2 = round(steps2 * vol_step, 4)
                    lot3 = round(remaining - lot2, 4)
            else:
                lot1 = round(total_lots, 4)
                lot2 = 0.0
                lot3 = 0.0

            tp1_pct = round((lot1 / total_lots * 100.0), 1) if total_lots > 0 else 0.0
            tp2_pct = round((lot2 / total_lots * 100.0), 1) if total_lots > 0 else 0.0
            tp3_pct = round((lot3 / total_lots * 100.0), 1) if total_lots > 0 else 0.0

        # Compute dollar reward ($) for each TP level accurately
        single_mode = (lot2 <= 0.0 and lot3 <= 0.0)
        effective_tp1 = tp2_price if (single_mode and tp2_price is not None) else tp1_price
        tp1_dist = abs(effective_tp1 - entry_price) if effective_tp1 is not None else 0.0
        tp2_dist = abs(tp2_price - entry_price) if tp2_price is not None else 0.0
        tp3_dist = abs(tp3_price - entry_price) if tp3_price is not None else 0.0

        unit_reward_per_price = (risk_per_one_lot / sl_distance) if sl_distance > 0 else contract_size
        tp1_reward_usd = round(lot1 * tp1_dist * unit_reward_per_price, 2)
        tp2_reward_usd = round(lot2 * tp2_dist * unit_reward_per_price, 2)
        tp3_reward_usd = round(lot3 * tp3_dist * unit_reward_per_price, 2)
        total_reward_usd = round(tp1_reward_usd + tp2_reward_usd + tp3_reward_usd, 2)

        return {
            'symbol': broker_symbol,
            'balance_usd': balance_usd,
            'target_risk_pct': risk_pct,
            'target_risk_usd': round(target_risk_usd, 2),
            'actual_risk_usd': round(actual_risk_usd, 2),
            'actual_risk_pct': round(actual_risk_pct, 2),
            'total_lots': total_lots,
            'tp1_pct': tp1_pct,
            'tp2_pct': tp2_pct,
            'tp3_pct': tp3_pct,
            'auto_adjusted_min': auto_adjusted_min if 'auto_adjusted_min' in locals() else False,
            'vol_min': round(vol_min, 4),
            'vol_step': round(vol_step, 4),
            'min_lot_risk_usd': round(min_lot_risk_usd, 2),
            'lot_split': {
                'tp1_lots': lot1,
                'tp2_lots': lot2,
                'tp3_lots': lot3,
                'tp1_pct': tp1_pct,
                'tp2_pct': tp2_pct,
                'tp3_pct': tp3_pct,
                'tp1_reward_usd': tp1_reward_usd,
                'tp2_reward_usd': tp2_reward_usd,
                'tp3_reward_usd': tp3_reward_usd,
                'total_reward_usd': total_reward_usd
            },
            'tp1_reward_usd': tp1_reward_usd,
            'tp2_reward_usd': tp2_reward_usd,
            'tp3_reward_usd': tp3_reward_usd,
            'total_reward_usd': total_reward_usd,
            'contract_size': contract_size,
            'volume_min': vol_min,
            'sl_distance': sl_distance,
            'sl_distance_pct': round((sl_distance / entry_price) * 100.0, 3)
        }

    def execute_multi_target_trade(
        self,
        broker_symbol: str,
        action: str,  # 'BUY' or 'SELL'
        sl_price: float,
        tp1_price: float,
        tp2_price: float,
        tp3_price: float,
        lot_split: Dict[str, float],
        deviation_points: int = 20,
        timeframe: str = '15m',
        strategy_tag: str = 'DEFAULT',
        custom_magic: Optional[int] = None,
        custom_comment_prefix: Optional[str] = None,
        entry_type: str = 'MARKET',
        limit_price: Optional[float] = None,
        limit_expiry_minutes: Optional[int] = None,
        stop_price: Optional[float] = None,
        max_open_per_symbol: Optional[int] = None,
        min_sl_spread_mult: float = 0.0,
        preserve_single_tp1: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes multi-target orders on Exness MT5:
          - Submits child orders for each non-zero TP lot.
          - Configures exact SL and TP directly with the broker.
        """
        if not self._ensure_connection():
            return {'success': False, 'error': 'MetaTrader 5 terminal not connected'}

        try:
            import MetaTrader5 as mt5

            term_info = mt5.terminal_info()
            if term_info and not term_info.trade_allowed:
                return {
                    'success': False,
                    'error': 'Algo/AutoTrading is disabled in your MetaTrader 5 terminal. Please click the "Algo Trading" (AutoTrading) button on your MT5 top toolbar or press Ctrl+E / Tools -> Options -> Expert Advisors -> check "Allow Algo Trading". (Code: 10027)'
                }

            specs = self.get_symbol_trade_specs(broker_symbol)
            if not specs:
                return {'success': False, 'error': f'Symbol specs unavailable for {broker_symbol}'}

            digits = specs['digits']
            order_type = mt5.ORDER_TYPE_BUY if 'BUY' in action.upper() else mt5.ORDER_TYPE_SELL
            is_buy = (order_type == mt5.ORDER_TYPE_BUY)

            tick = mt5.symbol_info_tick(broker_symbol)
            if tick is None:
                return {'success': False, 'error': f'Cannot get live tick for {broker_symbol}'}

            # ── Live MT5 Open Position / Pending Order Duplicate Guard ──────────
            target_magic = custom_magic if custom_magic is not None else self.MAGIC_NUMBER
            if max_open_per_symbol is not None and int(max_open_per_symbol) > 0:
                try:
                    live_pos = mt5.positions_get(symbol=broker_symbol) or []
                    live_ord = mt5.orders_get(symbol=broker_symbol) or []
                    bot_pos_batches = set()
                    for _p in live_pos:
                        if int(getattr(_p, 'magic', -1) or -1) == int(target_magic):
                            _c = str(getattr(_p, 'comment', '') or '')
                            _parts = _c.split('_')
                            _bid = _parts[1] if len(_parts) >= 2 and _parts[0] in ('QS', 'AX', 'APEX') else str(getattr(_p, 'ticket', ''))
                            bot_pos_batches.add(_bid)
                    for _o in live_ord:
                        if int(getattr(_o, 'magic', -1) or -1) == int(target_magic):
                            _c = str(getattr(_o, 'comment', '') or '')
                            _parts = _c.split('_')
                            _bid = _parts[1] if len(_parts) >= 2 and _parts[0] in ('QS', 'AX', 'APEX') else str(getattr(_o, 'ticket', ''))
                            bot_pos_batches.add(_bid)
                    if len(bot_pos_batches) >= int(max_open_per_symbol):
                        return {
                            'success': False,
                            'blocked_reason': 'BLOCKED_DUPLICATE_OR_MAX_OPEN',
                            'error': f'BLOCKED_DUPLICATE_OR_MAX_OPEN: {broker_symbol} already has {len(bot_pos_batches)} active/pending bot batch(es) ({sorted(bot_pos_batches)}).'
                        }
                except Exception:
                    pass

            # Get current market price for validation
            current_market_price = tick.ask if is_buy else tick.bid

            # ── Minimum SL Floor (prevents razor-thin SL slippage blowups) ───────
            _etype_floor = str(entry_type or 'MARKET').upper().strip()
            _sl_anchor_p = float(limit_price) if (_etype_floor == 'LIMIT' and limit_price is not None and float(limit_price) > 0) else float(current_market_price)
            sl_raw_check = abs(_sl_anchor_p - float(sl_price))
            live_spread_est = max(0.0, float(getattr(tick, 'ask', 0.0) or 0.0) - float(getattr(tick, 'bid', 0.0) or 0.0))
            if min_sl_spread_mult > 0 and live_spread_est > 0:
                min_floor = float(min_sl_spread_mult) * live_spread_est
                if sl_raw_check < min_floor:
                    return {
                        'success': False,
                        'blocked_reason': 'SL_BELOW_MIN_SPREAD_FLOOR',
                        'error': f'SL_BELOW_MIN_SPREAD_FLOOR: SL dist {sl_raw_check:.5f} < {min_sl_spread_mult:.1f}x spread ({min_floor:.5f}) on {broker_symbol}.'
                    }

            # ── Minimum Stop Distance Guard ─────────────────────────────────────
            # Prevents "Invalid stops (Code: 10016)": SL/TP must be at least
            # max(broker stop_level, spread) away from current market price.
            min_dist = float(specs.get('min_stop_distance_price', 0.0))
            # Add a 20% safety buffer on top of the broker minimum
            min_dist_safe = round(min_dist * 1.20, digits)

            sl_raw  = float(sl_price)
            tp1_raw = float(tp1_price)
            tp2_raw = float(tp2_price)
            tp3_raw = float(tp3_price)

            if is_buy:
                # For BUY: SL must be BELOW (current_price - min_dist), TP must be ABOVE (current_price + min_dist)
                sl_floor  = round(current_market_price - min_dist_safe, digits)
                tp1_floor = round(current_market_price + min_dist_safe, digits)
                sl  = round(min(sl_raw, sl_floor), digits)   # keep the lower of the two (safer SL)
                tp1 = round(max(tp1_raw, tp1_floor), digits) # push TP up if too close
                tp2 = round(max(tp2_raw, tp1_floor + round(min_dist_safe * 0.5, digits)), digits)
                tp3 = round(max(tp3_raw, tp1_floor + round(min_dist_safe * 1.0, digits)), digits)
            else:
                # For SELL: SL must be ABOVE (current_price + min_dist), TP must be BELOW (current_price - min_dist)
                sl_ceil   = round(current_market_price + min_dist_safe, digits)
                tp1_ceil  = round(current_market_price - min_dist_safe, digits)
                sl  = round(max(sl_raw, sl_ceil), digits)
                tp1 = round(min(tp1_raw, tp1_ceil), digits)
                tp2 = round(min(tp2_raw, tp1_ceil - round(min_dist_safe * 0.5, digits)), digits)
                tp3 = round(min(tp3_raw, tp1_ceil - round(min_dist_safe * 1.0, digits)), digits)

            # Final sanity: SL and TP must not equal each other or current price
            if is_buy and (sl >= current_market_price or tp1 <= current_market_price):
                return {'success': False, 'error': f'Invalid stops after adjustment: BUY but SL={sl}>={current_market_price} or TP1={tp1}<={current_market_price}'}
            if not is_buy and (sl <= current_market_price or tp1 >= current_market_price):
                return {'success': False, 'error': f'Invalid stops after adjustment: SELL but SL={sl}<={current_market_price} or TP1={tp1}>={current_market_price}'}

            import logging as _log
            _eff_sl_d = abs(current_market_price - sl)
            _eff_tp1_r = (abs(tp1 - current_market_price) / _eff_sl_d) if _eff_sl_d > 0 else 0.0
            _log.getLogger("MT5Executor").info(
                f"[StopGuard] {broker_symbol} {action} | Market={current_market_price} | min_dist={min_dist_safe} | "
                f"SL: {sl_raw}->{sl} | TP1: {tp1_raw}->{tp1} ({_eff_tp1_r:.2f}R) | TP2: {tp2_raw}->{tp2} | TP3: {tp3_raw}->{tp3}"
            )

            filling_mode = specs.get('filling_mode', 3)
            type_filling = mt5.ORDER_FILLING_IOC if (filling_mode & 2) else mt5.ORDER_FILLING_FOK

            batch_id = int(time.time()) % 1000000  # Unique 6-digit trade batch ID

            # If only a single order is placed (e.g. broker minimum lot constraint where volume cannot be split),
            # preserve TP1 when explicitly requested (e.g. custom 0.55R scalp geometry), otherwise use TP2.
            single_order_mode = (lot_split.get('tp2_lots', 0.0) <= 0 and lot_split.get('tp3_lots', 0.0) <= 0)
            if single_order_mode:
                orders_to_place = [
                    ('TP1', lot_split.get('tp1_lots', 0.0), tp1 if preserve_single_tp1 else tp2),
                ]
            else:
                orders_to_place = [
                    ('TP1', lot_split.get('tp1_lots', 0.0), tp1),
                    ('TP2', lot_split.get('tp2_lots', 0.0), tp2),
                    ('TP3', lot_split.get('tp3_lots', 0.0), tp3),
                ]

            placed_tickets = []
            errors = []
            vol_min = float(specs.get('volume_min', 0.01))

            for label, volume, tp_target in orders_to_place:
                if volume <= 0:
                    continue
                if volume < vol_min:
                    errors.append(f"{label} (lots: {volume:.2f}) is below broker minimum ({vol_min:.2f}) for {broker_symbol}")
                    continue

                fresh_tick = mt5.symbol_info_tick(broker_symbol) or tick
                _etype_u = str(entry_type or 'MARKET').upper().strip()
                is_pending_limit = (_etype_u == 'LIMIT' and limit_price is not None and float(limit_price) > 0)
                is_pending_stop_limit = (_etype_u == 'STOP_LIMIT' and stop_price is not None and float(stop_price) > 0 and limit_price is not None and float(limit_price) > 0)
                if is_pending_limit:
                    pending_p = round(float(limit_price), digits)
                    if is_buy and pending_p >= float(fresh_tick.ask):
                        errors.append(f"{label} BUY_LIMIT {pending_p} >= ask {fresh_tick.ask}")
                        continue
                    if (not is_buy) and pending_p <= float(fresh_tick.bid):
                        errors.append(f"{label} SELL_LIMIT {pending_p} <= bid {fresh_tick.bid}")
                        continue
                    clean_tag = str(strategy_tag or 'DEF').replace('_', '').replace(' ', '')[:6].upper()
                    comment_text = f"{custom_comment_prefix if custom_comment_prefix else 'QS'}_{batch_id}_{clean_tag}_{str(timeframe).lower()[:4]}_{label}"
                    request = {
                        'action': mt5.TRADE_ACTION_PENDING,
                        'symbol': broker_symbol,
                        'volume': float(volume),
                        'type': mt5.ORDER_TYPE_BUY_LIMIT if is_buy else mt5.ORDER_TYPE_SELL_LIMIT,
                        'price': pending_p,
                        'sl': sl,
                        'tp': tp_target,
                        'magic': custom_magic if custom_magic is not None else self.MAGIC_NUMBER,
                        'comment': comment_text,
                        'type_time': mt5.ORDER_TIME_SPECIFIED if (limit_expiry_minutes and limit_expiry_minutes > 0) else mt5.ORDER_TIME_GTC,
                        'type_filling': type_filling,
                    }
                    if limit_expiry_minutes and limit_expiry_minutes > 0:
                        request['expiration'] = int(time.time()) + int(limit_expiry_minutes * 60)
                elif is_pending_stop_limit:
                    pend_stop = round(float(stop_price), digits)
                    pend_lim = round(float(limit_price), digits)
                    if is_buy and pend_stop <= float(fresh_tick.ask):
                        errors.append(f"{label} BUY_STOP_LIMIT stop {pend_stop} <= ask {fresh_tick.ask}")
                        continue
                    if (not is_buy) and pend_stop >= float(fresh_tick.bid):
                        errors.append(f"{label} SELL_STOP_LIMIT stop {pend_stop} >= bid {fresh_tick.bid}")
                        continue
                    clean_tag = str(strategy_tag or 'DEF').replace('_', '').replace(' ', '')[:6].upper()
                    comment_text = f"{custom_comment_prefix if custom_comment_prefix else 'QS'}_{batch_id}_{clean_tag}_{str(timeframe).lower()[:4]}_{label}"
                    request = {
                        'action': mt5.TRADE_ACTION_PENDING,
                        'symbol': broker_symbol,
                        'volume': float(volume),
                        'type': mt5.ORDER_TYPE_BUY_STOP_LIMIT if is_buy else mt5.ORDER_TYPE_SELL_STOP_LIMIT,
                        'price': pend_stop,
                        'stoplimit': pend_lim,
                        'sl': sl,
                        'tp': tp_target,
                        'magic': custom_magic if custom_magic is not None else self.MAGIC_NUMBER,
                        'comment': comment_text,
                        'type_time': mt5.ORDER_TIME_SPECIFIED if (limit_expiry_minutes and limit_expiry_minutes > 0) else mt5.ORDER_TIME_GTC,
                        'type_filling': type_filling,
                    }
                    if limit_expiry_minutes and limit_expiry_minutes > 0:
                        request['expiration'] = int(time.time()) + int(limit_expiry_minutes * 60)
                else:
                    entry_p = fresh_tick.ask if is_buy else fresh_tick.bid

                    clean_tag = str(strategy_tag or 'DEF').replace('_', '').replace(' ', '')[:6].upper()
                    comment_text = f"{custom_comment_prefix if custom_comment_prefix else 'QS'}_{batch_id}_{clean_tag}_{str(timeframe).lower()[:4]}_{label}"

                    request = {
                        'action': mt5.TRADE_ACTION_DEAL,
                        'symbol': broker_symbol,
                        'volume': float(volume),
                        'type': order_type,
                        'price': round(float(entry_p), digits),
                        'sl': sl,
                        'tp': tp_target,
                        'deviation': deviation_points,
                        'magic': custom_magic if custom_magic is not None else self.MAGIC_NUMBER,
                        'comment': comment_text,
                        'type_time': mt5.ORDER_TIME_GTC,
                        'type_filling': type_filling,
                    }

                result = mt5.order_send(request)
                _ok_codes = (mt5.TRADE_RETCODE_DONE, getattr(mt5, 'TRADE_RETCODE_PLACED', 10008))
                if result is None or result.retcode not in _ok_codes:
                    ret_code = getattr(result, 'retcode', -1)
                    comment = getattr(result, 'comment', 'Order send failed')
                    errors.append(f"{label} (lots: {volume}) failed: {comment} (Code: {ret_code})")
                else:
                    placed_tickets.append({
                        'label': label,
                        'ticket': int(result.order),
                        'volume': float(volume),
                        'price': float(result.price),
                        'sl': sl,
                        'tp': tp_target
                    })

            if placed_tickets:
                return {
                    'success': True,
                    'batch_id': batch_id,
                    'broker_symbol': broker_symbol,
                    'symbol': broker_symbol,
                    'action': action,
                    'orders_placed': len(placed_tickets),
                    'tickets': placed_tickets,
                    'errors': errors if errors else None
                }
            else:
                return {
                    'success': False,
                    'symbol': broker_symbol,
                    'error': "; ".join(errors) if errors else "No orders could be executed."
                }

        except Exception as e:
            return {'success': False, 'error': str(e)}

    def cancel_pending_order(self, order_ticket: int) -> Dict[str, Any]:
        """Cancel an unfilled pending order in MT5 by order ticket (TRADE_ACTION_REMOVE)."""
        if not self._ensure_connection():
            return {'success': False, 'error': 'MT5 terminal not connected'}
        try:
            import MetaTrader5 as mt5
            req = {
                'action': mt5.TRADE_ACTION_REMOVE,
                'order': int(order_ticket),
            }
            res = mt5.order_send(req)
            ok_codes = (mt5.TRADE_RETCODE_DONE, getattr(mt5, 'TRADE_RETCODE_PLACED', 10008))
            if res is not None and res.retcode in ok_codes:
                return {'success': True, 'order': int(order_ticket)}
            return {
                'success': False,
                'order': int(order_ticket),
                'error': getattr(res, 'comment', 'Cancel pending order failed') if res is not None else 'order_send returned None',
                'retcode': int(getattr(res, 'retcode', -1) or -1),
            }
        except Exception as e:
            return {'success': False, 'order': int(order_ticket), 'error': str(e)}

    def get_open_positions(self, broker_symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Fetch all open positions on Exness MT5 with live PnL and details.
        """
        if not self._ensure_connection():
            return []

        try:
            import MetaTrader5 as mt5
            positions = mt5.positions_get(symbol=broker_symbol) if broker_symbol else mt5.positions_get()
            if positions is None:
                return []

            results = []
            for p in positions:
                pos_type = 'BUY' if p.type == 0 else 'SELL'
                open_price = float(p.price_open)
                curr_price = float(p.price_current)
                profit_usd = float(p.profit)
                volume = float(p.volume)
                sl = float(p.sl)
                tp = float(p.tp)

                ret_pct = 0.0
                if open_price > 0:
                    if pos_type == 'BUY':
                        ret_pct = ((curr_price - open_price) / open_price) * 100.0
                    else:
                        ret_pct = ((open_price - curr_price) / open_price) * 100.0

                results.append({
                    'ticket': int(p.ticket),
                    'symbol': p.symbol,
                    'type': pos_type,
                    'volume': volume,
                    'price_open': open_price,
                    'price_current': curr_price,
                    'sl': sl,
                    'tp': tp,
                    'profit': round(profit_usd, 2),
                    'return_pct': round(ret_pct, 2),
                    'comment': p.comment,
                    'magic': int(p.magic),
                    'time': datetime.fromtimestamp(p.time, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                })

            return results
        except Exception:
            return []

    def close_position(self, ticket: int, volume: Optional[float] = None) -> Dict[str, Any]:
        """
        Closes an open position by ticket number immediately at market.
        If volume is specified and < pos.volume, performs a partial close of the specified volume.
        """
        if not self._ensure_connection():
            return {'success': False, 'error': 'MT5 terminal not connected'}

        try:
            import MetaTrader5 as mt5
            positions = mt5.positions_get(ticket=ticket)
            if not positions:
                return {'success': False, 'error': f'Position {ticket} not found'}

            pos = positions[0]
            close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
            tick = mt5.symbol_info_tick(pos.symbol)
            if tick is None:
                return {'success': False, 'error': f'Cannot get tick for {pos.symbol}'}

            price = tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask
            specs = self.get_symbol_trade_specs(pos.symbol) or {}
            filling_mode = specs.get('filling_mode', 3)
            type_filling = mt5.ORDER_FILLING_IOC if (filling_mode & 2) else mt5.ORDER_FILLING_FOK

            pos_vol = float(pos.volume)
            close_vol = pos_vol
            if volume is not None and 0.0 < float(volume) < pos_vol:
                vol_step = float(specs.get('volume_step', 0.01))
                vol_min = float(specs.get('volume_min', 0.01))
                steps = round(float(volume) / vol_step)
                close_vol = max(vol_min, round(steps * vol_step, 4))
                if close_vol >= pos_vol or round(pos_vol - close_vol, 4) < vol_min:
                    close_vol = pos_vol

            request = {
                'action': mt5.TRADE_ACTION_DEAL,
                'position': ticket,
                'symbol': pos.symbol,
                'volume': close_vol,
                'type': close_type,
                'price': price,
                'deviation': 20,
                'magic': self.MAGIC_NUMBER,
                'comment': 'QuantSniper_Close' if close_vol >= pos_vol else 'QuantSniper_Partial',
                'type_time': mt5.ORDER_TIME_GTC,
                'type_filling': type_filling
            }

            result = mt5.order_send(request)
            if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
                return {
                    'success': True,
                    'ticket': ticket,
                    'close_price': result.price,
                    'closed_volume': close_vol,
                    'remaining_volume': round(pos_vol - close_vol, 2)
                }
            else:
                comment = getattr(result, 'comment', 'Close failed')
                retcode = getattr(result, 'retcode', -1)
                return {'success': False, 'error': f"{comment} (Code: {retcode})"}

        except Exception as e:
            return {'success': False, 'error': str(e)}

    def move_to_breakeven(self, ticket: int, spread_buffer_points: int = 5, target_sl: Optional[float] = None) -> Dict[str, Any]:
        """
        Shifts the Stop-Loss of a position to its institutional Breakeven Mark (+ buffer) or explicit target_sl.
        """
        if not self._ensure_connection():
            return {'success': False, 'error': 'MT5 terminal not connected'}

        try:
            import MetaTrader5 as mt5
            positions = mt5.positions_get(ticket=ticket)
            if not positions:
                return {'success': False, 'error': f'Position {ticket} not found'}

            pos = positions[0]
            specs = self.get_symbol_trade_specs(pos.symbol)
            if not specs:
                return {'success': False, 'error': 'Symbol specs unavailable'}

            point = specs['point']
            digits = specs['digits']
            open_p = float(pos.price_open)

            # Check if explicit target_sl provided or if batch comment has stored institutional BE
            resolved_be = target_sl
            if resolved_be is None or resolved_be <= 0:
                pos_cmt = str(pos.comment or '')
                if 'QS_' in pos_cmt:
                    parts = pos_cmt.split('_')
                    if len(parts) >= 2:
                        batch_id = parts[1]
                        try:
                            state_file = Path(".autonomous_trader_state.json")
                            if state_file.exists():
                                with open(state_file, 'r', encoding='utf-8') as f:
                                    st_data = json.load(f)
                                b_info = st_data.get('open_batches', {}).get(str(batch_id), {})
                                if b_info.get('breakeven_sl'):
                                    resolved_be = float(b_info['breakeven_sl'])
                        except Exception:
                            pass

            if resolved_be is not None and resolved_be > 0:
                new_sl = round(resolved_be, digits)
            else:
                buffer_val = spread_buffer_points * point
                if pos.type == mt5.ORDER_TYPE_BUY:
                    new_sl = round(open_p + buffer_val, digits)
                else:
                    new_sl = round(open_p - buffer_val, digits)

            request = {
                'action': mt5.TRADE_ACTION_SLTP,
                'position': ticket,
                'symbol': pos.symbol,
                'sl': new_sl,
                'tp': float(pos.tp)
            }

            result = mt5.order_send(request)
            if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
                return {'success': True, 'ticket': ticket, 'new_sl': new_sl}
            else:
                comment = getattr(result, 'comment', 'BE modify failed')
                retcode = getattr(result, 'retcode', -1)
                return {'success': False, 'error': f"{comment} (Code: {retcode})"}

        except Exception as e:
            return {'success': False, 'error': str(e)}

    def check_and_apply_auto_breakeven(
        self,
        broker_symbol: Optional[str] = None,
        batch_breakeven_sl_map: Optional[Dict[str, float]] = None,
        batch_info_map: Optional[Dict[str, Any]] = None,
        breakeven_mode: str = 'tight'
    ) -> List[Dict[str, Any]]:
        """
        Auto-Breakeven Monitor:
        Finds open Quant Terminal child orders (magic == 999888).

        Modes supported:
        - 'tight': Immediate Breakeven Lock at TP1 (0.55 ATR). Snaps SL to entry immediately.
        - 'loose': 2-Stage Runner Breathing Room.
            Stage 1 (TP1 hit): Moves SL to soft risk-reduction buffer (0.45 ATR cushion below entry)
                               so retest pullbacks don't choke the trade.
            Stage 2 (0.85 ATR expansion): Advances SL to True Hard Breakeven once the breakout is proven.
        """
        if not self._ensure_connection():
            return []

        import MetaTrader5 as mt5

        # Auto-load batch info and breakeven SL map if not explicitly passed
        if batch_info_map is None or batch_breakeven_sl_map is None:
            try:
                state_file = Path(".autonomous_trader_state.json")
                if state_file.exists():
                    with open(state_file, 'r', encoding='utf-8') as f:
                        st_data = json.load(f)
                    if batch_info_map is None:
                        batch_info_map = st_data.get('open_batches', {})
                    if batch_breakeven_sl_map is None:
                        batch_breakeven_sl_map = {
                            str(bid): float(binfo['breakeven_sl'])
                            for bid, binfo in st_data.get('open_batches', {}).items()
                            if binfo.get('breakeven_sl')
                        }
            except Exception:
                if batch_info_map is None:
                    batch_info_map = {}
                if batch_breakeven_sl_map is None:
                    batch_breakeven_sl_map = {}
        batch_info_map = batch_info_map or {}

        # Map known TP1 tickets from batch_info_map to batch_ids
        tp1_ticket_map: Dict[int, str] = {}
        for bid, binfo in batch_info_map.items():
            tkts = binfo.get('tickets', [])
            if tkts:
                try:
                    tp1_ticket_map[int(tkts[0])] = str(bid)
                except (ValueError, TypeError):
                    pass

        # Find all closed TP1 deals in recent history (past 24h) and record their batch_ids / symbols
        closed_tp1_batches = set()
        closed_tp1_symbols = set()
        try:
            now_utc = datetime.now(timezone.utc)
            deals = mt5.history_deals_get(now_utc - timedelta(hours=24), now_utc)
            if deals:
                for d in deals:
                    cmt = str(getattr(d, 'comment', ''))
                    is_tp_close = (d.profit > 0 or 'tp' in cmt.lower()) and d.entry == 1
                    if is_tp_close:
                        deal_sym = getattr(d, 'symbol', '')
                        pos_id = int(getattr(d, 'position_id', 0) or 0)
                        order_id = int(getattr(d, 'order', 0) or 0)

                        matched_bid = None
                        # 1. Direct ticket lookup from batch_info_map
                        if pos_id in tp1_ticket_map:
                            matched_bid = tp1_ticket_map[pos_id]
                        elif order_id in tp1_ticket_map:
                            matched_bid = tp1_ticket_map[order_id]
                        # 2. Broker comment match if preserved (QS_<batch_id>_..._TP1)
                        elif 'QS_' in cmt:
                            parts = cmt.split('_')
                            if len(parts) >= 2 and any(p.startswith('TP1') for p in parts[2:]):
                                matched_bid = parts[1]
                        # 3. History order lookup for original order comment
                        elif pos_id > 0:
                            h_orders = mt5.history_orders_get(ticket=pos_id)
                            if h_orders:
                                ord_cmt = str(getattr(h_orders[0], 'comment', ''))
                                if 'QS_' in ord_cmt:
                                    parts = ord_cmt.split('_')
                                    if len(parts) >= 2 and any(p.startswith('TP1') for p in parts[2:]):
                                        matched_bid = parts[1]

                        if matched_bid:
                            closed_tp1_batches.add(str(matched_bid))
                            closed_tp1_symbols.add(deal_sym)
                        elif 'tp' in cmt.lower() or getattr(d, 'magic', 0) == self.MAGIC_NUMBER:
                            closed_tp1_symbols.add(deal_sym)
        except Exception:
            pass

        open_pos = self.get_open_positions(broker_symbol)
        quant_orders = [p for p in open_pos if p['magic'] == self.MAGIC_NUMBER]
        results = []

        # Batch runner invariant: if TP1 is no longer open in MT5, but runners (TP2/TP3) are still open, mark TP1 as hit
        if batch_info_map and quant_orders:
            open_ticket_set = {p['ticket'] for p in quant_orders}
            for bid, binfo in batch_info_map.items():
                tkts = binfo.get('tickets', [])
                if len(tkts) >= 2:
                    try:
                        tp1_tkt = int(tkts[0])
                        runner_tkts = [int(t) for t in tkts[1:]]
                        if tp1_tkt not in open_ticket_set and any(rt in open_ticket_set for rt in runner_tkts):
                            closed_tp1_batches.add(str(bid))
                            if binfo.get('broker_sym'):
                                closed_tp1_symbols.add(str(binfo['broker_sym']))
                    except (ValueError, TypeError):
                        pass

        for pos in quant_orders:
            open_p = pos['price_open']
            curr_p = pos['price_current']
            pos_type = pos['type']
            current_sl = pos['sl']
            pos_sym = pos['symbol']
            pos_cmt = pos.get('comment', '')

            is_profitable = (curr_p > open_p) if pos_type == 'BUY' else (curr_p < open_p)
            sl_at_be = (current_sl >= open_p) if pos_type == 'BUY' else (current_sl <= open_p and current_sl > 0)

            # Check if THIS specific order's batch had its TP1 hit, OR fallback to same symbol profit
            pos_batch = None
            if 'QS_' in pos_cmt:
                parts = pos_cmt.split('_')
                if len(parts) >= 2:
                    pos_batch = parts[1]

            b_info = batch_info_map.get(str(pos_batch), {}) if pos_batch else {}
            entry_p = float(b_info.get('entry_price') or open_p)
            init_sl = float(b_info.get('sl_price') or 0.0)
            tp1_p = float(b_info.get('tp1_price') or 0.0)
            tp2_p = float(b_info.get('tp2_price') or 0.0)

            # Target Hard Breakeven SL
            target_be_sl = None
            if batch_breakeven_sl_map and pos_batch and str(pos_batch) in batch_breakeven_sl_map:
                target_be_sl = batch_breakeven_sl_map[str(pos_batch)]
            elif b_info.get('breakeven_sl'):
                target_be_sl = float(b_info['breakeven_sl'])

            # Determine if Smart Solution is active (from engine breakeven_mode override or batch info)
            mode_str = str(breakeven_mode).lower().strip() if breakeven_mode else ''
            if mode_str == 'smart_breathing_be':
                is_smart_batch = True
            elif mode_str in ('tight', 'loose', 'standard'):
                is_smart_batch = False
            else:
                is_smart_batch = bool(b_info.get('smart_solution'))

            # Soft Breakeven SL (for Smart Breathing Room / Loose Mode Stage 1)
            target_soft_sl = None
            if b_info.get('soft_breakeven_sl'):
                target_soft_sl = float(b_info['soft_breakeven_sl'])
            elif init_sl > 0:
                atr = abs(open_p - init_sl) / 1.8
                be_cushion = 0.25 * atr if is_smart_batch else 0.45 * atr
                if pos_type == 'BUY':
                    target_soft_sl = round(open_p - be_cushion, 5)
                else:
                    target_soft_sl = round(open_p + be_cushion, 5)

            # If this batch has multiple tickets (TP1 scalp + runners), NEVER move TP1's own SL to breakeven!
            # TP1 exists to bank the initial 0.55 ATR scalp profit; moving its SL to entry suffocates it before banking profit.
            b_tkts = b_info.get('tickets', [])
            try:
                tp1_ticket_id = int(b_tkts[0]) if b_tkts else None
            except (ValueError, TypeError):
                tp1_ticket_id = None

            if tp1_ticket_id is not None and pos['ticket'] == tp1_ticket_id and len(b_tkts) > 1:
                continue

            batch_tp1_hit = (pos_batch is not None and str(pos_batch) in closed_tp1_batches)

            raw_batch_be = str(b_info.get('breakeven_mode') or '').lower().strip()
            if raw_batch_be == 'no_early_be' or str(b_info.get('strategy_used') or '') in ('BOOK_1M_PATS_H2L2_SCALPER', 'BOOK_1M_TURTLE_SOUP_SWEEP'):
                continue

            if is_smart_batch:
                active_be_mode = 'smart_breathing_be'
            else:
                active_be_mode = mode_str if mode_str in ('tight', 'loose') else str(b_info.get('breakeven_mode') or 'tight').lower().strip()
                if active_be_mode == 'smart_breathing_be':
                    active_be_mode = 'tight'

            # ── 1. STRATEGY-SPECIFIC FIXED R:R TARGET (BREATHING ROOM WITH EXPANSION / TP1 PROTECTION) ──
            # Lets the trade breathe without premature choking, but ONCE TP1 is banked OR price expands >= 50% toward TP2,
            # locks Breakeven so profitable runners NEVER reverse into full 1.80 ATR stop loss losses!
            if active_be_mode in ['fixed_rr_target', 'none', 'hold_target']:
                is_expansion_reached = False
                if pos_type == 'BUY':
                    profit_dist = curr_p - open_p
                    if tp2_p > open_p and profit_dist >= 0.50 * (tp2_p - open_p):
                        is_expansion_reached = True
                    elif batch_tp1_hit or (len(b_tkts) > 1 and tp1_p > open_p and profit_dist >= (tp1_p - open_p) * 0.95):
                        is_expansion_reached = True
                else:
                    profit_dist = open_p - curr_p
                    if tp2_p > 0 and tp2_p < open_p and profit_dist >= 0.50 * (open_p - tp2_p):
                        is_expansion_reached = True
                    elif batch_tp1_hit or (len(b_tkts) > 1 and tp1_p > 0 and tp1_p < open_p and profit_dist >= (open_p - tp1_p) * 0.95):
                        is_expansion_reached = True

                if is_profitable and is_expansion_reached and not sl_at_be:
                    res = self.move_to_breakeven(pos['ticket'], target_sl=target_be_sl)
                    if res.get('success'):
                        results.append({
                            'ticket': pos['ticket'],
                            'status': 'MOVED_TO_EXPANSION_BE',
                            'mode': active_be_mode.upper(),
                            'new_sl': res['new_sl']
                        })
                continue

            # ── 2. STRATEGY-SPECIFIC MOVING AVERAGE & EXPANSION TRAILING MODES ──
            # (Smart Breathing Room, Rayner Teo, Oliver Velez, Qullamaggie, Paul FTMO, Turtle, Hougaard, Williams, Darvas, Raschke, Brooks, Volman, Crabel, Minervini)
            # 2-Stage Breathing Room: Stage 1 sets soft buffer on TP1 hit, Stage 2 locks Hard Breakeven on expansion toward TP2
            if active_be_mode in [
                'smart_breathing_be', 'trailing_20_ema', 'trailing_20_sma', 'qullamaggie_ema_trail', 'fib_extension_be',
                'gcr_cycle_be', 'delta_neutral_spread_be', 'atr_buffer_be', 'turtle_trailing_be',
                'hougaard_vwap_trail', 'williams_volatility_be', 'darvas_box_trail', 'raschke_grail_be',
                'brooks_signal_bar_be', 'volman_buildup_be', 'crabel_nr7_expansion_be', 'vcp_pivot_be'
            ]:
                is_expansion_reached = False
                if pos_type == 'BUY':
                    profit_dist = curr_p - open_p
                    if tp2_p > open_p and profit_dist >= 0.45 * (tp2_p - open_p):
                        is_expansion_reached = True
                    elif len(b_tkts) > 1 and tp1_p > open_p and profit_dist >= 1.8 * (tp1_p - open_p):
                        is_expansion_reached = True
                else:
                    profit_dist = open_p - curr_p
                    if tp2_p > 0 and tp2_p < open_p and profit_dist >= 0.45 * (open_p - tp2_p):
                        is_expansion_reached = True
                    elif len(b_tkts) > 1 and tp1_p > 0 and tp1_p < open_p and profit_dist >= 1.8 * (open_p - tp1_p):
                        is_expansion_reached = True

                # Stage 2 Action: Move to Full Hard Breakeven once expansion toward TP2 is confirmed
                if is_profitable and is_expansion_reached and not sl_at_be:
                    res = self.move_to_breakeven(pos['ticket'], target_sl=target_be_sl)
                    if res.get('success'):
                        results.append({
                            'ticket': pos['ticket'],
                            'status': 'MOVED_TO_HARD_BREAKEVEN',
                            'mode': active_be_mode.upper(),
                            'new_sl': res['new_sl']
                        })
                # Stage 1 Action: Move to Soft Buffer on TP1 Hit (leaves 0.45 ATR breathing room below entry)
                elif is_profitable and batch_tp1_hit and target_soft_sl:
                    is_sl_wider_than_soft = (current_sl < target_soft_sl) if pos_type == 'BUY' else (current_sl > target_soft_sl or current_sl <= 0)
                    if is_sl_wider_than_soft and not sl_at_be:
                        res = self.move_to_breakeven(pos['ticket'], target_sl=target_soft_sl)
                        if res.get('success'):
                            results.append({
                                'ticket': pos['ticket'],
                                'status': 'MOVED_TO_SOFT_BUFFER',
                                'mode': f'{active_be_mode.upper()}_STAGE_1',
                                'new_sl': res['new_sl']
                            })
                continue

            # ── 2.5 WAQAR ASIM & SCALPING QUICK / INSTANT BREAKEVEN ───────────────
            if active_be_mode in ['waqar_asim_instant_be', 'instant_be', 'smc_partial_be', 'scalping_quick_be']:
                if len(b_tkts) > 1:
                    is_expansion_reached = (batch_tp1_hit or (is_profitable and pos.get('return_pct', 0) >= 0.10))
                else:
                    tp2_dist = abs(tp2_p - open_p) if tp2_p > 0 else 0.0
                    profit_dist = (curr_p - open_p) if pos_type == 'BUY' else (open_p - curr_p)
                    is_expansion_reached = (tp2_dist > 0 and profit_dist >= 0.50 * tp2_dist) or (is_profitable and pos.get('return_pct', 0) >= 0.50)
                if is_profitable and is_expansion_reached and not sl_at_be:
                    res = self.move_to_breakeven(pos['ticket'], target_sl=target_be_sl)
                    if res.get('success'):
                        results.append({
                            'ticket': pos['ticket'],
                            'status': 'MOVED_TO_INSTANT_BE',
                            'mode': active_be_mode.upper(),
                            'new_sl': res['new_sl']
                        })
                continue

            # ── 3. GENERIC LOOSE BREAKEVEN MODE (2-Stage Runner Breathing Room) ──
            if active_be_mode == 'loose':
                # Stage 2 Check: Has price expanded >= 0.85 ATR (or 50% to TP2)?
                is_expansion_reached = False
                if pos_type == 'BUY':
                    profit_dist = curr_p - open_p
                    if tp2_p > open_p and profit_dist >= 0.48 * (tp2_p - open_p):
                        is_expansion_reached = True
                    elif tp1_p > open_p and profit_dist >= 2.1 * (tp1_p - open_p):
                        is_expansion_reached = True
                    elif pos['return_pct'] >= 0.30:
                        is_expansion_reached = True
                else:
                    profit_dist = open_p - curr_p
                    if tp2_p > 0 and tp2_p < open_p and profit_dist >= 0.48 * (open_p - tp2_p):
                        is_expansion_reached = True
                    elif tp1_p > 0 and tp1_p < open_p and profit_dist >= 2.1 * (open_p - tp1_p):
                        is_expansion_reached = True
                    elif pos['return_pct'] >= 0.30:
                        is_expansion_reached = True

                # Stage 2 Action: Move to Full Hard Breakeven once 0.85 ATR expansion is proven
                if is_profitable and is_expansion_reached and not sl_at_be:
                    res = self.move_to_breakeven(pos['ticket'], target_sl=target_be_sl)
                    if res.get('success'):
                        results.append({
                            'ticket': pos['ticket'],
                            'status': 'MOVED_TO_HARD_BREAKEVEN',
                            'mode': 'LOOSE_STAGE_2',
                            'new_sl': res['new_sl']
                        })
                # Stage 1 Action: Move to Soft Buffer on TP1 Hit (leaves 0.45 ATR breathing room below entry)
                elif is_profitable and batch_tp1_hit and target_soft_sl:
                    # Check if SL is currently wider than soft buffer (i.e. still at wide initial SL)
                    is_sl_wider_than_soft = False
                    if pos_type == 'BUY':
                        is_sl_wider_than_soft = (current_sl < target_soft_sl)
                    else:
                        is_sl_wider_than_soft = (current_sl > target_soft_sl or current_sl <= 0)

                    if is_sl_wider_than_soft and not sl_at_be:
                        res = self.move_to_breakeven(pos['ticket'], target_sl=target_soft_sl)
                        if res.get('success'):
                            results.append({
                                'ticket': pos['ticket'],
                                'status': 'MOVED_TO_SOFT_BUFFER',
                                'mode': 'LOOSE_STAGE_1',
                                'new_sl': res['new_sl']
                            })
            else:
                # ── 4. TIGHT BREAKEVEN MODE / SMC PARTIAL BE ────────────────────────
                # Precision Invariant (Rule #2): TP1 (0.55 ATR) locks initial scalp profit & triggers Auto-Breakeven.
                # Once TP1 is banked in profit (batch_tp1_hit), remaining runner positions (TP2/TP3) are moved to Breakeven.
                profit_dist = (curr_p - open_p) if pos_type == 'BUY' else (open_p - curr_p)
                if len(b_tkts) > 1:
                    should_be = is_profitable and batch_tp1_hit
                else:
                    risk_dist = abs(open_p - init_sl) if init_sl > 0 else 0.0
                    is_macro_expansion = (risk_dist > 0 and profit_dist >= 1.0 * risk_dist)
                    high_profit_hit = (is_profitable and pos.get('return_pct', 0) >= 0.60)
                    should_be = is_profitable and (batch_tp1_hit or is_macro_expansion or high_profit_hit)

                if should_be and not sl_at_be:
                    target_be_sl_tight = target_be_sl
                    if not target_be_sl_tight and batch_breakeven_sl_map and pos_batch and str(pos_batch) in batch_breakeven_sl_map:
                        target_be_sl_tight = batch_breakeven_sl_map[str(pos_batch)]

                    res = self.move_to_breakeven(pos['ticket'], target_sl=target_be_sl_tight)
                    if res.get('success'):
                        results.append({
                            'ticket': pos['ticket'],
                            'status': 'MOVED_TO_BREAKEVEN',
                            'mode': 'TIGHT',
                            'new_sl': res['new_sl']
                        })

        return results

    def get_trade_history(self, days: int = 7) -> List[Dict[str, Any]]:
        """
        Retrieves closed trades history from Exness MT5.
        """
        if not self._ensure_connection():
            return []

        try:
            import MetaTrader5 as mt5
            from_date = datetime.now() - timedelta(days=days)
            to_date = datetime.now() + timedelta(days=1)
            deals = mt5.history_deals_get(from_date, to_date)
            if deals is None or len(deals) == 0:
                return []

            results = []
            for d in reversed(deals):
                if d.entry == 1:
                    deal_type = 'SELL' if d.type == 1 else 'BUY'
                    profit = float(d.profit)
                    results.append({
                        'deal_id': int(d.ticket),
                        'order_id': int(d.order),
                        'symbol': d.symbol,
                        'type': deal_type,
                        'volume': float(d.volume),
                        'price': float(d.price),
                        'profit': round(profit, 2),
                        'commission': round(float(d.commission), 2),
                        'swap': round(float(d.swap), 2),
                        'comment': d.comment,
                        'time': datetime.fromtimestamp(d.time, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                    })
            return results
        except Exception:
            return []
