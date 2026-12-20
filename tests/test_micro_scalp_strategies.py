import os
import sys
import unittest
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.strategies.micro_scalp_strategies import (
    MICRO_SCALP_KEYS,
    MICRO_SCALP_ELITE_KEYS,
    QUANT_1M_HIGH_WR_KEYS,
    MOMENTUM_1M_SNIPER_KEYS,
    MICRO_SCALP_METADATA,
    ApexVWAPMicroPullbackStrategy,
    GoldLiquiditySweepFVGSniperStrategy,
    CryptoVolatilitySqueezeIgnitionStrategy,
    ForexMeanReversionBandSnapStrategy,
    SessionMicroORBBreakoutStrategy,
    VelocityEMARibbonScalperStrategy,
    Quant1MVWAPZScoreSnapbackStrategy,
    Connors1MMicroDipSniperStrategy,
    Gold1MImpulsePullbackSniperStrategy,
    Quant1MSqueezeExplosionStrategy,
    Book1MPatsH2L2ScalperStrategy,
    Book1MTurtleSoupSweepStrategy,
    check_micro_spread_limit,
    check_micro_volatility_and_tp_gate,
    check_micro_1m_spread_and_vol_gate,
    check_spread_resistant_1m_gate,
    normalize_micro_symbol,
)
from src.strategies.streamer_playbook import MasterStreamerPlaybook
from src.engine.autonomous_manager import AVAILABLE_STRATEGIES as AUTO_STRATS, MICRO_SCALP_STRATEGIES, AutonomousTraderEngine
from src.engine.backtest_engine import AVAILABLE_STRATEGIES as BT_STRATS, MT5BacktestEngine
from src.engine.mt5_executor import MT5TradeExecutor
from src.engine.session_manager import SessionManager


def _make_df(n: int, start_iso: str, freq: str, base: float = 2000.0, step: float = 0.5) -> pd.DataFrame:
    ts = pd.date_range(start=start_iso, periods=n, freq=freq, tz="UTC")
    close = np.array([base + i * step for i in range(n)], dtype=float)
    open_p = close - (step * 0.6)
    high = np.maximum(open_p, close) + abs(step) * 0.4 + 0.1
    low = np.minimum(open_p, close) - abs(step) * 0.4 - 0.1
    vol = np.full(n, 1000.0, dtype=float)
    return pd.DataFrame({
        "timestamp": ts,
        "open": open_p,
        "high": high,
        "low": low,
        "close": close,
        "volume": vol,
    })


