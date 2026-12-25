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
from src.engine.strategy_daily_lockout import (
    classify_batch_sl_lockout_outcome,
    compute_daily_strategy_sl_state,
)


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
        self.assertEqual(data["autonomous_engine"]["risk_controls"]["max_consecutive_sl_per_strategy_day"], 3)
        self.assertEqual(data["backtesting_engine"]["risk_controls"]["max_consecutive_sl_per_strategy_day"], 3)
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
        self.assertEqual(a["max_consecutive_sl_per_strategy_day"], 3)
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
        self.assertEqual(b["max_consecutive_sl_per_strategy_day"], 3)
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
                at = AppTest.from_string(script, default_timeout=15)
                at.run(timeout=15)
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

    def test_strategy_daily_sl_lockout_rules_and_live_parity(self):
        from datetime import datetime, timezone
        from unittest.mock import MagicMock

        day1 = "2026-12-16"
        day2 = "2026-12-17"

        # 1. Batch classification rules:
        #    - Multi-ticket batch (3 sub-tickets inside 1 batch) hitting SL = 1 event
        multi_ticket_sl = {
            "batch_id": "B1",
            "strategy_used": "TOM_HOUGAARD",
            "closed_at": f"{day1}T08:10:00+00:00",
            "pnl": -15.0,
            "exit_reason": "FULL_SL",
            "tickets": [101, 102, 103],
        }
        self.assertEqual(classify_batch_sl_lockout_outcome(multi_ticket_sl), "SL")
        # Neutral BE close & losing non-SL TIME_STOP must NOT count as SL
        be_batch = {
            "batch_id": "B_BE",
            "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
            "closed_at": f"{day1}T08:20:00+00:00",
            "pnl": 0.0,
            "exit_reason": "BREAKEVEN_SL",
        }
        ts_loss_batch = {
            "batch_id": "B_TS",
            "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
            "closed_at": f"{day1}T08:30:00+00:00",
            "pnl": -4.25,
            "exit_reason": "TIME_STOP",
            "closed_by_time_stop": True,
        }
        ts_win_batch = {
            "batch_id": "B_TS_WIN",
            "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
            "closed_at": f"{day1}T08:35:00+00:00",
            "pnl": 3.50,
            "exit_reason": "TIME_STOP",
            "closed_by_time_stop": True,
        }
        self.assertEqual(classify_batch_sl_lockout_outcome(be_batch), "NEUTRAL")
        self.assertEqual(classify_batch_sl_lockout_outcome(ts_loss_batch), "NEUTRAL")
        self.assertEqual(classify_batch_sl_lockout_outcome(ts_win_batch), "WIN" if False else "RESET")

        # 2. SL -> SL -> WIN -> SL -> SL resets streak on WIN and stays unlocked (streak=2)
        seq_batches = [
            {"batch_id": "S1", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "closed_at": f"{day1}T07:01:00+00:00", "pnl": -10.0, "exit_reason": "FULL_SL"},
            {"batch_id": "S2", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "closed_at": f"{day1}T07:05:00+00:00", "pnl": -10.0, "exit_reason": "FULL_SL"},
            be_batch,
            ts_loss_batch,
            {"batch_id": "W1", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "closed_at": f"{day1}T08:40:00+00:00", "pnl": 18.0, "exit_reason": "TP1_SCALP_WIN"},
            {"batch_id": "S3", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "closed_at": f"{day1}T09:00:00+00:00", "pnl": -10.0, "exit_reason": "FULL_SL"},
            {"batch_id": "S4", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "closed_at": f"{day1}T09:15:00+00:00", "pnl": -10.0, "exit_reason": "SL_HIT"},
        ]
        streaks_seq, locked_seq = compute_daily_strategy_sl_state(seq_batches, day1, max_consecutive_sl=3)
        self.assertNotIn("BOOK_1M_PATS_H2L2_SCALPER", locked_seq)
        self.assertEqual(streaks_seq.get("BOOK_1M_PATS_H2L2_SCALPER"), 2)

        # Even if a single multi-ticket TOM_HOUGAARD batch hits SL 1x, streak is 1 (not 3)
        streaks_multi, locked_multi = compute_daily_strategy_sl_state([multi_ticket_sl], day1, max_consecutive_sl=3)
        self.assertNotIn("TOM_HOUGAARD", locked_multi)
        self.assertEqual(streaks_multi.get("TOM_HOUGAARD"), 1)

        # 3. 3rd consecutive SL locks Strategy A only, while Strategy B remains unlocked;
        #    midnight UTC rollover unlocks Strategy A; disabled (0) bypasses lock.
        three_sl_batches = seq_batches + [
            {"batch_id": "S5", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "closed_at": f"{day1}T09:30:00+00:00", "pnl": -10.0, "exit_reason": "FULL_SL"},
            multi_ticket_sl,
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            auto_cfg = os.path.join(tmpdir, "auto_settings.json")
            auto_state = os.path.join(tmpdir, "auto_state.json")
            base_settings = get_autonomous_default_settings()
            base_settings["enabled"] = True
            base_settings["max_consecutive_sl_per_strategy_day"] = 3
            with open(auto_cfg, "w", encoding="utf-8") as f:
                json.dump(base_settings, f)
            state_payload = {
                "open_batches": {},
                "closed_batches": three_sl_batches,
                "daily_pnl": {},
                "strategy_daily_sl_lockout": {},
                "last_scan_time": None,
                "total_pnl": 0.0,
                "total_wins": 0,
                "total_losses": 0,
                "total_breakevens": 0,
            }
            with open(auto_state, "w", encoding="utf-8") as f:
                json.dump(state_payload, f)

            with patch("src.engine.autonomous_manager.SETTINGS_FILE", auto_cfg), \
                 patch("src.engine.autonomous_manager.STATE_FILE", auto_state):
                eng = AutonomousTraderEngine()
                eng.executor = MagicMock()
                eng._append_activity_log = MagicMock()

                now_day1 = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
                now_day2 = datetime(2026, 12, 17, 0, 5, tzinfo=timezone.utc)

                locked_a, streak_a, lim_a = eng.get_strategy_daily_sl_status("BOOK_1M_PATS_H2L2_SCALPER", base_settings, state_payload, now_utc=now_day1)
                locked_b, streak_b, lim_b = eng.get_strategy_daily_sl_status("TOM_HOUGAARD", base_settings, state_payload, now_utc=now_day1)
                self.assertEqual((locked_a, streak_a, lim_a), (True, 3, 3))
                self.assertEqual((locked_b, streak_b, lim_b), (False, 1, 3))

                # Midnight UTC rollover unlocks Strategy A automatically
                locked_next_day, streak_next_day, _ = eng.get_strategy_daily_sl_status("BOOK_1M_PATS_H2L2_SCALPER", base_settings, state_payload, now_utc=now_day2)
                self.assertEqual((locked_next_day, streak_next_day), (False, 0))

                # Disabled (0) disables lockout completely
                disabled_settings = dict(base_settings, max_consecutive_sl_per_strategy_day=0)
                locked_dis, streak_dis, lim_dis = eng.get_strategy_daily_sl_status("BOOK_1M_PATS_H2L2_SCALPER", disabled_settings, state_payload, now_utc=now_day1)
                self.assertEqual((locked_dis, streak_dis, lim_dis), (False, 0, 0))

                # Restart safety: even if closed_batches is empty, persisted same-day lockout blocks
                restarted_state = {
                    "open_batches": {},
                    "closed_batches": [],
                    "strategy_daily_sl_lockout": {
                        "utc_day": day1,
                        "streaks": {"BOOK_1M_PATS_H2L2_SCALPER": 3},
                        "locked_strategies": ["BOOK_1M_PATS_H2L2_SCALPER"],
                    },
                }
                with open(auto_state, "w", encoding="utf-8") as f:
                    json.dump(restarted_state, f)

                with patch("src.engine.autonomous_manager.datetime") as mock_dt:
                    mock_dt.now.return_value = now_day1
                    mock_dt.fromisoformat.side_effect = datetime.fromisoformat
                    blocked_exec = eng.execute_trade_batch({
                        "symbol": "XAU/USD",
                        "timeframe": "1m",
                        "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
                        "strategy_name": "PATS H2/L2",
                        "prediction": {"action": "BUY", "confidence": 85.0},
                        "trade_setup": {"action": "BUY", "recommended_entry": 2650.0, "stop_loss": 2648.0, "tp1": 2652.0},
                    })
                self.assertFalse(blocked_exec)
                self.assertTrue(eng._append_activity_log.called)
                last_log = eng._append_activity_log.call_args[0][0]
                self.assertIn("Daily 3-SL Lockout", last_log.get("status", ""))

                # 4. audit_active_trades_and_learn: 1 multi-ticket batch (3 tickets) hitting SL = 1 event (NOT 3!)
                from types import SimpleNamespace
                from datetime import timedelta
                import pandas as pd
                eng_audit = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
                eng_audit.orch = MagicMock()
                eng_audit.orch.economic_calendar = None
                eng_audit.executor = MagicMock()
                eng_audit.executor.MAGIC_NUMBER = 999888
                eng_audit.executor.check_and_apply_auto_breakeven.return_value = []
                today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                opened_ts = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
                audit_state = {
                    "open_batches": {
                        "501": {
                            "batch_id": 501,
                            "symbol": "XAU/USD",
                            "broker_sym": "XAUUSDm",
                            "timeframe": "30m",
                            "action": "BUY",
                            "entry_price": 2650.0,
                            "sl_price": 2645.0,
                            "tp1_price": 2658.0,
                            "tp2_price": 2664.0,
                            "tp3_price": 2672.0,
                            "tickets": [777101, 777102, 777103],
                            "executed_at": opened_ts,
                            "strategy_used": "TOM_HOUGAARD",
                        }
                    },
                    "closed_batches": [],
                    "trade_history": [],
                    "strategy_daily_sl_lockout": {},
                    "scan_activity_log": [],
                }
                def _fake_deals(date_from=None, date_to=None, position=None, **kw):
                    if position in (777101, 777102, 777103):
                        return [SimpleNamespace(
                            ticket=position + 1000, position_id=position, order=position + 2000,
                            entry=1, profit=-5.0, swap=0.0, commission=0.0,
                            price=2645.0, comment="[sl 2645.00]", symbol="XAUUSDm", magic=999888,
                        )]
                    return []
                fake_mt5_audit = MagicMock()
                fake_mt5_audit.positions_get.return_value = []
                fake_mt5_audit.history_deals_get.side_effect = _fake_deals
                saved_audit_states = []
                cfg_audit = get_autonomous_default_settings()
                with patch.object(eng_audit, "load_state", return_value=audit_state), \
                     patch.object(eng_audit, "save_state", side_effect=lambda s: saved_audit_states.append(dict(s))), \
                     patch.object(eng_audit, "load_journal", return_value={"lessons_learned": [], "optimal_adjustments": {}}), \
                     patch.object(eng_audit, "load_settings", return_value=cfg_audit), \
                     patch.object(eng_audit, "_append_activity_log"), \
                     patch.dict(sys.modules, {"MetaTrader5": fake_mt5_audit}):
                    eng_audit.audit_active_trades_and_learn()
                self.assertTrue(saved_audit_states)
                lock_after_audit = audit_state.get("strategy_daily_sl_lockout") or {}
                self.assertEqual(lock_after_audit.get("utc_day"), today_utc)
                self.assertEqual((lock_after_audit.get("streaks") or {}).get("TOM_HOUGAARD"), 1)
                self.assertNotIn("TOM_HOUGAARD", lock_after_audit.get("locked_strategies") or [])

                # 5. scan_symbol_all_timeframes skips locked strategy A while keeping unlocked strategy B active
                from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP
                from src.strategies.streamer_playbook import MasterStreamerPlaybook
                df_scan = pd.DataFrame({
                    "timestamp": [datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc) - timedelta(minutes=i) for i in range(230, 0, -1)],
                    "open": [2650.0] * 230, "high": [2651.0] * 230, "low": [2649.0] * 230, "close": [2650.5] * 230,
                    "volume": [100.0] * 230,
                })
                fake_pred = {
                    "action": "BUY",
                    "prediction": "BUY",
                    "confidence": 85.0,
                    "df": df_scan,
                    "df_indicators": df_scan,
                    "technical": {"atr": 2.0, "ema_50": 2640.0, "adx": 28.0},
                    "market_data": {"current_price": 2650.5, "atr": 2.0},
                    "confluence": {"action": "BUY", "confirmed_pillars": 5, "total_pillars": 5},
                    "trade_setup": {"action": "BUY", "recommended_entry": 2650.5, "stop_loss": 2646.5, "tp1": 2656.5},
                }
                eng_scan = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
                eng_scan.orch = MagicMock()
                eng_scan.orch.economic_calendar = None
                eng_scan.orch.forex_feeds = None
                eng_scan.orch.run_prediction.return_value = fake_pred
                eng_scan._econ_manager = MagicMock()
                eng_scan._econ_manager.check_blackout_status.return_value = {"is_blackout": False}
                eng_scan.executor = MagicMock()
                eng_scan.executor.get_symbol_info.return_value = {"spread": 15, "point": 0.01}
                eng_scan._append_activity_log = MagicMock()
                scan_state = {
                    "open_batches": {},
                    "closed_batches": [],
                    "trade_history": [],
                    "strategy_daily_sl_lockout": {
                        "utc_day": day1,
                        "streaks": {"BOOK_1M_PATS_H2L2_SCALPER": 3},
                        "locked_strategies": ["BOOK_1M_PATS_H2L2_SCALPER"],
                    },
                }
                scan_cfg = get_autonomous_default_settings()
                scan_cfg["enabled"] = True
                scan_cfg["active_sessions"] = ["24/7 (Any Session)"]
                scan_cfg["news_filter_enabled"] = False
                scan_cfg["htf_filter_enabled"] = False
                scan_cfg["regime_filter_enabled"] = False
                tom_eval_ret = {
                    "strategy_key": "TOM_HOUGAARD",
                    "strategy_name": "Tom Hougaard",
                    "action": "BUY",
                    "status": "CONFIRMED",
                    "confidence": 85.0,
                    "trade_setup": {"action": "BUY", "status": "CONFIRMED", "recommended_entry": 2650.5, "stop_loss": 2644.5, "tp1": 2662.5},
                    "reasons": ["mock setup"],
                }
                with patch.object(eng_scan, "load_settings", return_value=scan_cfg), \
                     patch.object(eng_scan, "load_state", return_value=scan_state), \
                     patch.object(eng_scan, "save_state"), \
                     patch.object(eng_scan, "load_journal", return_value={"lessons_learned": [], "optimal_adjustments": {}}), \
                     patch("src.engine.autonomous_manager.datetime") as mock_scan_dt, \
                     patch.object(eng_scan, "_is_strat_session_allowed", return_value=(True, "London/NY Open")), \
                     patch.object(MICRO_SCALP_STRATEGY_MAP["BOOK_1M_PATS_H2L2_SCALPER"], "evaluate") as mock_pats_eval, \
                     patch.object(MasterStreamerPlaybook.STRATEGY_MAP["TOM_HOUGAARD"], "evaluate", return_value=tom_eval_ret) as mock_tom_eval:
                    mock_scan_dt.now.return_value = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
                    mock_scan_dt.fromisoformat.side_effect = datetime.fromisoformat
                    found = eng_scan.scan_symbol_all_timeframes("XAU/USD", ["1m", "30m"], cycle=1)
                self.assertFalse(mock_pats_eval.called)
                self.assertTrue(mock_tom_eval.called)
                self.assertIsNotNone(found)
                self.assertEqual(found.get("strategy_used"), "TOM_HOUGAARD")

    def test_direct_sl_only_tp1_hit_resets_even_on_runner_sl_or_negative_pnl(self):
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        day1 = "2026-12-16"
        # 1. Direct classify_batch_sl_lockout_outcome checks with tp1_hit=True
        self.assertEqual(classify_batch_sl_lockout_outcome({
            "tp1_hit": True, "pnl": 0.0, "exit_reason": "BREAKEVEN_SL",
        }), "RESET")
        self.assertEqual(classify_batch_sl_lockout_outcome({
            "tp1_hit": True, "pnl": -2.50, "exit_reason": "FULL_SL",
        }), "RESET")
        self.assertEqual(classify_batch_sl_lockout_outcome({
            "tp1_hit_count": 1, "pnl": -1.0, "exit_reason": "SL_HIT",
        }), "RESET")

        # 2. Live AutonomousTraderEngine multi-ticket batch:
        #    Prior 2 direct SLs -> Batch #601 Ticket 1 hits TP1 (+4.0) while Tickets 2 & 3 stay open ->
        #    later Tickets 2 & 3 hit Smart Breathing-Room SL (-3.0 each => net -2.0 <= 0).
        #    Batch #601 must persist tp1_hit=True and RESET streak to 0 (never lock out!).
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.orch = MagicMock()
        eng.orch.economic_calendar = None
        eng.executor = MagicMock()
        eng.executor.MAGIC_NUMBER = 999888
        eng.executor.check_and_apply_auto_breakeven.return_value = []

        now_utc = datetime.now(timezone.utc)
        today_utc = now_utc.strftime("%Y-%m-%d")
        opened_ts = (now_utc - timedelta(minutes=10)).isoformat()

        live_state = {
            "open_batches": {
                "601": {
                    "batch_id": 601,
                    "symbol": "XAU/USD",
                    "broker_sym": "XAUUSDm",
                    "timeframe": "30m",
                    "action": "BUY",
                    "entry_price": 2650.0,
                    "sl_price": 2645.0,
                    "tp1_price": 2652.0,
                    "tp2_price": 2658.0,
                    "tp3_price": 2664.0,
                    "tickets": [8881, 8882, 8883],
                    "executed_at": opened_ts,
                    "strategy_used": "TOM_HOUGAARD",
                    "tp1_hit": False,
                }
            },
            "closed_batches": [
                {"batch_id": "prior1", "strategy_used": "TOM_HOUGAARD", "closed_at": f"{today_utc}T01:00:00+00:00", "pnl": -10.0, "exit_reason": "FULL_SL", "tp1_hit": False},
                {"batch_id": "prior2", "strategy_used": "TOM_HOUGAARD", "closed_at": f"{today_utc}T02:00:00+00:00", "pnl": -10.0, "exit_reason": "FULL_SL", "tp1_hit": False},
            ],
            "trade_history": [],
            "strategy_daily_sl_lockout": {"utc_day": today_utc, "streaks": {"TOM_HOUGAARD": 2}, "locked_strategies": []},
            "scan_activity_log": [],
        }

        cfg = get_autonomous_default_settings()
        cfg["max_consecutive_sl_per_strategy_day"] = 3

        # Cycle 1: Ticket 8881 closed at TP1 (+4.0), Tickets 8882 & 8883 still open
        open_pos_c1 = [
            SimpleNamespace(ticket=8882, symbol="XAUUSDm", magic=999888, type=0, price_open=2650.0, sl=2649.0, tp=2658.0, volume=0.01, profit=0.5, comment="QS_601_TOM_30m_TP2"),
            SimpleNamespace(ticket=8883, symbol="XAUUSDm", magic=999888, type=0, price_open=2650.0, sl=2649.0, tp=2664.0, volume=0.01, profit=0.5, comment="QS_601_TOM_30m_TP3"),
        ]
        def _deals_c1(date_from=None, date_to=None, position=None, **kw):
            if position == 8881:
                return [SimpleNamespace(
                    ticket=18881, position_id=8881, order=28881,
                    entry=1, profit=4.0, swap=0.0, commission=0.0,
                    price=2652.0, comment="[tp 2652.00]", symbol="XAUUSDm", magic=999888,
                )]
            return []
        fake_mt5 = MagicMock()
        fake_mt5.positions_get.return_value = open_pos_c1
        fake_mt5.history_deals_get.side_effect = _deals_c1

        with patch.object(eng, "load_state", return_value=live_state), \
             patch.object(eng, "save_state"), \
             patch.object(eng, "load_journal", return_value={"lessons_learned": [], "optimal_adjustments": {}}), \
             patch.object(eng, "load_settings", return_value=cfg), \
             patch.object(eng, "_append_activity_log"), \
             patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
            eng.audit_active_trades_and_learn()

        self.assertIn("601", live_state["open_batches"])
        self.assertTrue(live_state["open_batches"]["601"]["tp1_hit"])

        # Cycle 2: Tickets 8882 & 8883 close at Smart Breathing-Room SL (-3.0 each => net -2.0 <= 0)
        def _deals_c2(date_from=None, date_to=None, position=None, **kw):
            if position == 8881:
                return [SimpleNamespace(
                    ticket=18881, position_id=8881, order=28881,
                    entry=1, profit=4.0, swap=0.0, commission=0.0,
                    price=2652.0, comment="[tp 2652.00]", symbol="XAUUSDm", magic=999888,
                )]
            if position in (8882, 8883):
                return [SimpleNamespace(
                    ticket=position + 10000, position_id=position, order=position + 20000,
                    entry=1, profit=-3.0, swap=0.0, commission=0.0,
                    price=2649.0, comment="[sl 2649.00]", symbol="XAUUSDm", magic=999888,
                )]
            return []
        fake_mt5.positions_get.return_value = []
        fake_mt5.history_deals_get.side_effect = _deals_c2

        with patch.object(eng, "load_state", return_value=live_state), \
             patch.object(eng, "save_state"), \
             patch.object(eng, "load_journal", return_value={"lessons_learned": [], "optimal_adjustments": {}}), \
             patch.object(eng, "load_settings", return_value=cfg), \
             patch.object(eng, "_append_activity_log"), \
             patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
            eng.audit_active_trades_and_learn()

        self.assertNotIn("601", live_state["open_batches"])
        closed_601 = [b for b in live_state["closed_batches"] if str(b.get("batch_id")) == "601"][0]
        self.assertTrue(closed_601["tp1_hit"])
        self.assertLessEqual(float(closed_601.get("profit", closed_601.get("pnl", 0.0))), 0.0)
        self.assertEqual(closed_601["exit_reason"], "TP1_RUNNER_SL")
        lock_out = live_state["strategy_daily_sl_lockout"]
        self.assertEqual((lock_out.get("streaks") or {}).get("TOM_HOUGAARD", 0), 0)
        self.assertNotIn("TOM_HOUGAARD", lock_out.get("locked_strategies") or [])

    def test_live_no_early_be_enforced_under_tight_be_and_news_shield(self):
        """
        BOOK_1M_PATS_H2L2_SCALPER & BOOK_1M_TURTLE_SOUP_SWEEP must never be moved to BE
        by MT5TradeExecutor.check_and_apply_auto_breakeven or AutonomousTraderEngine Pre-News Shield,
        even when smart_solution_enabled=False and breakeven_mode='tight'.
        """
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from src.engine.mt5_executor import MT5TradeExecutor

        ex = MT5TradeExecutor.__new__(MT5TradeExecutor)
        ex.MAGIC_NUMBER = 999888
        ex._ensure_connection = MagicMock(return_value=True)
        ex.move_to_breakeven = MagicMock(return_value={"success": True})
        fake_mt5 = MagicMock()
        fake_mt5.positions_get.return_value = [
            SimpleNamespace(ticket=9001, symbol="XAUUSDm", magic=999888, type=0, price_open=3960.0, sl=3956.0, tp=3963.0, volume=0.10, profit=15.0, comment="QS_701_BOOK1M_1m_TP1"),
        ]
        fake_mt5.history_deals_get.return_value = []
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(bid=3961.5, ask=3961.7)
        with patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
            be_res = ex.check_and_apply_auto_breakeven(
                batch_breakeven_sl_map={"701": 3960.0},
                batch_info_map={"701": {
                    "batch_id": 701, "symbol": "XAU/USD", "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER",
                    "entry_price": 3960.0, "sl_price": 3956.0, "tp1_price": 3963.0, "tickets": [9001],
                }},
                breakeven_mode="tight",
            )
        self.assertEqual(be_res, [])
        self.assertFalse(ex.move_to_breakeven.called)

        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.orch = MagicMock()
        eng.orch.economic_calendar = MagicMock()
        eng.orch.economic_calendar.check_blackout_status.return_value = {
            "is_blackout": True, "active_event": {"title": "US CPI", "minutes_away": 5.0},
        }
        eng.executor = ex
        eng._append_activity_log = MagicMock()
        cfg = get_autonomous_default_settings()
        cfg["smart_solution_enabled"] = False
        cfg["breakeven_mode"] = "tight"
        state = {
            "open_batches": {
                "701": {
                    "batch_id": 701, "symbol": "XAU/USD", "broker_sym": "XAUUSDm",
                    "timeframe": "1m", "action": "BUY", "entry_price": 3960.0,
                    "sl_price": 3956.0, "breakeven_sl": 3960.0, "tp1_price": 3963.0,
                    "tickets": [9001], "executed_at": datetime.now(timezone.utc).isoformat(),
                    "strategy_used": "BOOK_1M_PATS_H2L2_SCALPER", "breakeven_mode": "tight",
                }
            },
            "closed_batches": [], "trade_history": [], "strategy_daily_sl_lockout": {}, "scan_activity_log": [],
        }
        with patch.object(eng, "load_state", return_value=state), \
             patch.object(eng, "save_state"), \
             patch.object(eng, "load_journal", return_value={"lessons_learned": [], "optimal_adjustments": {}}), \
             patch.object(eng, "load_settings", return_value=cfg), \
             patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
            eng.audit_active_trades_and_learn()
        self.assertEqual(state["open_batches"]["701"]["breakeven_mode"], "NO_EARLY_BE")
        self.assertFalse(ex.move_to_breakeven.called)

    def test_1h_vol_regime_merge_handles_second_resolution_timestamps(self):
        """
        Regression test for pandas datetime64[s, UTC] + timedelta(hours=1) -> datetime64[us, UTC]
        MergeError that silently dropped htf_1h_atr14 / htf_1h_atr_sma50 in both live and backtest.
        """
        import pandas as pd
        from datetime import datetime, timedelta, timezone

        base_dt = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
        ts_1m = pd.Series([base_dt + timedelta(minutes=i) for i in range(240)]).astype("datetime64[s, UTC]")
        ts_1h = pd.Series([base_dt + timedelta(hours=j) for j in range(20)]).astype("datetime64[s, UTC]")
        df_1m = pd.DataFrame({
            "timestamp": ts_1m,
            "open": [3950.0] * 240, "high": [3951.0] * 240, "low": [3949.0] * 240, "close": [3950.5] * 240,
            "volume": [100.0] * 240,
        })
        df_1h = pd.DataFrame({
            "timestamp": ts_1h,
            "open": [3950.0] * 20, "high": [3955.0] * 20, "low": [3945.0] * 20, "close": [3952.0] * 20,
            "volume": [1000.0] * 20,
        })
        merged_live = AutonomousTraderEngine._attach_1h_vol_regime_live(df_1m, df_1h)
        self.assertIn("htf_1h_atr14", merged_live.columns)
        self.assertIn("htf_1h_atr_sma50", merged_live.columns)
        self.assertTrue(merged_live["htf_1h_atr14"].notna().any())
        self.assertTrue((merged_live["htf_1h_atr_sma50"].dropna() > 0).all())

    def test_app_economic_calendar_html_compact_and_escaped(self):
        with open(os.path.join(ROOT_DIR, "app.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("analyze_todays_events", src)
        self.assertIn("news_radar_filter_mode", src)
        self.assertIn("news_radar_event_picker", src)
        self.assertIn("btn_open_news_guide", src)
        self.assertIn("_show_news_detail_dialog", src)
        self.assertIn("Simple Quick Guide", src)
        self.assertIn("1-Min Pre-News Decision", src)
        self.assertIn("T-1m Signal", src)
        self.assertIn("render_html(cal_html)", src)
        self.assertNotIn('selection_mode="single-row"', src)
        self.assertNotIn("st.markdown(html_table, unsafe_allow_html=True)", src)

    def test_verified_cent_presets_and_editable_behavior(self):
        from src.config.preset_loader import VERIFIED_CENT_PRESETS, apply_verified_cent_preset
        self.assertEqual(
            list(VERIFIED_CENT_PRESETS.keys()),
            ["cent_gold_5m_safest", "raw_dual_xau5m_btc15m", "raw_trio_xau5m_gbp15m_btc15m"],
        )
        for bad in ("cent_option2_highfreq", "swarm_cent_gold_15m", "swarm_raw_dual_15m"):
            self.assertNotIn(bad, VERIFIED_CENT_PRESETS)

        p1 = apply_verified_cent_preset("cent_gold_5m_safest", {"enabled": False, "max_dollar_risk": 200.0}, is_autonomous=True)
        p2 = apply_verified_cent_preset("raw_dual_xau5m_btc15m", {"enabled": False}, is_autonomous=True)
        p3 = apply_verified_cent_preset("raw_trio_xau5m_gbp15m_btc15m", {"enabled": False}, is_autonomous=True)

        for p in (p1, p2, p3):
            self.assertFalse(p["enabled"])
            self.assertEqual(p["active_sessions"], ["London Session", "New York Session"])
            self.assertFalse(p["isolated_news_sniper_enabled"])
            self.assertTrue(p["news_filter_enabled"])
            self.assertTrue(p["worst_case_sl_first"])
            self.assertNotIn("SWARM_GOLD_SESSION_PULLBACK_LIMIT", p["active_strategies"])
            self.assertNotIn("TOM_HOUGAARD", p["active_strategies"])

        self.assertAlmostEqual(p1["max_dollar_risk"], 10.0)
        self.assertEqual(p1["selected_symbols"], ["XAU/USD"])
        self.assertEqual(p1["timeframes"], ["5m"])
        self.assertEqual(p1["active_strategies"], ["M5_VWAP_PULLBACK_M1_LIMIT"])
        self.assertAlmostEqual(p1["tp1_atr_mult"], 0.60)
        self.assertAlmostEqual(p1["tp1_booking_pct"], 100.0)
        self.assertAlmostEqual(p1["tp2_booking_pct"], 0.0)
        self.assertAlmostEqual(p1["tp3_booking_pct"], 0.0)

        self.assertAlmostEqual(p2["max_dollar_risk"], 10.0)
        self.assertEqual(p2["selected_symbols"], ["XAU/USD", "BTC/USD"])
        self.assertEqual(p2["timeframes"], ["5m", "15m"])
        self.assertEqual(p2["strategy_pair_whitelist"]["M5_VWAP_PULLBACK_M1_LIMIT"], [["XAU/USD", "5m"]])
        self.assertEqual(p2["strategy_pair_whitelist"]["SWARM_PDH_PDL_LIQ_RECLAIM"], [["BTC/USD", "15m"]])
        self.assertAlmostEqual(p2["tp1_booking_pct"], 100.0)

        self.assertAlmostEqual(p3["max_dollar_risk"], 150.0)
        self.assertAlmostEqual(p3["batch_lot_size"], 60.0)
        self.assertLessEqual(float(p3["batch_lot_size"]), 100.0)
        self.assertEqual(p3["max_concurrent_batches"], 3)
        self.assertEqual(p3["selected_symbols"], ["XAU/USD", "BTC/USD", "GBP/USD"])
        self.assertEqual(p3["timeframes"], ["5m", "15m"])
        self.assertEqual(p3["strategy_pair_whitelist"]["M5_VWAP_PULLBACK_M1_LIMIT"], [["XAU/USD", "5m"], ["GBP/USD", "15m"]])
        self.assertEqual(p3["strategy_pair_whitelist"]["SWARM_PDH_PDL_LIQ_RECLAIM"], [["BTC/USD", "15m"]])

        # Confirm mutating returned dict does not mutate VERIFIED_CENT_PRESETS
        p2["timeframes"].append("3m")
        p2["max_dollar_risk"] = 200.0
        self.assertEqual(VERIFIED_CENT_PRESETS["raw_dual_xau5m_btc15m"]["timeframes"], ["5m", "15m"])
        self.assertAlmostEqual(VERIFIED_CENT_PRESETS["raw_dual_xau5m_btc15m"]["max_dollar_risk"], 10.0)

        # Confirm exactly 3 preset buttons exist in app.py for Autonomous and Backtesting tabs
        with open(os.path.join(ROOT_DIR, "app.py"), "r", encoding="utf-8") as f:
            app_src = f.read()
        for tok in (
            "btn_auto_preset_cent_gold_5m", "btn_auto_preset_raw_dual", "btn_auto_preset_raw_trio",
            "btn_bt_preset_cent_gold_5m", "btn_bt_preset_raw_dual", "btn_bt_preset_raw_trio",
            "VERIFIED_CENT_PRESETS",
        ):
            self.assertIn(tok, app_src)

    def test_isolated_news_sniper_auto_injection_no_1m_leak(self):
        """With timeframes=['5m'] & isolated_news_sniper_enabled=True, both engines schedule
        NEWS_POST_T1M_PULLBACK_SNIPER on (BTC/USD, 1m) without leaking 5m strategies onto 1m."""
        from datetime import datetime, timezone
        from unittest.mock import MagicMock, patch
        import pandas as pd
        from src.engine.backtest_engine import MT5BacktestEngine
        from src.engine.autonomous_manager import AutonomousTraderEngine

        # 1. Autonomous manager schedules BTC/USD 1m exclusively for NEWS_POST_T1M_PULLBACK_SNIPER
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.orch = MagicMock()
        eng.load_settings = MagicMock(return_value={
            "enabled": False,
            "selected_symbols": ["BTC/USD"],
            "timeframes": ["5m"],
            "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
            "isolated_news_sniper_enabled": True,
            "strategy_pair_whitelist": {"M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"]]},
        })
        eng.load_state = MagicMock(return_value={"open_batches": {}, "tf_rotation_indices": {}})
        eng._append_activity_log = MagicMock()
        eng._econ_manager = MagicMock()
        eng._econ_manager.check_blackout_status.return_value = {"is_blackout": False}
        # Enabled flips False right before heavy ML call so we just verify log/routing cleanly
        with patch.object(eng, "load_settings", side_effect=[
            {
                "enabled": False, "selected_symbols": ["BTC/USD"], "timeframes": ["5m"],
                "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"], "isolated_news_sniper_enabled": True,
                "strategy_pair_whitelist": {"M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"]]},
            },
            {
                "enabled": False, "selected_symbols": ["BTC/USD"], "timeframes": ["5m"],
                "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"], "isolated_news_sniper_enabled": True,
                "strategy_pair_whitelist": {"M5_VWAP_PULLBACK_M1_LIMIT": [["BTC/USD", "5m"]]},
            },
            {"enabled": False},
        ]):
            eng.scan_symbol_all_timeframes("BTC/USD", ["5m"], cycle=1)
        # Ensure no crash and 1m was added cleanly during BTC scan
        src_auto = open(os.path.join(ROOT_DIR, "src", "engine", "autonomous_manager.py"), encoding="utf-8").read()
        self.assertIn("_inject_news_sniper_live", src_auto)
        self.assertIn('_wl_live[_sn_key_live] = [["BTC/USD", "1m"]]', src_auto)

        # 2. Backtest engine keeps M5_VWAP_PULLBACK_M1_LIMIT strictly off 1m when auto-injecting News Sniper
        base_dt = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
        ts1 = pd.date_range(base_dt, periods=40, freq="1min", tz="UTC")
        ts5 = pd.date_range(base_dt, periods=12, freq="5min", tz="UTC")
        df1 = pd.DataFrame({"timestamp": ts1, "open": 90000.0, "high": 90050.0, "low": 89950.0, "close": 90000.0, "volume": 100.0, "spread_price": 1.5, "atr": 50.0})
        df5 = pd.DataFrame({"timestamp": ts5, "open": 90000.0, "high": 90080.0, "low": 89920.0, "close": 90000.0, "volume": 500.0, "spread_price": 1.5, "atr": 100.0})
        seen_calls = []
        from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP
        from src.strategies.sniper_strategies import SNIPER_STRATEGY_MAP

        def _rec_vwap(df_s, *a, **kw):
            seen_calls.append(("VWAP", kw.get("symbol"), kw.get("timeframe")))
            return {"strategy_key": "M5_VWAP_PULLBACK_M1_LIMIT", "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": []}

        def _rec_sn(df_s, *a, **kw):
            seen_calls.append(("SNIPER", kw.get("symbol"), kw.get("timeframe")))
            return {"strategy_key": "NEWS_POST_T1M_PULLBACK_SNIPER", "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": []}

        with patch.object(MICRO_SCALP_STRATEGY_MAP["M5_VWAP_PULLBACK_M1_LIMIT"], "evaluate", side_effect=_rec_vwap), \
             patch.object(SNIPER_STRATEGY_MAP["NEWS_POST_T1M_PULLBACK_SNIPER"], "evaluate", side_effect=_rec_sn), \
             patch.object(MT5BacktestEngine, "save_results"):
            MT5BacktestEngine().run_backtest({
                "selected_symbols": ["BTC/USD"], "timeframes": ["5m"],
                "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
                "isolated_news_sniper_enabled": True,
                "date_from": "2026-10-30", "date_to": "2026-10-31",
                "initial_balance": 10000.0, "news_filter_enabled": False, "htf_filter_enabled": False,
                "active_sessions": ["24/7 (Any Session)"],
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"1m": df1, "5m": df5}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 1.5}},
            })
        self.assertIn(("SNIPER", "BTC/USD", "1m"), seen_calls)
        self.assertNotIn(("VWAP", "BTC/USD", "1m"), seen_calls)
        self.assertNotIn(("SNIPER", "BTC/USD", "5m"), seen_calls)

    def test_autonomous_pnl_summary_and_currency_formatting(self):
        from types import SimpleNamespace
        from src.engine.autonomous_manager import compute_autonomous_pnl_summary, format_account_amount

        # 1. Currency formatting (USC vs USD, signed vs unsigned, positive Avg Risk)
        self.assertEqual(format_account_amount(123.45, "USD", signed=True), "+$123.45")
        self.assertEqual(format_account_amount(-45.6, "USD", signed=True), "-$45.60")
        self.assertEqual(format_account_amount(-199.67, "USD", signed=False), "$199.67")
        self.assertEqual(format_account_amount(123.45, "USC", signed=True), "+123.45 USC")
        self.assertEqual(format_account_amount(-45.6, "USC", signed=True), "-45.60 USC")
        self.assertEqual(format_account_amount(-199.67, "USC", signed=False), "199.67 USC")

        # 2. closed_batches deduplication (no double-counting partial TP closes) + W/BE/L + Active/Pending + bot-only Live PnL
        state_batches = {
            "open_batches": {
                "b_act": {"status": "OPEN", "symbol": "BTC/USD", "tickets": [1001]},
                "b_pen": {"status": "PENDING_LIMIT", "symbol": "XAU/USD", "tickets": []},
            },
            "closed_batches": [
                {"batch_id": "cb1", "symbol": "BTC/USD", "profit": 42.50},
                {"batch_id": "cb1", "symbol": "BTC/USD", "profit": 42.50},  # duplicate partial leg
                {"batch_id": "cb2", "symbol": "BTC/USD", "profit": 0.02},   # BE within eps=0.05
                {"batch_id": "cb3", "symbol": "XAU/USD", "profit": -30.00},
            ],
        }
        fake_mt5 = SimpleNamespace(
            account_info=lambda: SimpleNamespace(currency="USC"),
            positions_get=lambda: [
                SimpleNamespace(ticket=1001, magic=111, symbol="BTCUSDc", profit=18.25, swap=-1.25),   # bot ticket
                SimpleNamespace(ticket=2002, magic=999, symbol="XAUUSDc", profit=-5.00, swap=0.50),    # bot magic
                SimpleNamespace(ticket=3003, magic=555, symbol="EURUSDc", profit=999.00, swap=0.00),   # manual trade (MUST IGNORE)
            ],
        )
        summary = compute_autonomous_pnl_summary(
            state=state_batches,
            magic_number=999,
            mt5_module=fake_mt5,
            eps=0.05,
        )
        self.assertEqual(summary["currency"], "USC")
        self.assertTrue(summary["mt5_connected"])
        self.assertEqual((summary["wins"], summary["breakevens"], summary["losses"]), (1, 1, 1))
        self.assertEqual(summary["closed_count"], 3)
        self.assertEqual(summary["active_count"], 1)
        self.assertEqual(summary["pending_count"], 1)
        self.assertAlmostEqual(summary["win_rate_pct"], 33.3, places=1)
        self.assertAlmostEqual(summary["net_realized_pnl"], 12.52, places=2)
        self.assertAlmostEqual(summary["live_floating_pnl"], 12.50, places=2)
        self.assertAlmostEqual(summary["total_pnl"], 25.02, places=2)
        self.assertEqual(summary["open_positions_count"], 2)
        self.assertEqual(summary["open_symbols"], ["BTCUSDc", "XAUUSDc"])
        # Per-pair sum == global sum
        self.assertAlmostEqual(sum(v["realized_pnl"] for v in summary["by_symbol"].values()), summary["net_realized_pnl"], places=2)
        self.assertAlmostEqual(sum(v["live_pnl"] for v in summary["by_symbol"].values()), summary["live_floating_pnl"], places=2)
        self.assertAlmostEqual(sum(v["total_pnl"] for v in summary["by_symbol"].values()), summary["total_pnl"], places=2)

        # 3. symbol_stats path + MT5 offline safe fallback
        state_stats = {
            "symbol_stats": {
                "BTC/USD": {"wins": 2, "breakevens": 0, "losses": 1, "total_profit": 15.0},
                "XAU/USD": {"wins": 0, "breakevens": 1, "losses": 1, "total_profit": -10.0},
            },
            "open_batches": {},
        }
        class _OfflineMT5:
            @staticmethod
            def account_info():
                raise RuntimeError("MT5 disconnected")
            @staticmethod
            def positions_get():
                raise RuntimeError("MT5 disconnected")
        off_summary = compute_autonomous_pnl_summary(state=state_stats, magic_number=999, mt5_module=_OfflineMT5())
        self.assertFalse(off_summary["mt5_connected"])
        self.assertEqual(off_summary["currency"], "USD")
        self.assertEqual(off_summary["live_floating_pnl"], 0.0)
        self.assertEqual(off_summary["net_realized_pnl"], 5.0)
        self.assertEqual(off_summary["total_pnl"], 5.0)
        self.assertEqual((off_summary["wins"], off_summary["breakevens"], off_summary["losses"]), (2, 1, 2))
        self.assertAlmostEqual(off_summary["win_rate_pct"], 40.0, places=1)

        # 4. Verify app.py wires helper + positive Avg Risk + dynamic currency labels
        app_src = open(os.path.join(ROOT_DIR, "app.py"), encoding="utf-8").read()
        for tok in (
            "compute_autonomous_pnl_summary",
            "format_account_amount",
            "Overall Outcome",
            "Net Realized PnL",
            "Live PnL (Floating)",
            "Total PnL (Real+Live)",
        ):
            self.assertIn(tok, app_src)

    def test_live_execution_guards_dedup_tp1_ratio_sl_floor_and_exec_mode(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        from src.engine.mt5_executor import MT5TradeExecutor

        # 1. Duplicate live MT5 position/order guard blocks 2nd-5th calls on same symbol
        ex = MT5TradeExecutor.__new__(MT5TradeExecutor)
        ex.MAGIC_NUMBER = 999888
        ex._ensure_connection = MagicMock(return_value=True)
        ex.get_symbol_trade_specs = MagicMock(return_value={
            "digits": 2, "point": 0.01, "volume_min": 0.01, "volume_step": 0.01,
            "volume_max": 100.0, "filling_mode": 2, "min_stop_distance_price": 0.10,
        })
        fake_mt5 = MagicMock()
        fake_mt5.ORDER_TYPE_BUY = 0
        fake_mt5.ORDER_TYPE_SELL = 1
        fake_mt5.TRADE_ACTION_DEAL = 1
        fake_mt5.ORDER_FILLING_IOC = 1
        fake_mt5.ORDER_TIME_GTC = 0
        fake_mt5.TRADE_RETCODE_DONE = 10009
        fake_mt5.terminal_info.return_value = SimpleNamespace(trade_allowed=True)
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(bid=2650.0, ask=2650.20)
        # First call: no open positions; subsequent calls: 1 open bot position on XAUUSDm
        pos_state = {"open": []}
        fake_mt5.positions_get.side_effect = lambda symbol=None: list(pos_state["open"])
        fake_mt5.orders_get.return_value = []
        def _send(req):
            pos_state["open"].append(SimpleNamespace(ticket=5001, magic=999888, comment=req["comment"]))
            return SimpleNamespace(retcode=10009, order=5001, price=req["price"], comment="ok")
        fake_mt5.order_send.side_effect = _send

        with patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
            results = [
                ex.execute_multi_target_trade(
                    broker_symbol="XAUUSDm", action="SELL",
                    sl_price=2652.0, tp1_price=2648.9, tp2_price=2647.6, tp3_price=2647.0,
                    lot_split={"tp1_lots": 0.02, "tp2_lots": 0.0, "tp3_lots": 0.0},
                    timeframe="5m", strategy_tag="M5VWAP", max_open_per_symbol=1,
                    min_sl_spread_mult=4.0, preserve_single_tp1=True,
                )
                for _ in range(5)
            ]
        self.assertEqual(sum(1 for r in results if r.get("success")), 1)
        self.assertEqual(sum(1 for r in results if r.get("blocked_reason") == "BLOCKED_DUPLICATE_OR_MAX_OPEN"), 4)

        # 2. Razor-thin BTC stop (< 4x spread) rejected cleanly
        fake_mt5_btc = MagicMock()
        fake_mt5_btc.ORDER_TYPE_BUY = 0
        fake_mt5_btc.ORDER_TYPE_SELL = 1
        fake_mt5_btc.terminal_info.return_value = SimpleNamespace(trade_allowed=True)
        fake_mt5_btc.symbol_info_tick.return_value = SimpleNamespace(bid=45900.0, ask=45915.0)  # spread = $15
        fake_mt5_btc.positions_get.return_value = []
        fake_mt5_btc.orders_get.return_value = []
        with patch.dict(sys.modules, {"MetaTrader5": fake_mt5_btc}):
            btc_res = ex.execute_multi_target_trade(
                broker_symbol="BTCUSDm", action="SELL",
                sl_price=45944.0, tp1_price=45875.0, tp2_price=45847.0, tp3_price=45834.0,  # SL dist=$44 < 4*15=$60
                lot_split={"tp1_lots": 0.02, "tp2_lots": 0.0, "tp3_lots": 0.0},
                timeframe="5m", strategy_tag="M5VWAP", max_open_per_symbol=1,
                min_sl_spread_mult=4.0,
            )
        self.assertFalse(btc_res.get("success"))
        self.assertEqual(btc_res.get("blocked_reason"), "SL_BELOW_MIN_SPREAD_FLOOR")

        # 3. Verify execution_mode & TP1/SL ratio guard wired across all 3 layers
        am_src = open(os.path.join(ROOT_DIR, "src", "engine", "autonomous_manager.py"), encoding="utf-8").read()
        bt_src = open(os.path.join(ROOT_DIR, "src", "engine", "backtest_engine.py"), encoding="utf-8").read()
        app_src = open(os.path.join(ROOT_DIR, "app.py"), encoding="utf-8").read()
        self.assertIn("with _TRADE_EXEC_LOCK:", am_src)
        self.assertIn("executed_candle_keys", am_src)
        self.assertIn("execution_mode", am_src)
        self.assertIn("execution_mode", bt_src)
        self.assertIn("auto_cfg_execution_mode_", app_src)
        self.assertIn("bt_execution_mode_select_", app_src)


if __name__ == "__main__":
    unittest.main()
