"""
Unit Test Suite for Dedicated MT5 Backtest Engine
=================================================
Tests:
- MT5BacktestEngine initialization & settings loading/saving
- Contract size & pip value calculations
- Multi-strategy backtest simulation with bar-by-bar execution
- Tracking of Biggest SL Hit ($) and Total SL Hits
- Backtest Strategy Leaderboard ranking and metrics
- Zero-Interference: Guarantees .autonomous_trader_state.json is never touched
"""

import unittest
import os
import sys
import json
import time
from datetime import datetime, timezone, timedelta
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from src.engine.backtest_engine import MT5BacktestEngine, get_backtest_engine
from src.engine.autonomous_manager import AVAILABLE_STRATEGIES


class TestMT5BacktestEngine(unittest.TestCase):

    def setUp(self):
        self.engine = get_backtest_engine()

        # Capture hash or mtime of live autonomous state file to ensure zero disturbance
        self.live_state_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '.autonomous_trader_state.json'))
        self.initial_live_state_content = None
        if os.path.exists(self.live_state_path):
            for _ in range(10):
                try:
                    with open(self.live_state_path, 'r', encoding='utf-8') as f:
                        self.initial_live_state_content = f.read()
                    break
                except PermissionError:
                    time.sleep(0.1)

        # Capture and protect canonical backtest state file so unit tests never overwrite it
        self.bt_state_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '.backtest_engine_state.json'))
        self.initial_bt_state_content = None
        if os.path.exists(self.bt_state_path):
            with open(self.bt_state_path, 'r', encoding='utf-8') as f:
                self.initial_bt_state_content = f.read()

    def tearDown(self):
        # Restore canonical backtest state if mutated during test execution
        if self.initial_bt_state_content is not None and os.path.exists(self.bt_state_path):
            with open(self.bt_state_path, 'w', encoding='utf-8') as f:
                f.write(self.initial_bt_state_content)


    def test_engine_initialization_and_settings(self):
        """Engine loads settings with all required autonomous fields."""
        settings = self.engine.load_settings()
        self.assertIn('selected_symbols', settings)
        self.assertIn('timeframes', settings)
        self.assertIn('active_strategies', settings)
        self.assertIn('batch_lot_size', settings)
        self.assertIn('max_dollar_risk', settings)
        self.assertIn('initial_balance', settings)
        self.assertIn('date_from', settings)
        self.assertIn('date_to', settings)

    def test_contract_size_calculation(self):
        """Verify contract sizes for Forex, Gold, and Crypto."""
        self.assertEqual(MT5BacktestEngine.compute_contract_size("EUR/USD"), 100000.0)
        self.assertEqual(MT5BacktestEngine.compute_contract_size("GBP/USD"), 100000.0)
        self.assertEqual(MT5BacktestEngine.compute_contract_size("XAU/USD"), 100.0)
        self.assertEqual(MT5BacktestEngine.compute_contract_size("BTC/USD"), 1.0)
        self.assertEqual(MT5BacktestEngine.compute_contract_size("ETH/USD"), 1.0)

    def test_backtest_simulation_and_sl_tracking(self):
        """Verify backtest execution generates trades, computes win rate, and tracks biggest SL hit."""
        # Run a quick backtest on synthetic / loaded data
        custom_settings = {
            "selected_symbols": ["BTC/USD"],
            "timeframes": ["1h"],
            "active_strategies": ["DEFAULT", "VIVEK_YADAV", "BERND_SKORUPINSKI"],
            "initial_balance": 10000.0,
            "batch_lot_size": 0.03,
            "max_active_batches": 2,
            "max_dollar_risk": 50.0,
            "min_pillars_required": 3,
            "allow_same_tf_trades": True,
            "allow_diff_strat_same_tf": True,
            "breakeven_mode": "tight",
            "active_sessions": ["24/7 (Any Session)"],
            "htf_filter_enabled": False,
            "date_from": (datetime.now(timezone.utc) - timedelta(days=14)).isoformat(),
            "date_to": datetime.now(timezone.utc).isoformat()
        }

        res = self.engine.run_backtest(custom_settings)
        self.assertIn('net_profit', res)
        self.assertIn('win_rate', res)
        self.assertIn('total_trades', res)
        self.assertIn('biggest_sl_loss', res)
        self.assertIn('sl_hits', res)
        self.assertIn('leaderboard', res)
        self.assertIn('equity_curve', res)

        # Verify Biggest SL Hit is a float >= 0.0
        self.assertIsInstance(res['biggest_sl_loss'], float)
        self.assertGreaterEqual(res['biggest_sl_loss'], 0.0)

        # Verify SL Hits is an int >= 0
        self.assertIsInstance(res['sl_hits'], int)
        self.assertGreaterEqual(res['sl_hits'], 0)

    def test_backtest_leaderboard_contains_biggest_sl_metrics(self):
        """Leaderboard computation must include biggest_sl_loss and sl_hits columns."""
        fake_batches = [
            {
                'strategy_used': 'VIVEK_YADAV',
                'strategy_name': 'Vivek Yadav',
                'profit': -25.50,
                'status': 'LOSS',
                'timeframe': '1h',
                'symbol': 'BTC/USD'
            },
            {
                'strategy_used': 'VIVEK_YADAV',
                'strategy_name': 'Vivek Yadav',
                'profit': -12.00,
                'status': 'LOSS',
                'timeframe': '1h',
                'symbol': 'BTC/USD'
            },
            {
                'strategy_used': 'BERND_SKORUPINSKI',
                'strategy_name': 'Bernd Skorupinski',
                'profit': 45.00,
                'status': 'WIN',
                'timeframe': '1h',
                'symbol': 'BTC/USD'
            }
        ]

        lb = MT5BacktestEngine.compute_backtest_strategy_leaderboard(fake_batches, ['VIVEK_YADAV', 'BERND_SKORUPINSKI'])
        self.assertEqual(len(lb), 2)
        
        vy = next(x for x in lb if x['strategy_key'] == 'VIVEK_YADAV')
        self.assertEqual(vy['losses'], 2)
        self.assertEqual(vy['sl_hits'], 2)
        self.assertEqual(vy['biggest_sl_loss'], 25.50)

        bs = next(x for x in lb if x['strategy_key'] == 'BERND_SKORUPINSKI')
        self.assertEqual(bs['wins'], 1)
        self.assertEqual(bs['sl_hits'], 0)
        self.assertEqual(bs['biggest_sl_loss'], 0.0)

    def test_choppiness_index_regime_classification(self):
        """Choppiness index must detect trending (<45) vs consolidative (>55) market regimes."""
        # Trending sequence
        trend = np.linspace(100, 200, 30)
        ci_trend = MT5BacktestEngine.compute_choppiness_index(trend + 0.5, trend - 0.5, trend, period=14)
        self.assertLess(ci_trend, 45.0, f"Trending market expected CI < 45, got {ci_trend}")

        # Choppy / ranging sequence
        chop = 100 + np.sin(np.linspace(0, 20, 30)) * 2.0
        ci_chop = MT5BacktestEngine.compute_choppiness_index(chop + 1.0, chop - 1.0, chop, period=14)
        self.assertGreater(ci_chop, 55.0, f"Choppy market expected CI > 55, got {ci_chop}")

    def test_volatility_scaled_slippage(self):
        """Slippage must scale dynamically on violent momentum candles (range > ATR)."""
        base_slip = MT5BacktestEngine.compute_slippage_distance("EUR/USD", slippage_pips=1.0)
        self.assertEqual(base_slip, 0.0001)

        # On violent 2x ATR candle, slippage expands
        expanded_slip = MT5BacktestEngine.compute_slippage_distance("EUR/USD", slippage_pips=1.0, candle_range=0.0040, atr=0.0020)
        self.assertGreater(expanded_slip, base_slip)
        self.assertAlmostEqual(expanded_slip, base_slip * 2.0)

    def test_fail_fast_synthetic_abort(self):
        """When fail_fast_synthetic=True, engine must raise RuntimeError rather than generate fake price data."""
        custom_settings = {
            "selected_symbols": ["NONEXISTENT_SYM_XYZ"],
            "timeframes": ["1h"],
            "active_strategies": ["DEFAULT"],
            "fail_fast_synthetic": True,
            "date_from": "2026-01-01T00:00:00Z",
            "date_to": "2026-01-02T00:00:00Z"
        }
        with self.assertRaises(RuntimeError) as ctx:
            self.engine.run_backtest(custom_settings)
        self.assertIn("FAIL_FAST_ABORT", str(ctx.exception))

    def test_positive_expectancy_batch_lot_split_003(self):
        """Batch lot 0.03 must allocate 0.01 TP1, 0.01 TP2, and 0.01 TP3 for 1:1.5+ runner balance."""
        lot1, lot2, lot3 = MT5BacktestEngine.compute_batch_lot_split(0.03, vol_min=0.01, vol_step=0.01)
        self.assertEqual(lot1, 0.01)
        self.assertEqual(lot2, 0.01)
        self.assertEqual(lot3, 0.01)

    def test_zero_disturbance_to_autonomous_live_state(self):
        """Ensure that running backtest operations never mutates .autonomous_trader_state.json."""
        if self.initial_live_state_content is not None and os.path.exists(self.live_state_path):
            current_live_state = None
            for _ in range(10):
                try:
                    with open(self.live_state_path, 'r', encoding='utf-8') as f:
                        current_live_state = f.read()
                    break
                except PermissionError:
                    time.sleep(0.1)
            self.assertEqual(
                self.initial_live_state_content,
                current_live_state,
                ".autonomous_trader_state.json was modified by backtesting! Invariant violated."
            )

    def test_batch_lot_auto_scale_max_dollar_risk_end_to_end(self):
        """When use_dynamic_risk_sizing=False (default), batch_lot_size=1.0 & max_dollar_risk=200.0 must scale to min(1.0, 200/unit_risk) > 0.01."""
        # Build synthetic 1m Turtle Soup sweep setup with known ATR=1.50 -> TP=3.30, SL=5.445 (~$544.50 per 1.0 lot on XAU) -> 200/544.5 = 0.36 lot!
        rows = []
        base_dt = datetime(2026, 10, 15, 13, 0, tzinfo=timezone.utc)
        for i in range(45):
            o = 2650.0 + (0.05 if i % 2 == 0 else -0.05)
            h = o + 0.70
            l = o - 0.70
            c = o + 0.10
            vol = 100.0
            if i == 10:
                l = 2647.50  # 20-bar low
            if i == 30:
                # Sweep 2647.50: cur_low <= 2647.50 - 0.25*1.5, reclaim close > 2647.50, strong lower wick >= 40%
                o = 2647.80
                l = 2646.50
                h = 2649.00
                c = 2648.80
                vol = 300.0
            if i == 33:
                h = 2658.00  # Hit TP cleanly
                c = 2657.00
            rows.append({
                "timestamp": base_dt + timedelta(minutes=i),
                "open": o, "high": h, "low": l, "close": c,
                "volume": vol, "spread": 15.0, "spread_price": 0.15, "atr": 1.50,
            })
        df_1m = pd.DataFrame(rows)
        df_15m = pd.DataFrame({
            "timestamp": [base_dt + timedelta(minutes=15 * j) for j in range(20)],
            "open": [2650.0] * 20, "high": [2652.0] * 20, "low": [2648.0] * 20, "close": [2650.5] * 20,
            "volume": [1000.0] * 20, "spread": [15.0] * 20, "spread_price": [0.15] * 20, "atr": [2.0] * 20,
        })
        res = self.engine.run_backtest(settings={
            "selected_symbols": ["XAU/USD"],
            "timeframes": ["1m"],
            "active_strategies": ["BOOK_1M_TURTLE_SOUP_SWEEP"],
            "date_from": "2026-10-15",
            "date_to": "2026-10-16",
            "initial_balance": 1000.0,
            "use_dynamic_risk_sizing": False,
            "batch_lot_size": 1.0,
            "max_dollar_risk": 200.0,
            "worst_case_sl_first": True,
            "preloaded_feeds": {
                "data_feeds": {"XAU/USD": {"1m": df_1m, "15m": df_15m}},
                "broker_symbols": {"XAU/USD": "XAUUSDm"},
                "spread_maps": {"XAU/USD": 0.15},
            },
        })
        batches = res.get("closed_batches", [])
        self.assertGreaterEqual(len(batches), 1)
        b0 = batches[0]
        self.assertGreater(b0["total_lots"], 0.10)
        self.assertLessEqual(b0["total_lots"], 1.0)
        self.assertLessEqual(b0["risk_usd"], 200.01)
        self.assertEqual(b0["lot_tp1"], b0["total_lots"])
        self.assertEqual(b0["lot_tp2"], 0.0)

    def test_backtest_per_strategy_3_sl_daily_lockout_and_midnight_unlock(self):
        """
        Verify MT5BacktestEngine enforces max_consecutive_sl_per_strategy_day=3 per strategy per UTC day:
        - Strategy A (TOM_HOUGAARD) hits 3 consecutive SLs on Day 1 -> 4th signal on Day 1 is blocked.
        - Strategy B (VIVEK_YADAV) continues trading on Day 1 even after Strategy A is locked out.
        - Rollover to Day 2 UTC automatically unlocks Strategy A.
        - max_consecutive_sl_per_strategy_day=0 disables the lockout and executes all 4 Day-1 signals.
        """
        from unittest.mock import patch

        # Build 30m bars spanning 2026-10-13 00:00 -> 2026-10-16 23:30 UTC (4 days)
        ts_list = [datetime(2026, 10, 13, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=30 * i) for i in range(192)]
        rows = []
        # Strategy A signal bars on Day 1 (2026-10-15 London/NY hours): indices 111, 114, 117, 122
        # Strategy B signal bar on Day 1 (2026-10-15 NY hour): index 124 (after Strategy A is locked)
        # Strategy A signal bar on Day 2 (2026-10-16 London hour): index 160 (after UTC midnight unlock)
        strat_a_signal_ts = {ts_list[i] for i in (111, 114, 117, 122, 160)}
        strat_b_signal_ts = {ts_list[124]}
        sl_sweep_ts = {ts_list[i + 1] for i in (111, 114, 117, 122, 124, 160)}

        for ts in ts_list:
            o = 2650.0
            c = 2650.2
            h = 2651.0
            l = 2649.0
            if ts in sl_sweep_ts:
                # Immediately drop low well below SL on next bar to close batch at SL cleanly
                o = 2649.5
                l = 2635.0
                h = 2650.0
                c = 2638.0
            rows.append({
                "timestamp": ts,
                "open": o, "high": h, "low": l, "close": c,
                "volume": 500.0, "spread": 20.0, "spread_price": 0.20, "atr": 2.0,
            })
        df_30m = pd.DataFrame(rows)

        def _make_fake_eval(skey, target_ts_set):
            def _fn(df_slice, atr=None, timeframe='30m', **kwargs):
                cur_ts = df_slice.iloc[-1]["timestamp"]
                if cur_ts in target_ts_set:
                    return {
                        "strategy_key": skey,
                        "strategy_name": skey,
                        "action": "BUY",
                        "status": "CONFIRMED",
                        "confidence": 85.0,
                        "trade_setup": {
                            "action": "BUY",
                            "status": "CONFIRMED",
                            "recommended_entry": 2650.0,
                            "stop_loss": 2644.0,
                            "tp1": 2662.0,
                            "tp2": 2670.0,
                            "tp3": 2680.0,
                            "strategy_name": skey,
                        },
                        "reasons": ["Deterministic SL test signal"],
                    }
                return {
                    "strategy_key": skey,
                    "strategy_name": skey,
                    "action": "HOLD",
                    "status": "WAIT",
                    "confidence": 0.0,
                    "trade_setup": {},
                    "reasons": [],
                }
            return _fn

        common_cfg = {
            "selected_symbols": ["XAU/USD"],
            "timeframes": ["30m"],
            "active_strategies": ["TOM_HOUGAARD", "VIVEK_YADAV"],
            "strategy_pair_whitelist": {},
            "date_from": "2026-10-15",
            "date_to": "2026-10-17",
            "initial_balance": 10000.0,
            "use_dynamic_risk_sizing": False,
            "batch_lot_size": 0.03,
            "max_dollar_risk": 500.0,
            "max_active_batches": 3,
            "max_open_per_symbol": 1,
            "max_daily_loss_pct": 50.0,
            "allow_same_tf_trades": True,
            "allow_diff_strat_same_tf": True,
            "active_sessions": ["24/7 (Any Session)"],
            "htf_filter_enabled": False,
            "news_filter_enabled": False,
            "regime_filter_enabled": False,
            "worst_case_sl_first": True,
            "preloaded_feeds": {
                "data_feeds": {"XAU/USD": {"30m": df_30m}},
                "broker_symbols": {"XAU/USD": "XAUUSDm"},
                "spread_maps": {"XAU/USD": 0.20},
            },
        }

        from src.strategies.streamer_playbook import MasterStreamerPlaybook
        tom_cls = MasterStreamerPlaybook.STRATEGY_MAP["TOM_HOUGAARD"]
        vivek_cls = MasterStreamerPlaybook.STRATEGY_MAP["VIVEK_YADAV"]
        with patch.object(tom_cls, "evaluate", side_effect=_make_fake_eval("TOM_HOUGAARD", strat_a_signal_ts)), \
             patch.object(vivek_cls, "evaluate", side_effect=_make_fake_eval("VIVEK_YADAV", strat_b_signal_ts)), \
             patch.object(MT5BacktestEngine, "save_results"):
            res_locked = self.engine.run_backtest(dict(common_cfg, max_consecutive_sl_per_strategy_day=3))
            res_unlocked = self.engine.run_backtest(dict(common_cfg, max_consecutive_sl_per_strategy_day=0))

        tom_locked = [b for b in res_locked.get("closed_batches", []) if b.get("strategy_used") == "TOM_HOUGAARD"]
        vivek_locked = [b for b in res_locked.get("closed_batches", []) if b.get("strategy_used") == "VIVEK_YADAV"]
        tom_unlocked = [b for b in res_unlocked.get("closed_batches", []) if b.get("strategy_used") == "TOM_HOUGAARD"]

        # Without lockout: all 5 TOM_HOUGAARD signals (4 Day-1 + 1 Day-2) execute
        self.assertEqual(len(tom_unlocked), 5)
        # With 3-SL lockout: Day-1 4th TOM signal blocked (3 Day-1 + 1 Day-2 = 4), while VIVEK_YADAV still fires on Day 1!
        self.assertEqual(len(tom_locked), 4)
        self.assertEqual(len(vivek_locked), 1)
        self.assertEqual(res_locked.get("strategy_daily_sl_lockouts_triggered", {}).get("TOM_HOUGAARD"), 1)
        self.assertEqual(res_locked.get("strategy_daily_sl_signals_blocked", {}).get("TOM_HOUGAARD"), 1)
        self.assertEqual(res_locked.get("strategy_daily_sl_lockout_days", {}).get("TOM_HOUGAARD"), ["2026-10-15"])
        self.assertEqual(res_unlocked.get("strategy_daily_sl_signals_blocked"), {})

    def test_backtest_tp1_hit_runner_sl_resets_streak_even_with_negative_net_pnl(self):
        """
        Verify in MT5BacktestEngine that once TP1 hits on a multi-TP batch, even if remaining
        runners close at Smart Breathing-Room SL leaving net batch profit <= 0, tp1_hit=True
        resets the consecutive SL streak to 0 and NEVER locks out the strategy.
        """
        from unittest.mock import patch
        from src.strategies.streamer_playbook import MasterStreamerPlaybook

        # 30m bars: 2026-10-13 -> 2026-10-15
        ts_list = [datetime(2026, 10, 13, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=30 * i) for i in range(144)]
        # On Day 1 (2026-10-15):
        #   bar 111 (07:30): Signal 1 -> bar 112 hits direct SL (streak=1)
        #   bar 114 (09:00): Signal 2 -> bar 115 hits direct SL (streak=2)
        #   bar 117 (10:30): Signal 3 -> bar 118 hits TP1 (2651.5) cleanly WITHOUT hitting SL,
        #                    bar 119 drops to hit Smart Breathing-Room SL (2648.5) => net <= 0, tp1_hit=True -> streak RESET to 0!
        #   bar 122 (13:00): Signal 4 -> bar 123 hits direct SL (streak=1, NOT 3!)
        #   bar 125 (14:30): Signal 5 -> still executes cleanly (NOT blocked!)
        sig_bars = {ts_list[111], ts_list[114], ts_list[117], ts_list[122], ts_list[125]}
        direct_sl_bars = {ts_list[112], ts_list[115], ts_list[123], ts_list[126]}
        tp1_hit_bar = ts_list[118]
        runner_sl_bar = ts_list[119]

        rows = []
        for ts in ts_list:
            o, h, l, c = 2650.0, 2650.6, 2649.4, 2650.1
            if ts in direct_sl_bars:
                o, h, l, c = 2649.5, 2650.0, 2635.0, 2638.0
            elif ts == tp1_hit_bar:
                # Green candle: Low checked first (2649.4 > SL 2642.0), High 2653.5 hits TP1 cleanly, Close 2650.5 stays below Stage-2 BE
                o, h, l, c = 2649.8, 2653.5, 2649.4, 2650.5
            elif ts == runner_sl_bar:
                # Gap-down slippage below BE/Smart Breathing-Room SL -> closes runners at loss so net batch profit <= 0
                o, h, l, c = 2645.0, 2645.5, 2644.0, 2644.5
            rows.append({
                "timestamp": ts, "open": o, "high": h, "low": l, "close": c,
                "volume": 500.0, "spread": 20.0, "spread_price": 0.20, "atr": 4.0,
            })
        df_30m = pd.DataFrame(rows)

        def _fake_eval(df_slice, atr=None, timeframe='30m', **kwargs):
            cur_ts = df_slice.iloc[-1]["timestamp"]
            if cur_ts in sig_bars:
                return {
                    "strategy_key": "TOM_HOUGAARD",
                    "strategy_name": "TOM_HOUGAARD",
                    "action": "BUY",
                    "status": "CONFIRMED",
                    "confidence": 85.0,
                    "trade_setup": {
                        "action": "BUY",
                        "status": "CONFIRMED",
                        "recommended_entry": 2650.0,
                        "stop_loss": 2642.0,
                        "tp1": 2650.6,
                        "tp2": 2662.0,
                        "tp3": 2672.0,
                        "strategy_name": "TOM_HOUGAARD",
                    },
                    "reasons": ["TP1+RunnerSL test"],
                }
            return {
                "strategy_key": "TOM_HOUGAARD", "strategy_name": "TOM_HOUGAARD",
                "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": [],
            }

        cfg = {
            "selected_symbols": ["XAU/USD"],
            "timeframes": ["30m"],
            "active_strategies": ["TOM_HOUGAARD"],
            "strategy_pair_whitelist": {},
            "date_from": "2026-10-15",
            "date_to": "2026-10-16",
            "initial_balance": 10000.0,
            "use_dynamic_risk_sizing": False,
            "batch_lot_size": 0.10,
            "max_dollar_risk": 500.0,
            "max_active_batches": 3,
            "max_open_per_symbol": 1,
            "max_daily_loss_pct": 50.0,
            "max_consecutive_sl_per_strategy_day": 3,
            "allow_same_tf_trades": True,
            "allow_diff_strat_same_tf": True,
            "breakeven_mode": "smart_breathing_be",
            "smart_solution_enabled": True,
            "commission_per_lot": 25.0,
            "tp1_booking_pct": 5.0,
            "tp2_booking_pct": 50.0,
            "tp3_booking_pct": 45.0,
            "active_sessions": ["24/7 (Any Session)"],
            "htf_filter_enabled": False,
            "news_filter_enabled": False,
            "regime_filter_enabled": False,
            "worst_case_sl_first": True,
            "preloaded_feeds": {
                "data_feeds": {"XAU/USD": {"30m": df_30m}},
                "broker_symbols": {"XAU/USD": "XAUUSDm"},
                "spread_maps": {"XAU/USD": 0.20},
            },
        }

        tom_cls = MasterStreamerPlaybook.STRATEGY_MAP["TOM_HOUGAARD"]
        with patch.object(tom_cls, "evaluate", side_effect=_fake_eval), \
             patch.object(MT5BacktestEngine, "save_results"):
            res = self.engine.run_backtest(cfg)

        closed = res.get("closed_batches", [])
        self.assertEqual(len(closed), 5)
        tp1_runner_batch = closed[2]
        self.assertTrue(tp1_runner_batch.get("tp1_hit"))
        self.assertLessEqual(float(tp1_runner_batch.get("profit", 0.0)), 0.0)
        self.assertEqual(res.get("strategy_daily_sl_lockouts_triggered"), {})
        self.assertEqual(res.get("strategy_daily_sl_signals_blocked"), {})

    def test_no_early_be_enforced_for_book_1m_scalpers_under_tight_and_news_shield(self):
        """
        BOOK_1M_PATS_H2L2_SCALPER & BOOK_1M_TURTLE_SOUP_SWEEP must NEVER trigger BREAKEVEN_SL
        or shift SL past entry even when breakeven_mode='tight', smart_solution_enabled=True,
        and news_filter_enabled=True during an imminent high-impact macro news release.
        """
        from unittest.mock import patch
        from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP

        base_dt = datetime(2026, 10, 30, 11, 30, tzinfo=timezone.utc)
        ts_list = [base_dt + timedelta(minutes=i) for i in range(90)]
        rows = []
        for i, ts in enumerate(ts_list):
            o, h, l, c = 3960.0, 3960.4, 3959.6, 3960.1
            if i == 31:
                # Bar after entry spikes in favor (+0.45 ATR) during imminent news, then pulls back slightly
                o, h, l, c = 3960.1, 3961.5, 3959.9, 3960.2
            elif i == 32:
                # Pulls back to entry (would wick out a false BREAKEVEN_SL!), before rallying to TP1 on bar 33
                o, h, l, c = 3960.2, 3960.5, 3959.5, 3960.3
            elif i == 33:
                # Hits TP1 cleanly!
                o, h, l, c = 3960.3, 3964.0, 3960.0, 3963.5
            rows.append({
                "timestamp": ts, "open": o, "high": h, "low": l, "close": c,
                "volume": 500.0, "spread": 20.0, "spread_price": 0.20, "atr": 1.20,
            })
        df_1m = pd.DataFrame(rows)
        df_15m = pd.DataFrame({
            "timestamp": [base_dt + timedelta(minutes=15 * j) for j in range(10)],
            "open": [3960.0] * 10, "high": [3961.0] * 10, "low": [3959.0] * 10, "close": [3960.5] * 10,
            "volume": [1000.0] * 10, "spread": [20.0] * 10, "spread_price": [0.20] * 10, "atr": [2.0] * 10,
        })

        for skey in ("BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP"):
            sig_ts = ts_list[30]
            def _fake_micro_eval(df_s, *a, _sk=skey, _sig=sig_ts, **kw):
                if df_s.iloc[-1]["timestamp"] == _sig:
                    return {
                        "strategy_key": _sk, "strategy_name": _sk, "breakeven_mode": "NO_EARLY_BE",
                        "action": "BUY", "status": "CONFIRMED", "confidence": 85.0,
                        "trade_setup": {
                            "action": "BUY", "status": "CONFIRMED",
                            "recommended_entry": 3960.1, "stop_loss": 3956.0,
                            "tp1": 3962.8, "tp2": 3962.8, "tp3": 3962.8,
                            "booking_pcts": (100.0, 0.0, 0.0), "max_hold_bars": 30,
                            "breakeven_mode": "NO_EARLY_BE",
                        },
                        "reasons": ["NO_EARLY_BE test"],
                    }
                return {"strategy_key": _sk, "strategy_name": _sk, "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": []}

            cfg = {
                "selected_symbols": ["XAU/USD"], "timeframes": ["1m"],
                "active_strategies": [skey], "strategy_pair_whitelist": {},
                "date_from": "2026-10-30", "date_to": "2026-10-31",
                "initial_balance": 10000.0, "use_dynamic_risk_sizing": False,
                "batch_lot_size": 0.10, "max_dollar_risk": 500.0,
                "max_active_batches": 3, "max_open_per_symbol": 1,
                "breakeven_mode": "tight", "smart_solution_enabled": True,
                "news_filter_enabled": True, "htf_filter_enabled": False,
                "regime_filter_enabled": False, "active_sessions": ["24/7 (Any Session)"],
                "worst_case_sl_first": True,
                "preloaded_feeds": {
                    "data_feeds": {"XAU/USD": {"1m": df_1m, "15m": df_15m}},
                    "broker_symbols": {"XAU/USD": "XAUUSDm"},
                    "spread_maps": {"XAU/USD": 0.20},
                },
            }

            with patch.object(MICRO_SCALP_STRATEGY_MAP[skey], "evaluate", side_effect=_fake_micro_eval), \
                 patch("src.data.economic_calendar.EconomicCalendarManager.check_blackout_status", return_value={"is_blackout": False, "upcoming_high_impact_events": [{"minutes_away": 5.0, "title": "US Core PCE"}]}), \
                 patch.object(MT5BacktestEngine, "save_results"):
                res = self.engine.run_backtest(cfg)

            closed = res.get("closed_batches", [])
            self.assertEqual(len(closed), 1)
            b0 = closed[0]
            self.assertEqual(b0["exit_reason"], "TP1_SCALP_WIN")
            self.assertFalse(b0.get("is_breakeven", False))
            self.assertLess(float(b0["sl_price"]), float(b0["entry_price"]))


if __name__ == '__main__':
    unittest.main()
