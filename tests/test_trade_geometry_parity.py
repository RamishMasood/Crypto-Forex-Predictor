import unittest
from src.engine.trade_geometry import compute_ui_levels, compute_ui_leg_splits, format_ui_config_log


class TestTradeGeometryParity(unittest.TestCase):
    def test_compute_ui_levels_exact_preset1_and_custom(self):
        # Preset 1: SL=1.00x ATR, TP1=0.55x ATR, TP2=1.20R, TP3=1.50R
        lv_buy = compute_ui_levels("BUY", 2650.0, 2.0, 1.00, 0.55, 1.20, 1.50, digits=2)
        self.assertAlmostEqual(lv_buy["sl"], 2648.0, places=2)
        self.assertAlmostEqual(lv_buy["tp1"], 2651.10, places=2)
        self.assertAlmostEqual(lv_buy["tp2"], 2652.40, places=2)
        self.assertAlmostEqual(lv_buy["tp3"], 2653.00, places=2)
        self.assertAlmostEqual(lv_buy["tp1_rr"], 0.55, places=4)

        lv_sell = compute_ui_levels("SELL", 2650.0, 2.0, 1.00, 0.55, 1.20, 1.50, digits=2)
        self.assertAlmostEqual(lv_sell["sl"], 2652.0, places=2)
        self.assertAlmostEqual(lv_sell["tp1"], 2648.90, places=2)
        self.assertAlmostEqual(lv_sell["tp2"], 2647.60, places=2)
        self.assertAlmostEqual(lv_sell["tp3"], 2647.00, places=2)

        # Custom UI change: SL=1.50, TP1=0.80, TP2=1.60R, TP3=2.20R
        lv_custom = compute_ui_levels("BUY", 100.0, 10.0, 1.50, 0.80, 1.60, 2.20, digits=2)
        self.assertAlmostEqual(lv_custom["sl"], 85.0, places=2)
        self.assertAlmostEqual(lv_custom["tp1"], 108.0, places=2)
        self.assertAlmostEqual(lv_custom["tp2"], 124.0, places=2)
        self.assertAlmostEqual(lv_custom["tp3"], 133.0, places=2)

    def test_compute_ui_leg_splits_exact_and_priority(self):
        # 65/20/15 on 1.00 lot -> (0.65, 0.20, 0.15)
        self.assertEqual(compute_ui_leg_splits(1.00, 65.0, 20.0, 15.0, 0.01, 0.01), (0.65, 0.20, 0.15))
        # 50/30/20 on 1.00 lot -> (0.50, 0.30, 0.20)
        self.assertEqual(compute_ui_leg_splits(1.00, 50.0, 30.0, 20.0, 0.01, 0.01), (0.50, 0.30, 0.20))
        # 85/15/0 on 1.00 lot -> 2 legs (0.85, 0.15, 0.0)
        self.assertEqual(compute_ui_leg_splits(1.00, 85.0, 15.0, 0.0, 0.01, 0.01), (0.85, 0.15, 0.0))
        # 100/0/0 on 0.50 lot -> 1 leg (0.50, 0.0, 0.0)
        self.assertEqual(compute_ui_leg_splits(0.50, 100.0, 0.0, 0.0, 0.01, 0.01), (0.50, 0.0, 0.0))
        # Tiny lot 0.01 prioritizes TP1 (never drops TP1)
        self.assertEqual(compute_ui_leg_splits(0.01, 65.0, 20.0, 15.0, 0.01, 0.01), (0.01, 0.0, 0.0))
        # 0.02 lot prioritizes TP1 + TP2
        self.assertEqual(compute_ui_leg_splits(0.02, 65.0, 20.0, 15.0, 0.01, 0.01), (0.01, 0.01, 0.0))

    def test_format_ui_config_log(self):
        msg = format_ui_config_log({
            "sl_atr_mult": 1.00, "tp1_atr_mult": 0.55,
            "tp2_rr_mult": 1.20, "tp3_rr_mult": 1.50,
            "tp1_booking_pct": 65.0, "tp2_booking_pct": 20.0, "tp3_booking_pct": 15.0,
            "active_sessions": ["London Session", "New York Session"],
            "max_dollar_risk": 10.0, "execution_mode": "NATIVE",
        })
        self.assertIn("UI_CONFIG_APPLIED:", msg)
        self.assertIn("SL=1.00xATR", msg)
        self.assertIn("TP1=0.55xATR", msg)
        self.assertIn("Split=65/20/15", msg)
        self.assertIn("Mode=NATIVE", msg)


if __name__ == "__main__":
    unittest.main()