class TestMicroScalpStrategies(unittest.TestCase):
    def test_registry_and_metadata_integration(self):
        self.assertEqual(len(MICRO_SCALP_KEYS), 21)
        self.assertEqual(len(QUANT_1M_HIGH_WR_KEYS), 2)
        self.assertEqual(len(MOMENTUM_1M_SNIPER_KEYS), 2)
        self.assertEqual(len(MICRO_SCALP_ELITE_KEYS), 1)
        self.assertEqual(set(MICRO_SCALP_ELITE_KEYS), {"SESSION_MICRO_ORB_BREAKOUT"})
        self.assertEqual(len(MICRO_SCALP_STRATEGIES), 21)
        for k in MICRO_SCALP_KEYS:
            self.assertIn(k, MasterStreamerPlaybook.STRATEGY_MAP)
            self.assertIn(k, AUTO_STRATS)
            self.assertIn(k, BT_STRATS)
            self.assertIn(k, SessionManager.STRATEGY_SPECIFIC_WINDOWS)
            self.assertIn(k, MICRO_SCALP_METADATA)
            self.assertIn(MICRO_SCALP_METADATA[k]["category"], ("Micro-Scalp 1m-5m", "1m High-WR Lab (Exp)", "1m Momentum Sniper (Exp)", "Book 1m Price-Action Lab", "LIMIT_SCALP"))

    def test_asset_and_timeframe_restrictions(self):
        df = _make_df(70, "2026-10-15 08:00:00", "1min")
        # Gold Sniper rejects BTCUSD and 1m (now 3m/5m only)
        r_asset = GoldLiquiditySweepFVGSniperStrategy.evaluate(df, atr=1.0, timeframe="3m", symbol="BTC/USD")
        self.assertEqual(r_asset["status"], "ASSET_INCOMPATIBLE")
        r_tf = GoldLiquiditySweepFVGSniperStrategy.evaluate(df, atr=1.0, timeframe="1m", symbol="XAU/USD")
        self.assertEqual(r_tf["status"], "TIMEFRAME_INCOMPATIBLE")

        # Crypto Squeeze rejects XAUUSD and 3m (5m only)
        self.assertEqual(
            CryptoVolatilitySqueezeIgnitionStrategy.evaluate(df, atr=10.0, timeframe="5m", symbol="XAU/USD")["status"],
            "ASSET_INCOMPATIBLE",
        )
        self.assertEqual(
            CryptoVolatilitySqueezeIgnitionStrategy.evaluate(df, atr=10.0, timeframe="1m", symbol="BTC/USD")["status"],
            "TIMEFRAME_INCOMPATIBLE",
        )

        # Forex BandSnap rejects XAUUSD and 1m (3m/5m only)
        self.assertEqual(
            ForexMeanReversionBandSnapStrategy.evaluate(df, atr=0.001, timeframe="3m", symbol="XAU/USD")["status"],
            "ASSET_INCOMPATIBLE",
        )
        self.assertEqual(
            ForexMeanReversionBandSnapStrategy.evaluate(df, atr=0.001, timeframe="1m", symbol="EUR/USD")["status"],
            "TIMEFRAME_INCOMPATIBLE",
        )

        # Calibrated Gold & Forex 5m Sniper asset & timeframe restrictions
        self.assertEqual(
            ApexVWAPMicroPullbackStrategy.evaluate(df, atr=1.0, timeframe="3m", symbol="XAU/USD")["status"],
            "TIMEFRAME_INCOMPATIBLE",
        )
        self.assertEqual(
            ApexVWAPMicroPullbackStrategy.evaluate(df, atr=1.0, timeframe="5m", symbol="BTC/USD")["status"],
            "ASSET_INCOMPATIBLE",
        )
        self.assertEqual(
            SessionMicroORBBreakoutStrategy.evaluate(df, atr=1.0, timeframe="1m", symbol="XAU/USD")["status"],
            "TIMEFRAME_INCOMPATIBLE",
        )
        self.assertEqual(
            SessionMicroORBBreakoutStrategy.evaluate(df, atr=1.0, timeframe="5m", symbol="BTC/USD")["status"],
            "ASSET_INCOMPATIBLE",
        )
        self.assertEqual(
            VelocityEMARibbonScalperStrategy.evaluate(df, atr=1.0, timeframe="5m", symbol="BTC/USD")["status"],
            "ASSET_INCOMPATIBLE",
        )

    def test_dynamic_spread_guard_and_volatility_gate(self):
        # Gold: $0.40 max (3-digit Exness $0.25 must pass!)
        self.assertEqual(normalize_micro_symbol("XAUUSDm"), "XAUUSD")
        self.assertEqual(normalize_micro_symbol("XAU/USD"), "XAUUSD")
        ok_gold, _ = check_micro_spread_limit("XAU/USD", spread_price=0.25)
        bad_gold, msg_gold = check_micro_spread_limit("XAUUSDm", spread_price=0.45)
        self.assertTrue(ok_gold)
        self.assertFalse(bad_gold)
        self.assertIn("$0.40", msg_gold)

        # Forex Majors: 0.00020 (EUR/GBP), 0.020 (USD/JPY)
        ok_fx, _ = check_micro_spread_limit("EUR/USD", spread_price=0.00015)
        bad_fx, _ = check_micro_spread_limit("EUR/USD", spread_price=0.00025)
        self.assertTrue(ok_fx)
        self.assertFalse(bad_fx)

        ok_jpy, _ = check_micro_spread_limit("USD/JPY", spread_price=0.015)
        bad_jpy, _ = check_micro_spread_limit("USD/JPY", spread_price=0.025)
        self.assertTrue(ok_jpy)
        self.assertFalse(bad_jpy)

        # Crypto: 0.08% max
        ok_btc, _ = check_micro_spread_limit("BTC/USD", spread_price=40.0, current_price=80000.0)
        bad_btc, _ = check_micro_spread_limit("BTC/USD", spread_price=80.0, current_price=80000.0)
        self.assertTrue(ok_btc)
        self.assertFalse(bad_btc)

        # TP-to-Spread & Volatility Gate
        v_ok, _ = check_micro_volatility_and_tp_gate(atr=1.0, tp1_dist=2.0, spread_price=0.20)
        v_low_atr, _ = check_micro_volatility_and_tp_gate(atr=0.5, tp1_dist=2.0, spread_price=0.20)
        v_tight_tp, _ = check_micro_volatility_and_tp_gate(atr=1.0, tp1_dist=0.8, spread_price=0.20)
        self.assertTrue(v_ok)
        self.assertFalse(v_low_atr)
        self.assertFalse(v_tight_tp)

    def test_session_micro_orb_breakout_signal(self):
        # Build 5m bars from 04:40 to 07:10 UTC (31 bars)
        df = _make_df(31, "2026-10-15 04:40:00", "5min", base=2650.0, step=0.05)
        # 07:00 UTC 5m bar defines ORB box [2651.0, 2652.0]
        ts_ser = df["timestamp"]
        mask_box = (ts_ser.dt.hour == 7) & (ts_ser.dt.minute == 0)
        df.loc[mask_box, "high"] = 2652.0
        df.loc[mask_box, "low"] = 2651.0
        df.loc[mask_box, "close"] = 2651.5
        # Last bar (07:10 UTC) breaks cleanly above ORB_High & VWAP with strong bullish body & 2x volume
        df.iloc[-1, df.columns.get_loc("open")] = 2652.1
        df.iloc[-1, df.columns.get_loc("low")] = 2652.0
        df.iloc[-1, df.columns.get_loc("high")] = 2654.2
        df.iloc[-1, df.columns.get_loc("close")] = 2654.0
        df.iloc[-1, df.columns.get_loc("volume")] = 2500.0

        res = SessionMicroORBBreakoutStrategy.evaluate(df, atr=1.0, timeframe="5m", symbol="XAU/USD")
        self.assertEqual(res["action"], "BUY")
        self.assertEqual(res["status"], "SIGNAL_CONFIRMED")
        self.assertIn("orb_session_id", res["trade_setup"])
        self.assertGreater(res["trade_setup"]["tp1"], res["trade_setup"]["entry_price"])
        self.assertLess(res["trade_setup"]["stop_loss"], res["trade_setup"]["entry_price"])

    def test_gold_liquidity_sweep_fvg_sniper_signal(self):
        # 30 bars at 08:00 UTC (London Open) on 3m
        df = _make_df(30, "2026-10-15 08:00:00", "3min", base=2650.0, step=0.0)
        df["high"] = 2651.0
        df["low"] = 2650.0
        df["open"] = 2650.4
        df["close"] = 2650.6
        # Bar -3: Liquidity sweep below 2650.0 and closes back above
        df.iloc[-3, df.columns.get_loc("high")] = 2650.8
        df.iloc[-3, df.columns.get_loc("low")] = 2648.5
        df.iloc[-3, df.columns.get_loc("open")] = 2650.3
        df.iloc[-3, df.columns.get_loc("close")] = 2650.5
        # Bar -2: transition bar
        df.iloc[-2, df.columns.get_loc("high")] = 2650.9
        df.iloc[-2, df.columns.get_loc("low")] = 2650.1
        df.iloc[-2, df.columns.get_loc("open")] = 2650.4
        df.iloc[-2, df.columns.get_loc("close")] = 2650.8
        # Bar -1: Strong displacement candle creating Bullish FVG (low[-1] > high[-3]) and breaking swing high 2651.0
        df.iloc[-1, df.columns.get_loc("low")] = 2651.2
        df.iloc[-1, df.columns.get_loc("open")] = 2651.3
        df.iloc[-1, df.columns.get_loc("close")] = 2653.5
        df.iloc[-1, df.columns.get_loc("high")] = 2653.8

        res = GoldLiquiditySweepFVGSniperStrategy.evaluate(df, atr=1.0, timeframe="3m", symbol="XAU/USD")
        self.assertEqual(res["action"], "BUY")
        self.assertEqual(res["status"], "SIGNAL_CONFIRMED")
        self.assertAlmostEqual(res["trade_setup"]["stop_loss"], 2648.5 - 0.3, places=2)

    def test_app_has_micro_scalp_preset(self):
        app_path = os.path.join(ROOT_DIR, "app.py")
        with open(app_path, "r", encoding="utf-8") as f:
            app_code = f.read()
        self.assertIn("Micro-Scalp Suite (1m/3m/5m)", app_code)
        self.assertIn("Micro-Scalp Elite Live (5m)", app_code)
        self.assertIn("btn_strat_micro_bt", app_code)
        self.assertIn("btn_strat_micro_auto", app_code)
        self.assertIn("btn_strat_micro_elite_bt", app_code)
        self.assertIn("btn_strat_micro_elite_auto", app_code)

    def test_mt5_small_lot_partial_close_fallback_and_cent_suffixes(self):
        # 0.01 lot -> cannot split 60/40, must fall back to 100% close at TP1 (is_partial=False)
        tp1_lot, rem_lot, is_part = MT5TradeExecutor.compute_safe_partial_close_lots(0.01, 0.60, 0.01, 0.01)
        self.assertEqual(tp1_lot, 0.01)
        self.assertEqual(rem_lot, 0.0)
        self.assertFalse(is_part)

        # 0.05 lot -> safely splits 0.03 TP1 (60%) / 0.02 TP2 (40%)
        tp1_lot5, rem_lot5, is_part5 = MT5TradeExecutor.compute_safe_partial_close_lots(0.05, 0.60, 0.01, 0.01)
        self.assertEqual(tp1_lot5, 0.03)
        self.assertEqual(rem_lot5, 0.02)
        self.assertTrue(is_part5)

        # Exness Standard & Cent suffix normalization
        for raw, norm_micro, norm_auto in [
            ("XAUUSDm", "XAUUSD", "XAU/USD"),
            ("XAUUSDc", "XAUUSD", "XAU/USD"),
            ("EURUSDc", "EURUSD", "EUR/USD"),
            ("GBPUSDc", "GBPUSD", "GBP/USD"),
        ]:
            self.assertEqual(normalize_micro_symbol(raw), norm_micro)
            self.assertEqual(AutonomousTraderEngine.normalize_symbol(raw), norm_auto)

    def test_quant_1m_vwap_zscore_and_connors_dip_and_time_stop(self):
        # 1. Verify UI has Experimental 1m High-WR Lab button
        app_path = os.path.join(ROOT_DIR, "app.py")
        with open(app_path, "r", encoding="utf-8") as f:
            app_code = f.read()
        self.assertIn("1m High-WR Lab (Experimental)", app_code)
        self.assertIn("btn_strat_1m_lab_bt", app_code)
        self.assertIn("btn_strat_1m_lab_auto", app_code)

        # 2. Quant 1m VWAP Z-Score Snapback BUY signal in balance regime (15m ADX < 22)
        df_1m = _make_df(45, "2026-10-15 09:00:00", "1min", base=2650.0, step=0.0)
        # Oscillate slightly to keep 15m ADX low, then drop sharply at bar -2 and snap back at bar -1
        for i in range(42):
            v = 2650.0 + (0.2 if i % 2 == 0 else -0.2)
            df_1m.iloc[i, df_1m.columns.get_loc("open")] = v - 0.05
            df_1m.iloc[i, df_1m.columns.get_loc("close")] = v + 0.05
            df_1m.iloc[i, df_1m.columns.get_loc("high")] = v + 0.15
            df_1m.iloc[i, df_1m.columns.get_loc("low")] = v - 0.15
        # Bar -2: sharp drop below VWAP
        df_1m.iloc[-2, df_1m.columns.get_loc("open")] = 2649.8
        df_1m.iloc[-2, df_1m.columns.get_loc("high")] = 2649.9
        df_1m.iloc[-2, df_1m.columns.get_loc("low")] = 2647.5
        df_1m.iloc[-2, df_1m.columns.get_loc("close")] = 2647.7
        # Bar -1: bullish snap candle closing above bar -2 low
        df_1m.iloc[-1, df_1m.columns.get_loc("open")] = 2647.8
        df_1m.iloc[-1, df_1m.columns.get_loc("low")] = 2647.7
        df_1m.iloc[-1, df_1m.columns.get_loc("high")] = 2648.9
        df_1m.iloc[-1, df_1m.columns.get_loc("close")] = 2648.7

        df_15m_range = _make_df(30, "2026-10-15 02:00:00", "15min", base=2650.0, step=0.0)
        for i in range(30):
            v = 2650.0 + (0.3 if i % 2 == 0 else -0.3)
            df_15m_range.iloc[i, df_15m_range.columns.get_loc("high")] = v + 0.4
            df_15m_range.iloc[i, df_15m_range.columns.get_loc("low")] = v - 0.4
            df_15m_range.iloc[i, df_15m_range.columns.get_loc("close")] = v

        res_z = Quant1MVWAPZScoreSnapbackStrategy.evaluate(
            df_1m, atr=0.8, timeframe="1m", symbol="XAU/USD", df_15m=df_15m_range, spread_price=0.15
        )
        self.assertEqual(res_z["action"], "BUY")
        self.assertEqual(res_z["trade_setup"]["max_hold_bars"], 15)
        self.assertEqual(res_z["trade_setup"]["booking_pcts"], (100.0, 0.0, 0.0))

        # 3. Connors 1m Micro Dip Sniper BUY signal in strong uptrend
        df_15m_up = _make_df(60, "2026-10-14 18:00:00", "15min", base=2600.0, step=1.0)
        df_5m_up = _make_df(40, "2026-10-15 06:00:00", "5min", base=2630.0, step=0.6)
        df_c = _make_df(45, "2026-10-15 09:00:00", "1min", base=2650.0, step=0.2)
        # Bar -2: sharp 1m panic dip below EMA(9)
        df_c.iloc[-2, df_c.columns.get_loc("open")] = 2658.2
        df_c.iloc[-2, df_c.columns.get_loc("high")] = 2658.3
        df_c.iloc[-2, df_c.columns.get_loc("low")] = 2653.0
        df_c.iloc[-2, df_c.columns.get_loc("close")] = 2653.2
        # Bar -1: reclaim bullish close
        df_c.iloc[-1, df_c.columns.get_loc("open")] = 2653.3
        df_c.iloc[-1, df_c.columns.get_loc("low")] = 2653.1
        df_c.iloc[-1, df_c.columns.get_loc("high")] = 2655.0
        df_c.iloc[-1, df_c.columns.get_loc("close")] = 2654.8

        res_c = Connors1MMicroDipSniperStrategy.evaluate(
            df_c, atr=0.8, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_up
        )
        self.assertEqual(res_c["action"], "BUY")
        self.assertEqual(res_c["trade_setup"]["max_hold_bars"], 12)

        # 4. Verify 1m spread & volatility gate
        ok_1m, _ = check_micro_1m_spread_and_vol_gate("XAU/USD", atr=0.8, tp_dist=1.0, spread_price=0.20, current_price=2650.0)
        bad_1m, _ = check_micro_1m_spread_and_vol_gate("XAU/USD", atr=0.5, tp_dist=1.0, spread_price=0.20, current_price=2650.0)
        self.assertTrue(ok_1m)
        self.assertFalse(bad_1m)

        # 5. Verify TIME_STOP & Max 1 Open/Symbol non-collision in MT5BacktestEngine
        # Create flat 1m bars after a Z-Score snapback entry so neither SL nor TP hits for 16+ bars
        df_ts = df_1m.copy()
        extra = _make_df(20, "2026-10-15 09:45:00", "1min", base=2648.7, step=0.0)
        extra["open"] = 2648.68
        extra["close"] = 2648.72
        extra["high"] = 2648.80
        extra["low"] = 2648.60
        df_ts = pd.concat([df_ts, extra], ignore_index=True)
        df_ts["atr"] = 0.8
        df_ts["spread"] = 15
        df_ts["spread_price"] = 0.15
        df_15m_range["atr"] = 1.5
        df_15m_range["spread"] = 15
        df_15m_range["spread_price"] = 0.15

        eng = MT5BacktestEngine()
        bt_res = eng.run_backtest(
            settings={
                "selected_symbols": ["XAU/USD"],
                "timeframes": ["1m", "15m"],
                "active_strategies": ["QUANT_1M_VWAP_ZSCORE_SNAPBACK", "SESSION_MICRO_ORB_BREAKOUT"],
                "date_from": "2026-10-15",
                "date_to": "2026-10-16",
                "initial_balance": 1000.0,
                "micro_risk_pct": 0.75,
                "max_dollar_risk": 10.0,
                "preloaded_feeds": {
                    "data_feeds": {"XAU/USD": {"1m": df_ts, "15m": df_15m_range}},
                    "broker_symbols": {"XAU/USD": "XAUUSDm"},
                    "spread_maps": {"XAU/USD": 0.15},
                },
            }
        )
        self.assertEqual(bt_res["status"], "COMPLETED")
        time_stops = [b for b in bt_res.get("closed_batches", []) if b.get("exit_reason") == "TIME_STOP"]
        self.assertGreaterEqual(len(time_stops), 1)

    def test_momentum_1m_snipers_and_8x_spread_gate(self):
        # 1. Verify UI has 1m Momentum Sniper Lab button
        app_path = os.path.join(ROOT_DIR, "app.py")
        with open(app_path, "r", encoding="utf-8") as f:
            app_code = f.read()
        self.assertIn("1m Momentum Sniper Lab", app_code)
        self.assertIn("btn_strat_1m_mom_bt", app_code)
        self.assertIn("btn_strat_1m_mom_auto", app_code)

        # 2. Verify SL >= 5.0 * spread_price floor
        ok_sp, _ = check_spread_resistant_1m_gate("XAUUSD", sl_distance=1.20, spread_price=0.20, current_price=2650.0)
        bad_sp, _ = check_spread_resistant_1m_gate("XAUUSD", sl_distance=0.80, spread_price=0.20, current_price=2650.0)
        self.assertTrue(ok_sp)
        self.assertFalse(bad_sp)

        # 3. Gold 1m Impulse Pullback Sniper BUY signal
        df_15m = _make_df(60, "2026-10-14 18:00:00", "15min", base=2600.0, step=1.0)
        df_5m = _make_df(40, "2026-10-15 05:00:00", "5min", base=2630.0, step=0.6)
        df_1m = _make_df(70, "2026-10-15 07:30:00", "1min", base=2650.0, step=0.05)
        # Bar -2: strong bullish displacement candle breaking 10-bar high with 2x volume & large range
        df_1m.iloc[-2, df_1m.columns.get_loc("open")] = 2653.5
        df_1m.iloc[-2, df_1m.columns.get_loc("low")] = 2653.4
        df_1m.iloc[-2, df_1m.columns.get_loc("high")] = 2657.2
        df_1m.iloc[-2, df_1m.columns.get_loc("close")] = 2657.0
        df_1m.iloc[-2, df_1m.columns.get_loc("volume")] = 3000.0
        # Bar -1: shallow pullback >25% without breaking impulse low, closing bullish above EMA9
        df_1m.iloc[-1, df_1m.columns.get_loc("open")] = 2655.6
        df_1m.iloc[-1, df_1m.columns.get_loc("low")] = 2655.4
        df_1m.iloc[-1, df_1m.columns.get_loc("high")] = 2656.8
        df_1m.iloc[-1, df_1m.columns.get_loc("close")] = 2656.5

        res_imp = Gold1MImpulsePullbackSniperStrategy.evaluate(
            df_1m, atr=0.8, timeframe="1m", symbol="XAU/USD", df_5m=df_5m, df_15m=df_15m, spread_price=0.20
        )
        self.assertEqual(res_imp["action"], "BUY")
        self.assertEqual(res_imp["trade_setup"]["be_trigger_r"], 1.35)
        self.assertEqual(res_imp["trade_setup"]["max_hold_bars"], 90)
        self.assertIn("session_cap_id", res_imp["trade_setup"])

        # 4. Quant 1m Squeeze Explosion: must REJECT XAU/USD and ACCEPT BTC/USD, BTCUSDm, BTCUSDc
        df_sq = _make_df(50, "2026-10-15 13:30:00", "1min", base=65000.0, step=0.0)
        df_5m_btc = _make_df(35, "2026-10-15 11:00:00", "5min", base=64800.0, step=5.0)
        df_5m_btc["high"] = df_5m_btc["close"] + 30.0
        df_5m_btc["low"] = df_5m_btc["close"] - 30.0
        df_15m_btc = _make_df(60, "2026-10-15 00:00:00", "15min", base=64000.0, step=15.0)
        # First 35 bars volatile, then 14 tight bars to compress ATR5/ATR30 < 0.85
        for i in range(35):
            df_sq.iloc[i, df_sq.columns.get_loc("high")] = 65040.0
            df_sq.iloc[i, df_sq.columns.get_loc("low")] = 64960.0
            df_sq.iloc[i, df_sq.columns.get_loc("close")] = 65010.0 if i % 2 == 0 else 64990.0
        for i in range(35, 49):
            df_sq.iloc[i, df_sq.columns.get_loc("open")] = 65000.0
            df_sq.iloc[i, df_sq.columns.get_loc("high")] = 65005.0
            df_sq.iloc[i, df_sq.columns.get_loc("low")] = 64995.0
            df_sq.iloc[i, df_sq.columns.get_loc("close")] = 65002.0
        # Breakout bar -1
        df_sq.iloc[-1, df_sq.columns.get_loc("open")] = 65003.0
        df_sq.iloc[-1, df_sq.columns.get_loc("low")] = 65001.0
        df_sq.iloc[-1, df_sq.columns.get_loc("high")] = 65065.0
        df_sq.iloc[-1, df_sq.columns.get_loc("close")] = 65060.0
        df_sq.iloc[-1, df_sq.columns.get_loc("volume")] = 3000.0

        res_sq_xau = Quant1MSqueezeExplosionStrategy.evaluate(
            df_sq, atr=20.0, timeframe="1m", symbol="XAU/USD", df_5m=df_5m, df_15m=df_15m, spread_price=0.20
        )
        self.assertEqual(res_sq_xau["status"], "ASSET_INCOMPATIBLE")
        self.assertEqual(res_sq_xau["action"], "HOLD")

        for btc_sym in ("BTC/USD", "BTCUSDm", "BTCUSDc"):
            res_sq = Quant1MSqueezeExplosionStrategy.evaluate(
                df_sq, atr=20.0, timeframe="1m", symbol=btc_sym, df_5m=df_5m_btc, df_15m=df_15m_btc, spread_price=6.40
            )
            self.assertEqual(res_sq["action"], "BUY", f"Expected BUY for {btc_sym}, got {res_sq}")
            self.assertEqual(res_sq["trade_setup"]["be_trigger_r"], 1.35)
            self.assertEqual(res_sq["trade_setup"]["booking_pcts"], (100.0, 0.0, 0.0))

        # 5. Verify Dual-Engine Live Preset registration in autonomous_manager & app.py
        from src.engine.autonomous_manager import DUAL_ENGINE_LIVE_STRATEGIES
        self.assertEqual(DUAL_ENGINE_LIVE_STRATEGIES, ["SESSION_MICRO_ORB_BREAKOUT", "QUANT_1M_SQUEEZE_EXPLOSION"])
        with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "app.py"), "r", encoding="utf-8") as f:
            app_src = f.read()
        self.assertIn("Dual-Engine Live (Gold 5m + BTC 1m)", app_src)
        self.assertIn("btn_strat_dual_engine_auto", app_src)
        self.assertIn("btn_strat_dual_engine_bt", app_src)

    def test_backtest_engine_runs_micro_scalp_suite(self):
        df_1m = _make_df(80, "2026-10-15 07:00:00", "1min", base=2650.0, step=0.1)
        df_1m["atr"] = 1.0
        df_1m["spread"] = 15
        df_1m["spread_price"] = 0.15
        df_5m = _make_df(60, "2026-10-15 03:00:00", "5min", base=2640.0, step=0.2)
        df_5m["atr"] = 2.0
        df_5m["spread"] = 15
        df_5m["spread_price"] = 0.15

        engine = MT5BacktestEngine()
        res = engine.run_backtest(
            settings={
                "selected_symbols": ["XAU/USD"],
                "timeframes": ["1m", "5m"],
                "active_strategies": list(MICRO_SCALP_KEYS),
                "date_from": "2026-10-15",
                "date_to": "2026-10-16",
                "initial_balance": 500.0,
                "batch_lot_size": 0.03,
                "max_dollar_risk": 25.0,
                "preloaded_feeds": {
                    "data_feeds": {"XAU/USD": {"1m": df_1m, "5m": df_5m}},
                    "broker_symbols": {"XAU/USD": "XAUUSDm"},
                    "spread_maps": {"XAU/USD": 0.15},
                },
            },
        )
        self.assertEqual(res["status"], "COMPLETED")
        self.assertIn("leaderboard", res)

    def test_session_micro_orb_dst_aware_windows(self):
        from datetime import datetime, timezone
        from src.engine.session_manager import SessionManager

        # Summer DST (July 15, 2026): London opens 06:00 UTC (trade 06:05-07:30), NY opens 11:30 UTC (trade 11:35-13:30)
        self.assertTrue(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 7, 15, 6, 15, tzinfo=timezone.utc), asset_type="metals")[0])
        self.assertTrue(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 7, 15, 11, 45, tzinfo=timezone.utc), asset_type="metals")[0])
        # 07:45 UTC in July is outside LDN (ends 07:30 UTC) and before NY
        self.assertFalse(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 7, 15, 7, 45, tzinfo=timezone.utc), asset_type="metals")[0])
        # 13:45 UTC in July is outside NY (ends 13:30 UTC)
        self.assertFalse(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 7, 15, 13, 45, tzinfo=timezone.utc), asset_type="metals")[0])

        # Winter Standard Time (Dec 15, 2026): London opens 07:00 UTC (07:05-08:30), NY opens 12:30 UTC (12:35-14:30)
        self.assertFalse(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 12, 15, 6, 15, tzinfo=timezone.utc), asset_type="metals")[0])
        self.assertTrue(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 12, 15, 7, 15, tzinfo=timezone.utc), asset_type="metals")[0])
        self.assertTrue(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 12, 15, 12, 45, tzinfo=timezone.utc), asset_type="metals")[0])
        self.assertTrue(SessionManager.is_strategy_session_allowed("SESSION_MICRO_ORB_BREAKOUT", datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc), asset_type="metals")[0])

        # Verify Summer DST Box detection at 06:00 UTC triggers BUY at 06:15 UTC
        df_sum = _make_df(30, "2026-07-15 03:50:00", "5min", base=2650.0, step=0.05)
        # Bar at 06:00 UTC (index -4): ORB box
        df_sum.iloc[-4, df_sum.columns.get_loc("high")] = 2652.0
        df_sum.iloc[-4, df_sum.columns.get_loc("low")] = 2650.0
        # Breakout bar at 06:15 UTC (index -1)
        df_sum.iloc[-1, df_sum.columns.get_loc("open")] = 2651.5
        df_sum.iloc[-1, df_sum.columns.get_loc("low")] = 2651.4
        df_sum.iloc[-1, df_sum.columns.get_loc("high")] = 2655.0
        df_sum.iloc[-1, df_sum.columns.get_loc("close")] = 2654.8
        df_sum.iloc[-1, df_sum.columns.get_loc("volume")] = 3000.0
        res_sum = SessionMicroORBBreakoutStrategy.evaluate(df_sum, atr=1.5, timeframe="5m", symbol="XAU/USD")
        self.assertEqual(res_sum["action"], "BUY")

        # Verify Winter Box detection at 07:00 UTC triggers BUY at 07:15 UTC
        df_win = _make_df(30, "2026-12-15 04:50:00", "5min", base=2650.0, step=0.05)
        df_win.iloc[-4, df_win.columns.get_loc("high")] = 2652.0
        df_win.iloc[-4, df_win.columns.get_loc("low")] = 2650.0
        df_win.iloc[-1, df_win.columns.get_loc("open")] = 2651.5
        df_win.iloc[-1, df_win.columns.get_loc("low")] = 2651.4
        df_win.iloc[-1, df_win.columns.get_loc("high")] = 2655.0
        df_win.iloc[-1, df_win.columns.get_loc("close")] = 2654.8
        df_win.iloc[-1, df_win.columns.get_loc("volume")] = 3000.0
        res_win = SessionMicroORBBreakoutStrategy.evaluate(df_win, atr=1.5, timeframe="5m", symbol="XAU/USD")
        self.assertEqual(res_win["action"], "BUY")

        # Verify U3a 1H Volatility Regime Gate (0.90x SMA50): skips when < 0.90x, fires when >= 0.90x
        df_1h_low = _make_df(60, "2026-12-12 00:00:00", "1h", base=2650.0, step=0.1)
        for i in range(45):
            df_1h_low.iloc[i, df_1h_low.columns.get_loc("high")] = 2660.0
            df_1h_low.iloc[i, df_1h_low.columns.get_loc("low")] = 2640.0
        for i in range(45, 60):
            df_1h_low.iloc[i, df_1h_low.columns.get_loc("high")] = 2651.0
            df_1h_low.iloc[i, df_1h_low.columns.get_loc("low")] = 2649.0
        res_low_vol = SessionMicroORBBreakoutStrategy.evaluate(
            df_win, atr=1.5, timeframe="5m", symbol="XAU/USD", df_1h=df_1h_low, orb_vol_regime_mult=0.90
        )
        self.assertEqual(res_low_vol["action"], "HOLD")
        self.assertEqual((res_low_vol.get("metadata") or {}).get("reject_stage"), "VOL_REGIME")

        df_1h_ok = _make_df(60, "2026-12-12 00:00:00", "1h", base=2650.0, step=0.1)
        df_1h_ok["high"] = df_1h_ok["close"] + 10.0
        df_1h_ok["low"] = df_1h_ok["close"] - 10.0
        res_ok_vol = SessionMicroORBBreakoutStrategy.evaluate(
            df_win, atr=1.5, timeframe="5m", symbol="XAU/USD", df_1h=df_1h_ok, orb_vol_regime_mult=0.90
        )
        self.assertEqual(res_ok_vol["action"], "BUY")

    def test_book_1m_pats_h2l2_and_turtle_soup_and_worst_case_sl(self):
        # 1. PATS H2/L2 Second Entry BUY at 1m EMA(21)
        df_5m_up = _make_df(30, "2026-10-15 07:00:00", "5min", base=2640.0, step=0.5)
        df_p = _make_df(45, "2026-10-15 08:30:00", "1min", base=2645.0, step=0.12)
        # Swing high at -8, then Leg 1 down (-7,-6), H1 bounce (-5,-4), Leg 2 down touching EMA21 (-3,-2), H2 trigger (-1)
        df_p.iloc[-8, df_p.columns.get_loc("high")] = 2652.0
        df_p.iloc[-8, df_p.columns.get_loc("close")] = 2651.5
        df_p.iloc[-7, df_p.columns.get_loc("low")] = 2649.8
        df_p.iloc[-6, df_p.columns.get_loc("low")] = 2649.2
        df_p.iloc[-5, df_p.columns.get_loc("high")] = 2650.4
        df_p.iloc[-4, df_p.columns.get_loc("high")] = 2650.9
        df_p.iloc[-3, df_p.columns.get_loc("low")] = 2649.4
        df_p.iloc[-2, df_p.columns.get_loc("low")] = 2648.9
        df_p.iloc[-2, df_p.columns.get_loc("high")] = 2649.6
        df_p.iloc[-2, df_p.columns.get_loc("close")] = 2649.2
        # Strong bullish H2 trigger closing above bar -2 high and in top 35%
        df_p.iloc[-1, df_p.columns.get_loc("open")] = 2649.2
        df_p.iloc[-1, df_p.columns.get_loc("low")] = 2649.1
        df_p.iloc[-1, df_p.columns.get_loc("high")] = 2650.5
        df_p.iloc[-1, df_p.columns.get_loc("close")] = 2650.3

        res_p = Book1MPatsH2L2ScalperStrategy.evaluate(
            df_p, atr=0.6, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, spread_price=0.08, commission_per_lot=7.0, scalp_exit_mode="PATS_HIGH_WR"
        )
        self.assertEqual(res_p["action"], "BUY")
        self.assertEqual(res_p["trade_setup"]["max_hold_bars"], 20)
        self.assertEqual(res_p["trade_setup"]["be_trigger_r"], 999.0)
        self.assertAlmostEqual(res_p["metadata"]["sl_dist"] / res_p["metadata"]["tp_dist"], 1.65, places=2)

        # 2. Turtle Soup 1m Liquidity Sweep BUY
        df_15m_rng = _make_df(30, "2026-10-15 02:00:00", "15min", base=2650.0, step=0.0)
        for i in range(30):
            v = 2650.0 + (0.3 if i % 2 == 0 else -0.3)
            df_15m_rng.iloc[i, df_15m_rng.columns.get_loc("high")] = v + 0.4
            df_15m_rng.iloc[i, df_15m_rng.columns.get_loc("low")] = v - 0.4
            df_15m_rng.iloc[i, df_15m_rng.columns.get_loc("close")] = v

        df_ts = _make_df(35, "2026-10-15 08:30:00", "1min", base=2650.0, step=0.0)
        for i in range(34):
            df_ts.iloc[i, df_ts.columns.get_loc("high")] = 2651.0
            df_ts.iloc[i, df_ts.columns.get_loc("low")] = 2649.5
            df_ts.iloc[i, df_ts.columns.get_loc("close")] = 2650.2
        # LL20 formed 10 bars ago at 2649.0
        df_ts.iloc[-10, df_ts.columns.get_loc("low")] = 2649.0
        # Sweep bar -1: sweeps below 2649.0 by >= 0.25*ATR and closes back inside with >=40% lower wick + 1.2x vol
        df_ts.iloc[-1, df_ts.columns.get_loc("open")] = 2649.4
        df_ts.iloc[-1, df_ts.columns.get_loc("low")] = 2648.3
        df_ts.iloc[-1, df_ts.columns.get_loc("high")] = 2649.8
        df_ts.iloc[-1, df_ts.columns.get_loc("close")] = 2649.6
        df_ts.iloc[-1, df_ts.columns.get_loc("volume")] = 2500.0

        res_ts = Book1MTurtleSoupSweepStrategy.evaluate(
            df_ts, atr=0.6, timeframe="1m", symbol="XAU/USD", df_15m=df_15m_rng, spread_price=0.08, commission_per_lot=7.0, scalp_exit_mode="VOLMAN_1TO1"
        )
        self.assertEqual(res_ts["action"], "BUY")
        self.assertAlmostEqual(res_ts["metadata"]["sl_dist"] / res_ts["metadata"]["tp_dist"], 1.0, places=2)

        # 3. Verify worst_case_sl_first=True forces SL-first even on red/green ambiguous bar & 20-bar TIME_STOP works
        # Test worst_case_sl_first on a Turtle Soup BUY followed by a single red candle spanning BOTH SL and TP
        df_amb = df_ts.copy()
        bar_amb = _make_df(2, "2026-10-15 09:05:00", "1min", base=2649.6, step=0.0)
        # Red candle spanning 2647.0 (below SL) to 2653.0 (above TP)
        bar_amb.iloc[0, bar_amb.columns.get_loc("open")] = 2651.0
        bar_amb.iloc[0, bar_amb.columns.get_loc("high")] = 2653.0
        bar_amb.iloc[0, bar_amb.columns.get_loc("low")] = 2647.0
        bar_amb.iloc[0, bar_amb.columns.get_loc("close")] = 2649.0
        df_amb = pd.concat([df_amb, bar_amb], ignore_index=True)
        df_amb["atr"] = 0.6
        df_amb["spread"] = 8
        df_amb["spread_price"] = 0.08
        df_15m_rng["atr"] = 1.0

        eng = MT5BacktestEngine()
        r_wc = eng.run_backtest(
            settings={
                "selected_symbols": ["XAU/USD"],
                "timeframes": ["1m"],
                "active_strategies": ["BOOK_1M_TURTLE_SOUP_SWEEP"],
                "date_from": "2026-10-15",
                "date_to": "2026-10-16",
                "initial_balance": 1000.0,
                "micro_risk_pct": 0.75,
                "max_dollar_risk": 0.0,
                "batch_lot_size": 0.01,
                "tp1_booking_pct": 100.0,
                "tp2_booking_pct": 0.0,
                "tp3_booking_pct": 0.0,
                "htf_filter_enabled": False,
                "worst_case_sl_first": True,
            "slippage_pips": 0.0,
                "scalp_exit_mode": "VOLMAN_1TO1",
                "preloaded_feeds": {
                    "data_feeds": {"XAU/USD": {"1m": df_amb, "15m": df_15m_rng}},
                    "broker_symbols": {"XAU/USD": "XAUUSDm"},
                    "spread_maps": {"XAU/USD": 0.08},
                },
            }
        )
        self.assertGreaterEqual(r_wc.get("total_trades", 0), 1)
        first_exit = r_wc["closed_batches"][0]
        self.assertEqual(first_exit["status"], "LOSS")
        self.assertEqual(first_exit["exit_reason"], "FULL_SL")

    def test_book_1m_configurable_hold_tp_adx_and_whitelist(self):
        self.assertEqual(MT5BacktestEngine.compute_contract_size("US30"), 1.0)
        self.assertEqual(MT5BacktestEngine.compute_contract_size("USTEC"), 1.0)
        self.assertEqual(MT5BacktestEngine.compute_symbol_vol_min("US30"), 0.05)
        self.assertEqual(MT5BacktestEngine.compute_symbol_vol_min("USTEC"), 0.05)

        df_5m_up = _make_df(30, "2026-10-15 07:00:00", "5min", base=2640.0, step=0.5)
        df_p = _make_df(45, "2026-10-15 08:30:00", "1min", base=2645.0, step=0.12)
        df_p.iloc[-8, df_p.columns.get_loc("high")] = 2652.0
        df_p.iloc[-8, df_p.columns.get_loc("close")] = 2651.5
        df_p.iloc[-7, df_p.columns.get_loc("low")] = 2649.8
        df_p.iloc[-6, df_p.columns.get_loc("low")] = 2649.2
        df_p.iloc[-5, df_p.columns.get_loc("high")] = 2650.4
        df_p.iloc[-4, df_p.columns.get_loc("high")] = 2650.9
        df_p.iloc[-3, df_p.columns.get_loc("low")] = 2649.4
        df_p.iloc[-2, df_p.columns.get_loc("low")] = 2648.9
        df_p.iloc[-2, df_p.columns.get_loc("high")] = 2649.6
        df_p.iloc[-2, df_p.columns.get_loc("close")] = 2649.2
        df_p.iloc[-1, df_p.columns.get_loc("open")] = 2649.2
        df_p.iloc[-1, df_p.columns.get_loc("low")] = 2649.1
        df_p.iloc[-1, df_p.columns.get_loc("high")] = 2650.5
        df_p.iloc[-1, df_p.columns.get_loc("close")] = 2650.3

        # 1. Custom hold=45 and tp_atr_mult=1.8
        res_cust = Book1MPatsH2L2ScalperStrategy.evaluate(
            df_p, atr=0.6, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up,
            spread_price=0.08, commission_per_lot=7.0,
            max_hold_bars=45, tp_atr_mult=1.8,
        )
        self.assertEqual(res_cust["action"], "BUY")
        self.assertEqual(res_cust["trade_setup"]["max_hold_bars"], 45)
        self.assertAlmostEqual(res_cust["metadata"]["tp_dist"], 1.8 * 0.6, places=4)

        # 2. Sideways 15m (ADX < 18) gets blocked when pats_min_15m_adx=18.0
        df_15m_chop = _make_df(35, "2026-10-15 00:00:00", "15min", base=2650.0, step=0.0)
        for i in range(35):
            v = 2650.0 + (0.3 if i % 2 == 0 else -0.3)
            df_15m_chop.iloc[i, df_15m_chop.columns.get_loc("high")] = v + 0.4
            df_15m_chop.iloc[i, df_15m_chop.columns.get_loc("low")] = v - 0.4
            df_15m_chop.iloc[i, df_15m_chop.columns.get_loc("close")] = v
        # Append an unfinished 15m bar at 09:05 (after closed 08:45, current 1m is 09:14) -> must still trim/use closed bars
        res_chop = Book1MPatsH2L2ScalperStrategy.evaluate(
            df_p, atr=0.6, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_chop,
            spread_price=0.08, commission_per_lot=7.0,
            pats_min_15m_adx=18.0,
        )
        self.assertEqual(res_chop["action"], "HOLD")
        self.assertEqual(res_chop["metadata"].get("reject_stage"), "HTF_ADX_CHOP")

        # Trending 15m (ADX >= 18) passes cleanly
        df_15m_trend = _make_df(35, "2026-10-15 00:00:00", "15min", base=2620.0, step=1.2)
        res_tr = Book1MPatsH2L2ScalperStrategy.evaluate(
            df_p, atr=0.6, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_trend,
            spread_price=0.08, commission_per_lot=7.0,
            pats_min_15m_adx=18.0,
        )
        self.assertEqual(res_tr["action"], "BUY")

        # 3. Volatility Regime Gate (1H ATR < 0.90 * SMA50 blocks entry; >= passes)
        df_low_vol = df_p.copy()
        df_low_vol["htf_1h_atr14"] = 2.0
        df_low_vol["htf_1h_atr_sma50"] = 3.0
        res_lv = Book1MPatsH2L2ScalperStrategy.evaluate(
            df_low_vol, atr=0.6, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up,
            spread_price=0.08, commission_per_lot=7.0,
            pats_vol_regime_enabled=True, pats_vol_regime_mult=0.90,
        )
        self.assertEqual(res_lv["action"], "HOLD")
        self.assertEqual(res_lv["metadata"].get("reject_stage"), "HTF_VOL_REGIME")

    def test_cross_pair_unit_risk_cost_geometry_and_tom_optin(self):
        from src.strategies.micro_scalp_strategies import _book_1m_cost_geometry, _book_1m_session_ok
        from src.strategies.streamer_playbook import TomHougaardStrategy

        # Cross-pair sessions
        self.assertTrue(_book_1m_session_ok("GBPAUD", datetime(2026, 10, 15, 2, 0, tzinfo=timezone.utc))[0])
        self.assertTrue(_book_1m_session_ok("USDJPY", datetime(2026, 10, 15, 8, 30, tzinfo=timezone.utc))[0])
        self.assertFalse(_book_1m_session_ok("GBPJPY", datetime(2026, 10, 15, 21, 30, tzinfo=timezone.utc))[0])
        self.assertTrue(_book_1m_session_ok("ETHUSD", datetime(2026, 10, 15, 14, 0, tzinfo=timezone.utc))[0])

        # XAGUSD (csize=5000) and ETHUSD (csize=1) cost geometry
        ok_xag, tp_xag, _, _ = _book_1m_cost_geometry("XAGUSD", atr1m=0.08, spread_price=0.017, commission_per_lot=7.0)
        self.assertTrue(ok_xag)
        self.assertAlmostEqual(tp_xag, 2.2 * 0.08, places=4)
        ok_eth, tp_eth, _, _ = _book_1m_cost_geometry("ETHUSD", atr1m=4.0, spread_price=0.30, commission_per_lot=0.80)
        self.assertTrue(ok_eth)
        self.assertAlmostEqual(tp_eth, 2.2 * 4.0, places=4)

        # Cross-pair AUD conversion in convert_delta_to_usd
        usd_risk_gbpaud = MT5BacktestEngine.convert_delta_to_usd(
            0.0020, "GBP/AUD", 1.995, 100000.0, 1.0, {"AUD/USD": 0.64}
        )
        self.assertAlmostEqual(usd_risk_gbpaud, 128.0, places=2)

        # TomHougaard defaults remain XAU + 30m restricted, but opt-in allows BTC/15m
        df_btc = _make_df(40, "2026-10-15 08:00:00", "15min", base=60000.0, step=10.0)
        r_def = TomHougaardStrategy.evaluate(df_btc, atr=100.0, timeframe="15m", symbol="BTC/USD")
        self.assertEqual(r_def["status"], "TIMEFRAME_INCOMPATIBLE")
        r_opt = TomHougaardStrategy.evaluate(
            df_btc, atr=100.0, timeframe="15m", symbol="BTC/USD",
            tom_allow_all_assets=True, tom_allowed_tfs=["15m", "30m"],
        )
        self.assertNotIn(r_opt["status"], ("TIMEFRAME_INCOMPATIBLE", "ASSET_INCOMPATIBLE"))

    def test_executor_cent_fallback_and_single_tp_allocation(self):
        from unittest.mock import patch
        from src.engine.mt5_executor import MT5TradeExecutor

        ex = MT5TradeExecutor()
        with patch.object(ex, "get_symbol_trade_specs", return_value=None):
            calc_xau_c = ex.calculate_lot_and_risk(
                broker_symbol="XAUUSDc",
                entry_price=2650.0,
                stop_loss_price=2640.0,
                balance_usd=1000.0,
                risk_pct=0.60,
                tp1_pct=100.0,
                tp2_pct=0.0,
                tp3_pct=0.0,
                tp1_price=2655.0,
            )
            self.assertEqual(calc_xau_c["lot_split"]["tp2_lots"], 0.0)
            self.assertEqual(calc_xau_c["lot_split"]["tp3_lots"], 0.0)
            self.assertAlmostEqual(calc_xau_c["lot_split"]["tp1_lots"], calc_xau_c["total_lots"], places=4)
            # XAUUSDc uses contract_size=1.0 ($10 risk per 1.0 lot for $10 SL move) -> 0.60 lots for $6 risk
            self.assertAlmostEqual(calc_xau_c["total_lots"], 0.60, places=2)

            calc_btc_c = ex.calculate_lot_and_risk(
                broker_symbol="BTCUSDc",
                entry_price=90000.0,
                stop_loss_price=89800.0,
                balance_usd=1000.0,
                risk_pct=0.60,
                tp1_pct=100.0,
                tp2_pct=0.0,
                tp3_pct=0.0,
                tp1_price=90120.0,
            )
            self.assertEqual(calc_btc_c["lot_split"]["tp2_lots"], 0.0)
            self.assertGreaterEqual(calc_btc_c["total_lots"], 0.03)

    def test_lot_split_parity_and_vol_step_rounding(self):
        from unittest.mock import MagicMock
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
        cases = [
            (0.03, (65.0, 20.0, 15.0), (0.01, 0.01, 0.01)),
            (0.03, (100.0, 0.0, 0.0), (0.03, 0.0, 0.0)),
            (0.03, (60.0, 40.0, 0.0), (0.02, 0.01, 0.0)),
            (0.03, (50.0, 0.0, 50.0), (0.01, 0.0, 0.02)),
            (0.03, (0.0, 60.0, 40.0), (0.0, 0.02, 0.01)),
            (0.10, (50.0, 30.0, 20.0), (0.05, 0.03, 0.02)),
            (0.10, (50.0, 0.0, 50.0), (0.05, 0.0, 0.05)),
            (0.10, (0.0, 50.0, 50.0), (0.0, 0.05, 0.05)),
        ]
        for lots, pcts, expected in cases:
            bt_split = MT5BacktestEngine.compute_batch_lot_split(lots, vol_min=0.01, vol_step=0.01, booking_pcts=pcts)
            self.assertEqual(bt_split, expected, f"Backtest split mismatch for lots={lots}, pcts={pcts}")
            res = ex.calculate_lot_and_risk(
                broker_symbol="XAUUSDm",
                entry_price=2650.0,
                stop_loss_price=2645.0,
                balance_usd=1000.0,
                tp1_pct=pcts[0],
                tp2_pct=pcts[1],
                tp3_pct=pcts[2],
                tp1_price=2652.0,
                tp2_price=2655.0,
                tp3_price=2660.0,
                total_volume_lots=lots,
            )
            live_split = (
                res["lot_split"]["tp1_lots"],
                res["lot_split"]["tp2_lots"],
                res["lot_split"]["tp3_lots"],
            )
            self.assertEqual(live_split, expected, f"Executor split mismatch for lots={lots}, pcts={pcts}")

    def test_backtest_ui_geometry_and_booking_parity_for_1m_3m_5m_micro_scalpers(self):
        from unittest.mock import patch
        from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP

        cases = [
            ("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD", "1m", "1min", 2650.0, 2.0, 0.20),
            ("FOREX_MEANREVERSION_BANDSNAP", "EUR/USD", "3m", "3min", 1.1000, 0.0010, 0.0001),
            ("SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m", "5min", 2650.0, 3.0, 0.20),
        ]
        for skey, sym, tf, freq, base_p, atr_v, spread_v in cases:
            base_dt = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)
            n_bars = 80
            ts_list = [base_dt + i * pd.Timedelta(freq) for i in range(n_bars)]
            rows = []
            for i, ts in enumerate(ts_list):
                o = base_p
                h = base_p + 0.1 * atr_v
                l = base_p - 0.1 * atr_v
                c = base_p
                if i == 56:
                    # Hits TP1, TP2, TP3 cleanly
                    h = base_p + 12.0 * atr_v
                    c = base_p + 11.5 * atr_v
                rows.append({
                    "timestamp": ts, "open": o, "high": h, "low": l, "close": c,
                    "volume": 500.0, "spread": 10.0, "spread_price": spread_v, "atr": atr_v,
                })
            df_tf = pd.DataFrame(rows)
            df_15m = pd.DataFrame({
                "timestamp": [base_dt - timedelta(hours=6) + timedelta(minutes=15 * j) for j in range(40)],
                "open": [base_p] * 40, "high": [base_p + atr_v] * 40, "low": [base_p - atr_v] * 40, "close": [base_p] * 40,
                "volume": [1000.0] * 40, "spread": [10.0] * 40, "spread_price": [spread_v] * 40, "atr": [atr_v] * 40,
            })

            sig_ts = ts_list[55]
            def _fake_eval(df_s, *a, _sk=skey, _sig=sig_ts, _bp=base_p, _av=atr_v, **kw):
                if df_s.iloc[-1]["timestamp"] == _sig:
                    return {
                        "strategy_key": _sk, "strategy_name": _sk,
                        "action": "BUY", "status": "CONFIRMED", "confidence": 85.0,
                        "trade_setup": {
                            "action": "BUY", "status": "CONFIRMED",
                            "recommended_entry": _bp,
                            "stop_loss": _bp - 1.5 * _av,
                            "tp1": _bp + 1.0 * _av,
                            "tp2": _bp + 2.0 * _av,
                            "tp3": _bp + 3.0 * _av,
                            "booking_pcts": (100.0, 0.0, 0.0),
                        },
                        "reasons": ["UI parity test"],
                    }
                return {"strategy_key": _sk, "strategy_name": _sk, "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": []}

            base_cfg = {
                "selected_symbols": [sym], "timeframes": [tf],
                "active_strategies": [skey], "strategy_pair_whitelist": {},
                "date_from": "2026-10-30", "date_to": "2026-10-31",
                "initial_balance": 10000.0, "use_dynamic_risk_sizing": False,
                "batch_lot_size": 0.10, "max_dollar_risk": 5000.0,
                "max_active_batches": 3, "max_open_per_symbol": 1,
                "htf_filter_enabled": False, "news_filter_enabled": False,
                "regime_filter_enabled": False, "active_sessions": ["24/7 (Any Session)"],
                "worst_case_sl_first": True,
            "slippage_pips": 0.0,
                "preloaded_feeds": {
                    "data_feeds": {sym: {tf: df_tf, "15m": df_15m}},
                    "broker_symbols": {sym: sym.replace("/", "") + "m"},
                    "spread_maps": {sym: spread_v},
                },
            }

            eng = MT5BacktestEngine()
            # 1. Default unmodified geometry/booking preserves strategy-native 100/0/0 and native TP1
            with patch.object(MICRO_SCALP_STRATEGY_MAP[skey], "evaluate", side_effect=_fake_eval), \
                 patch.object(MT5BacktestEngine, "save_results"):
                res_def = eng.run_backtest(dict(base_cfg))
            b_def = res_def["closed_batches"][0]
            self.assertEqual(b_def["exit_reason"], "TP1_SCALP_WIN")
            self.assertAlmostEqual(b_def["tp1_price"], base_p + 1.0 * atr_v, places=5)

            # 2. Custom UI geometry + custom 50/30/20 booking overrides native geometry & splits lots/PnL
            custom_cfg = dict(base_cfg)
            custom_cfg.update({
                "sl_atr_mult": 2.50,
                "tp1_atr_mult": 1.25,
                "tp2_rr_mult": 1.50,
                "tp3_rr_mult": 3.00,
                "tp1_booking_pct": 50.0,
                "tp2_booking_pct": 30.0,
                "tp3_booking_pct": 20.0,
            })
            with patch.object(MICRO_SCALP_STRATEGY_MAP[skey], "evaluate", side_effect=_fake_eval), \
                 patch.object(MT5BacktestEngine, "save_results"):
                res_cust = eng.run_backtest(custom_cfg)
            b_cust = res_cust["closed_batches"][0]
            entry_p = float(b_cust["entry_price"])
            orig_sl_dist = float(b_cust["orig_sl_dist"])
            eff_atr = orig_sl_dist / 2.50
            self.assertGreater(eff_atr, 0.0)
            self.assertAlmostEqual(b_cust["tp1_price"], entry_p + 1.25 * eff_atr, places=4)
            self.assertAlmostEqual(b_cust["tp2_price"], entry_p + 1.50 * orig_sl_dist, places=4)
            self.assertAlmostEqual(b_cust["tp3_price"], entry_p + 3.00 * orig_sl_dist, places=4)
            self.assertEqual(b_cust["exit_reason"], "MACRO_TP3_WIN")
            self.assertGreater(b_cust["profit"], b_def["profit"])

            # 3. Custom 50/0/50 booking (0% TP2) still hits TP3 with 50% volume
            zero_tp2_cfg = dict(custom_cfg)
            zero_tp2_cfg.update({
                "tp1_booking_pct": 50.0,
                "tp2_booking_pct": 0.0,
                "tp3_booking_pct": 50.0,
            })
            with patch.object(MICRO_SCALP_STRATEGY_MAP[skey], "evaluate", side_effect=_fake_eval), \
                 patch.object(MT5BacktestEngine, "save_results"):
                res_z2 = eng.run_backtest(zero_tp2_cfg)
            b_z2 = res_z2["closed_batches"][0]
            self.assertEqual(b_z2["exit_reason"], "MACRO_TP3_WIN")
            self.assertGreater(b_z2["profit"], b_cust["profit"])

    def test_autonomous_live_ui_geometry_and_booking_parity_for_micro_scalpers(self):
        import tempfile
        from unittest.mock import MagicMock, patch

        for skey, sym, tf, entry_p, atr_v in [
            ("BOOK_1M_PATS_H2L2_SCALPER", "XAU/USD", "1m", 2650.0, 2.0),
            ("FOREX_MEANREVERSION_BANDSNAP", "EUR/USD", "3m", 1.1000, 0.0010),
            ("SESSION_MICRO_ORB_BREAKOUT", "XAU/USD", "5m", 2650.0, 3.0),
        ]:
            with tempfile.TemporaryDirectory() as tmpdir:
                state_path = os.path.join(tmpdir, "state.json")
                settings_path = os.path.join(tmpdir, "settings.json")
                custom_settings = {
                    "enabled": True,
                    "selected_symbols": [sym],
                    "timeframes": [tf],
                    "active_strategies": [skey],
                    "use_dynamic_risk_sizing": False,
                    "batch_lot_size": 0.10,
                    "max_dollar_risk": 5000.0,
                    "sl_atr_mult": 2.40,
                    "tp1_atr_mult": 1.10,
                    "tp2_rr_mult": 1.60,
                    "tp3_rr_mult": 2.80,
                    "tp1_booking_pct": 50.0,
                    "tp2_booking_pct": 30.0,
                    "tp3_booking_pct": 20.0,
                    "smart_solution_enabled": False,
                }
                with patch("src.engine.autonomous_manager.STATE_FILE", state_path), \
                     patch("src.engine.autonomous_manager.SETTINGS_FILE", settings_path):
                    eng = AutonomousTraderEngine()
                    eng.save_settings(custom_settings)
                    eng.save_state({"open_batches": {}, "closed_batches": [], "trades_by_symbol": {}})

                    captured_exec = {}
                    def _fake_exec_multi(**kw):
                        captured_exec.update(kw)
                        return {"success": True, "batch_id": 999, "tickets": [{"ticket": 1001}, {"ticket": 1002}, {"ticket": 1003}]}

                    eng.executor = MT5TradeExecutor.__new__(MT5TradeExecutor)
                    eng.executor._ensure_connection = MagicMock(return_value=True)
                    eng.executor.get_symbol_trade_specs = MagicMock(return_value={
                        "contract_size": 100.0 if "XAU" in sym else 100000.0,
                        "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100.0,
                        "point": 0.01 if "XAU" in sym else 0.00001,
                        "digits": 2 if "XAU" in sym else 5,
                        "trade_tick_size": 0.01 if "XAU" in sym else 0.00001,
                        "trade_tick_value": 1.0,
                    })
                    eng.executor.execute_multi_target_trade = MagicMock(side_effect=_fake_exec_multi)

                    fake_mt5 = MagicMock()
                    fake_mt5.account_info.return_value = MagicMock(balance=10000.0)
                    fake_mt5.symbol_info.return_value = MagicMock(spread=5, point=0.01 if "XAU" in sym else 0.00001)

                    setup_data = {
                        "symbol": sym,
                        "timeframe": tf,
                        "cycle": 1,
                        "strategy_used": skey,
                        "strategy_key": skey,
                        "strategy_name": skey,
                        "action": "BUY",
                        "trade_setup": {
                            "action": "BUY", "status": "CONFIRMED",
                            "recommended_entry": entry_p,
                            "stop_loss": entry_p - 1.5 * atr_v,
                            "tp1": entry_p + 0.8 * atr_v,
                            "tp2": entry_p + 1.5 * atr_v,
                            "tp3": entry_p + 2.0 * atr_v,
                            "booking_pcts": (100.0, 0.0, 0.0),
                        },
                        "prediction": {"market_data": {"atr": atr_v, "current_price": entry_p}},
                        "matched_pillars": 5,
                    }
                    with patch.dict("sys.modules", {"MetaTrader5": fake_mt5}), \
                         patch("src.data.economic_calendar.EconomicCalendarManager.check_blackout_status", return_value={"is_blackout": False}):
                        ok = eng.execute_trade_batch(setup_data)

                    self.assertTrue(ok, f"Autonomous _execute_setup failed for {skey}")
                    exp_sl_dist = 2.40 * atr_v
                    self.assertAlmostEqual(captured_exec["sl_price"], round(entry_p - exp_sl_dist, 5), places=5)
                    self.assertAlmostEqual(captured_exec["tp1_price"], round(entry_p + 1.10 * atr_v, 5), places=5)
                    self.assertAlmostEqual(captured_exec["tp2_price"], round(entry_p + 1.60 * exp_sl_dist, 5), places=5)
                    self.assertAlmostEqual(captured_exec["tp3_price"], round(entry_p + 2.80 * exp_sl_dist, 5), places=5)
                    self.assertEqual(captured_exec["lot_split"]["tp1_lots"], 0.05)
                    self.assertEqual(captured_exec["lot_split"]["tp2_lots"], 0.03)
                    self.assertEqual(captured_exec["lot_split"]["tp3_lots"], 0.02)

    def test_promoted_orb_and_connors_structural_gates_and_geometry(self):
        # 1. SESSION_MICRO_ORB_BREAKOUT (XAU/USD 5m — Iter3_Strict85_15)
        df_orb = _make_df(31, "2026-10-15 04:40:00", "5min", base=2650.0, step=0.05)
        ts_ser = df_orb["timestamp"]
        mask_box = (ts_ser.dt.hour == 7) & (ts_ser.dt.minute == 0)
        df_orb.loc[mask_box, "high"] = 2652.0
        df_orb.loc[mask_box, "low"] = 2651.0
        df_orb.loc[mask_box, "close"] = 2651.5
        df_orb.iloc[-1, df_orb.columns.get_loc("open")] = 2652.1
        df_orb.iloc[-1, df_orb.columns.get_loc("low")] = 2652.0
        df_orb.iloc[-1, df_orb.columns.get_loc("high")] = 2654.2
        df_orb.iloc[-1, df_orb.columns.get_loc("close")] = 2654.0
        df_orb.iloc[-1, df_orb.columns.get_loc("volume")] = 2500.0

        # Rejects 15m ADX < 22
        df_orb_chop = df_orb.copy()
        df_orb_chop["htf_15m_adx14"] = 18.0
        res_orb_chop = SessionMicroORBBreakoutStrategy.evaluate(df_orb_chop, atr=2.0, timeframe="5m", symbol="XAU/USD")
        self.assertEqual(res_orb_chop["action"], "HOLD")
        self.assertEqual((res_orb_chop.get("metadata") or {}).get("reject_stage"), "HTF_ADX_CHOP")

        # Rejects spread > 0.22 * ATR
        res_orb_sp = SessionMicroORBBreakoutStrategy.evaluate(
            df_orb, atr=1.0, timeframe="5m", symbol="XAU/USD", spread_price=0.30
        )
        self.assertEqual(res_orb_sp["action"], "HOLD")
        self.assertEqual((res_orb_sp.get("metadata") or {}).get("reject_stage"), "SPREAD_ATR_GATE")

        # Passing gates produces SL=1.50*ATR, TP1=0.70*ATR, TP2=1.15*SL, booking=(85,15,0)
        df_orb_ok = df_orb.copy()
        df_orb_ok["htf_15m_adx14"] = 26.0
        df_orb_ok["htf_1h_atr14"] = 6.0
        df_orb_ok["htf_1h_atr_sma50"] = 5.5
        res_orb_ok = SessionMicroORBBreakoutStrategy.evaluate(
            df_orb_ok, atr=2.0, timeframe="5m", symbol="XAU/USD", spread_price=0.30
        )
        self.assertEqual(res_orb_ok["action"], "BUY")
        ts_orb = res_orb_ok["trade_setup"]
        self.assertAlmostEqual(ts_orb["entry_price"] - ts_orb["stop_loss"], 3.0, places=5)
        self.assertAlmostEqual(ts_orb["tp1"] - ts_orb["entry_price"], 1.4, places=5)
        self.assertAlmostEqual(ts_orb["tp2"] - ts_orb["entry_price"], 1.15 * 3.0, places=5)
        self.assertEqual(ts_orb["booking_pcts"], (85.0, 15.0, 0.0))

        # 2. CONNORS_1M_MICRO_DIP_SNIPER (XAU/USD 1m — Iter3_SL1.8_TP1.00_75_25)
        df_15m_up = _make_df(60, "2026-10-14 18:00:00", "15min", base=2600.0, step=1.0)
        df_5m_up = _make_df(40, "2026-10-15 06:00:00", "5min", base=2630.0, step=0.6)
        df_c = _make_df(45, "2026-10-15 09:00:00", "1min", base=2650.0, step=0.2)
        df_c.iloc[-2, df_c.columns.get_loc("open")] = 2658.2
        df_c.iloc[-2, df_c.columns.get_loc("high")] = 2658.3
        df_c.iloc[-2, df_c.columns.get_loc("low")] = 2653.0
        df_c.iloc[-2, df_c.columns.get_loc("close")] = 2653.2
        df_c.iloc[-1, df_c.columns.get_loc("open")] = 2653.3
        df_c.iloc[-1, df_c.columns.get_loc("low")] = 2653.1
        df_c.iloc[-1, df_c.columns.get_loc("high")] = 2655.0
        df_c.iloc[-1, df_c.columns.get_loc("close")] = 2654.8

        # Rejects outside 08:00-19:00 UTC (e.g. 07:30 UTC)
        df_c_early = _make_df(45, "2026-10-15 06:45:00", "1min", base=2650.0, step=0.2)
        res_c_early = Connors1MMicroDipSniperStrategy.evaluate(
            df_c_early, atr=1.0, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_up
        )
        self.assertEqual(res_c_early["status"], "SESSION_INCOMPATIBLE")

        # Rejects 15m ADX < 22
        df_c_chop = df_c.copy()
        df_c_chop["htf_15m_adx14"] = 19.0
        res_c_chop = Connors1MMicroDipSniperStrategy.evaluate(
            df_c_chop, atr=1.0, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_up
        )
        self.assertEqual(res_c_chop["action"], "HOLD")
        self.assertEqual((res_c_chop.get("metadata") or {}).get("reject_stage"), "HTF_ADX_CHOP")

        # Rejects 1H Vol Regime < 1.00 * SMA50
        df_c_lowv = df_c.copy()
        df_c_lowv["htf_1h_atr14"] = 4.0
        df_c_lowv["htf_1h_atr_sma50"] = 5.0
        res_c_lowv = Connors1MMicroDipSniperStrategy.evaluate(
            df_c_lowv, atr=1.0, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_up
        )
        self.assertEqual(res_c_lowv["action"], "HOLD")
        self.assertEqual((res_c_lowv.get("metadata") or {}).get("reject_stage"), "VOL_REGIME")

        # Rejects spread > 0.20 * ATR
        res_c_sp = Connors1MMicroDipSniperStrategy.evaluate(
            df_c, atr=1.0, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_up, spread_price=0.25
        )
        self.assertEqual(res_c_sp["action"], "HOLD")
        self.assertEqual((res_c_sp.get("metadata") or {}).get("reject_stage"), "SPREAD_ATR_GATE")

        # Passing gates produces SL=1.80*ATR, TP1=1.00*ATR, TP2=1.15*SL, booking=(75,25,0)
        df_c_ok = df_c.copy()
        df_c_ok["htf_15m_adx14"] = 25.0
        df_c_ok["htf_1h_atr14"] = 5.5
        df_c_ok["htf_1h_atr_sma50"] = 5.0
        res_c_ok = Connors1MMicroDipSniperStrategy.evaluate(
            df_c_ok, atr=2.0, timeframe="1m", symbol="XAU/USD", df_5m=df_5m_up, df_15m=df_15m_up, spread_price=0.30
        )
        self.assertEqual(res_c_ok["action"], "BUY")
        ts_c = res_c_ok["trade_setup"]
        self.assertAlmostEqual(ts_c["entry_price"] - ts_c["stop_loss"], 3.6, places=5)
        self.assertAlmostEqual(ts_c["tp1"] - ts_c["entry_price"], 2.0, places=5)
        self.assertAlmostEqual(ts_c["tp2"] - ts_c["entry_price"], 1.15 * 3.6, places=5)
        self.assertEqual(ts_c["booking_pcts"], (75.0, 25.0, 0.0))

    def test_limit_order_strict_fill_expiry_sl_first_and_executor_parity(self):
        from unittest.mock import MagicMock, patch
        from src.engine.backtest_engine import MT5BacktestEngine
        from src.engine.mt5_executor import MT5TradeExecutor
        from src.strategies.micro_scalp_strategies import LIMIT_ORDER_SCALPER_KEYS, MICRO_SCALP_STRATEGY_MAP

        # 1. All 4 new Limit-Order strategies registered cleanly
        for k in LIMIT_ORDER_SCALPER_KEYS:
            self.assertIn(k, MICRO_SCALP_STRATEGY_MAP)
            self.assertIn(k, MICRO_SCALP_KEYS)

        def _make_5m(rows_spec):
            base = pd.Timestamp("2026-10-15 08:00:00", tz="UTC")
            recs = []
            for i, (o, h, l, c) in enumerate(rows_spec):
                recs.append({
                    "timestamp": base + pd.Timedelta(minutes=5 * i),
                    "open": o, "high": h, "low": l, "close": c,
                    "volume": 100.0, "spread": 10.0, "spread_price": 0.10, "atr": 1.0,
                })
            return pd.DataFrame(recs)

        # Case A: Strict fill check — exact touch without piercing beyond spread must NOT fill; expires cleanly (0 trades)
        base_rows = [(2650.0, 2651.0, 2649.0, 2650.0) for _ in range(35)]
        # Bar 35 emits BUY LIMIT @ 2649.0, expiry 2 bars
        # Bar 36 has low=2648.90 + spread 0.10 == 2649.00 (exact touch, NOT strictly < 2649.00)
        # Bar 37 has low=2649.20 (no pierce) -> expires cleanly!
        rows_exp = base_rows + [(2650.0, 2650.5, 2649.5, 2650.0), (2650.0, 2650.5, 2648.90, 2650.0), (2650.0, 2650.5, 2649.20, 2650.0)]
        df_exp = _make_5m(rows_exp)
        fired = {"done": False}
        def _fake_limit_once(df, atr=0.0, timeframe="5m", symbol=None, **kw):
            if (not fired["done"]) and len(df) >= 36:
                fired["done"] = True
                return {
                    "strategy_key": "M5_VWAP_PULLBACK_M1_LIMIT", "strategy_name": "Test Limit",
                    "action": "BUY", "confidence": 90.0, "breakeven_mode": "NO_EARLY_BE",
                    "trade_setup": {
                        "entry_type": "LIMIT", "limit_price": 2649.0, "limit_expiry_bars": 2,
                        "stop_loss": 2647.5, "tp1": 2650.5, "tp2": 2651.5, "tp3": 2651.5,
                        "booking_pcts": (100.0, 0.0, 0.0), "max_hold_bars": 10,
                    },
                }
            return {"action": "HOLD"}

        eng = MT5BacktestEngine()
        with patch.object(MICRO_SCALP_STRATEGY_MAP["M5_VWAP_PULLBACK_M1_LIMIT"], "evaluate", side_effect=_fake_limit_once), \
             patch.object(MT5BacktestEngine, "save_results"):
            r_exp = eng.run_backtest({
                "selected_symbols": ["XAU/USD"], "timeframes": ["5m"],
                "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
                "date_from": "2026-10-15", "date_to": "2026-10-16",
                "initial_balance": 10000.0, "use_dynamic_risk_sizing": False,
                "batch_lot_size": 0.10, "max_dollar_risk": 100.0,
                "worst_case_sl_first": True,
            "slippage_pips": 0.0, "news_filter_enabled": False, "htf_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"XAU/USD": {"5m": df_exp}}, "broker_symbols": {"XAU/USD": "XAUUSDm"}, "spread_maps": {"XAU/USD": 0.10}},
            })
        self.assertEqual(r_exp["total_trades"], 0)

        # Case B: Piercing fill bar that ALSO hits SL must close FULL_SL immediately under worst_case_sl_first=True
        rows_sl = base_rows + [(2650.0, 2650.5, 2649.5, 2650.0), (2650.0, 2652.0, 2647.0, 2651.5)]
        df_sl = _make_5m(rows_sl)
        fired["done"] = False
        with patch.object(MICRO_SCALP_STRATEGY_MAP["M5_VWAP_PULLBACK_M1_LIMIT"], "evaluate", side_effect=_fake_limit_once), \
             patch.object(MT5BacktestEngine, "save_results"):
            r_sl = eng.run_backtest({
                "selected_symbols": ["XAU/USD"], "timeframes": ["5m"],
                "active_strategies": ["M5_VWAP_PULLBACK_M1_LIMIT"],
                "date_from": "2026-10-15", "date_to": "2026-10-16",
                "initial_balance": 10000.0, "use_dynamic_risk_sizing": False,
                "batch_lot_size": 0.10, "max_dollar_risk": 100.0,
                "worst_case_sl_first": True,
            "slippage_pips": 0.0, "news_filter_enabled": False, "htf_filter_enabled": False,
                "preloaded_feeds": {"data_feeds": {"XAU/USD": {"5m": df_sl}}, "broker_symbols": {"XAU/USD": "XAUUSDm"}, "spread_maps": {"XAU/USD": 0.10}},
            })
        self.assertEqual(r_sl["total_trades"], 1)
        self.assertEqual(r_sl["closed_batches"][0]["status"], "LOSS")
        self.assertEqual(r_sl["closed_batches"][0]["exit_reason"], "FULL_SL")
        self.assertEqual(r_sl["closed_batches"][0]["entry_type"], "LIMIT")

        # Case C: MT5TradeExecutor pending LIMIT order parity
        ex = MT5TradeExecutor.__new__(MT5TradeExecutor)
        ex._ensure_connection = MagicMock(return_value=True)
        ex.MAGIC_NUMBER = 999888
        ex.get_symbol_trade_specs = MagicMock(return_value={
            "digits": 2, "point": 0.01, "contract_size": 100.0,
            "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100.0,
            "spread": 10, "stop_level_pts": 5, "min_stop_distance_price": 0.10, "filling_mode": 2,
        })
        sent_reqs = []
        fake_mt5 = MagicMock()
        fake_mt5.ORDER_TYPE_BUY = 0
        fake_mt5.ORDER_TYPE_SELL = 1
        fake_mt5.ORDER_TYPE_BUY_LIMIT = 2
        fake_mt5.ORDER_TYPE_SELL_LIMIT = 3
        fake_mt5.TRADE_ACTION_PENDING = 5
        fake_mt5.ORDER_TIME_SPECIFIED = 2
        fake_mt5.ORDER_TIME_GTC = 0
        fake_mt5.ORDER_FILLING_IOC = 1
        fake_mt5.ORDER_FILLING_FOK = 0
        fake_mt5.TRADE_RETCODE_DONE = 10009
        fake_mt5.symbol_info_tick.return_value = MagicMock(ask=2650.0, bid=2649.9)
        def _cap_send(req):
            sent_reqs.append(req)
            return MagicMock(retcode=10009, order=55501, price=req["price"])
        fake_mt5.order_send.side_effect = _cap_send
        with patch.dict("sys.modules", {"MetaTrader5": fake_mt5}):
            res_ex = ex.execute_multi_target_trade(
                broker_symbol="XAUUSDm", action="BUY",
                sl_price=2647.5, tp1_price=2651.5, tp2_price=2652.5, tp3_price=2652.5,
                lot_split={"tp1_lots": 0.10, "tp2_lots": 0.0, "tp3_lots": 0.0},
                timeframe="5m", strategy_tag="M5VWAPL",
                entry_type="LIMIT", limit_price=2649.0, limit_expiry_minutes=15,
            )
        self.assertTrue(res_ex["success"])
        self.assertEqual(sent_reqs[0]["action"], 5)  # TRADE_ACTION_PENDING
        self.assertEqual(sent_reqs[0]["type"], 2)    # ORDER_TYPE_BUY_LIMIT
        self.assertEqual(sent_reqs[0]["price"], 2649.0)

    def test_mixed_timeframe_open_position_isolation(self):
        """
        Stage A regression test: When 5m and 30m feeds run together on the same symbol,
        an OPEN 5m position MUST ONLY be evaluated on 5m candles — never against a 30m
        candle's wider high/low range at :00/:30 timestamps.
        """
        from unittest.mock import patch
        from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP

        base_dt = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)
        # 5m bars stay calmly around 1000.0 -> 1002.0 (never hit SL=995.0, hit TP1=1002.0 at bar 10:30)
        ts5 = [base_dt + i * pd.Timedelta("5min") for i in range(60)]
        rows5 = []
        for i, ts in enumerate(ts5):
            if i == 30:  # 10:30 UTC - calmly hits TP1=1002.0, never touches SL=995.0
                rows5.append({"timestamp": ts, "open": 1000.5, "high": 1004.0, "low": 1000.2, "close": 1003.5, "volume": 100.0, "spread_price": 0.1, "atr": 1.0})
            else:
                rows5.append({"timestamp": ts, "open": 1000.0, "high": 1000.8, "low": 999.6, "close": 1000.2, "volume": 100.0, "spread_price": 0.1, "atr": 1.0})
        df_5m = pd.DataFrame(rows5)

        # 30m bar at 10:30 UTC has a massive spike low=990.0 (would wipe out SL=995.0 if evaluated on 5m trade!)
        ts30 = [base_dt + i * pd.Timedelta("30min") for i in range(12)]
        rows30 = []
        for i, ts in enumerate(ts30):
            if ts == base_dt + pd.Timedelta("150min"):  # 10:30 UTC
                rows30.append({"timestamp": ts, "open": 1000.0, "high": 1002.5, "low": 990.0, "close": 1001.0, "volume": 600.0, "spread_price": 0.1, "atr": 5.0})
            else:
                rows30.append({"timestamp": ts, "open": 1000.0, "high": 1001.0, "low": 999.0, "close": 1000.0, "volume": 600.0, "spread_price": 0.1, "atr": 5.0})
        df_30m = pd.DataFrame(rows30)

        sig_ts = ts5[28]  # 10:20 UTC
        def _fake_eval(df_s, *a, **kw):
            if df_s.iloc[-1]["timestamp"] == sig_ts:
                return {
                    "strategy_key": "SWEEP_RECLAIM_LIMIT_3M5M",
                    "strategy_name": "SWEEP_RECLAIM_LIMIT_3M5M",
                    "action": "BUY", "status": "CONFIRMED", "confidence": 85.0,
                    "trade_setup": {
                        "action": "BUY", "status": "CONFIRMED",
                        "stop_loss": 995.0, "tp1": 1002.0, "tp2": 1004.0, "tp3": 1006.0,
                        "booking_pcts": (100.0, 0.0, 0.0),
                    },
                    "reasons": ["Stage A mixed-TF isolation test"],
                }
            return {"strategy_key": "SWEEP_RECLAIM_LIMIT_3M5M", "strategy_name": "SWEEP_RECLAIM_LIMIT_3M5M", "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": []}

        cfg = {
            "selected_symbols": ["BTC/USD"], "timeframes": ["5m", "30m"],
            "active_strategies": ["SWEEP_RECLAIM_LIMIT_3M5M"],
            "strategy_pair_whitelist": {"SWEEP_RECLAIM_LIMIT_3M5M": [["BTC/USD", "5m"]]},
            "date_from": "2026-10-30", "date_to": "2026-10-31",
            "initial_balance": 10000.0, "use_dynamic_risk_sizing": False,
            "batch_lot_size": 1.0, "max_dollar_risk": 500.0,
            "max_active_batches": 5, "max_open_per_symbol": 1,
            "htf_filter_enabled": False, "news_filter_enabled": False,
            "regime_filter_enabled": False, "active_sessions": ["24/7 (Any Session)"],
            "worst_case_sl_first": True,
            "slippage_pips": 0.0,
            "commission_per_lot": 0.0,
            "preloaded_feeds": {
                "data_feeds": {"BTC/USD": {"5m": df_5m, "30m": df_30m}},
                "broker_symbols": {"BTC/USD": "BTCUSDm"},
                "spread_maps": {"BTC/USD": 0.1},
            },
        }
        with patch.object(MICRO_SCALP_STRATEGY_MAP["SWEEP_RECLAIM_LIMIT_3M5M"], "evaluate", side_effect=_fake_eval), \
             patch.object(MT5BacktestEngine, "save_results"):
            res = MT5BacktestEngine().run_backtest(cfg)

        closed = res.get("closed_batches") or []
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["exit_reason"], "TP1_SCALP_WIN")
        self.assertGreater(closed[0]["profit"], 0.0)

    def test_stop_limit_strict_fill_gap_cancel_and_cent_lot_sizing(self):
        """Stage 0 regression test: STOP_LIMIT fill/gap-cancel, executor parity, Cent -c sizing."""
        from unittest.mock import patch, MagicMock
        from src.engine.mt5_executor import MT5TradeExecutor
        from src.strategies.micro_scalp_strategies import MICRO_SCALP_STRATEGY_MAP

        # 1. Backtest STOP_LIMIT strict fill + gap-cancel
        base_dt = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)
        ts5 = [base_dt + i * pd.Timedelta("5min") for i in range(45)]
        rows = []
        for i, ts in enumerate(ts5):
            if i == 31:  # Triggers BUY STOP @ 1002.0 within limit 1003.0, fills and hits TP1=1005.5
                rows.append({"timestamp": ts, "open": 1001.5, "high": 1007.0, "low": 1001.0, "close": 1006.5, "volume": 100.0, "spread_price": 0.1, "atr": 1.0})
            else:
                rows.append({"timestamp": ts, "open": 1000.0, "high": 1000.8, "low": 999.5, "close": 1000.2, "volume": 100.0, "spread_price": 0.1, "atr": 1.0})
        df_5m = pd.DataFrame(rows)
        sig_ts = ts5[30]

        def _fake_sl_eval(df_s, *a, **kw):
            if df_s.iloc[-1]["timestamp"] == sig_ts:
                return {
                    "strategy_key": "H1_M5_EMA_STOPLIMIT_1TO1",
                    "strategy_name": "H1_M5_EMA_STOPLIMIT_1TO1",
                    "action": "BUY", "status": "SIGNAL_CONFIRMED", "confidence": 87.0,
                    "trade_setup": {
                        "entry_type": "STOP_LIMIT",
                        "stop_price": 1002.0,
                        "limit_price": 1003.0,
                        "limit_expiry_bars": 6,
                        "stop_loss": 999.0,
                        "tp1": 1005.5,
                        "tp2": 1007.0,
                        "tp3": 1007.0,
                        "booking_pcts": (100.0, 0.0, 0.0),
                        "max_hold_bars": 12,
                    },
                    "reasons": ["STOP_LIMIT fill test"],
                }
            return {"strategy_key": "H1_M5_EMA_STOPLIMIT_1TO1", "strategy_name": "H1_M5_EMA_STOPLIMIT_1TO1", "action": "HOLD", "status": "WAIT", "confidence": 0.0, "trade_setup": {}, "reasons": []}

        cfg = {
            "selected_symbols": ["BTC/USD"], "timeframes": ["5m"],
            "active_strategies": ["H1_M5_EMA_STOPLIMIT_1TO1"],
            "strategy_pair_whitelist": {"H1_M5_EMA_STOPLIMIT_1TO1": [["BTC/USD", "5m"]]},
            "date_from": "2026-10-30", "date_to": "2026-10-31",
            "initial_balance": 10000.0, "use_dynamic_risk_sizing": False,
            "batch_lot_size": 1.0, "max_dollar_risk": 500.0,
            "max_active_batches": 5, "max_open_per_symbol": 1,
            "htf_filter_enabled": False, "news_filter_enabled": False,
            "regime_filter_enabled": False, "active_sessions": ["24/7 (Any Session)"],
            "worst_case_sl_first": True, "slippage_pips": 0.0, "commission_per_lot": 0.0,
            "preloaded_feeds": {
                "data_feeds": {"BTC/USD": {"5m": df_5m}},
                "broker_symbols": {"BTC/USD": "BTCUSDm"},
                "spread_maps": {"BTC/USD": 0.1},
            },
        }
        with patch.object(MICRO_SCALP_STRATEGY_MAP["H1_M5_EMA_STOPLIMIT_1TO1"], "evaluate", side_effect=_fake_sl_eval), \
             patch.object(MT5BacktestEngine, "save_results"):
            res = MT5BacktestEngine().run_backtest(cfg)
        closed = res.get("closed_batches") or []
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["entry_type"], "STOP_LIMIT")
        self.assertEqual(closed[0]["exit_reason"], "TP1_SCALP_WIN")

        # Gap past limit_price cancels cleanly (0 trades)
        rows_gap = list(rows)
        rows_gap[31] = {"timestamp": ts5[31], "open": 1005.0, "high": 1007.0, "low": 1004.5, "close": 1006.5, "volume": 100.0, "spread_price": 0.1, "atr": 1.0}
        cfg["preloaded_feeds"]["data_feeds"]["BTC/USD"]["5m"] = pd.DataFrame(rows_gap)
        with patch.object(MICRO_SCALP_STRATEGY_MAP["H1_M5_EMA_STOPLIMIT_1TO1"], "evaluate", side_effect=_fake_sl_eval), \
             patch.object(MT5BacktestEngine, "save_results"):
            res_gap = MT5BacktestEngine().run_backtest(cfg)
        self.assertEqual(len(res_gap.get("closed_batches") or []), 0)

        # 2. MT5TradeExecutor STOP_LIMIT parity & Cent (-c) order_calc_profit sizing
        ex = MT5TradeExecutor()
        ex.ensure_connected = MagicMock(return_value=True)
        ex.get_symbol_trade_specs = MagicMock(return_value={
            "digits": 2, "point": 0.01, "contract_size": 1.0,
            "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100.0,
            "spread": 10, "stop_level_pts": 5, "min_stop_distance_price": 0.10, "filling_mode": 2,
            "trade_tick_value": 0.01, "trade_tick_size": 0.01,
        })
        sent_reqs = []
        fake_mt5 = MagicMock()
        fake_mt5.ORDER_TYPE_BUY = 0
        fake_mt5.ORDER_TYPE_SELL = 1
        fake_mt5.ORDER_TYPE_BUY_STOP_LIMIT = 6
        fake_mt5.ORDER_TYPE_SELL_STOP_LIMIT = 7
        fake_mt5.TRADE_ACTION_PENDING = 5
        fake_mt5.ORDER_TIME_SPECIFIED = 2
        fake_mt5.ORDER_TIME_GTC = 0
        fake_mt5.ORDER_FILLING_IOC = 1
        fake_mt5.ORDER_FILLING_FOK = 0
        fake_mt5.TRADE_RETCODE_DONE = 10009
        fake_mt5.symbol_info_tick.return_value = MagicMock(ask=2650.0, bid=2649.9)
        fake_mt5.order_calc_profit.return_value = -500.0  # 1.0 lot SL loss = 500 USC on Cent
        fake_mt5.order_send.side_effect = lambda req: (sent_reqs.append(req) or MagicMock(retcode=10009, order=77701, price=req["price"]))
        with patch.dict("sys.modules", {"MetaTrader5": fake_mt5}):
            # Cent sizing: balance=1000.0 USC, risk_pct=20% (=200.0 USC) with 1-lot risk=500.0 USC -> auto-scales to 0.40 lot
            sizing = ex.calculate_lot_and_risk(
                broker_symbol="XAUUSDc", entry_price=2650.0, stop_loss_price=2645.0,
                balance_usd=1000.0, risk_pct=20.0,
                tp1_pct=100.0, tp2_pct=0.0, tp3_pct=0.0, tp1_price=2655.0,
            )
            self.assertAlmostEqual(sizing["lot_split"]["tp1_lots"], 0.40, places=2)

            exec_res = ex.execute_multi_target_trade(
                broker_symbol="XAUUSDc", action="BUY",
                sl_price=2648.0, tp1_price=2655.0, tp2_price=2655.0, tp3_price=2655.0,
                lot_split={"tp1_lots": 0.40, "tp2_lots": 0.0, "tp3_lots": 0.0},
                timeframe="5m", strategy_tag="H1EMASL",
                entry_type="STOP_LIMIT", stop_price=2651.5, limit_price=2652.0, limit_expiry_minutes=60,
            )
        self.assertTrue(exec_res["success"])
        self.assertEqual(sent_reqs[0]["type"], 6)  # ORDER_TYPE_BUY_STOP_LIMIT
        self.assertEqual(sent_reqs[0]["price"], 2651.5)
        self.assertEqual(sent_reqs[0]["stoplimit"], 2652.0)

    def test_full_5_layer_strategy_parity_and_news_sniper_isolation(self):
        """Guarantees 100% 5-layer wiring parity across MICRO_SCALP_KEYS + SNIPER_STRATEGY_KEYS."""
        from src.strategies.sniper_strategies import SNIPER_STRATEGY_KEYS, NewsPostT1MPullbackSniperStrategy
        sm_map = SessionManager.STRATEGY_SPECIFIC_WINDOWS
        all_pb = set(MasterStreamerPlaybook.STRATEGY_MAP.keys())
        self.assertEqual(set(AUTO_STRATS), set(BT_STRATS))
        for k in list(MICRO_SCALP_KEYS) + list(SNIPER_STRATEGY_KEYS):
            self.assertIn(k, all_pb, f"{k} missing from MasterStreamerPlaybook.STRATEGY_MAP")
            self.assertIn(k, AUTO_STRATS, f"{k} missing from autonomous AVAILABLE_STRATEGIES")
            self.assertIn(k, BT_STRATS, f"{k} missing from backtest AVAILABLE_STRATEGIES")
            self.assertIn(k, sm_map, f"{k} missing from SessionManager.STRATEGY_SPECIFIC_WINDOWS")

        # Verify app.py wires isolated_news_sniper_enabled toggle in both tabs
        app_src = open(os.path.join(ROOT_DIR, "app.py"), encoding="utf-8").read()
        self.assertIn("isolated_news_sniper_enabled", app_src)
        self.assertIn("auto_cfg_isolated_news_sniper_", app_src)
        self.assertIn("bt_isolated_news_sniper_toggle_", app_src)

        # Verify Post-News Sniper strict T+1..T+3m window gate
        rows = [{"open": 90000.0, "high": 90040.0, "low": 89960.0, "close": 90000.0}] * 24
        rows.append({"open": 90000.0, "high": 90300.0, "low": 89990.0, "close": 90260.0})
        df_sn = pd.DataFrame(rows)
        r_out = NewsPostT1MPullbackSniperStrategy.evaluate(df_sn, symbol="BTC/USD", timeframe="1m", minutes_since_high_impact_news=10.0, pre_news_atr=80.0)
        self.assertEqual(r_out["action"], "HOLD")
        for blocked_sym in ("AUD/USD", "GBP/USD", "XAU/USD"):
            r_blk = NewsPostT1MPullbackSniperStrategy.evaluate(df_sn, symbol=blocked_sym, timeframe="1m", minutes_since_high_impact_news=2.0, pre_news_atr=80.0)
            self.assertEqual(r_blk["action"], "HOLD", f"{blocked_sym} must be blocked by BTC-only guard")
            self.assertEqual(r_blk["status"], "ASSET_INCOMPATIBLE")
        r_in = NewsPostT1MPullbackSniperStrategy.evaluate(df_sn, symbol="BTC/USD", timeframe="1m", minutes_since_high_impact_news=2.0, pre_news_atr=80.0)
        self.assertEqual(r_in["action"], "BUY")
        self.assertEqual(r_in["trade_setup"]["entry_type"], "LIMIT")


if __name__ == "__main__":
    unittest.main()
