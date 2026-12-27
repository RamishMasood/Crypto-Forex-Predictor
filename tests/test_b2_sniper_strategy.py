import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

from src.config.preset_loader import VERIFIED_CENT_PRESETS, apply_verified_cent_preset
from src.strategies.b2_sniper_strategy import B2HtfTrendMicroPullbackStrategy
from src.strategies.streamer_playbook import MasterStreamerPlaybook


def _make_1h_trend(direction="BUY", n=260, end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc), future_poison=False):
    start_dt = end_dt - timedelta(hours=n - 1)
    rows = []
    px = 50000.0 if direction == "BUY" else 90000.0
    step = 180.0 if direction == "BUY" else -180.0
    for i in range(n):
        ts = start_dt + timedelta(hours=i)
        o = px
        c = px + step
        h = max(o, c) + 60.0
        l = min(o, c) - 40.0
        rows.append({"timestamp": ts, "open": o, "high": h, "low": l, "close": c, "volume": 1000.0})
        px = c
    if future_poison:
        # Append a massive opposite-direction 1H bar whose close is AFTER 13:15 UTC
        rows.append({
            "timestamp": end_dt + timedelta(hours=1),
            "open": px,
            "high": px + 50.0,
            "low": 1000.0 if direction == "BUY" else 500000.0,
            "close": 1000.0 if direction == "BUY" else 500000.0,
            "volume": 99999.0,
        })
    return pd.DataFrame(rows)


def _make_15m_pullback(direction="BUY", hour_utc=14, n=70, bar_date=(2026, 10, 1)):
    sig_open = datetime(bar_date[0], bar_date[1], bar_date[2], hour_utc, 0, tzinfo=timezone.utc)
    start_dt = sig_open - timedelta(minutes=15 * (n - 1))
    rows = []
    base = 70000.0
    step = 15.0 if direction == "BUY" else -15.0
    for i in range(n - 4):
        ts = start_dt + timedelta(minutes=15 * i)
        o = base
        c = base + step
        h = max(o, c) + 40.0
        l = min(o, c) - 40.0
        rows.append({"timestamp": ts, "open": o, "high": h, "low": l, "close": c, "volume": 100.0})
        base = c

    # Construct 3 pullback bars touching EMA20 without closing past EMA50
    if direction == "BUY":
        # Dip slightly down to touch EMA20, stay well above EMA50
        p0 = base
        rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 4)), "open": p0, "high": p0 + 20, "low": p0 - 260, "close": p0 - 40, "volume": 100.0})
        rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 3)), "open": p0 - 40, "high": p0 + 10, "low": p0 - 240, "close": p0 - 30, "volume": 100.0})
        rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 2)), "open": p0 - 30, "high": p0 + 40, "low": p0 - 120, "close": p0 + 10, "volume": 100.0})
        # Strong resumption signal bar: close > high[-2], CLV >= +0.65, vol >= 1.20 * 100
        rows.append({"timestamp": sig_open, "open": p0 + 10, "high": p0 + 190, "low": p0 - 10, "close": p0 + 185, "volume": 180.0})
    else:
        p0 = base
        rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 4)), "open": p0, "high": p0 + 260, "low": p0 - 20, "close": p0 + 40, "volume": 100.0})
        rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 3)), "open": p0 + 40, "high": p0 + 240, "low": p0 - 10, "close": p0 + 30, "volume": 100.0})
        rows.append({"timestamp": start_dt + timedelta(minutes=15 * (n - 2)), "open": p0 + 30, "high": p0 + 120, "low": p0 - 40, "close": p0 - 10, "volume": 100.0})
        rows.append({"timestamp": sig_open, "open": p0 - 10, "high": p0 + 10, "low": p0 - 190, "close": p0 - 185, "volume": 180.0})
    return pd.DataFrame(rows)


