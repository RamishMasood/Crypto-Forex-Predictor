import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

from src.engine.backtest_engine import MT5BacktestEngine


def _make_df(rows, spread_price=0.20, atr=2.0, start=datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc), step_min=5):
    records = []
    for i, (o, h, l, c) in enumerate(rows):
        records.append({
            "timestamp": start + timedelta(minutes=i * step_min),
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": 1000.0,
            "spread": spread_price,
            "spread_price": spread_price,
            "atr": atr,
        })
    df = pd.DataFrame(records)
    df.attrs["symbol"] = "XAU/USD"
    return df


class _OneShotLimitStrategy:
    KEY = "TEST_ONE_SHOT_LIMIT"
    NAME = "Test One Shot Limit"
    fired = False
    setup = {}

    @classmethod
    def evaluate(cls, df, **kwargs):
        if cls.fired or len(df) != 21:
            return {"action": "HOLD", "status": "HOLD"}
        cls.fired = True
        return {
            "strategy_key": cls.KEY,
            "strategy_name": cls.NAME,
            "action": cls.setup["action"],
            "confidence": 90.0,
            "breakeven_mode": "NO_EARLY_BE",
            "trade_setup": {
                "entry_type": "LIMIT",
                "limit_price": cls.setup["limit_price"],
                "limit_expiry_bars": 3,
                "stop_loss": cls.setup["stop_loss"],
                "tp1": cls.setup["tp1"],
                "tp2": cls.setup["tp1"],
                "tp3": cls.setup["tp1"],
                "max_hold_bars": 12,
                "be_trigger_r": 999.0,
            },
        }


def _run_one_shot(rows, action, limit_price, sl, tp1, spread_price=0.20, atr=2.0):
    df = _make_df(rows, spread_price=spread_price, atr=atr)
    _OneShotLimitStrategy.fired = False
    _OneShotLimitStrategy.setup = {
        "action": action,
        "limit_price": limit_price,
        "stop_loss": sl,
        "tp1": tp1,
    }
    eng = MT5BacktestEngine()
    cfg = {
        "selected_symbols": ["XAU/USD"],
        "timeframes": ["5m"],
        "active_strategies": [_OneShotLimitStrategy.KEY],
        "date_from": "2026-10-01",
        "date_to": "2026-10-02",
        "initial_balance": 1000.0,
        "batch_lot_size": 0.10,
        "max_dollar_risk": 500.0,
        "max_active_batches": 1,
        "active_sessions": ["24/7 (Any Session)"],
        "execution_mode": "NATIVE",
        "sl_atr_mult": 1.80,
        "tp1_atr_mult": 0.55,
        "tp2_rr_mult": 1.15,
        "tp3_rr_mult": 2.20,
        "tp1_booking_pct": 100.0,
        "tp2_booking_pct": 0.0,
        "tp3_booking_pct": 0.0,
        "commission_per_lot": 0.0,
        "slippage_pips": 0.0,
        "enable_swaps": False,
        "news_filter_enabled": False,
        "htf_filter_enabled": False,
        "smart_solution_enabled": False,
        "regime_filter_enabled": False,
        "worst_case_sl_first": True,
        "skip_state_save": True,
        "preloaded_feeds": {
            "data_feeds": {"XAU/USD": {"5m": df}},
            "broker_symbols": {"XAU/USD": "XAUUSDm"},
            "spread_maps": {"XAU/USD": spread_price},
        },
    }
    with patch.dict(
        "src.engine.backtest_engine.MasterStreamerPlaybook.STRATEGY_MAP",
        {_OneShotLimitStrategy.KEY: _OneShotLimitStrategy},
        clear=False,
    ), patch("src.engine.backtest_engine.SessionManager.is_strategy_session_allowed", return_value=(True, "OK")):
        res = eng.run_backtest(cfg)
    return res["closed_batches"]


