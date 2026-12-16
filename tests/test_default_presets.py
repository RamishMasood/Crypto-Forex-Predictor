import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.config.preset_loader import (
    DEFAULT_PRESETS_PATH,
    get_autonomous_default_settings,
    get_backtest_default_settings,
    load_default_presets,
)
from src.engine.autonomous_manager import AutonomousTraderEngine
from src.engine.backtest_engine import MT5BacktestEngine


class TestDefaultEnginePresets(unittest.TestCase):
    def test_default_json_is_valid_and_complete(self):
        self.assertTrue(os.path.exists(DEFAULT_PRESETS_PATH))
        data = load_default_presets()
        self.assertEqual(data["validated_benchmark"]["strategy"], "SESSION_MICRO_ORB_BREAKOUT")
        self.assertFalse(data["autonomous_engine"]["auto_start"])
        self.assertEqual(data["autonomous_engine"]["geometry_and_targets"]["breakeven_mode"], "AFTER_TP1_ONLY")
        self.assertEqual(data["backtesting_engine"]["geometry_and_targets"]["breakeven_mode"], "AFTER_TP1_ONLY")

    def test_engines_initialize_from_default_json_when_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            auto_cfg = os.path.join(tmpdir, "auto_settings.json")
            bt_cfg = os.path.join(tmpdir, "bt_settings.json")
            with patch("src.engine.autonomous_manager.SETTINGS_FILE", auto_cfg), \
                 patch("src.engine.backtest_engine.BACKTEST_SETTINGS_FILE", bt_cfg):
                a = AutonomousTraderEngine.load_settings()
                b = MT5BacktestEngine.load_settings()

        self.assertFalse(a["enabled"])
        self.assertEqual(a["active_strategies"], ["SESSION_MICRO_ORB_BREAKOUT"])
        self.assertEqual(a["selected_symbols"], ["XAU/USD"])
        self.assertEqual(a["timeframes"], ["5m"])
        self.assertEqual(a["micro_risk_pct"], 0.75)
        self.assertEqual(a["max_daily_loss_pct"], 3.0)
        self.assertEqual(a["max_dollar_risk"], 0.0)
        self.assertEqual((a["tp1_booking_pct"], a["tp2_booking_pct"], a["tp3_booking_pct"]), (60.0, 40.0, 0.0))
        self.assertFalse(a["htf_filter_enabled"])
        self.assertTrue(a["orb_vol_regime_enabled"])
        self.assertEqual(a["orb_vol_regime_mult"], 0.90)

        self.assertEqual(b["active_strategies"], ["SESSION_MICRO_ORB_BREAKOUT"])
        self.assertEqual(b["selected_symbols"], ["XAU/USD"])
        self.assertEqual(b["timeframes"], ["5m"])
        self.assertEqual(b["initial_balance"], 1000.0)
        self.assertEqual(b["micro_risk_pct"], 0.75)
        self.assertEqual(b["max_daily_loss_pct"], 3.0)
        self.assertEqual((b["tp1_booking_pct"], b["tp2_booking_pct"], b["tp3_booking_pct"]), (60.0, 40.0, 0.0))
        self.assertFalse(b["htf_filter_enabled"])
        self.assertTrue(b["orb_vol_regime_enabled"])
        self.assertEqual(b["orb_vol_regime_mult"], 0.90)

    def test_autonomous_max_dollar_risk_zero_and_pillar_bypass(self):
        with open(os.path.join(ROOT_DIR, "src", "engine", "autonomous_manager.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("if max_dollar_risk > 0 and actual_risk_usd > max_dollar_risk:", src)
        self.assertIn("is_default_eligible = (p_cnt >= min(active_min_pillars, total_req))", src)
        self.assertIn("if strat_key == 'DEFAULT':", src)

    def test_reset_preserves_trade_history_and_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            auto_cfg = os.path.join(tmpdir, "auto_settings.json")
            auto_state = os.path.join(tmpdir, "auto_state.json")
            bt_cfg = os.path.join(tmpdir, "bt_settings.json")
            bt_state = os.path.join(tmpdir, "bt_state.json")

            sample_auto_state = {"total_trades_taken": 5, "closed_batches": [{"ticket": 12345, "profit": 18.5}]}
            sample_bt_state = {"last_results": {"total_trades": 46, "net_profit": 172.48}}
            with open(auto_state, "w", encoding="utf-8") as f:
                json.dump(sample_auto_state, f)
            with open(bt_state, "w", encoding="utf-8") as f:
                json.dump(sample_bt_state, f)

            with patch("src.engine.autonomous_manager.SETTINGS_FILE", auto_cfg), \
                 patch("src.engine.autonomous_manager.STATE_FILE", auto_state), \
                 patch("src.engine.backtest_engine.BACKTEST_SETTINGS_FILE", bt_cfg), \
                 patch("src.engine.backtest_engine.BACKTEST_STATE_FILE", bt_state):
                AutonomousTraderEngine.reset_to_default_settings()
                MT5BacktestEngine.reset_to_default_settings()

            with open(auto_state, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), sample_auto_state)
            with open(bt_state, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), sample_bt_state)

    def test_app_ui_reset_and_save_buttons_present(self):
        with open(os.path.join(ROOT_DIR, "app.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("btn_reset_defaults_auto", src)
        self.assertIn("btn_reset_defaults_bt", src)
        self.assertIn("btn_save_defaults_auto", src)
        self.assertIn("btn_save_defaults_bt", src)


if __name__ == "__main__":
    unittest.main()
