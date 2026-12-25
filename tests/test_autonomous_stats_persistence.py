import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from src.config.preset_loader import apply_verified_cent_preset
from src.engine.autonomous_manager import AutonomousTraderEngine, compute_autonomous_pnl_summary
import src.engine.autonomous_manager as am_mod


class TestAutonomousStatsPersistence(unittest.TestCase):
    def test_pnl_summary_dedup_and_total_invariant(self):
        state = {
            "open_batches": {
                "b1": {"status": "OPEN", "symbol": "XAU/USD", "tickets": [101]},
            },
            "closed_batches": [
                {"batch_id": "c1", "symbol": "XAU/USD", "profit": 25.50},
                {"batch_id": "c1", "symbol": "XAU/USD", "profit": 25.50},  # duplicate leg
                {"batch_id": "c2", "symbol": "XAU/USD", "profit": -10.00},
                {"batch_id": "c3", "symbol": "XAU/USD", "profit": 0.01},   # BE
            ],
        }
        fake_mt5 = SimpleNamespace(
            account_info=lambda: SimpleNamespace(currency="USC"),
            positions_get=lambda: [
                SimpleNamespace(ticket=101, magic=999, symbol="XAUUSDc", profit=6.25, swap=-0.25),
                SimpleNamespace(ticket=999, magic=123, symbol="EURUSDc", profit=500.0, swap=0.0),  # manual
            ],
        )
        res = compute_autonomous_pnl_summary(state=state, magic_number=999, mt5_module=fake_mt5, eps=0.05)
        self.assertEqual(res["currency"], "USC")
        self.assertEqual((res["wins"], res["losses"], res["breakevens"]), (1, 1, 1))
        self.assertAlmostEqual(res["net_realized_pnl"], 15.51, places=2)
        self.assertAlmostEqual(res["live_floating_pnl"], 6.00, places=2)
        self.assertAlmostEqual(res["total_pnl"], round(res["net_realized_pnl"] + res["live_floating_pnl"], 2), places=2)

    def test_stats_survive_presets_restart_and_mt5_disconnect(self):
        orig_state_file = am_mod.STATE_FILE
        try:
            with tempfile.TemporaryDirectory() as tmp:
                am_mod.STATE_FILE = os.path.join(tmp, "auto_state.json")
                payload = {
                    "open_batches": {},
                    "closed_batches": [
                        {"batch_id": "c1", "symbol": "XAU/USD", "profit": 18.0},
                        {"batch_id": "c2", "symbol": "XAU/USD", "profit": -9.0},
                    ],
                    "stats_reset_utc": datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc).isoformat(),
                }
                AutonomousTraderEngine.save_state(payload)

                # Applying presets never touches state file
                apply_verified_cent_preset("cent_gold_5m_safest", {"enabled": False}, is_autonomous=True)
                apply_verified_cent_preset("raw_dual_xau5m_btc15m", {"enabled": False}, is_autonomous=True)

                # Re-load from disk (simulates restart / rerun)
                reloaded = AutonomousTraderEngine.load_state()
                self.assertEqual(len(reloaded["closed_batches"]), 2)
                self.assertEqual(reloaded["stats_reset_utc"], payload["stats_reset_utc"])

                # Simulated MT5 disconnect must NOT corrupt realized stats
                class _OfflineMT5:
                    @staticmethod
                    def account_info():
                        raise RuntimeError("offline")
                    @staticmethod
                    def positions_get():
                        return None

                off = compute_autonomous_pnl_summary(state=reloaded, mt5_module=_OfflineMT5())
                self.assertFalse(off["mt5_connected"])
                self.assertAlmostEqual(off["net_realized_pnl"], 9.0, places=2)
                self.assertAlmostEqual(off["live_floating_pnl"], 0.0, places=2)
                self.assertAlmostEqual(off["total_pnl"], 9.0, places=2)
        finally:
            am_mod.STATE_FILE = orig_state_file

    def test_swarm_strategy_map_runtime_evaluate_no_import_error(self):
        import pandas as pd
        from src.strategies.swarm_scalp_strategies import SWARM_STRATEGY_MAP, SWARM_SCALP_STRATEGY_MAP
        self.assertIs(SWARM_STRATEGY_MAP, SWARM_SCALP_STRATEGY_MAP)
        ts15 = pd.date_range("2026-12-20", periods=100, freq="15min", tz="UTC")
        ts1h = pd.date_range("2026-12-15", periods=80, freq="1h", tz="UTC")
        df15 = pd.DataFrame({"timestamp": ts15, "open": 2650.0, "high": 2652.0, "low": 2648.0, "close": 2651.0, "volume": 100.0})
        df1h = pd.DataFrame({"timestamp": ts1h, "open": 2640.0, "high": 2655.0, "low": 2635.0, "close": 2650.0, "volume": 400.0})
        r_btc = SWARM_STRATEGY_MAP["SWARM_PDH_PDL_LIQ_RECLAIM"].evaluate(df15, atr=50.0, timeframe="15m", symbol="BTC/USD", df_1h=df1h)
        r_xau = SWARM_STRATEGY_MAP["SWARM_GOLD_SESSION_PULLBACK_LIMIT"].evaluate(df15, atr=2.0, timeframe="15m", symbol="XAU/USD", df_1h=df1h)
        self.assertIsInstance(r_btc, dict)
        self.assertIsInstance(r_xau, dict)
        self.assertIn("action", r_btc)
        self.assertIn("action", r_xau)


if __name__ == "__main__":
    unittest.main()
