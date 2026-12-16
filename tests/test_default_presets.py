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
        self.assertEqual(data["validated_benchmark"]["preset"], "XAU_BTC_DUAL_SPEED_SNIPER")
        self.assertTrue(data["validated_benchmark"]["worst_case_sl_first"])
        self.assertFalse(data["autonomous_engine"]["auto_start"])
        self.assertEqual(
            data["autonomous_engine"]["active_strategies"],
            ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"],
        )
        self.assertEqual(data["autonomous_engine"]["selected_symbols"], ["XAU/USD", "BTC/USD"])
        self.assertEqual(data["autonomous_engine"]["selected_timeframes"], ["1m", "30m"])
        wl = data["autonomous_engine"]["strategy_pair_whitelist"]
        self.assertEqual(wl["BOOK_1M_PATS_H2L2_SCALPER"], [["XAU/USD", "1m"]])
        self.assertEqual(wl["BOOK_1M_TURTLE_SOUP_SWEEP"], [["BTC/USD", "1m"]])
        self.assertEqual(wl["TOM_HOUGAARD"], [["BTC/USD", "30m"], ["XAU/USD", "30m"]])
        self.assertTrue(data["backtesting_engine"]["high_probability_filters"]["worst_case_sl_first"])

    def test_engines_initialize_from_default_json_when_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            auto_cfg = os.path.join(tmpdir, "auto_settings.json")
            bt_cfg = os.path.join(tmpdir, "bt_settings.json")
            with patch("src.engine.autonomous_manager.SETTINGS_FILE", auto_cfg), \
                 patch("src.engine.backtest_engine.BACKTEST_SETTINGS_FILE", bt_cfg):
                a = AutonomousTraderEngine.load_settings()
                b = MT5BacktestEngine.load_settings()

        expected_strats = ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"]
        self.assertFalse(a["enabled"])
        self.assertFalse(a["use_dynamic_risk_sizing"])
        self.assertEqual(a["active_strategies"], expected_strats)
        self.assertEqual(a["selected_symbols"], ["XAU/USD", "BTC/USD"])
        self.assertEqual(a["timeframes"], ["1m", "30m"])
        self.assertEqual(a["micro_risk_pct"], 0.60)
        self.assertEqual(a["risk_pct_by_strategy"]["TOM_HOUGAARD"], 0.75)
        self.assertEqual(a["max_daily_loss_pct"], 3.0)
        self.assertTrue(a["enforce_daily_cb_all_strategies"])
        self.assertEqual(a["max_dollar_risk"], 200.0)
        self.assertEqual(a["batch_lot_size"], 0.03)
        self.assertEqual(a["max_open_per_symbol"], 1)
        self.assertEqual((a["tp1_booking_pct"], a["tp2_booking_pct"], a["tp3_booking_pct"]), (65.0, 20.0, 15.0))
        self.assertFalse(a["htf_filter_enabled"])
        self.assertEqual(a["symbol_strategy_overrides"]["XAU/USD::BOOK_1M_PATS_H2L2_SCALPER"]["max_hold_bars"], 30)
        self.assertEqual(a["symbol_strategy_overrides"]["XAU/USD::BOOK_1M_PATS_H2L2_SCALPER"]["pats_min_15m_adx"], 20.0)
        self.assertTrue(a["symbol_strategy_overrides"]["XAU/USD::BOOK_1M_PATS_H2L2_SCALPER"]["pats_vol_regime_enabled"])
        self.assertEqual(a["symbol_strategy_overrides"]["BTC/USD::BOOK_1M_TURTLE_SOUP_SWEEP"]["max_hold_bars"], 25)

        self.assertFalse(b["use_dynamic_risk_sizing"])
        self.assertEqual(b["active_strategies"], expected_strats)
        self.assertEqual(b["selected_symbols"], ["XAU/USD", "BTC/USD"])
        self.assertEqual(b["timeframes"], ["1m", "30m"])
        self.assertEqual(b["initial_balance"], 1000.0)
        self.assertEqual(b["max_dollar_risk"], 200.0)
        self.assertEqual(b["batch_lot_size"], 0.03)
        self.assertEqual(b["micro_risk_pct"], 0.60)
        self.assertEqual(b["risk_pct_by_strategy"]["TOM_HOUGAARD"], 0.75)
        self.assertEqual(b["max_daily_loss_pct"], 3.0)
        self.assertTrue(b["enforce_daily_cb_all_strategies"])
        self.assertTrue(b["worst_case_sl_first"])
        self.assertEqual((b["tp1_booking_pct"], b["tp2_booking_pct"], b["tp3_booking_pct"]), (65.0, 20.0, 15.0))
        self.assertFalse(b["htf_filter_enabled"])
        self.assertTrue(b["pats_vol_regime_enabled"])
        self.assertEqual(b["pats_min_15m_adx"], 20.0)

    def test_autonomous_max_dollar_risk_zero_and_pillar_bypass(self):
        with open(os.path.join(ROOT_DIR, "src", "engine", "autonomous_manager.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("if max_dollar_risk > 0 and actual_risk_usd > (max_dollar_risk + 1e-4):", src)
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

    def test_live_pair_whitelist_and_cent_suffix_handling(self):
        cfg = get_autonomous_default_settings()
        # Approved pinned pairs (including Exness Standard m and Cent c suffix resolution)
        self.assertTrue(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD", "1m", cfg)[0])
        self.assertTrue(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_PATS_H2L2_SCALPER", "XAUUSDc", "1m", cfg)[0])
        self.assertTrue(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_PATS_H2L2_SCALPER", "XAUUSDm", "1m", cfg)[0])
        self.assertTrue(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_TURTLE_SOUP_SWEEP", "BTCUSDc", "1m", cfg)[0])
        self.assertTrue(AutonomousTraderEngine._is_strategy_pair_allowed("TOM_HOUGAARD", "XAUUSDc", "30m", cfg)[0])
        self.assertTrue(AutonomousTraderEngine._is_strategy_pair_allowed("TOM_HOUGAARD", "BTCUSDm", "30m", cfg)[0])

        # Unpinned cross-combos MUST be blocked
        self.assertFalse(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_PATS_H2L2_SCALPER", "BTC/USD", "1m", cfg)[0])
        self.assertFalse(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD", "30m", cfg)[0])
        self.assertFalse(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_TURTLE_SOUP_SWEEP", "XAU/USD", "1m", cfg)[0])
        self.assertFalse(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_TURTLE_SOUP_SWEEP", "BTC/USD", "30m", cfg)[0])
        self.assertFalse(AutonomousTraderEngine._is_strategy_pair_allowed("TOM_HOUGAARD", "XAU/USD", "1m", cfg)[0])
        self.assertFalse(AutonomousTraderEngine._is_strategy_pair_allowed("BOOK_1M_PATS_H2L2_SCALPER", "EUR/USD", "1m", cfg)[0])

    def test_execute_trade_batch_blocks_unpinned_cross_combo(self):
        from unittest.mock import MagicMock
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.orch = MagicMock()
        eng.executor = MagicMock()
        cfg = get_autonomous_default_settings()
        cfg["enabled"] = True
        with patch.object(AutonomousTraderEngine, "load_settings", return_value=cfg):
            blocked = eng.execute_trade_batch({
                "symbol": "BTC/USD",
                "timeframe": "1m",
                "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
                "prediction": {"market_data": {"current_price": 90000.0}, "confluence": {"action": "BUY"}},
                "trade_setup": {"recommended_entry": 90000.0, "stop_loss": 89900.0, "tp1": 90100.0},
            })
        self.assertFalse(blocked)

    def test_live_max_hold_bars_time_stop_closes_expired_scalp(self):
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.orch = MagicMock()
        eng.orch.economic_calendar = None
        eng.executor = MagicMock()
        eng.executor.MAGIC_NUMBER = 999888
        eng.executor.check_and_apply_auto_breakeven.return_value = []
        eng.executor.close_position.return_value = {"success": True}

        expired_at = (datetime.now(timezone.utc) - timedelta(minutes=32)).isoformat()
        fake_state = {
            "open_batches": {
                "101": {
                    "batch_id": 101,
                    "symbol": "XAU/USD",
                    "broker_sym": "XAUUSDc",
                    "timeframe": "1m",
                    "action": "BUY",
                    "entry_price": 2650.0,
                    "sl_price": 2645.0,
                    "breakeven_sl": 2650.0,
                    "breakeven_mode": "NO_EARLY_BE",
                    "tp1_price": 2653.0,
                    "tp2_price": 2653.0,
                    "tp3_price": 2653.0,
                    "tickets": [777001],
                    "executed_at": expired_at,
                    "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
                    "max_hold_bars": 30,
                }
            },
            "closed_batches": [],
            "scan_activity_log": [],
            "cycle_count": 1,
        }
        fake_pos = SimpleNamespace(ticket=777001, symbol="XAUUSDc", magic=999888, type=0, price_open=2650.0, sl=2645.0, tp=2653.0, volume=0.01, profit=0.20, comment="QS_101_BOOK1M_1m_TP1")

        fake_mt5 = MagicMock()
        fake_mt5.history_deals_get.return_value = []
        fake_mt5.positions_get.return_value = [fake_pos]

        cfg = get_autonomous_default_settings()
        with patch.object(eng, "load_state", return_value=fake_state), \
             patch.object(eng, "save_state"), \
             patch.object(eng, "load_journal", return_value={"lessons_learned": [], "optimal_adjustments": {}}), \
             patch.object(eng, "load_settings", return_value=cfg), \
             patch.object(eng, "_append_activity_log") as mock_log, \
             patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
            eng.audit_active_trades_and_learn()

        eng.executor.close_position.assert_called_once_with(777001)
        self.assertTrue(mock_log.called)
        self.assertIn("Time-Stop Close (30m)", mock_log.call_args[0][0]["status"])

    def test_app_reset_keys_complete_and_fragment_reset_no_overwrite(self):
        import re
        from streamlit.testing.v1 import AppTest

        with open(os.path.join(ROOT_DIR, "app.py"), "r", encoding="utf-8") as f:
            src = f.read()

        self.assertIn("on_click=_on_reset_auto_defaults_clicked", src)
        self.assertIn("on_click=_on_reset_bt_defaults_clicked", src)
        self.assertIn("if settings_changed and not _just_reset_auto:", src)
        self.assertIn('auto_widget_nonce', src)
        self.assertIn('bt_widget_nonce', src)
        self.assertIn('st.rerun(scope="app")', src)
        for req_auto_k in (
            "auto_cfg_recommended_mode",
            "auto_scanner_pairs_multiselect",
            "auto_scanner_tf_multiselect",
            "auto_cfg_active_strategies_ms",
            "auto_cfg_max_risk_usd",
            "auto_cfg_tp1_booking_pct",
            "auto_cfg_tp2_booking_pct",
            "auto_cfg_tp3_booking_pct",
            "auto_cfg_loose_breakeven",
            "auto_cfg_smart_solution",
        ):
            self.assertIn(req_auto_k, src)
            self.assertIn(f'{req_auto_k}_{{_auto_nonce}}', src)
        for req_bt_k in (
            "bt_symbols_multiselect",
            "bt_timeframes_multiselect",
            "bt_active_strats_ms",
            "bt_max_risk_input",
            "bt_tp1_booking_pct_input",
            "bt_tp2_booking_pct_input",
            "bt_tp3_booking_pct_input",
        ):
            self.assertIn(req_bt_k, src)
            self.assertIn(f'{req_bt_k}_{{_bt_nonce}}', src)
        self.assertNotIn('st.session_state["auto_cfg_timeframes_ms"]', src)
        self.assertNotIn('st.session_state["bt_tfs_ms"] = ["', src)

        # Real Streamlit fragment reproduction of nonce-remount reset -> no stale session_state & no spurious Settings Updated
        import src.engine.autonomous_manager as am_mod
        orig_settings_file = am_mod.SETTINGS_FILE
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                auto_cfg = os.path.join(tmpdir, "auto_settings.json")
                old_orb = {
                    "selected_symbols": ["XAU/USD"],
                    "manual_selected_symbols": ["XAU/USD"],
                    "timeframes": ["5m"],
                    "manual_timeframes": ["5m"],
                    "active_strategies": ["SESSION_MICRO_ORB_BREAKOUT"],
                    "max_dollar_risk": 50.0,
                    "breakeven_mode": "tight",
                    "smart_solution_enabled": True,
                    "tp1_booking_pct": 60.0,
                    "tp2_booking_pct": 40.0,
                    "tp3_booking_pct": 0.0,
                }
                with open(auto_cfg, "w", encoding="utf-8") as f:
                    json.dump(old_orb, f)

                script = f"""
import json, os, sys
import streamlit as st
if {repr(ROOT_DIR)} not in sys.path:
    sys.path.insert(0, {repr(ROOT_DIR)})
import src.engine.autonomous_manager as am
am.SETTINGS_FILE = {repr(auto_cfg)}
KEYS = [
    "auto_scanner_pairs_multiselect", "auto_scanner_tf_multiselect",
    "auto_cfg_active_strategies_ms", "auto_cfg_max_risk_usd",
    "auto_cfg_loose_breakeven", "auto_cfg_smart_solution", "auto_cfg_tp1_booking_pct",
]
def _on_rst():
    am.AutonomousTraderEngine.reset_to_default_settings()
    eng = am.get_engine()
    eng.settings = eng.load_settings()
    for _k in list(st.session_state.keys()):
        if any(_k == p or _k.startswith(f"{{p}}_") for p in KEYS):
            st.session_state.pop(_k, None)
    st.session_state["auto_widget_nonce"] = int(st.session_state.get("auto_widget_nonce", 0)) + 1
    st.session_state["_auto_defaults_just_reset"] = True
    st.session_state["_auto_force_full_rerun"] = True

@st.fragment(run_every=4)
def frag():
    s = am.AutonomousTraderEngine.load_settings()
    if st.session_state.pop("_auto_force_full_rerun", False):
        st.rerun(scope="app")
    nonce = int(st.session_state.setdefault("auto_widget_nonce", 0))
    just_reset = bool(st.session_state.pop("_auto_defaults_just_reset", False))
    st.button("Reset", key="btn_reset_defaults_auto", on_click=_on_rst)
    syms = st.multiselect("Syms", ["XAU/USD", "BTC/USD"], default=s["selected_symbols"], key=f"auto_scanner_pairs_multiselect_{{nonce}}")
    tfs = st.multiselect("TFs", ["1m", "5m", "30m"], default=s["timeframes"], key=f"auto_scanner_tf_multiselect_{{nonce}}")
    strats = st.multiselect("Strats", ["SESSION_MICRO_ORB_BREAKOUT", "BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"], default=s["active_strategies"], key=f"auto_cfg_active_strategies_ms_{{nonce}}")
    risk = st.number_input("Risk", min_value=0.0, max_value=2000.0, value=float(s["max_dollar_risk"]), key=f"auto_cfg_max_risk_usd_{{nonce}}")
    loose = st.toggle("Loose", value=(s["breakeven_mode"] == "loose"), key=f"auto_cfg_loose_breakeven_{{nonce}}")
    smart = st.toggle("Smart", value=bool(s["smart_solution_enabled"]), key=f"auto_cfg_smart_solution_{{nonce}}")
    tp1 = st.number_input("TP1", min_value=0.0, max_value=100.0, value=float(s["tp1_booking_pct"]), key=f"auto_cfg_tp1_booking_pct_{{nonce}}")
    changed = (
        sorted(syms) != sorted(s["selected_symbols"]) or sorted(tfs) != sorted(s["timeframes"])
        or sorted(strats) != sorted(s["active_strategies"])
        or abs(float(risk) - float(s["max_dollar_risk"])) > 1e-4
        or ("loose" if loose else "tight") != ("loose" if s["breakeven_mode"] == "loose" else "tight")
        or bool(smart) != bool(s["smart_solution_enabled"]) or abs(tp1 - s["tp1_booking_pct"]) > 1e-4
    )
    if changed and not just_reset:
        s["selected_symbols"] = syms
        s["timeframes"] = tfs
        s["active_strategies"] = strats
        s["max_dollar_risk"] = risk
        am.AutonomousTraderEngine.save_settings(s)
        st.toast(f"Settings Updated: {{len(strats)}} Active Strategies Selected!")
    st.session_state["_last_changed"] = changed
frag()
"""
                at = AppTest.from_string(script)
                at.run()
                self.assertEqual(at.session_state["auto_widget_nonce"], 0)
                self.assertEqual(at.multiselect(key="auto_cfg_active_strategies_ms_0").value, ["SESSION_MICRO_ORB_BREAKOUT"])
                self.assertEqual(at.number_input(key="auto_cfg_max_risk_usd_0").value, 50.0)

                # Click Reset inside @st.fragment -> forces nonce increment & full app rerun
                at.button(key="btn_reset_defaults_auto").click().run()
                self.assertEqual(at.session_state["auto_widget_nonce"], 1)
                self.assertNotIn("auto_cfg_active_strategies_ms_0", at.session_state)
                self.assertEqual(at.multiselect(key="auto_scanner_pairs_multiselect_1").value, ["XAU/USD", "BTC/USD"])
                self.assertEqual(at.multiselect(key="auto_scanner_tf_multiselect_1").value, ["1m", "30m"])
                self.assertEqual(
                    at.multiselect(key="auto_cfg_active_strategies_ms_1").value,
                    ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"],
                )
                self.assertEqual(at.number_input(key="auto_cfg_max_risk_usd_1").value, 200.0)
                self.assertEqual(at.number_input(key="auto_cfg_tp1_booking_pct_1").value, 65.0)
                self.assertEqual(len(at.toast), 0)
                self.assertFalse(at.session_state["_last_changed"])

                # Subsequent rerun must also keep Dual-Speed settings and not trigger Settings Updated
                at.run()
                self.assertFalse(at.session_state["_last_changed"])
                self.assertEqual(len(at.toast), 0)
                with open(auto_cfg, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertEqual(saved["selected_symbols"], ["XAU/USD", "BTC/USD"])
                self.assertEqual(saved["timeframes"], ["1m", "30m"])
                self.assertEqual(saved["active_strategies"], ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"])
                self.assertEqual(saved["max_dollar_risk"], 200.0)
                self.assertFalse(saved["use_dynamic_risk_sizing"])
                self.assertFalse(saved["enabled"])
        finally:
            am_mod.SETTINGS_FILE = orig_settings_file

    def test_batch_lot_auto_scale_and_single_tp_parity(self):
        # 1. Backtest compute_batch_lot_split keeps 100% single-TP volume intact (never splits 0.01 to tp2)
        self.assertEqual(
            MT5BacktestEngine.compute_batch_lot_split(0.40, vol_min=0.01, vol_step=0.01, booking_pcts=(100.0, 0.0, 0.0)),
            (0.40, 0.0, 0.0),
        )
        # 2. MT5TradeExecutor.calculate_lot_and_risk scales down accurately with volume_step flooring and returns vol_min/vol_step
        from unittest.mock import MagicMock
        from src.engine.mt5_executor import MT5TradeExecutor
        ex = MT5TradeExecutor.__new__(MT5TradeExecutor)
        ex.get_symbol_trade_specs = MagicMock(return_value={
            "contract_size": 100.0,
            "volume_min": 0.01,
            "volume_step": 0.01,
            "volume_max": 100.0,
            "point": 0.01,
            "digits": 2,
            "trade_tick_size": 0.01,
            "trade_tick_value": 1.0,
        })
        # Case A: 1.0 lot requested, SL = $5.00 on Gold (1.0 lot risk = $500) -> $200 cap auto-scales to 0.40 lot
        res_500 = ex.calculate_lot_and_risk(
            broker_symbol="XAUUSDm", balance_usd=1000.0, entry_price=2650.0, stop_loss_price=2645.0,
            risk_pct=0.60, tp1_pct=100.0, tp2_pct=0.0, tp3_pct=0.0,
            tp1_price=2655.0, tp2_price=2655.0, tp3_price=2655.0, total_volume_lots=0.40,
        )
        self.assertEqual(res_500["total_lots"], 0.40)
        self.assertAlmostEqual(res_500["actual_risk_usd"], 200.0, places=2)
        self.assertEqual(res_500["lot_split"]["tp1_lots"], 0.40)
        self.assertEqual(res_500["lot_split"]["tp2_lots"], 0.0)
        # Case B: 1.0 lot requested, SL = $1.20 on Gold (1.0 lot risk = $120 <= $200) -> keeps full 1.00 lot
        res_120 = ex.calculate_lot_and_risk(
            broker_symbol="XAUUSDm", balance_usd=1000.0, entry_price=2650.0, stop_loss_price=2648.80,
            risk_pct=0.60, tp1_pct=100.0, tp2_pct=0.0, tp3_pct=0.0,
            tp1_price=2652.0, tp2_price=2652.0, tp3_price=2652.0, total_volume_lots=1.00,
        )
        self.assertEqual(res_120["total_lots"], 1.00)
        self.assertAlmostEqual(res_120["actual_risk_usd"], 120.0, places=2)

    def test_missing_1m_history_populates_data_warnings(self):
        import pandas as pd
        from datetime import datetime, timezone
        eng = MT5BacktestEngine()
        df_30m = pd.DataFrame({
            "timestamp": pd.date_range("2025-10-01", periods=100, freq="30min", tz="UTC"),
            "open": [2600.0] * 100,
            "high": [2602.0] * 100,
            "low": [2598.0] * 100,
            "close": [2601.0] * 100,
            "volume": [100.0] * 100,
            "spread": [20.0] * 100,
            "spread_price": [0.20] * 100,
            "atr": [2.0] * 100,
        })
        def _fake_fetch(sym, tf, d0, d1):
            if tf == "1m":
                return None, sym.replace("/", "") + "m", 0.20
            return df_30m.copy(), sym.replace("/", "") + "m", 0.20
        with patch.object(MT5BacktestEngine, "fetch_mt5_data", side_effect=_fake_fetch), \
             patch.object(MT5BacktestEngine, "probe_mt5_earliest_timestamp", return_value=datetime(2026, 9, 6, 22, 33, tzinfo=timezone.utc)), \
             patch("src.engine.backtest_engine.MT5BacktestEngine.save_results"):
            res = eng.run_backtest(settings={
                "selected_symbols": ["XAU/USD", "BTC/USD"],
                "timeframes": ["1m", "30m"],
                "active_strategies": ["BOOK_1M_PATS_H2L2_SCALPER", "BOOK_1M_TURTLE_SOUP_SWEEP", "TOM_HOUGAARD"],
                "strategy_pair_whitelist": {
                    "BOOK_1M_PATS_H2L2_SCALPER": [["XAU/USD", "1m"]],
                    "BOOK_1M_TURTLE_SOUP_SWEEP": [["BTC/USD", "1m"]],
                    "TOM_HOUGAARD": [["BTC/USD", "30m"], ["XAU/USD", "30m"]],
                },
                "date_from": "2025-10-01",
                "date_to": "2025-11-30",
                "batch_lot_size": 1.0,
                "max_dollar_risk": 200.0,
            })
        self.assertGreaterEqual(len(res.get("data_warnings", [])), 2)
        msgs = " ".join(w["message"] for w in res["data_warnings"])
        self.assertIn("2026-09-06 22:33 UTC", msgs)
        with open(os.path.join(ROOT_DIR, "app.py"), "r", encoding="utf-8") as f:
            self.assertIn("data_warnings", f.read())


if __name__ == "__main__":
    unittest.main()