class TestBacktestLookaheadFix(unittest.TestCase):
    def test_sell_limit_no_same_bar_tp_win(self):
        rows = [(2000.0, 2000.5, 1999.5, 2000.0)] * 21
        # Bar 21 (fill bar): high=2001.2 fills SELL LIMIT @ 2001.0, low=1998.0 covers TP1=1999.0
        rows.append((2000.0, 2001.2, 1998.0, 2000.5))
        # Bar 22: rallies to SL=2003.6 (high=2003.5 + spread 0.20 = 2003.7 >= 2003.6)
        rows.append((2000.5, 2003.5, 2000.2, 2003.0))
        rows.extend([(2003.0, 2003.2, 2002.8, 2003.0)] * 3)

        trades = _run_one_shot(rows, action="SELL", limit_price=2001.0, sl=2003.6, tp1=1999.0, spread_price=0.20)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertNotEqual(t["filled_at"], t["closed_at"])
        self.assertEqual(t["exit_reason"], "FULL_SL")
        self.assertLess(t["profit"], 0.0)

    def test_buy_limit_no_same_bar_tp_win(self):
        rows = [(2000.0, 2000.5, 1999.5, 2000.0)] * 21
        # Bar 21 (fill bar): low=1998.5 + spread 0.20 = 1998.7 <= limit 1999.0, high=2002.0 covers TP1=2001.0
        rows.append((2000.0, 2002.0, 1998.5, 1999.5))
        # Bar 22: drops to SL=1996.4 -> conservative SL hit on bar 22
        rows.append((1999.5, 1999.8, 1996.0, 1996.5))
        rows.extend([(1996.5, 1996.8, 1996.2, 1996.5)] * 3)

        trades = _run_one_shot(rows, action="BUY", limit_price=1999.0, sl=1996.4, tp1=2001.0, spread_price=0.20)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertNotEqual(t["filled_at"], t["closed_at"])
        self.assertEqual(t["exit_reason"], "FULL_SL")
        self.assertLess(t["profit"], 0.0)

    def test_sell_limit_same_bar_sl_is_stopped_conservatively(self):
        rows = [(2000.0, 2000.5, 1999.5, 2000.0)] * 21
        # Bar 21: fills SELL LIMIT @ 2001.0 AND high=2003.5 + spread 0.20 = 2003.7 >= SL 2003.6
        rows.append((2000.0, 2003.5, 1998.0, 2000.0))
        rows.extend([(2000.0, 2000.5, 1999.5, 2000.0)] * 3)

        trades = _run_one_shot(rows, action="SELL", limit_price=2001.0, sl=2003.6, tp1=1999.0, spread_price=0.20)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["exit_reason"], "FULL_SL")
        self.assertLess(t["profit"], 0.0)

    def test_sell_exit_requires_ask_spread_for_tp_and_sl(self):
        rows = [(2000.0, 2000.5, 1999.5, 2000.0)] * 21
        # Bar 21: fills SELL LIMIT @ 2001.0 cleanly
        rows.append((2000.0, 2001.2, 2000.2, 2000.5))
        # Bar 22: Bid low=1998.9 <= TP1 1999.0, BUT Ask low = 1998.9 + 0.20 = 1999.1 > 1999.0 -> MUST NOT TP
        rows.append((2000.5, 2001.0, 1998.9, 2000.5))
        # Bar 23: Bid high=2003.45 < SL 2003.6, BUT Ask high = 2003.45 + 0.20 = 2003.65 >= 2003.6 -> MUST SL
        rows.append((2000.5, 2003.45, 2000.2, 2003.0))
        rows.extend([(2003.0, 2003.2, 2002.8, 2003.0)] * 2)

        trades = _run_one_shot(rows, action="SELL", limit_price=2001.0, sl=2003.6, tp1=1999.0, spread_price=0.20)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["exit_reason"], "FULL_SL")
        self.assertLess(t["profit"], 0.0)


if __name__ == "__main__":
    unittest.main()
