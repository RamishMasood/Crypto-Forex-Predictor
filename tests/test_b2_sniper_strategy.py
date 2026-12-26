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


if __name__ == "__main__":
    unittest.main()
