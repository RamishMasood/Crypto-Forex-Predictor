"""Anti-regression & 5-layer parity tests for Gatekeeper-promoted swarm scalpers."""
import json
import os
import unittest
from datetime import datetime, timezone

from src.config.preset_loader import VERIFIED_CENT_PRESETS, apply_verified_cent_preset
from src.engine.autonomous_manager import STRATEGY_METADATA as AUTO_META, SWARM_SCALP_STRATEGIES as AUTO_SWARM
from src.engine.backtest_engine import AVAILABLE_STRATEGIES as BT_AVAIL, STRATEGY_METADATA as BT_META
from src.engine.session_manager import SessionManager
from src.engine.trade_geometry import compute_ui_leg_splits, compute_ui_levels
from src.strategies.streamer_playbook import MasterStreamerPlaybook
from src.strategies.swarm_scalp_strategies import _norm_symbol

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROMOTED_KEYS = ("SWARM_PDH_PDL_LIQ_RECLAIM", "SWARM_GOLD_SESSION_PULLBACK_LIMIT")


class TestSwarmWiringParity(unittest.TestCase):
    def test_5_layer_strategy_registration_parity(self):
        for key in PROMOTED_KEYS:
            self.assertIn(key, MasterStreamerPlaybook.STRATEGY_MAP)
            self.assertIn(key, BT_AVAIL)
            self.assertIn(key, BT_META)
            self.assertIn(key, AUTO_META)
            self.assertIn(key, AUTO_SWARM)
            cls = MasterStreamerPlaybook.STRATEGY_MAP[key]
            self.assertEqual(cls.BE_MODE, "NO_EARLY_BE")
        self.assertIn("TOM_HOUGAARD", MasterStreamerPlaybook.STRATEGY_MAP)

    def test_session_manager_honors_user_ui_sessions(self):
        dt_asian = datetime(2025, 6, 4, 2, 0, tzinfo=timezone.utc)
        dt_ldn = datetime(2025, 6, 4, 9, 0, tzinfo=timezone.utc)
        for key in PROMOTED_KEYS:
            self.assertNotIn(key, SessionManager.STRATEGY_SPECIFIC_WINDOWS)
            ok_asian, _ = SessionManager.is_strategy_session_allowed(
                key, dt=dt_asian, generic_allowed_sessions=["London Session"], asset_type="forex"
            )
            ok_ldn, _ = SessionManager.is_strategy_session_allowed(
                key, dt=dt_ldn, generic_allowed_sessions=["London Session"], asset_type="forex"
            )
            self.assertFalse(ok_asian)
            self.assertTrue(ok_ldn)

    def test_swarm_presets_safe_editable_and_tom_off(self):
        for pid in ("swarm_raw_dual_regime", "swarm_cent_gold_core"):
            self.assertIn(pid, VERIFIED_CENT_PRESETS)
            out = apply_verified_cent_preset(pid, {"enabled": False}, is_autonomous=True)
            self.assertFalse(out["enabled"])
            self.assertFalse(out["isolated_news_sniper_enabled"])
            self.assertFalse(out["tom_allow_all_assets"])
            self.assertNotIn("TOM_HOUGAARD", out["active_strategies"])
            self.assertTrue(out["worst_case_sl_first"])
            self.assertTrue(out["news_filter_enabled"])
            self.assertEqual(out["max_open_per_symbol"], 1)
            self.assertEqual(out["tp1_booking_pct"], 100.0)
            self.assertEqual(out["tp2_booking_pct"], 0.0)
            self.assertEqual(out["tp3_booking_pct"], 0.0)
            # Confirm deep copy / full editability
            out["selected_symbols"].append("EUR/USD")
            self.assertNotIn("EUR/USD", VERIFIED_CENT_PRESETS[pid]["selected_symbols"])

    def test_trade_geometry_100_0_0_parity(self):
        lvls = compute_ui_levels("BUY", entry_price=2650.0, atr=10.0, sl_atr_mult=1.0, tp1_atr_mult=0.60, tp2_rr=1.2, tp3_rr=1.5, digits=2)
        self.assertAlmostEqual(lvls["sl"], 2640.0)
        self.assertAlmostEqual(lvls["tp1"], 2656.0)
        splits = compute_ui_leg_splits(0.30, tp1_pct=100.0, tp2_pct=0.0, tp3_pct=0.0)
        self.assertEqual(splits, (0.30, 0.0, 0.0))

    def test_cent_symbol_normalization_and_safety_lock(self):
        self.assertEqual(_norm_symbol("XAUUSDc"), "XAUUSD")
        self.assertEqual(_norm_symbol("BTCUSDc"), "BTCUSD")
        self.assertEqual(_norm_symbol("XAU/USD"), "XAUUSD")
        settings_path = os.path.join(ROOT_DIR, ".autonomous_trader_settings.json")
        with open(settings_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        self.assertFalse(st.get("enabled", True))


if __name__ == "__main__":
    unittest.main()
