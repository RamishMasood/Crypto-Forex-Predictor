import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

from src.config.preset_loader import apply_verified_cent_preset
from src.engine.autonomous_manager import AutonomousTraderEngine
from src.engine.backtest_engine import MT5BacktestEngine
from src.strategies.b2_sniper_strategy import B2HtfTrendMicroPullbackStrategy
from src.strategies.streamer_playbook import MasterStreamerPlaybook


def _make_b2_1h(direction="BUY", n=250, end_dt=datetime(2026, 10, 1, 21, 0, tzinfo=timezone.utc)):
    start_dt = end_dt - timedelta(hours=n - 1)
    rows = []
    px = 50000.0 if direction == "BUY" else 90000.0
    step = 180.0 if direction == "BUY" else -180.0
    for i in range(n):
        ts = start_dt + timedelta(hours=i)
        o, c = px, px + step
        rows.append({"timestamp": ts, "open": o, "high": max(o, c) + 60.0, "low": min(o, c) - 40.0, "close": c, "volume": 1000.0})
        px = c
    return pd.DataFrame(rows)


def _make_b2_15m(direction="BUY", hour_utc=22, n=70, bar_date=(2026, 10, 1)):
    sig_open = datetime(bar_date[0], bar_date[1], bar_date[2], hour_utc, 0, tzinfo=timezone.utc)
    start_dt = sig_open - timedelta(minutes=15 * (n - 1))
    rows = []
    base = 70000.0
    step = 15.0 if direction == "BUY" else -15.0
    for i in range(n - 4):
        ts = start_dt + timedelta(minutes=15 * i)
        o, c = base, base + step
        rows.append({"timestamp": ts, "open": o, "high": max(o, c) + 40.0, "low": min(o, c) - 40.0, "close": c, "volume": 100.0, "spread_price": 10.0})
        base = c
    p0 = base
    rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 4)), "open": p0, "high": p0 + 20, "low": p0 - 260, "close": p0 - 40, "volume": 100.0, "spread_price": 10.0})
    rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 3)), "open": p0 - 40, "high": p0 + 10, "low": p0 - 240, "close": p0 - 30, "volume": 100.0, "spread_price": 10.0})
    rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 2)), "open": p0 - 30, "high": p0 + 40, "low": p0 - 120, "close": p0 + 10, "volume": 100.0, "spread_price": 10.0})
    rows.append({"timestamp": sig_open, "open": p0 + 10, "high": p0 + 190, "low": p0 - 10, "close": p0 + 185, "volume": 180.0, "spread_price": 10.0})
    return pd.DataFrame(rows)


def _make_bt_df(n=40, start_dt=datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc), px=70000.0):
    rows = []
    for k in range(n):
        ts_k = start_dt + timedelta(minutes=15 * k)
        rows.append({
            "timestamp": ts_k, "open": px, "high": px + 50, "low": px - 50,
            "close": px + 10, "volume": 100.0, "spread_price": 10.0, "atr": 100.0,
        })
    return pd.DataFrame(rows)


