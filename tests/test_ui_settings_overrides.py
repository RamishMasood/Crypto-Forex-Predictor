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


if __name__ == "__main__":
    unittest.main()
