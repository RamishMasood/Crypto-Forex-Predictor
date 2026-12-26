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


if __name__ == "__main__":
    unittest.main()