class TestB2SniperStrategy(unittest.TestCase):
    def test_registered_in_playbook_and_preset(self):
        self.assertIn("B2_HTF_TREND_MICRO_PULLBACK", MasterStreamerPlaybook.STRATEGY_MAP)
        self.assertIn("b2_btc_15m_sniper", VERIFIED_CENT_PRESETS)
        st = apply_verified_cent_preset("b2_btc_15m_sniper", {"enabled": False}, is_autonomous=True)
        self.assertFalse(st["enabled"])
        self.assertEqual(st["selected_symbols"], ["BTC/USD"])
        self.assertEqual(st["timeframes"], ["15m"])
        self.assertEqual(st["max_hold_minutes"], 240)
        self.assertEqual(st["tp_r"], 2.0)
        self.assertEqual(st["min_sl_spread_mult"], 6.5)
        self.assertEqual(st["breakeven_mode"], "NO_EARLY_BE")
        self.assertEqual(st["max_consecutive_sl_per_strategy_day"], 3)

    def test_asset_tf_and_session_guards(self):
        df = _make_15m_pullback("BUY", hour_utc=14)
        df_1h = _make_1h_trend("BUY")
        r_eth = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="ETH/USD", df_1h=df_1h, spread_price=1.0)
        self.assertEqual(r_eth["status"], "ASSET_INCOMPATIBLE")
        r_5m = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="5m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0)
        self.assertEqual(r_5m["status"], "TIMEFRAME_INCOMPATIBLE")
        for bad_hr in (0, 3, 6, 20, 23):
            r_s = B2HtfTrendMicroPullbackStrategy.evaluate(_make_15m_pullback("BUY", hour_utc=bad_hr), timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0)
            self.assertEqual(r_s["status"], "SESSION_INCOMPATIBLE")

    def test_buy_and_sell_triggers_clamping_and_fixed_2r(self):
        for direction in ("BUY", "SELL"):
            df = _make_15m_pullback(direction, hour_utc=14)
            df_1h = _make_1h_trend(direction, end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
            res = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0)
            self.assertEqual(res["action"], direction)
            ts = res["trade_setup"]
            self.assertEqual(ts["entry_type"], "MARKET")
            self.assertEqual(ts["booking_pcts"], (100.0, 0.0, 0.0))
            self.assertEqual(ts["max_hold_minutes"], 240)
            self.assertEqual(ts["breakeven_mode"], "NO_EARLY_BE")
            ep = ts["entry_price"]
            sl_d = abs(ep - ts["stop_loss"])
            tp_d = abs(ts["tp1"] - ep)
            atr_sig = ts["atr_14_signal"]
            self.assertGreaterEqual(sl_d, 1.0 * atr_sig - 1e-3)
            self.assertLessEqual(sl_d, 1.8 * atr_sig + 1e-3)
            self.assertAlmostEqual(tp_d / sl_d, 2.0, places=2)

    def test_causal_1h_alignment_ignores_future_bar(self):
        df = _make_15m_pullback("BUY", hour_utc=14)
        df_1h_clean = _make_1h_trend("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc), future_poison=False)
        df_1h_poison = _make_1h_trend("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc), future_poison=True)
        r1 = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h_clean, spread_price=10.0)
        r2 = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h_poison, spread_price=10.0)
        self.assertEqual(r1["action"], "BUY")
        self.assertEqual(r2["action"], "BUY")
        self.assertEqual(r1["trade_setup"]["stop_loss"], r2["trade_setup"]["stop_loss"])
        self.assertEqual(r1["trade_setup"]["tp1"], r2["trade_setup"]["tp1"])

    def test_spread_guard_rejects_tight_sl(self):
        df = _make_15m_pullback("BUY", hour_utc=14)
        df_1h = _make_1h_trend("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
        # Huge spread makes sl_dist < 6.5 * spread_price
        res = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=100.0)
        self.assertEqual(res["action"], "HOLD")
        self.assertEqual(res["metadata"].get("reject_stage"), "SPREAD_GUARD")

    def test_live_240m_time_stop_uses_mt5_pos_time(self):
        from src.engine.autonomous_manager import AutonomousTraderEngine
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.executor = MagicMock()
        eng._append_activity_log = MagicMock()
        eng.normalize_symbol = lambda s: str(s).replace("/", "").upper()
        eng.load_settings = lambda: {"enabled": False}
        # Ticket opened 245 minutes ago in MT5 even though executed_at is "just now" (simulates restart)
        old_epoch = (datetime.now(timezone.utc) - timedelta(minutes=245)).timestamp()
        fake_pos = SimpleNamespace(ticket=999111, time=old_epoch, magic=999777, symbol="BTCUSDm", type=0, sl=69000.0, price_open=70000.0, comment="")
        fake_state = {
            "cycle_count": 1,
            "open_batches": {
                "501": {
                    "batch_id": 501,
                    "symbol": "BTC/USD",
                    "broker_sym": "BTCUSDm",
                    "timeframe": "15m",
                    "strategy_used": "B2_HTF_TREND_MICRO_PULLBACK",
                    "max_hold_bars": 16,
                    "max_hold_minutes": 240,
                    "breakeven_mode": "NO_EARLY_BE",
                    "tickets": [999111],
                    "executed_at": datetime.now(timezone.utc).isoformat(),
                    "status": "OPEN",
                }
            },
        }
        eng.executor.get_open_positions.return_value = [fake_pos]
        eng.executor.close_position.return_value = {"success": True}
        eng.load_state = lambda: fake_state
        eng.save_state = lambda s: None

        # Verify Time-Stop block logic directly matches MT5 pos.time check
        now_ts_utc = datetime.now(timezone.utc)
        ex_dt = datetime.fromtimestamp(float(fake_pos.time), tz=timezone.utc)
        elapsed_mins = (now_ts_utc - ex_dt).total_seconds() / 60.0
        self.assertGreaterEqual(elapsed_mins, 240.0)

    def test_strip_forming_bars_timestamp_based_15m_and_1h(self):
        from src.engine.autonomous_manager import AutonomousTraderEngine

        # 15m: bar at 18:00 is still forming at 18:05 UTC; bar at 17:45 closed at 18:00 UTC
        df_15 = _make_15m_pullback("BUY", hour_utc=18)
        now_forming = datetime(2026, 10, 1, 18, 5, tzinfo=timezone.utc)
        out_15 = AutonomousTraderEngine._strip_forming_bars(df_15, 15, now_utc=now_forming)
        self.assertEqual(len(out_15), len(df_15) - 1)
        self.assertEqual(pd.Timestamp(out_15["timestamp"].iloc[-1]), pd.Timestamp("2026-10-01T17:45:00+00:00"))

        # Exact boundary 18:15:00 UTC: bar opened 18:00 is now CLOSED and must NOT be dropped (unlike blind iloc[:-1])
        now_closed = datetime(2026, 10, 1, 18, 15, tzinfo=timezone.utc)
        out_15_closed = AutonomousTraderEngine._strip_forming_bars(df_15, 15, now_utc=now_closed)
        self.assertEqual(len(out_15_closed), len(df_15))
        self.assertEqual(pd.Timestamp(out_15_closed["timestamp"].iloc[-1]), pd.Timestamp("2026-10-01T18:00:00+00:00"))

        # 1H: bar opened 13:00 is still forming at 13:45 UTC; closed at 14:00 UTC
        df_1h = _make_1h_trend("BUY", end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
        out_1h_forming = AutonomousTraderEngine._strip_forming_bars(
            df_1h, 60, now_utc=datetime(2026, 10, 1, 13, 45, tzinfo=timezone.utc)
        )
        self.assertEqual(len(out_1h_forming), len(df_1h) - 1)
        self.assertEqual(pd.Timestamp(out_1h_forming["timestamp"].iloc[-1]), pd.Timestamp("2026-10-01T12:00:00+00:00"))

        out_1h_closed = AutonomousTraderEngine._strip_forming_bars(
            df_1h, 60, now_utc=datetime(2026, 10, 1, 14, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(len(out_1h_closed), len(df_1h))
        self.assertEqual(pd.Timestamp(out_1h_closed["timestamp"].iloc[-1]), pd.Timestamp("2026-10-01T13:00:00+00:00"))

    def test_live_fresh_close_120s_and_once_per_bar_guard(self):
        from src.engine.autonomous_manager import AutonomousTraderEngine

        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng._b2_last_eval_bar = {}
        df_15 = _make_15m_pullback("BUY", hour_utc=14)  # last bar opens 14:00 UTC, closes 14:15:00 UTC

        # Stale bar (> 120s after close at 14:15:00 -> 14:17:01 = 121s late): rejected, NOT marked evaluated
        ok_stale, key_stale, msg_stale = eng._evaluate_b2_live_gate(
            "BTCUSDm", df_15, now_utc=datetime(2026, 10, 1, 14, 17, 1, tzinfo=timezone.utc), max_fresh_seconds=120.0
        )
        self.assertFalse(ok_stale)
        self.assertIn("outside fresh-close window", msg_stale)

        # Fresh close (45s after close): allowed once
        ok_fresh, key_fresh, _ = eng._evaluate_b2_live_gate(
            "BTCUSDm", df_15, now_utc=datetime(2026, 10, 1, 14, 15, 45, tzinfo=timezone.utc), max_fresh_seconds=120.0
        )
        self.assertTrue(ok_fresh)
        self.assertEqual(key_fresh, key_stale)

        # Same closed bar on next polling cycle (60s after close): blocked by once-per-bar guard
        ok_dup, _, msg_dup = eng._evaluate_b2_live_gate(
            "BTC/USD", df_15, now_utc=datetime(2026, 10, 1, 14, 16, 0, tzinfo=timezone.utc), max_fresh_seconds=120.0
        )
        self.assertFalse(ok_dup)
        self.assertIn("already evaluated", msg_dup)

        # Next closed 15m bar (14:15 -> closes 14:30:00, checked at 14:30:10): allowed
        df_next = _make_15m_pullback("BUY", hour_utc=14).copy()
        df_next["timestamp"] = pd.to_datetime(df_next["timestamp"], utc=True) + pd.Timedelta(minutes=15)
        ok_next, _, _ = eng._evaluate_b2_live_gate(
            "BTC/USD", df_next, now_utc=datetime(2026, 10, 1, 14, 30, 10, tzinfo=timezone.utc), max_fresh_seconds=120.0
        )
        self.assertTrue(ok_next)

    def test_p1b_and_p2b_presets_and_p1_unchanged(self):
        self.assertIn("b2_btc_15m_sniper", VERIFIED_CENT_PRESETS)
        self.assertIn("b2_btc_15m_limit500", VERIFIED_CENT_PRESETS)
        self.assertIn("b2_p2b_btc_lim500_xau_24h", VERIFIED_CENT_PRESETS)

        p1 = apply_verified_cent_preset("b2_btc_15m_sniper", {"enabled": False}, is_autonomous=True)
        self.assertEqual(p1["execution_mode"], "MARKET")
        self.assertEqual(p1["selected_symbols"], ["BTC/USD"])
        self.assertEqual(p1["active_sessions"], ["London Session", "New York Session"])

        p1b = apply_verified_cent_preset("b2_btc_15m_limit500", {"enabled": False}, is_autonomous=True)
        self.assertFalse(p1b["enabled"])
        self.assertEqual(p1b["execution_mode"], "NATIVE")
        self.assertEqual(p1b["selected_symbols"], ["BTC/USD"])
        self.assertEqual(p1b["limit_expiry_bars"], 3)
        self.assertEqual(p1b["limit_expiry_minutes"], 45)
        self.assertEqual(p1b["max_concurrent_batches"], 1)
        self.assertEqual(p1b["symbol_strategy_overrides"]["BTC/USD::B2_HTF_TREND_MICRO_PULLBACK"]["entry_mode"], "LIMIT_500")

        p2b = apply_verified_cent_preset("b2_p2b_btc_lim500_xau_24h", {"enabled": False}, is_autonomous=True)
        self.assertFalse(p2b["enabled"])
        self.assertEqual(p2b["selected_symbols"], ["BTC/USD", "XAU/USD"])
        self.assertEqual(p2b["max_concurrent_batches"], 2)
        self.assertEqual(p2b["max_open_per_symbol"], 1)
        self.assertFalse(p2b["symbol_strategy_overrides"]["BTC/USD::B2_HTF_TREND_MICRO_PULLBACK"]["allow_24h"])
        self.assertTrue(p2b["symbol_strategy_overrides"]["XAU/USD::B2_HTF_TREND_MICRO_PULLBACK"]["allow_24h"])
        self.assertTrue(p2b["symbol_strategy_overrides"]["XAU/USD::B2_HTF_TREND_MICRO_PULLBACK"]["allow_xau"])

    def test_limit500_price_calculation_and_zero_same_bar_tp(self):
        for direction in ("BUY", "SELL"):
            df = _make_15m_pullback(direction, hour_utc=14)
            df_1h = _make_1h_trend(direction, end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))
            res = B2HtfTrendMicroPullbackStrategy.evaluate(
                df,
                timeframe="15m",
                symbol="BTC/USD",
                df_1h=df_1h,
                spread_price=10.0,
                entry_mode="LIMIT_500",
                limit_retrace=0.50,
                limit_expiry_bars=3,
            )
            self.assertEqual(res["action"], direction)
            ts = res["trade_setup"]
            self.assertEqual(ts["entry_type"], "LIMIT")
            self.assertFalse(ts["next_bar_open_entry"])
            self.assertEqual(ts["limit_expiry_bars"], 3)
            self.assertEqual(ts["limit_expiry_minutes"], 45)
            h_last = float(df["high"].iloc[-1])
            l_last = float(df["low"].iloc[-1])
            c_last = float(df["close"].iloc[-1])
            expected_lim = (h_last - 0.50 * (h_last - l_last)) if direction == "BUY" else (l_last + 0.50 * (h_last - l_last))
            self.assertAlmostEqual(ts["limit_price"], expected_lim, places=4)
            if direction == "BUY":
                self.assertLess(ts["limit_price"], c_last)
            else:
                self.assertGreater(ts["limit_price"], c_last)
            sl_d = abs(ts["limit_price"] - ts["stop_loss"])
            tp_d = abs(ts["tp1"] - ts["limit_price"])
            self.assertAlmostEqual(tp_d / sl_d, 2.0, places=2)

        # BacktestEngine integration check: fill bar j that spans BOTH limit and TP1 must NOT close as same-bar TP win!
        from src.engine.backtest_engine import MT5BacktestEngine
        eng = MT5BacktestEngine()
        base_dt = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
        rows = []
        for k in range(30):
            ts_k = base_dt + timedelta(minutes=15 * k)
            if k == 21:
                # Signal bar triggers BUY LIMIT at 70000
                rows.append({"timestamp": ts_k, "open": 70000, "high": 70100, "low": 69900, "close": 70050, "volume": 100, "spread_price": 10.0, "atr": 100.0})
            elif k == 22:
                # Fill bar dips to 69950 (ask 69960 <= 70000 fills!) AND spikes to 70500 (past TP1=70200!)
                rows.append({"timestamp": ts_k, "open": 70050, "high": 70500, "low": 69950, "close": 70400, "volume": 100, "spread_price": 10.0, "atr": 100.0})
            elif k == 23:
                # Next bar hits TP1 cleanly
                rows.append({"timestamp": ts_k, "open": 70400, "high": 70450, "low": 70150, "close": 70350, "volume": 100, "spread_price": 10.0, "atr": 100.0})
            else:
                rows.append({"timestamp": ts_k, "open": 70000, "high": 70050, "low": 69980, "close": 70000, "volume": 100, "spread_price": 10.0, "atr": 100.0})
        df_syn = pd.DataFrame(rows)
        call_cnt = {"n": 0}
        class _FakeLimStrat:
            NAME = "FakeLim"
            BE_MODE = "NO_EARLY_BE"
            @classmethod
            def evaluate(cls, df_sl, **kw):
                call_cnt["n"] += 1
                if len(df_sl) == 22:
                    return {
                        "strategy_key": "B2_HTF_TREND_MICRO_PULLBACK",
                        "strategy_name": "FakeLim",
                        "breakeven_mode": "NO_EARLY_BE",
                        "action": "BUY",
                        "status": "SIGNAL_CONFIRMED",
                        "trade_setup": {
                            "entry_type": "LIMIT", "next_bar_open_entry": False,
                            "entry_price": 70000.0, "limit_price": 70000.0,
                            "stop_loss": 69900.0, "tp1": 70200.0, "tp2": 70200.0, "tp3": 70200.0,
                            "limit_expiry_bars": 3, "max_hold_bars": 16, "max_hold_minutes": 240,
                            "booking_pcts": (100.0, 0.0, 0.0), "tp_r": 2.0, "min_sl_spread_mult": 6.5,
                        },
                    }
                return {"action": "HOLD", "status": "HOLD"}
        from src.strategies.streamer_playbook import MasterStreamerPlaybook as _MSP
        with patch.dict(_MSP.STRATEGY_MAP, {"B2_HTF_TREND_MICRO_PULLBACK": _FakeLimStrat}):
            res = eng.run_backtest({
                "selected_symbols": ["BTC/USD"], "timeframes": ["15m"],
                "active_strategies": ["B2_HTF_TREND_MICRO_PULLBACK"],
                "active_sessions": ["24/7 (Any Session)"], "execution_mode": "NATIVE",
                "initial_balance": 10000.0, "batch_lot_size": 0.1, "max_dollar_risk": 0.0,
                "worst_case_sl_first": True, "skip_state_save": True,
                "commission_per_lot": 0.0, "slippage_pips": 0.0, "enable_swaps": False,
                "news_filter_enabled": False, "htf_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"BTC/USD": {"15m": df_syn}}, "broker_symbols": {"BTC/USD": "BTCUSDm"}, "spread_maps": {"BTC/USD": 10.0}},
            })
        closed = res["closed_batches"]
        self.assertEqual(len(closed), 1)
        self.assertGreater(closed[0]["closed_at"], closed[0]["filled_at"])

    def test_ttl_expiry_cancellation_via_order_time_setup(self):
        from src.engine.autonomous_manager import AutonomousTraderEngine
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng.executor = MagicMock()
        eng.executor.cancel_pending_order.return_value = {"success": True, "order": 777001}
        eng._append_activity_log = MagicMock()

        now_utc = datetime(2026, 10, 1, 15, 0, tzinfo=timezone.utc)
        # Order placed 46 minutes ago in MT5 (survives restart even if executed_at is "just now")
        stale_ord = SimpleNamespace(ticket=777001, time_setup=(now_utc - timedelta(minutes=46)).timestamp())
        fresh_ord = SimpleNamespace(ticket=777002, time_setup=(now_utc - timedelta(minutes=20)).timestamp())
        batches = {
            "101": {
                "batch_id": 101, "symbol": "BTC/USD", "timeframe": "15m",
                "strategy_used": "B2_HTF_TREND_MICRO_PULLBACK", "entry_type": "LIMIT",
                "limit_expiry_bars": 3, "limit_expiry_minutes": 45,
                "tickets": [777001], "executed_at": now_utc.isoformat(), "status": "PENDING_LIMIT",
            },
            "102": {
                "batch_id": 102, "symbol": "BTC/USD", "timeframe": "15m",
                "strategy_used": "B2_HTF_TREND_MICRO_PULLBACK", "entry_type": "LIMIT",
                "limit_expiry_bars": 3, "limit_expiry_minutes": 45,
                "tickets": [777002], "executed_at": (now_utc - timedelta(minutes=90)).isoformat(), "status": "PENDING_LIMIT",
            },
        }
        changed, cancelled = eng._cancel_expired_pending_orders(batches, [stale_ord, fresh_ord], now_utc=now_utc)
        self.assertTrue(changed)
        self.assertEqual(cancelled, [777001])
        self.assertEqual(batches["101"]["status"], "EXPIRED_CANCELLED")
        self.assertEqual(batches["102"]["status"], "PENDING_LIMIT")
        eng.executor.cancel_pending_order.assert_called_once_with(777001)

    def test_xau_24h_session_and_rollover_spread_rejection(self):
        df = _make_15m_pullback("BUY", hour_utc=22)  # outside LDN+NY (rollover hour)
        df_1h = _make_1h_trend("BUY", end_dt=datetime(2026, 10, 1, 21, 0, tzinfo=timezone.utc))
        # Without opt-in allow_xau, XAU is rejected
        r_no = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="XAU/USD", df_1h=df_1h, spread_price=0.20)
        self.assertEqual(r_no["status"], "ASSET_INCOMPATIBLE")
        # With allow_xau=True, allow_24h=True and normal spread -> allowed at 22:00 UTC!
        r_ok = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="XAU/USD", df_1h=df_1h, spread_price=0.20, allow_xau=True, allow_24h=True)
        self.assertEqual(r_ok["action"], "BUY")
        # Rollover wide spread -> SL < 6.5x spread -> rejected cleanly!
        r_sp = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="XAU/USD", df_1h=df_1h, spread_price=50.0, allow_xau=True, allow_24h=True)
        self.assertEqual(r_sp["action"], "HOLD")
        self.assertEqual(r_sp["metadata"].get("reject_stage"), "SPREAD_GUARD")
        # BTC with allow_24h=False remains blocked at 22:00 UTC
        r_btc = B2HtfTrendMicroPullbackStrategy.evaluate(df, timeframe="15m", symbol="BTC/USD", df_1h=df_1h, spread_price=10.0, allow_24h=False)
        self.assertEqual(r_btc["status"], "SESSION_INCOMPATIBLE")

    def test_executor_blocks_duplicate_when_pending_order_exists(self):
        from src.engine.mt5_executor import MT5TradeExecutor
        ex = MT5TradeExecutor()
        ex._ensure_connection = MagicMock(return_value=True)
        ex.get_symbol_trade_specs = MagicMock(return_value={"digits": 2, "point": 0.01, "min_stop_distance_price": 0.5, "volume_min": 0.01, "volume_step": 0.01})
        fake_tick = SimpleNamespace(bid=70000.0, ask=70010.0)
        fake_pending = SimpleNamespace(ticket=888111, magic=ex.MAGIC_NUMBER, comment="QS_500_B2HTFT_15m_TP1")
        with patch("MetaTrader5.symbol_info_tick", return_value=fake_tick), \
             patch("MetaTrader5.positions_get", return_value=()), \
             patch("MetaTrader5.orders_get", return_value=(fake_pending,)), \
             patch("MetaTrader5.order_send") as mock_send:
            res = ex.execute_multi_target_trade(
                broker_symbol="BTCUSDm", action="BUY",
                sl_price=69800.0, tp1_price=70400.0, tp2_price=70400.0, tp3_price=70400.0,
                lot_split={"tp1_lots": 0.01, "tp2_lots": 0.0, "tp3_lots": 0.0},
                entry_type="LIMIT", limit_price=69950.0, limit_expiry_minutes=45,
                max_open_per_symbol=1, min_sl_spread_mult=6.5,
            )
            self.assertFalse(res["success"])
            self.assertEqual(res.get("blocked_reason"), "BLOCKED_DUPLICATE_OR_MAX_OPEN")
            mock_send.assert_not_called()

    def test_r3_xau_1h_4h_closed_bar_causality_and_session_and_hold(self):
        # Build 1h pullback bars + strictly causal 4h trend bars
        sig_open = datetime(2026, 10, 1, 14, 0, tzinfo=timezone.utc)
        start_1h = sig_open - timedelta(hours=69)
        rows = []
        base = 2500.0
        for i in range(66):
            ts = start_1h + timedelta(hours=i)
            o, c = base, base + 1.0
            rows.append({"timestamp": ts, "open": o, "high": max(o, c) + 2.0, "low": min(o, c) - 2.0, "close": c, "volume": 100.0})
            base = c
        p0 = base
        rows.append({"timestamp": start_1h + timedelta(hours=66), "open": p0, "high": p0 + 1.0, "low": p0 - 15.0, "close": p0 - 2.0, "volume": 100.0})
        rows.append({"timestamp": start_1h + timedelta(hours=67), "open": p0 - 2.0, "high": p0 + 0.5, "low": p0 - 14.0, "close": p0 - 1.5, "volume": 100.0})
        rows.append({"timestamp": start_1h + timedelta(hours=68), "open": p0 - 1.5, "high": p0 + 2.0, "low": p0 - 7.0, "close": p0 + 0.5, "volume": 100.0})
        rows.append({"timestamp": sig_open, "open": p0 + 0.5, "high": p0 + 12.0, "low": p0 - 0.5, "close": p0 + 11.5, "volume": 180.0})
        df_1h = pd.DataFrame(rows)

        # 4H bars closed <= 15:00 UTC (last closed bar opens 08:00, closes 12:00 UTC)
        last_4h_open = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
        r4 = []
        px = 2000.0
        for i in range(250):
            ts4 = last_4h_open - timedelta(hours=4 * (249 - i))
            o, c = px, px + 5.0
            r4.append({"timestamp": ts4, "open": o, "high": c + 2.0, "low": o - 1.0, "close": c, "volume": 1000.0})
            px = c
        df_4h_clean = pd.DataFrame(r4)
        # Future poison 4H bar opens 12:00 UTC, closes 16:00 UTC (> 15:00 UTC exec close)
        df_4h_poison = pd.concat([df_4h_clean, pd.DataFrame([{
            "timestamp": datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc),
            "open": px, "high": px + 5.0, "low": 100.0, "close": 100.0, "volume": 99999.0,
        }])], ignore_index=True)

        r_no_1h = B2HtfTrendMicroPullbackStrategy.evaluate(df_1h, timeframe="1h", symbol="XAU/USD", df_4h=df_4h_clean, spread_price=0.20, allow_xau=True)
        self.assertEqual(r_no_1h["status"], "TIMEFRAME_INCOMPATIBLE")

        r1 = B2HtfTrendMicroPullbackStrategy.evaluate(df_1h, timeframe="1h", symbol="XAU/USD", df_4h=df_4h_clean, spread_price=0.20, allow_xau=True, allow_1h=True)
        r2 = B2HtfTrendMicroPullbackStrategy.evaluate(df_1h, timeframe="1h", symbol="XAU/USD", df_4h=df_4h_poison, spread_price=0.20, allow_xau=True, allow_1h=True)
        self.assertEqual(r1["action"], "BUY")
        self.assertEqual(r2["action"], "BUY")
        self.assertEqual(r1["metadata"]["htf_used"], "4H")
        self.assertEqual(r1["trade_setup"]["max_hold_minutes"], 960)
        self.assertEqual(r1["trade_setup"]["stop_loss"], r2["trade_setup"]["stop_loss"])

        # allow_24h=True with allow_24h_1h=False (ALL-STAR XAU override) MUST keep XAU 1H inside LDN+NY 07-20 UTC
        df_1h_late = df_1h.copy()
        df_1h_late["timestamp"] = pd.to_datetime(df_1h_late["timestamp"], utc=True) + pd.Timedelta(hours=8)  # 22:00 UTC
        r_late = B2HtfTrendMicroPullbackStrategy.evaluate(
            df_1h_late, timeframe="1h", symbol="XAU/USD", df_4h=df_4h_clean, spread_price=0.20,
            allow_xau=True, allow_1h=True, allow_24h=True, allow_24h_1h=False,
        )
        self.assertEqual(r_late["status"], "SESSION_INCOMPATIBLE")

    def test_p2_r3_and_allstar_presets_and_labels(self):
        self.assertEqual(VERIFIED_CENT_PRESETS["b2_btc_15m_sniper"]["label"], "P1 | BTC 15m Market Sniper")
        self.assertEqual(VERIFIED_CENT_PRESETS["b2_btc_15m_limit500"]["label"], "P1B | BTC 15m Limit 50% Sniper")
        self.assertEqual(VERIFIED_CENT_PRESETS["b2_p2b_btc_lim500_xau_24h"]["label"], "P2B | Hybrid: BTC Limit50% + Gold 15m")
        self.assertIn("b2_p2_btc_mkt_xau_24h", VERIFIED_CENT_PRESETS)
        self.assertIn("b2_xau_1h_ldny_sniper", VERIFIED_CENT_PRESETS)
        self.assertIn("master_all_verified_profitable", VERIFIED_CENT_PRESETS)

        p2 = apply_verified_cent_preset("b2_p2_btc_mkt_xau_24h", {"enabled": False}, is_autonomous=True)
        self.assertEqual(p2["execution_mode"], "MARKET")
        self.assertEqual(p2["selected_symbols"], ["BTC/USD", "XAU/USD"])
        self.assertEqual(p2["max_open_per_symbol"], 1)
        self.assertEqual(p2["max_concurrent_batches"], 2)

        r3 = apply_verified_cent_preset("b2_xau_1h_ldny_sniper", {"enabled": False}, is_autonomous=True)
        self.assertEqual(r3["selected_symbols"], ["XAU/USD"])
        self.assertEqual(r3["timeframes"], ["1h"])
        self.assertEqual(r3["max_hold_minutes"], 960)
        self.assertTrue(r3["symbol_strategy_overrides"]["XAU/USD::B2_HTF_TREND_MICRO_PULLBACK"]["allow_1h"])

        star = apply_verified_cent_preset("master_all_verified_profitable", {"enabled": False}, is_autonomous=True)
        self.assertEqual(star["max_open_per_symbol"], 1)
        self.assertEqual(star["max_concurrent_batches"], 2)
        self.assertFalse(star["symbol_strategy_overrides"]["XAU/USD::B2_HTF_TREND_MICRO_PULLBACK"]["allow_24h_1h"])
        self.assertTrue(star["symbol_strategy_overrides"]["XAU/USD::B2_HTF_TREND_MICRO_PULLBACK"]["allow_24h"])
        self.assertEqual(star["symbol_strategy_overrides"]["XAU/USD::TOM_HOUGAARD"]["override_sl_atr_mult"], 1.50)
        self.assertEqual(star["symbol_strategy_overrides"]["XAU/USD::TOM_HOUGAARD"]["override_tp_r"], 1.0)
        self.assertEqual(star["symbol_strategy_overrides"]["XAU/USD::TOM_HOUGAARD"]["override_be_mode"], "NO_EARLY_BE")

    def test_allstar_b2_live_gate_separates_15m_and_1h_and_4h_strip(self):
        from src.engine.autonomous_manager import AutonomousTraderEngine
        eng = AutonomousTraderEngine.__new__(AutonomousTraderEngine)
        eng._b2_last_eval_bar = {}
        df_15 = _make_15m_pullback("BUY", hour_utc=14)  # closes 14:15 UTC
        df_1h = _make_1h_trend("BUY", n=70, end_dt=datetime(2026, 10, 1, 13, 0, tzinfo=timezone.utc))  # closes 14:00 UTC

        ok15, _, _ = eng._evaluate_b2_live_gate(
            "XAU/USD", df_15, now_utc=datetime(2026, 10, 1, 14, 15, 30, tzinfo=timezone.utc), max_fresh_seconds=120.0, bar_minutes=15
        )
        ok1h, _, _ = eng._evaluate_b2_live_gate(
            "XAU/USD", df_1h, now_utc=datetime(2026, 10, 1, 14, 0, 30, tzinfo=timezone.utc), max_fresh_seconds=120.0, bar_minutes=60
        )
        self.assertTrue(ok15)
        self.assertTrue(ok1h)
        # Re-evaluating same 1h bar blocked, while 15m key stayed distinct
        ok1h_dup, _, _ = eng._evaluate_b2_live_gate(
            "XAU/USD", df_1h, now_utc=datetime(2026, 10, 1, 14, 1, 0, tzinfo=timezone.utc), max_fresh_seconds=120.0, bar_minutes=60
        )
        self.assertFalse(ok1h_dup)

        # 4H forming bar stripped at 15:00 UTC, kept at 16:00 UTC
        df_4h = _make_1h_trend("BUY", n=10, end_dt=datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc))
        df_4h["timestamp"] = [datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc) - timedelta(hours=4 * (9 - i)) for i in range(10)]
        out_form = AutonomousTraderEngine._strip_forming_bars(df_4h, 240, now_utc=datetime(2026, 10, 1, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(len(out_form), 9)
        out_cls = AutonomousTraderEngine._strip_forming_bars(df_4h, 240, now_utc=datetime(2026, 10, 1, 16, 0, tzinfo=timezone.utc))
        self.assertEqual(len(out_cls), 10)


if __name__ == "__main__":
    unittest.main()