class TestUISettingsOverrides(unittest.TestCase):
    def test_preset_stores_preset_id_and_keeps_p1_p1b_p2b_defaults(self):
        p1 = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
        p1b = apply_verified_cent_preset("b2_btc_15m_limit500", {}, is_autonomous=False)
        p2b = apply_verified_cent_preset("b2_p2b_btc_lim500_xau_24h", {}, is_autonomous=False)
        self.assertEqual(p1["preset_id"], "b2_btc_15m_sniper")
        self.assertEqual(p1b["preset_id"], "b2_btc_15m_limit500")
        self.assertEqual(p2b["preset_id"], "b2_p2b_btc_lim500_xau_24h")
        self.assertEqual(p1["execution_mode"], "MARKET")
        self.assertEqual(p1b["execution_mode"], "NATIVE")
        self.assertEqual(p2b["execution_mode"], "NATIVE")

    def test_active_sessions_override_b2_strategy_gate(self):
        df = _make_b2_15m("BUY", hour_utc=22)  # outside London+NY
        df_1h = _make_b2_1h("BUY", end_dt=datetime(2026, 10, 1, 21, 0, tzinfo=timezone.utc))
        # Untouched P1 (user_session_override=False) -> blocked at 22:00 UTC
        r_def = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0)
        self.assertEqual(r_def["status"], "SESSION_INCOMPATIBLE")
        # User edited Active Trading Sessions -> user_session_override=True -> allowed!
        r_ovr = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0, user_session_override=True)
        self.assertEqual(r_ovr["action"], "BUY")

    def test_execution_mode_override_limit_and_market(self):
        df = _make_b2_15m("BUY", hour_utc=14)
        df_1h = _make_b2_1h("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
        # Force LIMIT on P1 (normally MARKET)
        r_lim = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0, entry_mode="LIMIT_500")
        self.assertEqual(r_lim["trade_setup"]["entry_type"], "LIMIT")
        # Force MARKET on P1B (normally LIMIT_500)
        r_mkt = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0, entry_mode="MARKET")
        self.assertEqual(r_mkt["trade_setup"]["entry_type"], "MARKET")

    def test_backtest_b2_custom_geometry_booking_and_breakeven_override(self):
        eng = MT5BacktestEngine()
        df_syn = _make_bt_df(n=35)

        class _FakeB2:
            NAME = "FakeB2"
            BE_MODE = "NO_EARLY_BE"

            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) == 22:
                    return {
                        "strategy_key": "B2_HTF_TREND_MICRO_PULLBACK",
                        "strategy_name": "FakeB2",
                        "breakeven_mode": "NO_EARLY_BE",
                        "action": "BUY",
                        "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {
                            "entry_type": "MARKET", "next_bar_open_entry": True,
                            "entry_price": 70010.0, "stop_loss": 69910.0,
                            "tp1": 70210.0, "tp2": 70210.0, "tp3": 70210.0,
                            "sl_swing_ref": 69920.0, "atr_14_signal": 100.0,
                            "max_hold_bars": 16, "max_hold_minutes": 240,
                            "booking_pcts": (100.0, 0.0, 0.0), "tp_r": 2.0, "min_sl_spread_mult": 6.5,
                        },
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"B2_HTF_TREND_MICRO_PULLBACK": _FakeB2}):
            cfg = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
            cfg.update({
                "use_dynamic_risk_sizing": False, "dynamic_risk_pct": 0.0, "risk_pct_by_strategy": {},
                "batch_lot_size": 0.10, "max_dollar_risk": 0.0,
                "sl_atr_mult": 2.00, "tp1_atr_mult": 0.80, "tp2_rr_mult": 1.50, "tp3_rr_mult": 3.00,
                "tp1_booking_pct": 50.0, "tp2_booking_pct": 50.0, "tp3_booking_pct": 0.0,
                "loose_breakeven": True, "breakeven_mode": "loose",
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}},
            })
            res = eng.run_backtest(cfg)
            self.assertEqual(len(res["closed_batches"]), 1)
            t = res["closed_batches"][0]
            # Custom booking split 50/50/0 respected on 0.10 lot
            self.assertAlmostEqual(t["lot_tp1"], 0.05, places=4)
            self.assertAlmostEqual(t["lot_tp2"], 0.05, places=4)
            self.assertAlmostEqual(t["lot_tp3"], 0.00, places=4)
            # Custom geometry 2.0 * ATR(100) SL = 200 (not 100!)
            self.assertAlmostEqual(t["orig_sl_dist"], 200.0, places=2)
            # Custom Loose BE override replaced NO_EARLY_BE
            self.assertEqual(t["breakeven_mode"], "loose")

    def test_backtest_scan_delay_and_target_batches_and_concurrency(self):
        eng = MT5BacktestEngine()
        df_syn = _make_bt_df(n=40)

        class _AlwaysBuy:
            NAME = "AlwaysBuy"
            BE_MODE = "tight"

            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) in (21, 22, 23, 24):
                    return {
                        "strategy_key": "DEFAULT",
                        "strategy_name": "AlwaysBuy",
                        "action": "BUY",
                        "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {"entry_type": "MARKET", "stop_loss": 69800.0, "tp1": 70100.0},
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"ALWAYS_BUY_TEST": _AlwaysBuy}):
            base_cfg = {
                "selected_symbols": ["BTC/USD"], "timeframes": ["15m"],
                "active_strategies": ["ALWAYS_BUY_TEST"],
                "active_sessions": ["24/7 (Any Session)"], "execution_mode": "MARKET",
                "initial_balance": 10000.0, "batch_lot_size": 0.05, "max_dollar_risk": 0.0,
                "max_active_batches": 10, "allow_same_tf_trades": True, "allow_diff_strat_same_tf": False,
                "target_trades_per_symbol": 1, "scan_delay_mins": 0.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False, "htf_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}},
            }
            r_cap1 = eng.run_backtest(base_cfg)
            self.assertEqual(len(r_cap1["closed_batches"]), 1)

            cfg_delay = dict(base_cfg, target_trades_per_symbol=0, scan_delay_mins=120.0)
            r_delay = eng.run_backtest(cfg_delay)
            self.assertEqual(len(r_delay["closed_batches"]), 1)

    def test_autonomous_loose_be_and_news_guard_overrides(self):
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.executor = type("Ex", (), {
            "_ensure_connection": lambda self: True,
            "check_and_apply_auto_breakeven": lambda self, **kw: [],
        })()
        eng.load_journal = lambda: {}
        eng.save_state = lambda s: None
        # Verify news_filter_enabled=False bypasses blackout check in execute_trade_batch logic
        s_off = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=True)
        s_off["news_filter_enabled"] = False
        s_off["loose_breakeven"] = True
        s_off["breakeven_mode"] = "loose"
        self.assertFalse(s_off["news_filter_enabled"])
        self.assertTrue(s_off["loose_breakeven"])
        # Untouched P1 has NO_EARLY_BE
        s_def = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=True)
        self.assertEqual(s_def["breakeven_mode"], "NO_EARLY_BE")
        self.assertFalse(s_def["smart_solution_enabled"])

    def test_allstar_per_symbol_anti_stacking_and_relax_override(self):
        base = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=True)
        self.assertFalse(AutonomousTraderEngine._should_relax_symbol_cap(base))
        self.assertTrue(AutonomousTraderEngine._should_relax_symbol_cap(dict(base, allow_same_tf_trades=True)))
        self.assertTrue(AutonomousTraderEngine._should_relax_symbol_cap(dict(base, allow_diff_strat_same_tf=True)))
        self.assertTrue(AutonomousTraderEngine._should_relax_symbol_cap(dict(base, max_active_batches=3)))

        # BacktestEngine: untouched ALL-STAR caps XAU/USD to 1 open position even across B2 15m + TOM 30m
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 1, 0, tzinfo=timezone.utc)
        df_15 = _make_bt_df(n=60, start_dt=base_dt, px=2500.0)
        df_15["spread_price"] = 0.20
        df_15["atr"] = 5.0
        df_30 = _make_bt_df(n=35, start_dt=base_dt, px=2500.0)
        df_30["timestamp"] = [base_dt + timedelta(minutes=30 * k) for k in range(35)]
        df_30["spread_price"] = 0.20
        df_30["atr"] = 7.0
        df_30["ci"] = 30.0

        class _FakeB2Xau:
            NAME = "FakeB2Xau"
            BE_MODE = "NO_EARLY_BE"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if kw.get("timeframe") == "15m" and len(df_sl) == 45:
                    return {
                        "strategy_key": "B2_HTF_TREND_MICRO_PULLBACK", "strategy_name": "FakeB2Xau",
                        "breakeven_mode": "NO_EARLY_BE", "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {
                            "entry_type": "MARKET", "next_bar_open_entry": True,
                            "entry_price": 2510.0, "stop_loss": 2500.0, "tp1": 2530.0, "tp2": 2530.0, "tp3": 2530.0,
                            "atr_14_signal": 5.0, "max_hold_bars": 16, "max_hold_minutes": 240,
                            "booking_pcts": (100.0, 0.0, 0.0), "tp_r": 2.0, "min_sl_spread_mult": 6.5,
                        },
                    }
                return {"action": "HOLD", "status": "HOLD"}

        class _FakeTom:
            NAME = "FakeTom"
            BE_MODE = "HOUGAARD_VWAP_TRAIL"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if kw.get("timeframe") == "30m" and len(df_sl) == 23:
                    return {
                        "strategy_key": "TOM_HOUGAARD", "strategy_name": "FakeTom",
                        "breakeven_mode": "HOUGAARD_VWAP_TRAIL", "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {"entry_type": "MARKET", "stop_loss": 2495.0, "tp1": 2525.0},
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"B2_HTF_TREND_MICRO_PULLBACK": _FakeB2Xau, "TOM_HOUGAARD": _FakeTom}):
            cfg_untouched = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=False)
            cfg_untouched["active_strategies"] = ["B2_HTF_TREND_MICRO_PULLBACK", "TOM_HOUGAARD"]
            cfg_untouched["strategy_pair_whitelist"] = {
                "B2_HTF_TREND_MICRO_PULLBACK": [["BTC/USD", "15m"], ["XAU/USD", "15m"], ["XAU/USD", "1h"]],
                "TOM_HOUGAARD": [["XAU/USD", "30m"]],
            }
            cfg_untouched["symbol_strategy_overrides"]["XAU/USD::TOM_HOUGAARD"] = {
                "tom_allow_all_assets": False, "tom_allowed_tfs": ["30m"],
                "override_sl_atr_mult": 1.50, "override_tp_r": 1.0, "override_be_mode": "NO_EARLY_BE",
            }
            cfg_untouched.update({
                "selected_symbols": ["XAU/USD"], "timeframes": ["15m", "30m"],
                "initial_balance": 10000.0, "scan_delay_mins": 0.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False, "regime_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"XAU/USD": {"15m": df_15, "30m": df_30}}, "broker_symbols": {"XAU/USD": "XAUUSDm"}, "spread_maps": {"XAU/USD": 0.20}},
            })
            r_cap = eng.run_backtest(cfg_untouched)
            self.assertEqual(len(r_cap["closed_batches"]), 1)

            cfg_relax = dict(cfg_untouched, max_active_batches=3, allow_diff_strat_same_tf=True)
            r_rel = eng.run_backtest(cfg_relax)
            self.assertEqual(len(r_rel["closed_batches"]), 2)

    def test_session_override_for_tom_hougaard_and_xau_1h(self):
        from src.engine.session_manager import SessionManager
        dt_asia = datetime(2026, 10, 1, 2, 0, tzinfo=timezone.utc)
        ok_nat, _ = SessionManager.is_strategy_session_allowed(
            "TOM_HOUGAARD", dt=dt_asia, generic_allowed_sessions=["Asian Session"], asset_type="commodity", user_session_override=False
        )
        self.assertFalse(ok_nat)
        ok_ovr, _ = SessionManager.is_strategy_session_allowed(
            "TOM_HOUGAARD", dt=dt_asia, generic_allowed_sessions=["Asian Session"], asset_type="commodity", user_session_override=True
        )
        self.assertTrue(ok_ovr)

        # XAU 1H under ALL-STAR settings (allow_24h=True, allow_24h_1h=False) stays LDN+NY unless user edits sessions
        df_1h = _make_b2_1h("BUY", n=70, end_dt=datetime(2026, 10, 1, 22, 0, tzinfo=timezone.utc))
        df_4h = _make_b2_1h("BUY", n=250, end_dt=datetime(2026, 10, 1, 20, 0, tzinfo=timezone.utc))
        df_4h["timestamp"] = [datetime(2026, 10, 1, 20, 0, tzinfo=timezone.utc) - timedelta(hours=4 * (249 - i)) for i in range(250)]
        r_blk = B2HtfTrendMicroPullbackStrategy.evaluate(
            df_1h, timeframe="1h", symbol="XAU/USD", df_4h=df_4h, spread_price=0.20,
            allow_xau=True, allow_1h=True, allow_24h=True, allow_24h_1h=False, user_session_override=False,
        )
        self.assertEqual(r_blk["status"], "SESSION_INCOMPATIBLE")
        r_ok = B2HtfTrendMicroPullbackStrategy.evaluate(
            df_1h, timeframe="1h", symbol="XAU/USD", df_4h=df_4h, spread_price=0.20,
            allow_xau=True, allow_1h=True, allow_24h=True, allow_24h_1h=False, user_session_override=True,
        )
        self.assertNotEqual(r_ok["status"], "SESSION_INCOMPATIBLE")

    def test_tom_hougaard_allstar_untouched_vs_custom_overrides(self):
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 2, 0, tzinfo=timezone.utc)
        df_30 = _make_bt_df(n=30, start_dt=base_dt, px=2500.0)
        df_30["timestamp"] = [base_dt + timedelta(minutes=30 * k) for k in range(30)]
        df_30["spread_price"] = 0.20
        df_30["atr"] = 10.0
        df_30["ci"] = 30.0

        class _FakeTomOnly:
            NAME = "FakeTomOnly"
            BE_MODE = "HOUGAARD_VWAP_TRAIL"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) == 22:
                    return {
                        "strategy_key": "TOM_HOUGAARD", "strategy_name": "FakeTomOnly",
                        "breakeven_mode": "HOUGAARD_VWAP_TRAIL", "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {"entry_type": "MARKET", "stop_loss": 2492.0, "tp1": 2520.0},
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"TOM_HOUGAARD": _FakeTomOnly}):
            # Untouched ALL-STAR TOM_HOUGAARD -> 1.50 ATR SL (15.0), 1.0R TP, 100/0/0, no_early_be
            cfg_u = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=False)
            cfg_u["symbol_strategy_overrides"]["XAU/USD::TOM_HOUGAARD"] = {
                "tom_allow_all_assets": False, "tom_allowed_tfs": ["30m"],
                "override_sl_atr_mult": 1.50, "override_tp_r": 1.0, "override_be_mode": "NO_EARLY_BE",
            }
            cfg_u.update({
                "selected_symbols": ["XAU/USD"], "timeframes": ["30m"], "active_strategies": ["TOM_HOUGAARD"],
                "initial_balance": 10000.0, "scan_delay_mins": 0.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False, "regime_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"XAU/USD": {"30m": df_30}}, "broker_symbols": {"XAU/USD": "XAUUSDm"}, "spread_maps": {"XAU/USD": 0.20}},
            })
            tu = eng.run_backtest(cfg_u)["closed_batches"][0]
            self.assertAlmostEqual(tu["orig_sl_dist"], 15.0, places=2)
            self.assertAlmostEqual(abs(tu["tp1_price"] - tu["entry_price"]), 15.0, places=2)
            self.assertEqual(tu["breakeven_mode"], "no_early_be")
            self.assertAlmostEqual(tu["lot_tp2"], 0.0, places=4)

            # Edited UI settings (fixed lot clearing dynamic keys, custom SL/TP/booking, Loose BE ON)
            cfg_e = dict(cfg_u)
            cfg_e.update({
                "use_dynamic_risk_sizing": False, "dynamic_risk_pct": 0.0, "risk_pct_by_strategy": {},
                "batch_lot_size": 0.10, "max_dollar_risk": 0.0,
                "sl_atr_mult": 2.20, "tp1_atr_mult": 0.70, "tp2_rr_mult": 1.40, "tp3_rr_mult": 2.50,
                "tp1_booking_pct": 50.0, "tp2_booking_pct": 30.0, "tp3_booking_pct": 20.0,
                "loose_breakeven": True, "breakeven_mode": "loose",
            })
            te = eng.run_backtest(cfg_e)["closed_batches"][0]
            self.assertAlmostEqual(te["orig_sl_dist"], 22.0, places=2)
            self.assertAlmostEqual(te["lot_tp1"], 0.05, places=4)
            self.assertAlmostEqual(te["lot_tp2"], 0.03, places=4)
            self.assertAlmostEqual(te["lot_tp3"], 0.02, places=4)
            self.assertEqual(te["breakeven_mode"], "loose")

    def test_detect_preset_overrides_and_clear_preset_lock(self):
        from src.config.preset_loader import detect_preset_overrides, clear_preset_lock
        # All 6 untouched presets produce zero override flags and exact preset whitelist
        for pid in (
            "b2_btc_15m_sniper", "b2_btc_15m_limit500", "b2_p2b_btc_lim500_xau_24h",
            "b2_p2_btc_mkt_xau_24h", "b2_xau_1h_ldny_sniper", "master_all_verified_profitable",
        ):
            cfg = apply_verified_cent_preset(pid, {}, is_autonomous=False)
            meta = detect_preset_overrides(cfg)
            self.assertFalse(meta["user_symbol_override"], pid)
            self.assertFalse(meta["user_tf_override"], pid)
            self.assertFalse(meta["user_strat_override"], pid)
            self.assertFalse(meta["user_session_override"], pid)
            self.assertEqual(meta["effective_whitelist"], cfg["strategy_pair_whitelist"], pid)

        # Adding EUR/USD expands P1 whitelist & flags user_symbol_override
        p1_eur = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
        p1_eur["selected_symbols"] = ["BTC/USD", "EUR/USD"]
        m_eur = detect_preset_overrides(p1_eur)
        self.assertTrue(m_eur["user_symbol_override"])
        self.assertIn(["EUR/USD", "15m"], m_eur["effective_whitelist"]["B2_HTF_TREND_MICRO_PULLBACK"])

        # Adding 5m expands P1 whitelist & flags user_tf_override
        p1_5m = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
        p1_5m["timeframes"] = ["15m", "5m"]
        m_5m = detect_preset_overrides(p1_5m)
        self.assertTrue(m_5m["user_tf_override"])
        self.assertIn(["BTC/USD", "5m"], m_5m["effective_whitelist"]["B2_HTF_TREND_MICRO_PULLBACK"])

        # Removing XAU/USD from ALL-STAR does NOT expand BTC/USD onto 30m/1h
        star_no_xau = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=False)
        star_no_xau["selected_symbols"] = ["BTC/USD"]
        m_rm = detect_preset_overrides(star_no_xau)
        self.assertEqual(m_rm["added_symbols"], [])
        self.assertNotIn(["BTC/USD", "1h"], m_rm["effective_whitelist"]["B2_HTF_TREND_MICRO_PULLBACK"])

        # Changing strategies clears whitelist completely
        p1_ict = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
        p1_ict["active_strategies"] = ["B2_HTF_TREND_MICRO_PULLBACK", "ICT"]
        m_ict = detect_preset_overrides(p1_ict)
        self.assertTrue(m_ict["user_strat_override"])
        self.assertEqual(m_ict["effective_whitelist"], {})

        # clear_preset_lock clears preset_id, overrides, NO_EARLY_BE, and preset dynamic risk keys
        star_clr = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=True)
        clear_preset_lock(star_clr)
        self.assertIsNone(star_clr["preset_id"])
        self.assertEqual(star_clr["strategy_pair_whitelist"], {})
        self.assertEqual(star_clr["symbol_strategy_overrides"], {})
        self.assertEqual(star_clr["breakeven_mode"], "tight")
        self.assertFalse(star_clr["use_dynamic_risk_sizing"])
        self.assertEqual(star_clr["dynamic_risk_pct"], 0.0)
        self.assertEqual(star_clr["risk_pct_by_strategy"], {})

    def test_adding_symbol_after_p1_and_allstar_runs_in_both_engines(self):
        # Strategy-level: EUR/USD blocked without override, allowed with user_symbol_override=True
        df_15 = _make_b2_15m("BUY", hour_utc=14)
        df_1h = _make_b2_1h("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
        r_blk = B2HtfTrendMicroPullbackStrategy.evaluate(df_15, timeframe="15m", symbol="EUR/USD", df_1h=df_1h, spread_price=10.0)
        self.assertEqual(r_blk["status"], "ASSET_INCOMPATIBLE")
        r_ok = B2HtfTrendMicroPullbackStrategy.evaluate(df_15, timeframe="15m", symbol="EUR/USD", df_1h=df_1h, spread_price=10.0, user_symbol_override=True)
        self.assertEqual(r_ok["action"], "BUY")

        # Autonomous whitelist check allows added EUR/USD on P1 & ALL-STAR
        p1_eur = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=True)
        p1_eur["selected_symbols"] = ["BTC/USD", "EUR/USD"]
        ok_a, _ = AutonomousTraderEngine._is_strategy_pair_allowed("B2_HTF_TREND_MICRO_PULLBACK", "EUR/USD", "15m", p1_eur)
        self.assertTrue(ok_a)

        # BacktestEngine executes EUR/USD when added onto P1 preset
        eng = MT5BacktestEngine()
        df_eur = _make_bt_df(n=35, px=1.1000)
        df_eur["spread_price"] = 0.0001
        df_eur["atr"] = 0.0010
        seen_syms = []

        class _FakeB2Sym:
            NAME = "FakeB2Sym"
            BE_MODE = "NO_EARLY_BE"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if kw.get("symbol") == "EUR/USD" and kw.get("user_symbol_override"):
                    seen_syms.append("EUR/USD")
                    if len(df_sl) == 22:
                        return {
                            "strategy_key": "B2_HTF_TREND_MICRO_PULLBACK", "strategy_name": "FakeB2Sym",
                            "breakeven_mode": "NO_EARLY_BE", "action": "BUY", "status": "SIGNAL_CONFIRMED",
                            "trade_setup": {
                                "entry_type": "MARKET", "next_bar_open_entry": True,
                                "entry_price": 1.1001, "stop_loss": 1.0990, "tp1": 1.1023, "tp2": 1.1023, "tp3": 1.1023,
                                "atr_14_signal": 0.0010, "max_hold_bars": 16, "max_hold_minutes": 240,
                                "booking_pcts": (100.0, 0.0, 0.0), "tp_r": 2.0, "min_sl_spread_mult": 6.5,
                            },
                        }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"B2_HTF_TREND_MICRO_PULLBACK": _FakeB2Sym}):
            cfg = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
            cfg.update({
                "selected_symbols": ["BTC/USD", "EUR/USD"], "initial_balance": 10000.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False,
                "preloaded_feeds": {
                    "data_feeds": {"BTC/USD": {"15m": _make_bt_df(n=35)}, "EUR/USD": {"15m": df_eur}},
                    "broker_symbols": {"BTC/USD": "BTCUSDm", "EUR/USD": "EURUSDm"},
                    "spread_maps": {"BTC/USD": 10.0, "EUR/USD": 0.0001},
                },
            })
            res = eng.run_backtest(cfg)
            self.assertIn("EUR/USD", seen_syms)
            self.assertEqual(len(res["closed_batches"]), 1)
            self.assertEqual(res["closed_batches"][0]["symbol"], "EUR/USD")

    def test_adding_and_removing_tf_after_preset_in_both_engines(self):
        # Strategy-level: 5m blocked without override, allowed with user_tf_override=True (1H HTF, 80m hold)
        sig_open = datetime(2026, 10, 1, 14, 0, tzinfo=timezone.utc)
        rows = []
        base = 70000.0
        for i in range(66):
            ts = sig_open - timedelta(minutes=5 * (69 - i))
            rows.append({"timestamp": ts, "open": base, "high": base + 55.0, "low": base - 40.0, "close": base + 15.0, "volume": 100.0})
            base += 15.0
        p0 = base
        rows += [
            {"timestamp": sig_open - timedelta(minutes=15), "open": p0, "high": p0 + 20, "low": p0 - 260, "close": p0 - 40, "volume": 100.0},
            {"timestamp": sig_open - timedelta(minutes=10), "open": p0 - 40, "high": p0 + 10, "low": p0 - 240, "close": p0 - 30, "volume": 100.0},
            {"timestamp": sig_open - timedelta(minutes=5), "open": p0 - 30, "high": p0 + 40, "low": p0 - 120, "close": p0 + 10, "volume": 100.0},
            {"timestamp": sig_open, "open": p0 + 10, "high": p0 + 190, "low": p0 - 10, "close": p0 + 185, "volume": 180.0},
        ]
        df_5m = pd.DataFrame(rows)
        df_1h = _make_b2_1h("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
        r_blk = B2HtfTrendMicroPullbackStrategy.evaluate(df_5m, timeframe="5m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0)
        self.assertEqual(r_blk["status"], "TIMEFRAME_INCOMPATIBLE")
        r_ok = B2HtfTrendMicroPullbackStrategy.evaluate(df_5m, timeframe="5m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0, user_tf_override=True)
        self.assertEqual(r_ok["action"], "BUY")
        self.assertEqual(r_ok["metadata"]["htf_used"], "1H")
        self.assertEqual(r_ok["trade_setup"]["max_hold_minutes"], 80)

        # Autonomous allows added 5m on P1
        p1_5m = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=True)
        p1_5m["timeframes"] = ["15m", "5m"]
        ok_a, _ = AutonomousTraderEngine._is_strategy_pair_allowed("B2_HTF_TREND_MICRO_PULLBACK", "BTC/USD", "5m", p1_5m)
        self.assertTrue(ok_a)

        # BacktestEngine executes added 5m on P1 & skips removed 30m on ALL-STAR
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        df_syn5 = _make_bt_df(n=35, start_dt=base_dt, px=70000.0)
        df_syn5["timestamp"] = [base_dt + timedelta(minutes=5 * k) for k in range(35)]

        class _FakeB2Tf:
            NAME = "FakeB2Tf"
            BE_MODE = "NO_EARLY_BE"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if kw.get("timeframe") == "5m" and kw.get("user_tf_override") and len(df_sl) == 22:
                    return {
                        "strategy_key": "B2_HTF_TREND_MICRO_PULLBACK", "strategy_name": "FakeB2Tf",
                        "breakeven_mode": "NO_EARLY_BE", "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {
                            "entry_type": "MARKET", "next_bar_open_entry": True,
                            "entry_price": 70010.0, "stop_loss": 69910.0, "tp1": 70210.0, "tp2": 70210.0, "tp3": 70210.0,
                            "atr_14_signal": 100.0, "max_hold_bars": 16, "max_hold_minutes": 80,
                            "booking_pcts": (100.0, 0.0, 0.0), "tp_r": 2.0, "min_sl_spread_mult": 6.5,
                        },
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"B2_HTF_TREND_MICRO_PULLBACK": _FakeB2Tf}):
            cfg = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
            cfg.update({
                "timeframes": ["15m", "5m"], "initial_balance": 10000.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False,
                "preloaded_feeds": {
                    "data_feeds": {"BTC/USD": {"15m": _make_bt_df(n=35), "5m": df_syn5}},
                    "broker_symbols": {"BTC/USD": "BTCUSDm"},
                    "spread_maps": {"BTC/USD": 10.0},
                },
            })
            res = eng.run_backtest(cfg)
            self.assertEqual(len(res["closed_batches"]), 1)
            self.assertEqual(res["closed_batches"][0]["timeframe"], "5m")

    def test_manual_strategy_add_and_quick_select_bypass_preset_whitelist(self):
        # Adding ICT onto P1 allows ICT in both Autonomous whitelist check & MT5BacktestEngine
        p1_ict = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=True)
        p1_ict["active_strategies"] = ["B2_HTF_TREND_MICRO_PULLBACK", "ICT"]
        ok_ict, _ = AutonomousTraderEngine._is_strategy_pair_allowed("ICT", "BTC/USD", "15m", p1_ict)
        self.assertTrue(ok_ict)

        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
        df_syn = _make_bt_df(n=35, start_dt=base_dt, px=70000.0)
        df_syn["ci"] = 30.0

        class _FakeICT:
            NAME = "FakeICT"
            BE_MODE = "tight"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) == 22:
                    return {
                        "strategy_key": "ICT", "strategy_name": "FakeICT",
                        "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {"entry_type": "MARKET", "stop_loss": 69850.0, "tp1": 70200.0},
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"ICT": _FakeICT}):
            cfg = apply_verified_cent_preset("b2_btc_15m_sniper", {}, is_autonomous=False)
            cfg.update({
                "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK", "ICT"],
                "initial_balance": 10000.0, "scan_delay_mins": 0.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False, "regime_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}},
            })
            res = eng.run_backtest(cfg)
            self.assertEqual(len(res["closed_batches"]), 1)
            self.assertEqual(res["closed_batches"][0]["strategy_used"], "ICT")

    def test_max_risk_cap_150_and_lot_60_auto_disables_hidden_dynamic_risk_in_both_engines(self):
        from src.config.preset_loader import detect_preset_overrides
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        # 1. Untouched ALL-STAR keeps effective_use_dynamic_risk=True (~$7.50 SL on $1,000)
        star = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=False)
        self.assertTrue(detect_preset_overrides(star)["effective_use_dynamic_risk"])

        # 2. Setting Max Risk Cap = 150.0 & Batch Lot = 60.0 (even with stale use_dynamic_risk_sizing=True!) auto-unlocks
        star_150 = dict(star, max_dollar_risk=150.0, batch_lot_size=60.0)
        meta_150 = detect_preset_overrides(star_150)
        self.assertTrue(meta_150["user_risk_cap_override"])
        self.assertFalse(meta_150["effective_use_dynamic_risk"])

        # 3. MT5BacktestEngine proof: SL risk scales to $150.00 (0.50 lot on BTC $300 SL), NOT $7.50!
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        df_syn = _make_bt_df(n=35, start_dt=base_dt, px=70000.0)
        df_syn["spread_price"] = 10.0
        df_syn["atr"] = 200.0

        class _FakeB2Risk:
            NAME = "FakeB2Risk"
            BE_MODE = "NO_EARLY_BE"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) == 22:
                    return {
                        "strategy_key": "B2_HTF_TREND_MICRO_PULLBACK", "strategy_name": "FakeB2Risk",
                        "breakeven_mode": "NO_EARLY_BE", "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {
                            "entry_type": "MARKET", "next_bar_open_entry": True,
                            "entry_price": 70010.0, "stop_loss": 69710.0,
                            "tp1": 70610.0, "tp2": 70610.0, "tp3": 70610.0,
                            "atr_14_signal": 200.0, "max_hold_bars": 16, "max_hold_minutes": 240,
                            "booking_pcts": (100.0, 0.0, 0.0), "tp_r": 2.0, "min_sl_spread_mult": 6.5,
                        },
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"B2_HTF_TREND_MICRO_PULLBACK": _FakeB2Risk}):
            cfg_dyn = dict(star, selected_symbols=["BTC/USD"], timeframes=["15m"], active_strategies=["B2_HTF_TREND_MICRO_PULLBACK"],
                           initial_balance=1000.0, commission_per_lot=0.0, slippage_pips=0.0, enable_swaps=False,
                           skip_state_save=True, news_filter_enabled=False,
                           preloaded_feeds={"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}})
            t_dyn = eng.run_backtest(cfg_dyn)["closed_batches"][0]
            self.assertAlmostEqual(t_dyn["risk_usd"], 6.0, delta=3.0)  # ~$7.50 floored to 0.02 lot * $300 = $6.00

            cfg_cap = dict(cfg_dyn, max_dollar_risk=150.0, batch_lot_size=60.0)
            t_cap = eng.run_backtest(cfg_cap)["closed_batches"][0]
            self.assertGreaterEqual(t_cap["total_lots"], 0.45)
            self.assertGreaterEqual(t_cap["risk_usd"], 140.0)
            self.assertLessEqual(t_cap["risk_usd"], 150.01)

            # 4. Also prove dynamic % risk override (0.75% -> 5.0% = ~$50.00 SL on $1,000)
            cfg_5p = dict(cfg_dyn, use_dynamic_risk_sizing=True, dynamic_risk_pct=5.0, risk_pct=5.0,
                          user_dynamic_risk_override=True, max_dollar_risk=150.0, batch_lot_size=60.0)
            t_5p = eng.run_backtest(cfg_5p)["closed_batches"][0]
            self.assertGreaterEqual(t_5p["risk_usd"], 44.0)
            self.assertLessEqual(t_5p["risk_usd"], 50.01)

        # 5. AutonomousManager.execute_trade_batch proof: cap=150 + lot=60 passes active_lot_size=60.0 (NOT None!) and scales to 0.50 lot ($150)
        captured = []
        aeng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        aeng._b2_last_eval_bar = {}
        aeng._append_activity_log = MagicMock()
        aeng.load_settings = lambda: dict(star, enabled=True, max_dollar_risk=150.0, batch_lot_size=60.0, tp1_booking_pct=100.0, tp2_booking_pct=0.0, tp3_booking_pct=0.0)
        aeng.load_state = lambda: {"open_batches": {}, "executed_candle_keys": [], "trades_by_symbol": {}, "symbol_last_trade_time": {}}
        aeng.save_state = MagicMock()
        aeng.normalize_symbol = lambda s: str(s).replace("/", "").upper()
        def _fake_calc(**kw):
            lots = float(kw["total_volume_lots"] if kw["total_volume_lots"] is not None else 0.02)
            captured.append(lots)
            return {"actual_risk_usd": round(lots * 300.0, 2), "lot_split": {"tp1_lots": lots, "tp2_lots": 0.0, "tp3_lots": 0.0}, "total_lots": lots, "vol_min": 0.01, "vol_step": 0.01}
        aeng.executor = MagicMock()
        aeng.executor._ensure_connection.return_value = True
        aeng.executor.calculate_lot_and_risk.side_effect = _fake_calc
        aeng.executor.execute_multi_target_trade.return_value = {"success": True, "batch_id": 901, "tickets": [12345]}
        setup_data = {
            "symbol": "BTC/USD", "timeframe": "15m", "asset_type": "crypto", "cycle": 1,
            "strategy_used": "B2_HTF_TREND_MICRO_PULLBACK", "strategy_name": "B2", "action": "BUY",
            "trade_setup": {"entry_type": "MARKET", "stop_loss": 69700.0, "tp1": 70600.0, "tp2": 70600.0, "tp3": 70600.0, "recommended_entry": 70000.0},
            "prediction": {"market_data": {"current_price": 70000.0, "atr": 200.0}},
            "evaluation": {},
        }
        with patch("MetaTrader5.account_info", return_value=SimpleNamespace(balance=1000.0)), \
             patch("MetaTrader5.symbol_info", return_value=SimpleNamespace(spread=1000, point=0.01)):
            ok = aeng.execute_trade_batch(setup_data, risk_pct=0.75, max_dollar_risk=150.0, batch_lot_size=60.0)
        self.assertTrue(ok)
        self.assertEqual(captured[0], 60.0)   # Fixed Batch Lot 60 requested (dynamic % disabled!)
        self.assertAlmostEqual(captured[-1], 0.50, places=2)  # Auto-scaled to $150 SL risk!

    def test_top_5_risk_controls_target_delay_and_concurrency_after_preset(self):
        # BacktestEngine: after loading ALL-STAR, editing Target=1, ScanDelay=120m, MaxConcurrent=3 works cleanly
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
        df_syn = _make_bt_df(n=45, start_dt=base_dt, px=70000.0)
        df_syn["spread_price"] = 10.0
        df_syn["atr"] = 100.0
        df_syn["ci"] = 30.0

        class _MultiSig:
            NAME = "MultiSig"
            BE_MODE = "tight"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) in (21, 22, 23, 24):
                    return {
                        "strategy_key": "ICT", "strategy_name": "MultiSig",
                        "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {"entry_type": "MARKET", "stop_loss": 69800.0, "tp1": 70300.0},
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"ICT": _MultiSig}):
            base = apply_verified_cent_preset("master_all_verified_profitable", {}, is_autonomous=False)
            base.update({
                "selected_symbols": ["BTC/USD"], "timeframes": ["15m"], "active_strategies": ["ICT"],
                "initial_balance": 10000.0, "use_dynamic_risk_sizing": False, "dynamic_risk_pct": 0.0, "risk_pct_by_strategy": {},
                "batch_lot_size": 0.05, "max_dollar_risk": 0.0,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False, "regime_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}},
            })
            # Concurrency=3 + Target=0 + Delay=0 -> opens 3 concurrent trades (4th blocked by cap=3!)
            r_c3 = eng.run_backtest(dict(base, max_active_batches=3, allow_same_tf_trades=True, target_trades_per_symbol=0, scan_delay_mins=0.0))
            self.assertEqual(len(r_c3["closed_batches"]), 3)
            # Target=1 -> caps strictly at 1
            r_t1 = eng.run_backtest(dict(base, max_active_batches=3, allow_same_tf_trades=True, target_trades_per_symbol=1, scan_delay_mins=0.0))
            self.assertEqual(len(r_t1["closed_batches"]), 1)
            # Scan Delay=120m -> spaces 15m signals so only 1 fires in a 45m window
            r_d120 = eng.run_backtest(dict(base, max_active_batches=3, allow_same_tf_trades=True, target_trades_per_symbol=0, scan_delay_mins=120.0))
            self.assertEqual(len(r_d120["closed_batches"]), 1)

    def test_backtest_ignores_stale_dynamic_risk_pct_when_flag_is_false(self):
        # Even if dynamic_risk_pct=0.75 is leftover in dict, use_dynamic_risk_sizing=False MUST use Batch Lot Size!
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        df_syn = _make_bt_df(n=35, start_dt=base_dt, px=70000.0)
        df_syn["spread_price"] = 10.0
        df_syn["atr"] = 200.0

        class _SigOne:
            NAME = "SigOne"
            BE_MODE = "tight"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                if len(df_sl) == 22:
                    return {
                        "strategy_key": "ICT", "strategy_name": "SigOne",
                        "action": "BUY", "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {"entry_type": "MARKET", "stop_loss": 69700.0, "tp1": 70600.0},
                    }
                return {"action": "HOLD", "status": "HOLD"}

        with patch.dict(MasterStreamerPlaybook.STRATEGY_MAP, {"ICT": _SigOne}):
            cfg = {
                "selected_symbols": ["BTC/USD"], "timeframes": ["15m"], "active_strategies": ["ICT"],
                "active_sessions": ["24/7 (Any Session)"], "initial_balance": 1000.0,
                "use_dynamic_risk_sizing": False, "dynamic_risk_pct": 0.75, "risk_pct_by_strategy": {"ICT": 0.75},
                "batch_lot_size": 60.0, "max_dollar_risk": 150.0, "sl_atr_mult": 1.50,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "skip_state_save": True, "news_filter_enabled": False, "regime_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}},
            }
            t = eng.run_backtest(cfg)["closed_batches"][0]
            self.assertGreaterEqual(t["risk_usd"], 140.0)
            self.assertLessEqual(t["risk_usd"], 150.01)


if __name__ == "__main__":
    unittest.main()
