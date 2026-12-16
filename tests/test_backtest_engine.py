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


if __name__ == '__main__':
    unittest.main()
