"""
MT5 Historical Multi-Strategy Backtesting Engine
================================================
Dedicated, institutional-grade historical simulation engine powered directly
by MetaTrader 5 (Exness) historical tick & bar data.

Features:
- Complete isolation: 100% separated from live AutonomousTraderEngine and state.
- Direct multi-year historical data ingestion from Exness MT5 (copy_rates_range).
- Exact mirror of Autonomous Engine settings (all 19 strategies + 5 presets).
- Bar-by-bar execution without lookahead bias.
- Real-world spread, slippage, and contract-size PnL modeling.
- Native author session windows / killzones via SessionManager.
- Decoupled native breakeven modes (qullamaggie_ema_trail, waqar_asim_instant_be, etc.).
- Calibrated SL (1.80 * ATR) and runner geometry (1:1+ to 1:2 TP2) invariants.
- Tracks comprehensive performance metrics including:
    * Net PnL ($) & ROI (%)
    * Win Rate % (Wins, Losses, Breakevens)
    * Profit Factor & Max Drawdown ($ / %)
    * Biggest SL Hit ($)
    * Total SL Hits
    * Backtest Strategy Performance Leaderboard with Dynamic Ranking.
"""

import os
import sys
import math
import json
import time
import logging
import threading
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Any, Optional, Tuple, Callable

import pandas as pd
import numpy as np

from ..strategies.streamer_playbook import MasterStreamerPlaybook
from ..config.preset_loader import get_backtest_default_settings
from ..strategies.micro_scalp_strategies import (
    MICRO_SCALP_KEYS,
    MICRO_SCALP_ELITE_KEYS,
    QUANT_1M_HIGH_WR_KEYS,
    MOMENTUM_1M_SNIPER_KEYS,
    BOOK_1M_SCALPER_KEYS,
    MICRO_SCALP_METADATA,
    check_micro_spread_limit,
    check_micro_volatility_and_tp_gate,
    check_micro_1m_spread_and_vol_gate,
    check_spread_resistant_1m_gate,
)
from ..strategies.swarm_scalp_strategies import SWARM_SCALP_KEYS, SWARM_SCALP_METADATA
from ..engine.session_manager import SessionManager
from ..engine.strategy_daily_lockout import classify_batch_sl_lockout_outcome
from ..engine.htf_confluence import HTFConfluenceChecker
from ..data.economic_calendar import EconomicCalendarManager

AVAILABLE_STRATEGIES: Dict[str, str] = {
    'DEFAULT': 'Institutional Core 5-Pillar Confluence (Trend, Pullback, Candle, RSI, ATR)'
}
for _k, _cls in MasterStreamerPlaybook.STRATEGY_MAP.items():
    AVAILABLE_STRATEGIES[_k] = getattr(_cls, 'NAME', _k)

ALL_PLAYBOOK_STRATEGIES = list(AVAILABLE_STRATEGIES.keys())
MICRO_SCALP_STRATEGIES = list(MICRO_SCALP_KEYS)
MICRO_SCALP_ELITE_STRATEGIES = list(MICRO_SCALP_ELITE_KEYS)
QUANT_1M_HIGH_WR_STRATEGIES = list(QUANT_1M_HIGH_WR_KEYS)
MOMENTUM_1M_SNIPER_STRATEGIES = list(MOMENTUM_1M_SNIPER_KEYS)
STRATEGY_METADATA = {**MICRO_SCALP_METADATA, **SWARM_SCALP_METADATA}

logger = logging.getLogger("MT5BacktestEngine")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')

BACKTEST_STATE_FILE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '.backtest_engine_state.json'))
BACKTEST_SETTINGS_FILE = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '.backtest_engine_settings.json'))

BACKTEST_CAPITAL_PRESETS: Dict[int, Dict[str, Any]] = {
    5: {
        'label': '🌱 $5 Micro Sniper (Ultra-Tight FX Guard)',
        'category': 'Micro ($5 - $30)',
        'initial_balance': 5.0,
        'max_dollar_risk': 1.0,
        'batch_lot_size': 0.01,
        'max_active_batches': 1,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO"],
        'description': "Ultra-micro account: 0.01 lot FX majors only. $1.00 strict risk cap to prevent blowout. No Gold/Crypto (SL too wide for $5). DEFAULT disabled to eliminate chop."
    },
    10: {
        'label': '🌱 $10 Micro Account (Empirical +255% ROI Tested)',
        'category': 'Micro ($5 - $30)',
        'initial_balance': 10.0,
        'max_dollar_risk': 2.0,
        'batch_lot_size': 0.01,
        'max_active_batches': 1,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO"],
        'description': "Empirically verified on MT5: Balance never dropped below $8.40 (100% preserved) and generated +$25.56 (+255.6% ROI). High-precision Forex snipers only. No Gold/Crypto."
    },
    15: {
        'label': '🌱 $15 Micro Account (High-Precision FX Snipers)',
        'category': 'Micro ($5 - $30)',
        'initial_balance': 15.0,
        'max_dollar_risk': 2.50,
        'batch_lot_size': 0.01,
        'max_active_batches': 1,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO"],
        'description': "Micro buffer account: $2.50 risk cap with 0.01 lot FX majors. Strictly no Gold/Silver wicks."
    },
    20: {
        'label': '🌱 $20 Micro Account (High-Precision FX Snipers)',
        'category': 'Micro ($5 - $30)',
        'initial_balance': 20.0,
        'max_dollar_risk': 3.0,
        'batch_lot_size': 0.01,
        'max_active_batches': 2,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO"],
        'description': "Allows up to 2 concurrent batches in liquid Forex majors with $3.00 risk cap."
    },
    30: {
        'label': '🌱 $30 Micro Growth (Dual-Batch FX Snipers)',
        'category': 'Micro ($5 - $30)',
        'initial_balance': 30.0,
        'max_dollar_risk': 4.0,
        'batch_lot_size': 0.01,
        'max_active_batches': 2,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO"],
        'description': "Forex majors and EUR/JPY cross with $4.00 max risk cap."
    },
    50: {
        'label': '📈 $50 Growth Account (Forex Multi-Pair Runners)',
        'category': 'Small Growth ($50 - $250)',
        'initial_balance': 50.0,
        'max_dollar_risk': 3.0,
        'batch_lot_size': 0.01,
        'max_active_batches': 2,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE"],
        'description': "Includes optimized Rayner Teo & Qullamaggie filters with 0.01 lot FX majors and crosses."
    },
    75: {
        'label': '📈 $75 Growth Account (Forex Multi-Pair Runners)',
        'category': 'Small Growth ($50 - $250)',
        'initial_balance': 75.0,
        'max_dollar_risk': 4.0,
        'batch_lot_size': 0.02,
        'max_active_batches': 2,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE"],
        'description': "0.02 lot enables partial banking on TP1 and runner expansion toward TP2."
    },
    100: {
        'label': '📈 $100 Growth Account (Empirical Tested 7-Pair)',
        'category': 'Small Growth ($50 - $250)',
        'initial_balance': 100.0,
        'max_dollar_risk': 5.0,
        'batch_lot_size': 0.02,
        'max_active_batches': 3,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM"],
        'description': "5% risk cap ($5.00) with 0.02 lot batch. Zero blowout risk when DEFAULT chop is excluded."
    },
    150: {
        'label': '📈 $150 Growth Account (Multi-Pair Momentum)',
        'category': 'Small Growth ($50 - $250)',
        'initial_balance': 150.0,
        'max_dollar_risk': 6.0,
        'batch_lot_size': 0.02,
        'max_active_batches': 3,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI"],
        'description': "Expanded FX majors and Yen crosses with Bernd Skorupinski and Waqar Asim."
    },
    200: {
        'label': '📈 $200 Growth Account (Multi-Pair Momentum)',
        'category': 'Small Growth ($50 - $250)',
        'initial_balance': 200.0,
        'max_dollar_risk': 8.0,
        'batch_lot_size': 0.02,
        'max_active_batches': 3,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI"],
        'description': "Solid growth foundation with 4% risk cap ($8.00) and 3 concurrent batches."
    },
    250: {
        'label': '📈 $250 Growth Account (Multi-Pair Momentum)',
        'category': 'Small Growth ($50 - $250)',
        'initial_balance': 250.0,
        'max_dollar_risk': 10.0,
        'batch_lot_size': 0.03,
        'max_active_batches': 3,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC"],
        'description': "0.03 lot batch size allows full 3-target execution (0.01 on TP1 scalp, 0.01 on TP2, 0.01 on TP3 runner)."
    },
    300: {
        'label': '💼 $300 Mid-Tier Portfolio (FX + Safe Gold Entry)',
        'category': 'Medium ($300 - $800)',
        'initial_balance': 300.0,
        'max_dollar_risk': 12.0,
        'batch_lot_size': 0.03,
        'max_active_batches': 3,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY", "XAU/USD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC"],
        'description': "Capital allows safe addition of Gold (XAU/USD) with $12.00 risk cap (4% risk)."
    },
    400: {
        'label': '💼 $400 Mid-Tier Portfolio (FX + Gold Safe Expansion)',
        'category': 'Medium ($300 - $800)',
        'initial_balance': 400.0,
        'max_dollar_risk': 15.0,
        'batch_lot_size': 0.03,
        'max_active_batches': 4,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "EUR/JPY", "GBP/JPY", "XAU/USD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC"],
        'description': "Up to 4 concurrent running batches across Forex majors and Gold with $15.00 risk cap."
    },
    500: {
        'label': '💼 $500 Mid-Tier Portfolio (Institutional Swing + Scalp)',
        'category': 'Medium ($300 - $800)',
        'initial_balance': 500.0,
        'max_dollar_risk': 15.0,
        'batch_lot_size': 0.03,
        'max_active_batches': 4,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC", "BOB_VOLMAN", "AL_BROOKS"],
        'description': "Diversified multi-pair portfolio with 3% risk cap ($15.00) and professional runner scaling."
    },
    800: {
        'label': '💼 $800 Mid-Tier Portfolio (Institutional Swing + Scalp)',
        'category': 'Medium ($300 - $800)',
        'initial_balance': 800.0,
        'max_dollar_risk': 20.0,
        'batch_lot_size': 0.04,
        'max_active_batches': 5,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD"],
        'active_strategies': ["ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC", "BOB_VOLMAN", "AL_BROOKS"],
        'description': "0.04 lot size with $20.00 risk cap (2.5% risk) across 10 asset feeds."
    },
    1000: {
        'label': '🏛️ $1,000 Prop / Large Account (Multi-Asset Diversified)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 1000.0,
        'max_dollar_risk': 20.0,
        'batch_lot_size': 0.05,
        'max_active_batches': 5,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD"],
        'active_strategies': ["DEFAULT", "ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC", "BOB_VOLMAN", "AL_BROOKS", "ROSS_CAMERON"],
        'description': "Standard 2% prop firm risk management ($20 risk cap). Re-enables DEFAULT Institutional Core across multi-pair portfolio."
    },
    1500: {
        'label': '🏛️ $1,500 Prop / Large Account (Multi-Asset Diversified)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 1500.0,
        'max_dollar_risk': 30.0,
        'batch_lot_size': 0.06,
        'max_active_batches': 6,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD"],
        'active_strategies': ["DEFAULT", "ICT", "VIVEK_YADAV", "TRADE_PRO", "NDEMAZEAH_GODLOVE", "TOBY_CRABEL", "ADAM_KHOO", "PAUL_FTMO", "RAYNER_TEO", "KRISTJAN_QULLAMAGGIE", "WAQAR_ASIM", "BERND_SKORUPINSKI", "TAMER_SMC", "BOB_VOLMAN", "AL_BROOKS", "ROSS_CAMERON"],
        'description': "0.06 lot batch with 2.0% risk cap ($30.00) and 6 concurrent batches."
    },
    2000: {
        'label': '🏛️ $2,000 Prop / Large Account (Multi-Asset Diversified)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 2000.0,
        'max_dollar_risk': 40.0,
        'batch_lot_size': 0.08,
        'max_active_batches': 6,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD", "ETH/USD"],
        'active_strategies': list(AVAILABLE_STRATEGIES.keys()),
        'description': "Full 28-strategy coverage across all liquid FX, Metals, and Crypto feeds with 2% risk cap ($40.00)."
    },
    2500: {
        'label': '🏛️ $2,500 Prop / Large Account (Multi-Asset Diversified)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 2500.0,
        'max_dollar_risk': 50.0,
        'batch_lot_size': 0.10,
        'max_active_batches': 7,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD", "ETH/USD"],
        'active_strategies': list(AVAILABLE_STRATEGIES.keys()),
        'description': "0.10 lot batch with 2.0% risk cap ($50.00) and up to 7 concurrent batches."
    },
    3000: {
        'label': '🏛️ $3,000 Prop / Large Account (Multi-Asset Diversified)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 3000.0,
        'max_dollar_risk': 60.0,
        'batch_lot_size': 0.12,
        'max_active_batches': 8,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD", "ETH/USD"],
        'active_strategies': list(AVAILABLE_STRATEGIES.keys()),
        'description': "0.12 lot batch with 2.0% risk cap ($60.00) and institutional macro runners."
    },
    5000: {
        'label': '🏛️ $5,000 Institutional Portfolio (Full Diversified)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 5000.0,
        'max_dollar_risk': 100.0,
        'batch_lot_size': 0.15,
        'max_active_batches': 10,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD", "ETH/USD"],
        'active_strategies': list(AVAILABLE_STRATEGIES.keys()),
        'description': "High-liquidity institutional portfolio: 0.15 lot size, $100 risk cap (2%), 10 concurrent active batches."
    },
    10000: {
        'label': '🏛️ $10,000 Master Institutional Account (1.5% Risk Cap)',
        'category': 'Institutional / Large ($1,000 - $10,000)',
        'initial_balance': 10000.0,
        'max_dollar_risk': 150.0,
        'batch_lot_size': 0.25,
        'max_active_batches': 12,
        'selected_symbols': ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "NZD/USD", "USD/CAD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "XAU/USD", "BTC/USD", "ETH/USD"],
        'active_strategies': list(AVAILABLE_STRATEGIES.keys()),
        'description': "Full institutional hedge fund setup: 1.5% risk cap ($150), 0.25 lot size, 12 concurrent batches."
    }
}


def get_capital_preset(amount: int) -> Optional[Dict[str, Any]]:
    """Returns preset definition for a specific capital level."""
    return BACKTEST_CAPITAL_PRESETS.get(amount)


def apply_capital_preset_to_settings(settings: Dict[str, Any], amount: int) -> Dict[str, Any]:
    """Applies capital preset to settings dictionary without touching live autonomous state."""
    preset = BACKTEST_CAPITAL_PRESETS.get(amount)
    if not preset:
        return settings
    settings['initial_balance'] = float(preset['initial_balance'])
    settings['max_dollar_risk'] = float(preset['max_dollar_risk'])
    settings['batch_lot_size'] = float(preset['batch_lot_size'])
    settings['max_active_batches'] = int(preset['max_active_batches'])
    settings['selected_symbols'] = list(preset['selected_symbols'])
    settings['active_strategies'] = list(preset['active_strategies'])
    settings['breakeven_mode'] = 'smart_breathing_be'
    settings['htf_filter_enabled'] = True
    settings['smart_solution_enabled'] = True
    settings['news_filter_enabled'] = True
    settings['current_capital_preset'] = amount
    return settings


MT5_TF_LOOKUP = {
    '1m': 1,       # TIMEFRAME_M1
    '3m': 3,       # TIMEFRAME_M3
    '5m': 5,       # TIMEFRAME_M5
    '15m': 15,     # TIMEFRAME_M15
    '30m': 30,     # TIMEFRAME_M30
    '1h': 16385,   # TIMEFRAME_H1
    '4h': 16388,   # TIMEFRAME_H4
    'Daily': 16408, # TIMEFRAME_D1
    '1d': 16408
}


class MT5BacktestEngine:
    """
    Dedicated Backtesting Engine that executes historical multi-strategy
    simulations directly using Exness MT5 data.
    """
    _instance: Optional['MT5BacktestEngine'] = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super(MT5BacktestEngine, cls).__new__(cls)
            cls._instance._is_running = False
            cls._instance._stop_requested = threading.Event()
            cls._instance._thread = None
            cls._instance._live_stats = {}
            cls._instance.settings = {}
            cls._instance._initialized = True
        return cls._instance

    def __init__(self):
        pass

    @property
    def is_running(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        return self._is_running

    def stop(self):
        """Signals the running simulation to halt cleanly."""
        logger.info("MT5BacktestEngine: STOP signal received.")
        self._stop_requested.set()
        self._is_running = False

    def get_live_stats(self) -> Dict[str, Any]:
        """Returns the most recent live simulation stats snapshot."""
        return dict(self._live_stats)

    def start_backtest(self, settings: Optional[Dict[str, Any]] = None):
        """Spawns the backtest simulation in an isolated background thread."""
        if self.is_running:
            logger.warning("MT5BacktestEngine: Simulation is already actively running.")
            return

        self._stop_requested.clear()
        self._is_running = True

        cfg = settings or self.load_settings()
        self.settings = cfg
        d_from_str = cfg.get('date_from', '')
        d_to_str = cfg.get('date_to', '')
        init_bal = float(cfg.get('initial_balance', 10000.0))

        self._live_stats = {
            'status': 'RUNNING',
            'current_bar': 0,
            'total_bars': 1,
            'progress_pct': 0.05,
            'msg': 'Connecting to Exness MT5 and downloading historical price feeds...',
            'date_from': d_from_str,
            'date_to': d_to_str,
            'cur_time': d_from_str,
            'balance': init_bal,
            'equity': init_bal,
            'net_pnl': 0.0,
            'roi_pct': 0.0,
            'total_trades': 0,
            'completed_trades': 0,
            'open_trades': 0,
            'wins': 0,
            'losses': 0,
            'breakevens': 0,
            'win_rate': 0.0,
            'strategy_counts': {},
            'open_preview': [],
            'recent_closed': []
        }

        def _worker():
            def _progress(pct, msg, stats=None):
                if stats:
                    stats['progress_pct'] = pct
                    stats['msg'] = msg
                    stats['date_from'] = d_from_str
                    stats['date_to'] = d_to_str
                    self._live_stats.update(stats)
                else:
                    self._live_stats['progress_pct'] = pct
                    self._live_stats['msg'] = msg

            try:
                self.run_backtest(cfg, progress_callback=_progress)
            except Exception as e:
                logger.exception(f"Error in backtest worker thread: {e}")
                self._live_stats['status'] = 'ERROR'
                self._live_stats['msg'] = f"Simulation Error: {e}"
            finally:
                self._is_running = False

        self._thread = threading.Thread(target=_worker, daemon=True, name="MT5BacktestWorkerThread")
        self._thread.start()

    @staticmethod
    def load_settings() -> Dict[str, Any]:
        """Load backtester settings with default fallbacks from config/default_engine_presets.json."""
        default_settings = get_backtest_default_settings()

        if os.path.exists(BACKTEST_SETTINGS_FILE):
            try:
                with open(BACKTEST_SETTINGS_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    default_settings.update(data)
            except Exception as e:
                logger.error(f"Error loading backtest settings: {e}")

        return default_settings

    @classmethod
    def reset_to_default_settings(cls) -> Dict[str, Any]:
        """Reset Backtesting Engine settings to config/default_engine_presets.json without touching trade/result state."""
        defaults = get_backtest_default_settings()
        cls.save_settings(defaults)
        return defaults

    @staticmethod
    def save_settings(settings: Dict[str, Any]):
        """Persist backtester settings."""
        try:
            tmp = BACKTEST_SETTINGS_FILE + ".tmp"
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(settings, f, indent=2)
            os.replace(tmp, BACKTEST_SETTINGS_FILE)
        except Exception as e:
            logger.error(f"Error saving backtest settings: {e}")

    @classmethod
    def load_state(cls) -> Dict[str, Any]:
        """Load backtest state and latest results from disk."""
        data = cls.load_latest_results()
        if not data:
            return {'last_results': {}}
        if 'last_results' in data:
            return data
        return {'last_results': data}

    @classmethod
    def save_state(cls, state: Dict[str, Any]):
        """Persist backtest state to disk."""
        cls.save_results(state)

    @staticmethod
    def load_latest_results() -> Optional[Dict[str, Any]]:
        """Load the most recent backtest results from disk."""
        if os.path.exists(BACKTEST_STATE_FILE):
            try:
                with open(BACKTEST_STATE_FILE, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Error loading backtest results: {e}")
        return None

    @staticmethod
    def save_results(results: Dict[str, Any]):
        """Persist backtest results to disk."""
        try:
            tmp = BACKTEST_STATE_FILE + ".tmp"
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(results, f, indent=2, default=str)
            os.replace(tmp, BACKTEST_STATE_FILE)
        except Exception as e:
            logger.error(f"Error saving backtest results: {e}")

    @staticmethod
    def compute_contract_size(symbol: str) -> float:
        """Determines dollar multiplier per lot per unit price move."""
        sym = str(symbol).upper().replace("/", "").replace("_", "")
        if 'XAU' in sym or 'GOLD' in sym:
            return 100.0   # 100 oz per standard lot
        elif 'XAG' in sym or 'SILVER' in sym:
            return 5000.0  # 5,000 oz per lot
        elif 'BTC' in sym or 'ETH' in sym or any(k in sym for k in ['US30', 'USTEC', 'NAS100', 'US100', 'DJ30']):
            return 1.0     # 1 coin / 1 index contract per lot
        elif any(c in sym for c in ['EUR', 'GBP', 'AUD', 'NZD', 'CAD', 'CHF', 'USD']):
            return 100000.0 # 100k standard forex lot
        return 100.0

    @staticmethod
    def compute_symbol_vol_min(symbol: str) -> float:
        """Determines minimum broker lot size for symbol (e.g. 0.10 for ETH, 0.05 for Index CFDs, 0.01 for others)."""
        sym = str(symbol).upper().replace("/", "").replace("_", "")
        if 'ETH' in sym:
            return 0.10
        if any(k in sym for k in ['US30', 'USTEC', 'NAS100', 'US100', 'DJ30']):
            return 0.05
        return 0.01

    @staticmethod
    def get_symbol_spread(sym: str, spread_maps: Optional[Dict[str, float]] = None) -> float:
        """
        Retrieves real broker spread or calibrated asset-class spread.
        Enforces institutional market geometry:
        - BUY entries executed at Ask = Close + Spread; exits at Bid = Low/High.
        - SELL entries executed at Bid = Close; exits at Ask = High/Low + Spread.
        """
        if spread_maps and sym in spread_maps and float(spread_maps[sym]) > 0:
            return float(spread_maps[sym])
        sym_u = sym.upper()
        if 'BTC' in sym_u:
            return 18.0
        elif 'ETH' in sym_u:
            return 1.50
        elif 'SOL' in sym_u:
            return 0.15
        elif 'XAU' in sym_u or 'GOLD' in sym_u:
            return 0.25 # 25 cents spread on Gold
        elif 'XAG' in sym_u or 'SILVER' in sym_u:
            return 0.03
        elif 'JPY' in sym_u:
            return 0.018 # ~1.8 pips on JPY pairs
        else:
            return 0.00015 # ~1.5 pips on Forex majors

    @staticmethod
    def compute_slippage_distance(symbol: str, slippage_pips: float = 0.5, candle_range: float = 0.0, atr: float = 0.0) -> float:
        """
        Computes price distance corresponding to execution slippage.
        Includes dynamic volatility scaling when candle_range > atr (violent momentum bars).
        """
        if slippage_pips <= 0:
            return 0.0
        sym_u = str(symbol).upper()
        if 'BTC' in sym_u:
            base = slippage_pips * 5.0
        elif 'ETH' in sym_u:
            base = slippage_pips * 0.50
        elif 'XAU' in sym_u or 'GOLD' in sym_u:
            base = slippage_pips * 0.05
        elif 'JPY' in sym_u:
            base = slippage_pips * 0.01
        else:
            base = slippage_pips * 0.0001

        if atr > 0 and candle_range > 0:
            vol_factor = min(max(candle_range / atr, 0.75), 3.0)
            return base * vol_factor
        return base

    @staticmethod
    def compute_choppiness_index(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> float:
        """
        Computes Dreiss Choppiness Index (CI).
        Values > 61.8 indicate high consolidation/chop (high false breakout rate).
        Values < 38.2 indicate strong directional trending market.
        """
        if len(highs) < period + 1:
            return 50.0
        h_slice = highs[-period:]
        l_slice = lows[-period:]
        c_prev = closes[-period - 1:-1]

        tr1 = h_slice - l_slice
        tr2 = np.abs(h_slice - c_prev)
        tr3 = np.abs(l_slice - c_prev)
        tr = np.maximum(tr1, np.maximum(tr2, tr3))
        sum_tr = np.sum(tr)

        max_h = np.max(h_slice)
        min_l = np.min(l_slice)
        denom = max_h - min_l
        if denom <= 0 or sum_tr <= 0:
            return 50.0
        ci = 100.0 * (np.log10(sum_tr / denom) / np.log10(period))
        return float(ci)

    @staticmethod
    def compute_swap_fee(entry_time_str: str, close_time_str: str, lots: float, symbol: str) -> float:
        """
        Calculates realistic overnight rollover financing for positions held across 00:00 UTC.
        Standard raw/ECN swap is approximately -$1.80 per standard lot per night.
        """
        if not entry_time_str or not close_time_str or lots <= 0:
            return 0.0
        try:
            e_dt = datetime.fromisoformat(str(entry_time_str).replace('Z', '+00:00'))
            c_dt = datetime.fromisoformat(str(close_time_str).replace('Z', '+00:00'))
            days_held = (c_dt.date() - e_dt.date()).days
            if days_held <= 0:
                return 0.0
            swap_rate = 1.80
            return round(days_held * swap_rate * lots, 2)
        except Exception:
            return 0.0

    @staticmethod
    def convert_delta_to_usd(
        delta_p: float,
        symbol: str,
        cur_price: float,
        contract_size: float,
        lots: float,
        latest_prices: Optional[Dict[str, float]] = None
    ) -> float:
        """
        Converts price delta * lots * contract_size into USD dollars accurately
        handling USD quote pairs, USD base pairs (USD/JPY, USD/CHF, USD/CAD), and cross pairs.
        """
        if lots <= 0 or contract_size <= 0:
            return 0.0
        raw_val = delta_p * lots * contract_size
        sym_clean = str(symbol).upper().replace('_', '/')
        parts = sym_clean.split('/')
        base = parts[0] if len(parts) == 2 else sym_clean[:3]
        quote = parts[1] if len(parts) == 2 else sym_clean[3:]

        # 1. Quoted in USD
        if quote in ('USD', 'USDT', 'USDC') or any(k in sym_clean for k in ['XAU', 'BTC', 'ETH', 'SOL', 'GOLD', 'SILVER', 'US30', 'USTEC', 'NAS100', 'US100', 'DJ30']):
            return raw_val

        # 2. USD Base Pairs (USD/JPY, USD/CHF, USD/CAD) -> divide by exchange rate
        if base == 'USD' and cur_price > 0:
            return raw_val / cur_price

        # 3. Cross pairs
        if latest_prices is None:
            latest_prices = {}

        if quote == 'JPY':
            usd_jpy = latest_prices.get('USD/JPY') or latest_prices.get('USDJPY') or (cur_price if 'JPY' in base else 150.0)
            return raw_val / max(usd_jpy, 1.0)
        elif quote == 'CHF':
            usd_chf = latest_prices.get('USD/CHF') or latest_prices.get('USDCHF') or 0.88
            return raw_val / max(usd_chf, 0.1)
        elif quote == 'CAD':
            usd_cad = latest_prices.get('USD/CAD') or latest_prices.get('USDCAD') or 1.35
            return raw_val / max(usd_cad, 0.1)
        elif quote == 'GBP':
            gbp_usd = latest_prices.get('GBP/USD') or latest_prices.get('GBPUSD') or 1.28
            return raw_val * gbp_usd
        elif quote == 'AUD':
            aud_usd = latest_prices.get('AUD/USD') or latest_prices.get('AUDUSD') or 0.66
            return raw_val * aud_usd
        elif quote == 'NZD':
            nzd_usd = latest_prices.get('NZD/USD') or latest_prices.get('NZDUSD') or 0.60
            return raw_val * nzd_usd

        if cur_price > 0 and base == 'USD':
            return raw_val / cur_price
        return raw_val

    @staticmethod
    def compute_batch_lot_split(batch_lot_size: float, vol_min: float = 0.01, vol_step: float = 0.01, booking_pcts: Optional[Tuple[float, float, float]] = None) -> Tuple[float, float, float]:
        """
        Exact institutional lot allocation matching Autonomous MT5 Executor:
        - Supports dynamic custom volume booking allocations (default: 65% TP1, 20% TP2, 15% TP3)
        - Respects broker minimum volume (vol_min) and step (vol_step).
        """
        p1_pct, p2_pct, p3_pct = booking_pcts if booking_pcts else (65.0, 20.0, 15.0)
        norm_sum = (p1_pct + p2_pct + p3_pct) if (p1_pct + p2_pct + p3_pct) > 0 else 100.0
        norm_p1 = max(0.0, p1_pct) / norm_sum
        norm_p2 = max(0.0, p2_pct) / norm_sum
        norm_p3 = max(0.0, p3_pct) / norm_sum

        total_lots = max(vol_min, round(round(batch_lot_size / vol_step) * vol_step, 4))
        # Single-target 100% allocation modes
        if norm_p1 >= 0.999 and norm_p2 <= 0.001 and norm_p3 <= 0.001:
            return round(total_lots, 4), 0.0, 0.0
        if norm_p2 >= 0.999 and norm_p1 <= 0.001 and norm_p3 <= 0.001:
            return 0.0, round(total_lots, 4), 0.0
        if norm_p3 >= 0.999 and norm_p1 <= 0.001 and norm_p2 <= 0.001:
            return 0.0, 0.0, round(total_lots, 4)

        if abs(total_lots - round(vol_min, 4)) < 1e-5 or total_lots < round(2 * vol_min, 4):
            if norm_p1 >= norm_p2 and norm_p1 >= norm_p3:
                return round(total_lots, 4), 0.0, 0.0
            elif norm_p2 >= norm_p3:
                return 0.0, round(total_lots, 4), 0.0
            else:
                return 0.0, 0.0, round(total_lots, 4)

        if abs(total_lots - round(2 * vol_min, 4)) < 1e-5:
            if norm_p1 <= 0.001:
                return 0.0, round(vol_min, 4), round(vol_min, 4)
            elif norm_p2 <= 0.001:
                return round(vol_min, 4), 0.0, round(vol_min, 4)
            else:
                return round(vol_min, 4), round(vol_min, 4), 0.0

        if abs(total_lots - round(3 * vol_min, 4)) < 1e-5:
            if norm_p1 <= 0.001:
                if norm_p2 >= 0.55:
                    return 0.0, round(2 * vol_min, 4), round(vol_min, 4)
                return 0.0, round(vol_min, 4), round(2 * vol_min, 4)
            if norm_p2 <= 0.001:
                if norm_p1 >= 0.55:
                    return round(2 * vol_min, 4), 0.0, round(vol_min, 4)
                return round(vol_min, 4), 0.0, round(2 * vol_min, 4)
            if norm_p3 < 0.15:
                if norm_p2 >= 0.55:
                    return round(vol_min, 4), round(2 * vol_min, 4), 0.0
                return round(2 * vol_min, 4), round(vol_min, 4), 0.0
            return round(vol_min, 4), round(vol_min, 4), round(vol_min, 4)

        # total_lots > 3 * vol_min: proportional step allocation respecting 0% TPs
        total_steps = int(round(total_lots / vol_step))
        min_step = max(1, int(round(vol_min / vol_step)))

        if norm_p1 <= 0.001:
            lot1 = 0.0
        else:
            other_active = (1 if norm_p2 > 0.001 else 0) + (1 if norm_p3 > 0.001 else 0)
            max_steps1 = max(min_step, total_steps - other_active * min_step)
            raw_steps1 = int(round(total_steps * norm_p1))
            steps1 = max(min_step, min(max_steps1, raw_steps1))
            lot1 = round(steps1 * vol_step, 4)

        remaining = round(total_lots - lot1, 4)
        rem_steps = max(0, int(round(remaining / vol_step)))
        if rem_steps == 0:
            return lot1, 0.0, 0.0

        if norm_p3 <= 0.001:
            lot2 = remaining
            lot3 = 0.0
        elif norm_p2 <= 0.001:
            lot2 = 0.0
            lot3 = remaining
        else:
            p2_of_rem = norm_p2 / (norm_p2 + norm_p3) if (norm_p2 + norm_p3) > 0 else 0.60
            max_steps2 = max(min_step, rem_steps - min_step)
            raw_steps2 = int(round(rem_steps * p2_of_rem))
            steps2 = max(min_step, min(max_steps2, raw_steps2))
            lot2 = round(steps2 * vol_step, 4)
            lot3 = round(remaining - lot2, 4)

        return round(lot1, 4), round(lot2, 4), round(lot3, 4)

    @classmethod
    def fetch_mt5_data(
        cls,
        symbol: str,
        timeframe: str,
        date_from: datetime,
        date_to: datetime
    ) -> Tuple[Optional[pd.DataFrame], Optional[str], Optional[float]]:
        """
        Fetches historical OHLCV data directly from MetaTrader 5 terminal.
        Returns: (df, broker_symbol, spread_points)
        """
        try:
            import MetaTrader5 as mt5
            if not mt5.initialize():
                return None, None, None

            from ..data.forex_feeds import MT5ExnessProvider
            ex_provider = MT5ExnessProvider()
            broker_sym = ex_provider.get_exness_symbol(symbol)
            if not broker_sym:
                return None, None, None

            if date_from is not None and getattr(date_from, 'tzinfo', None) is None:
                date_from = date_from.replace(tzinfo=timezone.utc)
            if date_to is not None and getattr(date_to, 'tzinfo', None) is None:
                date_to = date_to.replace(tzinfo=timezone.utc)

            tf_code = MT5_TF_LOOKUP.get(timeframe, 16385)
            chunk_days = 14 if str(timeframe).lower().strip() in ('1m', '3m') else 90
            if (date_to - date_from) > timedelta(days=chunk_days):
                all_chunks = []
                cur_dt = date_from
                while cur_dt < date_to:
                    nxt_dt = min(cur_dt + timedelta(days=chunk_days), date_to)
                    chunk_rates = mt5.copy_rates_range(broker_sym, tf_code, cur_dt, nxt_dt)
                    if chunk_rates is not None and len(chunk_rates) > 0:
                        all_chunks.append(pd.DataFrame(chunk_rates))
                    cur_dt = nxt_dt
                if all_chunks:
                    rates_df = pd.concat(all_chunks, ignore_index=True).drop_duplicates(subset=['time']).sort_values('time')
                    rates = rates_df.to_records(index=False)
                else:
                    rates = mt5.copy_rates_range(broker_sym, tf_code, date_from, date_to)
            else:
                rates = mt5.copy_rates_range(broker_sym, tf_code, date_from, date_to)

            if rates is None or len(rates) == 0:
                # Fallback to copy_rates_from_pos if date range is very far back (up to max broker depth)
                rates = mt5.copy_rates_from_pos(broker_sym, tf_code, 0, 80000)
                if rates is None or len(rates) == 0:
                    return None, broker_sym, None

            s_info = mt5.symbol_info(broker_sym)
            spread_val = getattr(s_info, 'spread', 0) if s_info else 0
            point_val = getattr(s_info, 'point', 0.0001) if s_info else 0.0001

            df = pd.DataFrame(rates)
            df['timestamp'] = pd.to_datetime(df['time'], unit='s', utc=True)
            # Filter within date range
            df = df[(df['timestamp'] >= date_from) & (df['timestamp'] <= date_to)]
            if len(df) == 0:
                return None, broker_sym, None
            df = df.rename(columns={'tick_volume': 'volume'})
            if 'spread' in df.columns:
                df['spread_price'] = df['spread'].astype(float) * point_val
            else:
                df['spread_price'] = float(spread_val) * point_val
            df = df[['timestamp', 'open', 'high', 'low', 'close', 'volume', 'spread', 'spread_price']].copy()
            df = df.sort_values('timestamp').reset_index(drop=True)

            # Compute ATR(14)
            high_low = df['high'] - df['low']
            high_close = (df['high'] - df['close'].shift()).abs()
            low_close = (df['low'] - df['close'].shift()).abs()
            tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
            df['atr'] = tr.rolling(window=14, min_periods=1).mean()
            df['atr'] = df['atr'].bfill().fillna(df['close'] * 0.002)

            return df, broker_sym, spread_val * point_val
        except Exception as e:
            logger.error(f"Error fetching MT5 data for {symbol} ({timeframe}): {e}")
            return None, None, None

    @classmethod
    def probe_mt5_earliest_timestamp(cls, symbol: str, timeframe: str) -> Optional[datetime]:
        """Probe the earliest cached historical bar timestamp on the local MT5 terminal."""
        try:
            import MetaTrader5 as mt5
            if not mt5.initialize():
                return None
            from ..data.forex_feeds import MT5ExnessProvider
            broker_sym = MT5ExnessProvider().get_exness_symbol(symbol)
            if not broker_sym:
                return None
            tf_code = MT5_TF_LOOKUP.get(timeframe, 16385)
            probe_start = datetime(2020, 1, 1, tzinfo=timezone.utc)
            probe_end = datetime(2020, 1, 2, tzinfo=timezone.utc)
            rates = mt5.copy_rates_range(broker_sym, tf_code, probe_start, probe_end)
            if rates is not None and len(rates) > 0:
                return pd.to_datetime(int(rates[0]['time']), unit='s', utc=True).to_pydatetime()
            rates_pos = mt5.copy_rates_from_pos(broker_sym, tf_code, 0, 80000)
            if rates_pos is not None and len(rates_pos) > 0:
                return pd.to_datetime(int(rates_pos[0]['time']), unit='s', utc=True).to_pydatetime()
        except Exception:
            pass
        return None

    def run_backtest(
        self,
        settings: Optional[Dict[str, Any]] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None
    ) -> Dict[str, Any]:
        """
        Executes a complete historical backtest across all selected symbols,
        timeframes, and strategies.
        """
        self._is_running = True
        cfg = settings or self.load_settings()
        self.settings = cfg

        symbols = list(cfg.get('selected_symbols', ["BTC/USD", "EUR/USD", "XAU/USD"]))
        timeframes = list(cfg.get('timeframes', ["15m", "1h"]))
        strategies = list(cfg.get('active_strategies', ALL_PLAYBOOK_STRATEGIES))
        orig_symbols_for_wl = list(symbols)
        orig_tfs_for_wl = [str(t).lower().strip() for t in timeframes]
        isolated_news_sniper_enabled = bool(cfg.get('isolated_news_sniper_enabled', False))
        date_from_str = cfg.get('date_from')
        date_to_str = cfg.get('date_to')
        initial_balance = float(cfg.get('initial_balance', 10000.0))
        batch_lot_size = float(cfg.get('batch_lot_size', 0.03))
        max_active_batches = int(cfg.get('max_active_batches', 5))
        max_micro_concurrent = int(cfg.get('max_micro_concurrent', 2))
        worst_case_sl_first = bool(cfg.get('worst_case_sl_first', False))
        max_dollar_risk = float(cfg.get('max_dollar_risk', 50.0))
        min_pillars = int(cfg.get('min_pillars_required', 5))
        target_trades_per_symbol = int(cfg.get('target_trades_per_symbol', 0))
        scan_delay_mins = float(cfg.get('scan_delay_mins', 3.0))
        allow_same_tf = bool(cfg.get('allow_same_tf_trades', False))
        allow_diff_strat = bool(cfg.get('allow_diff_strat_same_tf', True))
        breakeven_mode = str(cfg.get('breakeven_mode', 'tight')).lower()
        allowed_sessions = cfg.get('active_sessions', ["London Session", "New York Session", "24/7 (Any Session)"])
        htf_filter_enabled = bool(cfg.get('htf_filter_enabled', True))
        smart_solution_enabled = bool(cfg.get('smart_solution_enabled', True))
        news_filter_enabled = bool(cfg.get('news_filter_enabled', True))
        comm_per_lot = float(cfg.get('commission_per_lot', 6.0))
        commission_by_symbol = cfg.get('commission_by_symbol') or {}
        strategy_symbol_whitelist = cfg.get('strategy_symbol_whitelist') or {}
        from ..config.preset_loader import detect_preset_overrides as _detect_preset_overrides
        _ov_meta_bt = _detect_preset_overrides(cfg)
        raw_pair_wl = _ov_meta_bt['effective_whitelist']
        strategy_pair_whitelist: Dict[str, set] = {}
        for _wsk, _wpairs in raw_pair_wl.items():
            _norm_set = set()
            for _wp in (_wpairs or []):
                if isinstance(_wp, (list, tuple)) and len(_wp) >= 2:
                    _wsym = str(_wp[0]).strip()
                    _wtf = str(_wp[1]).lower().strip()
                    _norm_set.add((_wsym, _wtf))
                    _norm_set.add((_wsym.upper().replace('/', ''), _wtf))
            strategy_pair_whitelist[str(_wsk)] = _norm_set
        if isolated_news_sniper_enabled:
            _sn_key = "NEWS_POST_T1M_PULLBACK_SNIPER"
            _need_btc = not any(str(s).upper().replace('/', '') == 'BTCUSD' for s in symbols)
            _need_1m = '1m' not in orig_tfs_for_wl
            if _need_btc or _need_1m:
                # Prevent user's regular strategies from leaking onto the injected BTC/USD 1m sniper feed
                for _us in list(strategies):
                    if _us != _sn_key and _us not in strategy_pair_whitelist:
                        _u_set = set()
                        for _osym in orig_symbols_for_wl:
                            for _otf in orig_tfs_for_wl:
                                _u_set.add((str(_osym).strip(), _otf))
                                _u_set.add((str(_osym).upper().replace('/', ''), _otf))
                        strategy_pair_whitelist[_us] = _u_set
            if _need_btc:
                symbols.append("BTC/USD")
            if _need_1m:
                timeframes.append("1m")
            if _sn_key not in strategies:
                strategies.append(_sn_key)
            strategy_pair_whitelist[_sn_key] = {("BTC/USD", "1m"), ("BTCUSD", "1m")}
        symbol_strategy_overrides = cfg.get('symbol_strategy_overrides') or {}
        risk_pct_by_strategy = cfg.get('risk_pct_by_strategy') or {}
        dynamic_risk_pct = float(cfg.get('dynamic_risk_pct', 0.0) or 0.0)
        enforce_daily_cb_all = bool(cfg.get('enforce_daily_cb_all_strategies', False))
        raw_max_consec_sl_day = cfg.get('max_consecutive_sl_per_strategy_day', 3)
        max_consec_sl_strat_day = int(raw_max_consec_sl_day if raw_max_consec_sl_day is not None else 3)
        max_open_per_symbol = int(cfg.get('max_open_per_symbol', 0) or 0)
        initial_ref_prices = cfg.get('initial_ref_prices') or {}
        ref_price_feeds = cfg.get('ref_price_feeds') or {}
        slippage_pips = float(cfg.get('slippage_pips', 0.5))
        enable_swaps = bool(cfg.get('enable_swaps', True))
        regime_filter_enabled = bool(cfg.get('regime_filter_enabled', True))
        if smart_solution_enabled:
            breakeven_mode = 'smart_breathing_be'
        econ_manager = EconomicCalendarManager() if (news_filter_enabled or isolated_news_sniper_enabled) else None

        # Parse date range
        now_dt = datetime.now(timezone.utc)
        try:
            d_from = datetime.fromisoformat(date_from_str).replace(tzinfo=timezone.utc) if date_from_str else (now_dt - timedelta(days=180))
        except Exception:
            d_from = now_dt - timedelta(days=180)

        try:
            d_to = datetime.fromisoformat(date_to_str).replace(tzinfo=timezone.utc) if date_to_str else now_dt
        except Exception:
            d_to = now_dt

        if progress_callback:
            progress_callback(0.05, "Connecting to Exness MT5 and downloading historical price feeds...")

        # 1. Ingest Data for all symbols and timeframes
        data_warnings: List[Dict[str, Any]] = []
        preloaded_feeds = cfg.get('preloaded_feeds')
        if preloaded_feeds:
            data_feeds = preloaded_feeds.get('data_feeds', {})
            broker_symbols = preloaded_feeds.get('broker_symbols', {})
            spread_maps = preloaded_feeds.get('spread_maps', {})
        else:
            data_feeds: Dict[str, Dict[str, pd.DataFrame]] = {}
            broker_symbols: Dict[str, str] = {}
            spread_maps: Dict[str, float] = {}

            def _targeted_strats_for_pair(_sym: str, _tf: str) -> List[str]:
                _tf_l = str(_tf).lower().strip()
                _sym_c = _sym.upper().replace('/', '')
                matched = []
                for _sk in strategies:
                    if _sk in strategy_pair_whitelist:
                        _wl = strategy_pair_whitelist[_sk]
                        if (_sym, _tf_l) in _wl or (_sym_c, _tf_l) in _wl:
                            matched.append(_sk)
                    elif _sk in BOOK_1M_SCALPER_KEYS:
                        if _tf_l == '1m':
                            matched.append(_sk)
                    else:
                        matched.append(_sk)
                return matched

            total_pairs = len(symbols)
            for p_idx, sym in enumerate(symbols):
                if self._stop_requested.is_set():
                    logger.info("Backtest halted by user during data ingestion.")
                    self._is_running = False
                    return {}

                data_feeds[sym] = {}
                for tf in timeframes:
                    df, broker_sym, sp_val = self.fetch_mt5_data(sym, tf, d_from, d_to)
                    tf_l = str(tf).lower().strip()
                    targeted = _targeted_strats_for_pair(sym, tf_l)
                    if df is not None and len(df) >= 30:
                        df.attrs['symbol'] = sym
                        data_feeds[sym][tf] = df
                        if broker_sym:
                            broker_symbols[sym] = broker_sym
                        if sp_val:
                            spread_maps[sym] = sp_val
                        if tf_l in ('1m', '3m') and targeted:
                            first_bar_dt = pd.to_datetime(df['timestamp'].iloc[0], utc=True).to_pydatetime()
                            if first_bar_dt > (d_from + timedelta(days=3)):
                                earliest_str = first_bar_dt.strftime("%Y-%m-%d %H:%M UTC")
                                msg = (
                                    f"{sym} ({tf}): Requested {d_from.strftime('%Y-%m-%d')} -> {d_to.strftime('%Y-%m-%d')}, "
                                    f"but Exness MT5 {tf} history starts at {earliest_str} ({len(df):,} bars loaded). "
                                    f"Earlier dates had 0 {tf} bars for {', '.join(targeted)}."
                                )
                                logger.warning(f"⚠️ {msg}")
                                data_warnings.append({
                                    'symbol': sym, 'timeframe': tf,
                                    'requested_from': d_from.strftime('%Y-%m-%d'),
                                    'requested_to': d_to.strftime('%Y-%m-%d'),
                                    'earliest_available_utc': earliest_str,
                                    'bars_returned': int(len(df)),
                                    'affected_strategies': targeted,
                                    'message': msg,
                                })
                    elif targeted:
                        bars_cnt = 0 if df is None else len(df)
                        earliest_dt = self.probe_mt5_earliest_timestamp(sym, tf)
                        earliest_str = earliest_dt.strftime("%Y-%m-%d %H:%M UTC") if earliest_dt else "Unavailable on MT5"
                        msg = (
                            f"{sym} ({tf}): 0 usable bars in {d_from.strftime('%Y-%m-%d')} -> {d_to.strftime('%Y-%m-%d')} "
                            f"(MT5 retains {tf} history starting {earliest_str}). Strategies affected: {', '.join(targeted)} — select a recent window (last 45-55 days) to backtest {tf}."
                        )
                        logger.warning(f"⚠️ {msg}")
                        data_warnings.append({
                            'symbol': sym, 'timeframe': tf,
                            'requested_from': d_from.strftime('%Y-%m-%d'),
                            'requested_to': d_to.strftime('%Y-%m-%d'),
                            'earliest_available_utc': earliest_str,
                            'bars_returned': int(bars_cnt),
                            'affected_strategies': targeted,
                            'message': msg,
                        })

                # Auto-fetch/resample auxiliary HTF feeds (5m, 15m, 1h) with 7-day warmup lookback when 1m strategies are active without preloaded HTFs
                if '1m' in data_feeds[sym] and any(sk in MICRO_SCALP_KEYS or sk in BOOK_1M_SCALPER_KEYS for sk in strategies):
                    d1_ref = data_feeds[sym]['1m']
                    aux_d_from = d_from - timedelta(days=7)
                    for aux_tf, res_rule in (('5m', '5min'), ('15m', '15min'), ('1h', '1h')):
                        if aux_tf not in data_feeds[sym]:
                            aux_df, _, _ = self.fetch_mt5_data(sym, aux_tf, aux_d_from, d_to)
                            if aux_df is None or len(aux_df) < 30:
                                try:
                                    _tmp = d1_ref.copy()
                                    _tmp['timestamp'] = pd.to_datetime(_tmp['timestamp'], utc=True)
                                    _agg = {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last'}
                                    if 'volume' in _tmp.columns:
                                        _agg['volume'] = 'sum'
                                    aux_df = _tmp.set_index('timestamp').sort_index().resample(
                                        res_rule, label='left', closed='left'
                                    ).agg(_agg).dropna(subset=['close']).reset_index()
                                except Exception:
                                    aux_df = None
                            if aux_df is not None and len(aux_df) >= 20:
                                aux_df.attrs['symbol'] = sym
                                data_feeds[sym][aux_tf] = aux_df

                # Auto-fetch/resample 1h HTF feed when intraday Swarm, B2, or micro-scalp strategies run without preloaded 1h data
                if '1h' not in data_feeds[sym] and any(t in data_feeds[sym] for t in ('1m', '3m', '5m', '15m', '30m')):
                    if any(sk in MICRO_SCALP_KEYS or str(sk).startswith('SWARM_') or sk == 'B2_HTF_TREND_MICRO_PULLBACK' for sk in strategies):
                        _needs_long_1h = ('B2_HTF_TREND_MICRO_PULLBACK' in strategies)
                        aux_d_from_1h = d_from - timedelta(days=45 if _needs_long_1h else 7)
                        aux_1h, _, _ = self.fetch_mt5_data(sym, '1h', aux_d_from_1h, d_to)
                        if aux_1h is None or len(aux_1h) < 55:
                            try:
                                _src_tf = next(t for t in ('30m', '15m', '5m', '3m', '1m') if t in data_feeds[sym])
                                _tmp = data_feeds[sym][_src_tf].copy()
                                _tmp['timestamp'] = pd.to_datetime(_tmp['timestamp'], utc=True)
                                _agg = {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last'}
                                if 'volume' in _tmp.columns:
                                    _agg['volume'] = 'sum'
                                aux_1h = _tmp.set_index('timestamp').sort_index().resample(
                                    '1h', label='left', closed='left'
                                ).agg(_agg).dropna(subset=['close']).reset_index()
                            except Exception:
                                aux_1h = None
                        if aux_1h is not None and len(aux_1h) >= 52:
                            aux_1h.attrs['symbol'] = sym
                            data_feeds[sym]['1h'] = aux_1h

                # Auto-resample 4h & 1d HTF feeds from 1h (zero extra disk downloads!) when B2 runs on 30m/1h/4h
                if '4h' not in data_feeds[sym] and '1h' in data_feeds[sym] and 'B2_HTF_TREND_MICRO_PULLBACK' in strategies:
                    try:
                        _tmp4 = data_feeds[sym]['1h'].copy()
                        _tmp4['timestamp'] = pd.to_datetime(_tmp4['timestamp'], utc=True)
                        _agg4 = {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last'}
                        if 'volume' in _tmp4.columns:
                            _agg4['volume'] = 'sum'
                        if 'spread_price' in _tmp4.columns:
                            _agg4['spread_price'] = 'median'
                        aux_4h = _tmp4.set_index('timestamp').sort_index().resample(
                            '4h', label='left', closed='left'
                        ).agg(_agg4).dropna(subset=['close']).reset_index()
                        if len(aux_4h) >= 205:
                            aux_4h.attrs['symbol'] = sym
                            data_feeds[sym]['4h'] = aux_4h
                    except Exception:
                        pass
                if '1d' not in data_feeds[sym] and '4h' in data_feeds[sym] and '4h' in timeframes and 'B2_HTF_TREND_MICRO_PULLBACK' in strategies:
                    try:
                        _tmpd = data_feeds[sym]['4h'].copy()
                        _tmpd['timestamp'] = pd.to_datetime(_tmpd['timestamp'], utc=True)
                        _aggd = {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last'}
                        if 'volume' in _tmpd.columns:
                            _aggd['volume'] = 'sum'
                        if 'spread_price' in _tmpd.columns:
                            _aggd['spread_price'] = 'median'
                        aux_1d = _tmpd.set_index('timestamp').sort_index().resample(
                            '1d', label='left', closed='left'
                        ).agg(_aggd).dropna(subset=['close']).reset_index()
                        if len(aux_1d) >= 205:
                            aux_1d.attrs['symbol'] = sym
                            data_feeds[sym]['1d'] = aux_1d
                    except Exception:
                        pass
                
                prog = 0.05 + (0.25 * ((p_idx + 1) / max(total_pairs, 1)))
                if progress_callback:
                    progress_callback(prog, f"Ingested MT5 data for {sym}...")

        # Check if any feeds were retrieved
        is_synthetic_feed = False
        has_data = any(len(tfs) > 0 for tfs in data_feeds.values())
        if not has_data:
            fail_fast = bool(cfg.get('fail_fast_synthetic', False))
            if fail_fast:
                logger.error("Fail-fast abort: Real MT5 broker data feeds could not be loaded and synthetic fallback is disabled.")
                self._is_running = False
                raise RuntimeError("FAIL_FAST_ABORT: MT5 broker connection or historical rates unavailable. Aborted to guarantee 100% realistic institutional data.")
            is_synthetic_feed = True
            logger.warning("No MT5 data feeds returned; generating calibrated test feed.")
            for sym in symbols[:2]:
                data_feeds[sym] = {}
                for tf in timeframes[:2]:
                    n_b = 500
                    base_p = 65000.0 if 'BTC' in sym else (1.0850 if 'EUR' in sym else 2600.0)
                    dates = pd.date_range(end=now_dt, periods=n_b, freq='1h', tz='UTC')
                    rets = np.random.normal(0.0001, 0.004, n_b)
                    close_s = base_p * np.exp(np.cumsum(rets))
                    high_s = close_s * (1 + np.random.uniform(0.001, 0.005, n_b))
                    low_s = close_s * (1 - np.random.uniform(0.001, 0.005, n_b))
                    open_s = close_s * (1 + np.random.normal(0, 0.002, n_b))
                    syn_df = pd.DataFrame({
                        'timestamp': dates,
                        'open': open_s,
                        'high': high_s,
                        'low': low_s,
                        'close': close_s,
                        'volume': np.random.uniform(500, 3000, n_b),
                        'atr': close_s * 0.005,
                        'spread': [0.0] * n_b
                    })
                    data_feeds[sym][tf] = syn_df
                    broker_symbols[sym] = sym.replace('/', '') + 'm'

        if progress_callback:
            progress_callback(0.35, "Simulating chronological multi-strategy execution...")

        # Attach closed-bar 1H volatility regime columns onto 5m (ORB) or 1m (PATS VolGate) feeds (zero lookahead)
        attach_5m_vol = ('SESSION_MICRO_ORB_BREAKOUT' in strategies)
        attach_1m_vol = ('CONNORS_1M_MICRO_DIP_SNIPER' in strategies) or bool(cfg.get('pats_vol_regime_enabled', False)) or any(
            bool((v or {}).get('pats_vol_regime_enabled', False)) for v in symbol_strategy_overrides.values()
        )
        if attach_5m_vol or attach_1m_vol:
            for sym_k, tfs_dict in data_feeds.items():
                for target_tf, should_attach in (('5m', attach_5m_vol), ('1m', attach_1m_vol)):
                    if not should_attach:
                        continue
                    df_tgt_ref = tfs_dict.get(target_tf)
                    if df_tgt_ref is not None and len(df_tgt_ref) >= 180 and 'htf_1h_atr14' not in df_tgt_ref.columns:
                        try:
                            df_1h_src = tfs_dict.get('1h')
                            if df_1h_src is not None and len(df_1h_src) >= 15:
                                df_1h_calc = df_1h_src.copy().sort_values('timestamp')
                                df_1h_calc['timestamp'] = (pd.to_datetime(df_1h_calc['timestamp'], utc=True) + timedelta(hours=1)).dt.as_unit('ns')
                            else:
                                df_tmp = df_tgt_ref.copy()
                                df_tmp['timestamp'] = pd.to_datetime(df_tmp['timestamp'], utc=True).dt.as_unit('ns')
                                df_1h_calc = df_tmp.set_index('timestamp').sort_index().resample('1h', label='right', closed='right').agg({
                                    'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last'
                                }).dropna().reset_index()
                                df_1h_calc['timestamp'] = pd.to_datetime(df_1h_calc['timestamp'], utc=True).dt.as_unit('ns')
                            if len(df_1h_calc) >= 15:
                                c1h = df_1h_calc['close'].to_numpy(dtype=float)
                                h1h = df_1h_calc['high'].to_numpy(dtype=float)
                                l1h = df_1h_calc['low'].to_numpy(dtype=float)
                                hl1 = h1h - l1h
                                hc1 = np.abs(h1h - np.roll(c1h, 1))
                                lc1 = np.abs(l1h - np.roll(c1h, 1))
                                hc1[0], lc1[0] = hl1[0], hl1[0]
                                tr1 = np.maximum(hl1, np.maximum(hc1, lc1))
                                atr1h = pd.Series(tr1).rolling(14, min_periods=1).mean()
                                sma50_1h = atr1h.rolling(50, min_periods=1).mean()
                                df_1h_calc['htf_1h_atr14'] = atr1h.to_numpy(dtype=float)
                                df_1h_calc['htf_1h_atr_sma50'] = sma50_1h.to_numpy(dtype=float)
                                df_tgt_sorted = df_tgt_ref.copy()
                                df_tgt_sorted['timestamp'] = pd.to_datetime(df_tgt_sorted['timestamp'], utc=True).dt.as_unit('ns')
                                tfs_dict[target_tf] = pd.merge_asof(
                                    df_tgt_sorted.sort_values('timestamp'),
                                    df_1h_calc[['timestamp', 'htf_1h_atr14', 'htf_1h_atr_sma50']].sort_values('timestamp'),
                                    on='timestamp',
                                    direction='backward',
                                ).reset_index(drop=True)
                        except Exception as e_1h_attach:
                            logger.warning(f"1H volatility regime attachment failed for {sym} ({target_tf}): {e_1h_attach}")

        # 2. Build Chronological Event Timeline
        # Collect all candle close events across symbols and timeframes
        sim_start_dt = None
        if cfg.get('sim_start_utc'):
            try:
                sim_start_dt = pd.Timestamp(cfg['sim_start_utc'])
                if sim_start_dt.tzinfo is None:
                    sim_start_dt = sim_start_dt.tz_localize('UTC')
            except Exception:
                sim_start_dt = None

        timeline_events = []
        feed_arrays = {}
        for sym, tfs in data_feeds.items():
            feed_arrays[sym] = {}
            for tf, df in tfs.items():
                feed_arrays[sym][tf] = {
                    'open': df['open'].to_numpy(dtype=float),
                    'high': df['high'].to_numpy(dtype=float),
                    'low': df['low'].to_numpy(dtype=float),
                    'close': df['close'].to_numpy(dtype=float),
                    'atr': df['atr'].to_numpy(dtype=float) if 'atr' in df.columns else np.zeros(len(df), dtype=float),
                    'spread': df['spread_price'].to_numpy(dtype=float) if 'spread_price' in df.columns else np.zeros(len(df), dtype=float),
                    'ts_int': pd.to_datetime(df['timestamp'], utc=True).dt.as_unit('ns').astype('int64').to_numpy(),
                }
                if tf not in timeframes:
                    continue
                ts_arr = df['timestamp'].to_numpy()
                n_rows = len(df)
                for idx in range(20, n_rows):
                    ev_ts = pd.Timestamp(ts_arr[idx])
                    if sim_start_dt is not None:
                        ev_ts_cmp = ev_ts.tz_localize('UTC') if ev_ts.tzinfo is None else ev_ts
                        if ev_ts_cmp < sim_start_dt:
                            continue
                    timeline_events.append({
                        'timestamp': ev_ts,
                        'symbol': sym,
                        'timeframe': tf,
                        'bar_idx': idx
                    })

        timeline_events.sort(key=lambda x: x['timestamp'])

        # 3. Bar-by-Bar Simulation
        balance = initial_balance
        equity = initial_balance
        peak_equity = initial_balance
        peak_balance = initial_balance
        lowest_balance_ever = initial_balance
        lowest_balance_time = d_from.strftime("%Y-%m-%d %H:%M")
        lowest_equity_ever = initial_balance
        max_drawdown_usd = 0.0
        max_drawdown_pct = 0.0
        news_shield_saves = 0
        news_blackout_blocks = 0

        open_batches: List[Dict[str, Any]] = []
        closed_batches: List[Dict[str, Any]] = []
        equity_curve: List[Tuple[str, float]] = []
        strat_trade_counts: Dict[str, int] = {k: 0 for k in strategies}
        trades_by_symbol: Dict[str, int] = {s: 0 for s in symbols}
        last_entry_time_by_symbol: Dict[str, datetime] = {}
        latest_prices: Dict[str, float] = {k: float(v) for k, v in initial_ref_prices.items()}
        ref_lookup_arrays: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        for ref_sym, ref_df in ref_price_feeds.items():
            if ref_df is not None and len(ref_df) > 0:
                ref_ts = pd.to_datetime(ref_df['timestamp'], utc=True).dt.as_unit('ns').astype('int64').to_numpy()
                ref_c = ref_df['close'].to_numpy(dtype=float)
                ref_lookup_arrays[ref_sym] = (ref_ts, ref_c)

        # Trade ID sequence
        next_trade_id = 100001
        incompatible_cache = set()
        micro_cons_sl: Dict[Tuple[str, str], int] = {}
        micro_cooldown_until: Dict[Tuple[str, str], datetime] = {}
        micro_orb_traded: set = set()
        velocity_last_bar: Dict[Tuple[str, str], int] = {}
        apex_last_bar: Dict[Tuple[str, str], int] = {}
        quant_1m_last_bar: Dict[Tuple[str, str, str], int] = {}
        mom_1m_last_close_bar: Dict[Tuple[str, str, str], int] = {}
        mom_1m_session_counts: Dict[Tuple[str, str, str], int] = {}

        # Global Daily Loss Circuit Breaker (Default 3.0% of start-of-day balance)
        max_daily_loss_pct = float(cfg.get('max_daily_loss_pct', 3.0) if cfg.get('max_daily_loss_pct') is not None else 3.0)
        current_utc_day = None
        day_start_balance = float(initial_balance)
        daily_realized_pnl = 0.0
        daily_cb_active = False
        daily_cb_triggered_days: set = set()
        strategy_daily_sl_streaks: Dict[str, int] = {}
        strategy_daily_sl_locked: set = set()
        strategy_daily_sl_lockouts_triggered: Dict[str, int] = {}
        strategy_daily_sl_lockout_days: Dict[str, List[str]] = {}
        strategy_daily_sl_signals_blocked: Dict[str, int] = {}

        # Track stats
        total_events = len(timeline_events)
        last_progress_pct = 0.35
        last_ui_update_time = time.time()
        last_sim_time = d_from

        for e_idx, ev in enumerate(timeline_events):
            if self._stop_requested.is_set():
                logger.info(f"MT5BacktestEngine: Halting simulation by user request at bar {e_idx + 1}/{total_events}...")
                break

            sym = ev['symbol']
            tf = ev['timeframe']
            idx = ev['bar_idx']
            df = data_feeds[sym][tf]
            arr = feed_arrays[sym][tf]
            cur_time = ev['timestamp']
            last_sim_time = cur_time

            # Reset Daily Loss Circuit Breaker at 00:00 UTC each day
            ev_day = cur_time.date()
            if current_utc_day is None or ev_day != current_utc_day:
                current_utc_day = ev_day
                day_start_balance = float(balance)
                daily_realized_pnl = 0.0
                daily_cb_active = False
                strategy_daily_sl_streaks.clear()
                strategy_daily_sl_locked.clear()
            cur_open = float(arr['open'][idx])
            cur_high = float(arr['high'][idx])
            cur_low = float(arr['low'][idx])
            cur_close = float(arr['close'][idx])
            cur_atr = float(arr['atr'][idx])
            latest_prices[sym] = cur_close
            if ref_lookup_arrays:
                ev_ns = int(arr['ts_int'][idx])
                for r_sym, (r_ts, r_c) in ref_lookup_arrays.items():
                    r_pos = int(np.searchsorted(r_ts, ev_ns, side='right')) - 1
                    if r_pos >= 0:
                        latest_prices[r_sym] = float(r_c[r_pos])

            contract_size = self.compute_contract_size(sym)
            asset_type = 'crypto' if any(c in sym for c in ['BTC', 'ETH', 'SOL']) else 'forex'
            is_jpy = ('JPY' in sym.upper())
            bar_spread = float(arr['spread'][idx]) if ('spread' in arr and len(arr['spread']) > idx and float(arr['spread'][idx]) > 0) else 0.0
            cur_spread = bar_spread if bar_spread > 0 else self.get_symbol_spread(sym, spread_maps)

            # ── A. Update Existing Open Batches for this Symbol ───────────────
            surviving_batches = []
            for b in open_batches:
                if b['symbol'] != sym:
                    surviving_batches.append(b)
                    continue
                if str(b.get('timeframe', '')).lower().strip() != str(tf).lower().strip():
                    surviving_batches.append(b)
                    continue

                # Multi-Timeframe deduplication:
                # Prevent auditing the exact same batch twice if multiple timeframe events have identical timestamp,
                # and prevent auditing a newly opened batch on the exact candle timestamp it entered (entry is at Close).
                if b.get('last_eval_time') == cur_time or b.get('entry_time') == cur_time.isoformat():
                    surviving_batches.append(b)
                    continue
                if b.get('entry_bar_close_time') and cur_time < b['entry_bar_close_time']:
                    surviving_batches.append(b)
                    continue
                b['last_eval_time'] = cur_time

                # Strict Honest Pending LIMIT / STOP_LIMIT / NEXT-BAR-OPEN MARKET Lifecycle (Zero Lookahead)
                filled_this_bar = False
                if b.get('status') == 'PENDING_MARKET_NEXT_OPEN':
                    if str(b.get('timeframe', '')).lower() != str(tf).lower():
                        surviving_batches.append(b)
                        continue
                    _sp_open = float(arr['spread'][idx]) if ('spread' in arr and len(arr['spread']) > idx and float(arr['spread'][idx]) > 0) else cur_spread
                    _fill_p = (cur_open + _sp_open) if b['action'] == 'BUY' else cur_open
                    _sw_ref = float(b.get('sl_swing_ref', 0.0) or 0.0)
                    _sig_atr = float(b.get('atr_14_signal', 0.0) or cur_atr)
                    _tp_r = float(b.get('tp_r', 2.0) or 2.0)
                    _min_sp_mult = float(b.get('min_sl_spread_mult', 6.5) or 6.5)
                    if b.get('has_custom_geom'):
                        _sl_d = float(b.get('orig_sl_dist', 0.0) or cur_atr)
                        _tp1_d = float(b.get('custom_tp1_dist', 0.0) or (_tp_r * _sl_d))
                        _tp2_d = float(b.get('custom_tp2_dist', 0.0) or (_tp_r * _sl_d))
                        _tp3_d = float(b.get('custom_tp3_dist', 0.0) or (_tp_r * _sl_d))
                    else:
                        if _sw_ref > 0 and _sig_atr > 0:
                            _raw_d = (_fill_p - (_sw_ref - 0.20 * _sig_atr)) if b['action'] == 'BUY' else ((_sw_ref + 0.20 * _sig_atr) - _fill_p)
                            _sl_d = min(max(_raw_d, 1.0 * _sig_atr), 1.8 * _sig_atr)
                        else:
                            _sl_d = float(b.get('orig_sl_dist', 0.0) or cur_atr)
                        _tp1_d = _tp2_d = _tp3_d = _tp_r * _sl_d
                    if _sl_d <= 0 or (_sp_open > 0 and _sl_d < _min_sp_mult * _sp_open):
                        continue
                    b['entry_price'] = round(_fill_p, 5)
                    b['spread_applied'] = round(_sp_open, 5)
                    b['orig_sl_dist'] = float(_sl_d)
                    if b['action'] == 'BUY':
                        b['sl_price'] = round(_fill_p - _sl_d, 5)
                        b['tp1_price'] = round(_fill_p + _tp1_d, 5)
                        b['tp2_price'] = round(_fill_p + _tp2_d, 5)
                        b['tp3_price'] = round(_fill_p + _tp3_d, 5)
                    else:
                        b['sl_price'] = round(_fill_p + _sl_d, 5)
                        b['tp1_price'] = round(_fill_p - _tp1_d, 5)
                        b['tp2_price'] = round(_fill_p - _tp2_d, 5)
                        b['tp3_price'] = round(_fill_p - _tp3_d, 5)
                    _unit_r = self.convert_delta_to_usd(_sl_d, sym, cur_open, contract_size, 1.0, latest_prices)
                    _dyn_pct = float(b.get('dyn_risk_pct', 0.0) or 0.0)
                    if _dyn_pct > 0 and _unit_r > 0:
                        _tgt_usd = max(0.0, balance) * (_dyn_pct / 100.0)
                        _vmin = self.compute_symbol_vol_min(sym)
                        _lots = max(_vmin, round(math.floor(((_tgt_usd / _unit_r) + 1e-9) / _vmin) * _vmin, 4))
                        _b_pks = b.get('booking_pcts_used') or (100.0, 0.0, 0.0)
                        _lp1, _lp2, _lp3 = self.compute_batch_lot_split(_lots, vol_min=_vmin, vol_step=_vmin, booking_pcts=_b_pks)
                        _ltot = round(_lp1 + _lp2 + _lp3, 4)
                        b['total_lots'] = _ltot
                        b['lot_tp1'] = _lp1
                        b['lot_tp2'] = _lp2
                        b['lot_tp3'] = _lp3
                        b['remaining_lots'] = _ltot
                        b['risk_usd'] = round(_ltot * _unit_r, 2)
                    b['status'] = 'OPEN'
                    b['entry_bar_idx'] = idx
                    b['executed_at'] = cur_time.isoformat()
                    b['filled_at'] = cur_time.isoformat()
                    # Market fill occurred at exact open[i+1], so entire bar i+1 High/Low is strictly AFTER entry!
                elif b.get('status') == 'PENDING_LIMIT':
                    if str(b.get('timeframe', '')).lower() != str(tf).lower():
                        surviving_batches.append(b)
                        continue
                    _lim_p = float(b.get('limit_price') or b['entry_price'])
                    _bars_waited = idx - int(b.get('limit_placed_bar_idx', idx))
                    _filled = (cur_low + cur_spread <= _lim_p) if b['action'] == 'BUY' else (cur_high >= _lim_p)
                    if _filled:
                        b['status'] = 'OPEN'
                        b['entry_price'] = _lim_p
                        b['entry_bar_idx'] = idx
                        b['filled_bar_idx'] = idx
                        b['executed_at'] = cur_time.isoformat()
                        b['filled_at'] = cur_time.isoformat()
                        filled_this_bar = True
                        # Fall through ONLY to check conservative SL breach on fill bar (no same-bar TP lookahead!)
                    elif _bars_waited >= int(b.get('limit_expiry_bars', 3) or 3):
                        # Cancelled cleanly (0 PnL, does not affect SL streaks)
                        continue
                    else:
                        surviving_batches.append(b)
                        continue
                elif b.get('status') == 'PENDING_STOP_LIMIT':
                    if str(b.get('timeframe', '')).lower() != str(tf).lower():
                        surviving_batches.append(b)
                        continue
                    _stop_p = float(b.get('stop_price') or b['entry_price'])
                    _lim_p = float(b.get('limit_price') or _stop_p)
                    _bars_waited = idx - int(b.get('limit_placed_bar_idx', idx))
                    if b['action'] == 'BUY':
                        _triggered = (cur_high + cur_spread >= _stop_p)
                        if _triggered:
                            _fill_p = max(_stop_p + cur_spread, cur_open + cur_spread)
                            if _fill_p <= _lim_p:
                                b['status'] = 'OPEN'
                                _shift = _fill_p - float(b['entry_price'])
                                b['entry_price'] = round(_fill_p, 5)
                                b['sl_price'] = round(float(b['sl_price']) + _shift, 5)
                                b['tp1_price'] = round(float(b['tp1_price']) + _shift, 5)
                                b['tp2_price'] = round(float(b['tp2_price']) + _shift, 5)
                                b['tp3_price'] = round(float(b['tp3_price']) + _shift, 5)
                                b['entry_bar_idx'] = idx
                                b['filled_bar_idx'] = idx
                                b['executed_at'] = cur_time.isoformat()
                                b['filled_at'] = cur_time.isoformat()
                                filled_this_bar = True
                            else:
                                # Gapped past limit_price -> cancel cleanly (0 PnL)
                                continue
                        elif _bars_waited >= int(b.get('limit_expiry_bars', 12) or 12):
                            continue
                        else:
                            surviving_batches.append(b)
                            continue
                    else:
                        _triggered = (cur_low <= _stop_p)
                        if _triggered:
                            _fill_p = min(_stop_p, cur_open)
                            if _fill_p >= _lim_p:
                                b['status'] = 'OPEN'
                                _shift = _fill_p - float(b['entry_price'])
                                b['entry_price'] = round(_fill_p, 5)
                                b['sl_price'] = round(float(b['sl_price']) + _shift, 5)
                                b['tp1_price'] = round(float(b['tp1_price']) + _shift, 5)
                                b['tp2_price'] = round(float(b['tp2_price']) + _shift, 5)
                                b['tp3_price'] = round(float(b['tp3_price']) + _shift, 5)
                                b['entry_bar_idx'] = idx
                                b['filled_bar_idx'] = idx
                                b['executed_at'] = cur_time.isoformat()
                                b['filled_at'] = cur_time.isoformat()
                                filled_this_bar = True
                            else:
                                continue
                        elif _bars_waited >= int(b.get('limit_expiry_bars', 12) or 12):
                            continue
                        else:
                            surviving_batches.append(b)
                            continue

                act = b['action']
                entry_p = b['entry_price']
                sl_p = b['sl_price']
                tp1_p = b['tp1_price']
                tp2_p = b['tp2_price']
                tp3_p = b['tp3_price']
                lots_rem = b['remaining_lots']
                lot_p1 = b['lot_tp1']
                lot_p2 = b['lot_tp2']
                lot_p3 = b['lot_tp3']

                closed_this_bar = False
                pnl_change = 0.0
                exit_reason = ""
                exit_price = cur_close
                be_mode = str(b.get('breakeven_mode', 'tight')).lower().strip()

                # Candle geometry for realistic intra-bar sequence
                is_green = (cur_close >= cur_open)
                is_fill_bar = filled_this_bar or (b.get('filled_bar_idx') is not None and int(b.get('filled_bar_idx', -1)) == idx)

                # BUY Trade Management
                if act == 'BUY':
                    profit_dist = cur_high - entry_p
                    tp2_dist = tp2_p - entry_p if tp2_p > entry_p else (1.15 * (entry_p - sl_p))
                    tp1_dist = tp1_p - entry_p if tp1_p > entry_p else (0.55 * cur_atr)

                    hit_tp1_this_bar = False
                    # ── Trade Progression Logic ──
                    # Pre-News Defensive Shield (Matching autonomous_manager.py line 1516-1540):
                    # Advance floating profitable trades to Breakeven 15m ahead of High-Impact Macro releases
                    if news_filter_enabled and econ_manager and not b.get('is_breakeven') and be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                        try:
                            n_st = econ_manager.check_blackout_status(sym, asset_type, check_time=cur_time, blackout_minutes=15)
                            is_imminent = n_st.get('is_blackout', False)
                            if not is_imminent and n_st.get('upcoming_high_impact_events'):
                                next_ev = n_st['upcoming_high_impact_events'][0]
                                if float(next_ev.get('minutes_away', 99)) <= 15.0:
                                    is_imminent = True
                            if is_imminent and (cur_close > entry_p or cur_high > entry_p + (0.05 * cur_atr)):
                                b['sl_price'] = max(b['sl_price'], entry_p)
                                b['is_breakeven'] = True
                                b['news_shield_triggered'] = True
                                b['news_shield_bar_time'] = cur_time
                                news_shield_saves += 1
                        except Exception:
                            pass

                    # +1.25R Clean Breakeven Trigger (Momentum 1m Snipers only; never before +1.25R)
                    be_trig_r = float(b.get('be_trigger_r', 0.0) or 0.0)
                    orig_sl_d = float(b.get('orig_sl_dist', 0.0) or 0.0)
                    if be_trig_r > 0 and orig_sl_d > 0 and not b.get('is_breakeven'):
                        if profit_dist >= (be_trig_r * orig_sl_d):
                            b_sp_buf = b.get('spread_applied', cur_spread)
                            b['sl_price'] = max(b['sl_price'], entry_p + b_sp_buf)
                            b['is_breakeven'] = True

                    # Natural intra-candle exploration sequence:
                    # Green candle: Open -> Low -> High -> Close (Check Low/SL first)
                    # Red candle: Open -> High -> Low -> Close (Check High/TP1 first)
                    if not b['tp1_hit']:
                        if is_fill_bar:
                            # Same-bar limit-fill guard: NEVER allow TP1/TP2/TP3 on fill bar (no intra-bar lookahead).
                            # Only check conservative SL breach on the fill bar; otherwise carry to bar i+1.
                            if cur_low <= b['sl_price']:
                                if cur_high >= tp1_p:
                                    b['ambiguous_same_bar_sl_tp'] = True
                                exit_price = b['sl_price']
                                _ex_slip = float(b.get('exit_slippage_dist', 0.0) or 0.0)
                                exit_pnl = self.convert_delta_to_usd((exit_price - _ex_slip) - entry_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                                b['accumulated_pnl'] += exit_pnl
                                closed_this_bar = True
                                exit_reason = "FULL_SL"
                                b['status'] = "LOSS"
                        elif is_green or worst_case_sl_first:
                            # 1. Low checked first on green candle
                            hit_sl = (cur_low <= b['sl_price'])
                            if hit_sl and b.get('news_shield_bar_time') == cur_time and cur_low > (entry_p - 1.80 * cur_atr):
                                hit_sl = False
                            if hit_sl:
                                if cur_high >= tp1_p:
                                    b['ambiguous_same_bar_sl_tp'] = True
                                exit_price = b['sl_price']
                                _is_be_sl_tmp = b.get('is_breakeven', False) or abs(exit_price - entry_p) <= 0.0001
                                _ex_slip = 0.0 if _is_be_sl_tmp else float(b.get('exit_slippage_dist', 0.0) or 0.0)
                                exit_pnl = self.convert_delta_to_usd((exit_price - _ex_slip) - entry_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                                b['accumulated_pnl'] += exit_pnl
                                is_be_sl = _is_be_sl_tmp
                                closed_this_bar = True
                                exit_reason = "BREAKEVEN_SL" if is_be_sl else "FULL_SL"
                                b['status'] = "BREAKEVEN" if is_be_sl else "LOSS"
                            elif cur_high >= tp1_p:
                                b['tp1_hit'] = True
                                hit_tp1_this_bar = True
                                p1_lots = min(lot_p1, b['remaining_lots'])
                                b['remaining_lots'] = round(max(0.0, b['remaining_lots'] - p1_lots), 4)
                                p1_pnl = self.convert_delta_to_usd(tp1_p - entry_p, sym, cur_close, contract_size, p1_lots, latest_prices)
                                b['accumulated_pnl'] += p1_pnl
                                balance += p1_pnl
                                b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p1_pnl
                                if be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                                    b['is_breakeven'] = True
                                    if b.get('strategy_used') in MICRO_SCALP_KEYS:
                                        b['sl_price'] = max(b['sl_price'], entry_p + (0.15 * cur_atr))
                                    else:
                                        b['sl_price'] = max(b['sl_price'], entry_p)

                                if b['remaining_lots'] <= 0.0001:
                                    closed_this_bar = True
                                    exit_reason = "TP1_SCALP_WIN"
                                    b['status'] = "WIN"
                                    exit_price = tp1_p
                        else:
                            # 1. High checked first on red candle (rally to TP1 before collapsing)
                            if cur_high >= tp1_p:
                                b['tp1_hit'] = True
                                hit_tp1_this_bar = True
                                p1_lots = min(lot_p1, b['remaining_lots'])
                                b['remaining_lots'] = round(max(0.0, b['remaining_lots'] - p1_lots), 4)
                                p1_pnl = self.convert_delta_to_usd(tp1_p - entry_p, sym, cur_close, contract_size, p1_lots, latest_prices)
                                b['accumulated_pnl'] += p1_pnl
                                balance += p1_pnl
                                b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p1_pnl
                                if be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                                    b['is_breakeven'] = True
                                    if b.get('strategy_used') in MICRO_SCALP_KEYS:
                                        b['sl_price'] = max(b['sl_price'], entry_p + (0.15 * cur_atr))
                                    else:
                                        b['sl_price'] = max(b['sl_price'], entry_p)

                                if b['remaining_lots'] <= 0.0001:
                                    closed_this_bar = True
                                    exit_reason = "TP1_SCALP_WIN"
                                    b['status'] = "WIN"
                                    exit_price = tp1_p
                            else:
                                hit_sl = (cur_low <= b['sl_price'])
                                if hit_sl and b.get('news_shield_bar_time') == cur_time and cur_low > (entry_p - 1.80 * cur_atr):
                                    hit_sl = False
                                if hit_sl:
                                    if cur_high >= tp1_p:
                                        b['ambiguous_same_bar_sl_tp'] = True
                                    exit_price = b['sl_price']
                                    exit_pnl = self.convert_delta_to_usd(exit_price - entry_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                                    b['accumulated_pnl'] += exit_pnl
                                    is_be_sl = b.get('is_breakeven', False) or abs(exit_price - entry_p) <= 0.0001
                                    closed_this_bar = True
                                    exit_reason = "BREAKEVEN_SL" if is_be_sl else "FULL_SL"
                                    b['status'] = "BREAKEVEN" if is_be_sl else "LOSS"

                    if not closed_this_bar and b['tp1_hit']:
                        # ── Runner Management (TP1 already locked in bank) ──
                        # Stage 2 Trailing Breakeven advancement on expansion toward TP2 (disabled for NO_EARLY_BE)
                        if be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                            if profit_dist >= (0.45 * tp2_dist):
                                b['sl_price'] = max(b['sl_price'], entry_p + (0.02 * cur_atr))
                            else:
                                b['sl_price'] = max(b['sl_price'], entry_p)

                        # Check Runner Stop (Breakeven or Trailing Stop)
                        if not hit_tp1_this_bar and cur_low <= b['sl_price']:
                            exit_price = b['sl_price']
                            exit_pnl = self.convert_delta_to_usd(exit_price - entry_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += exit_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "TP1_BANKED_BE_EXIT" if b['accumulated_pnl'] > 0.05 else "BREAKEVEN_SL"
                        elif hit_tp1_this_bar and ((not is_green and cur_low <= b['sl_price']) or cur_close <= b['sl_price']):
                            # Intra-bar reversal on TP1 bar: price spiked to TP1 but collapsed & hit breakeven SL
                            exit_price = b['sl_price']
                            exit_pnl = self.convert_delta_to_usd(exit_price - entry_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += exit_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "TP1_BANKED_BE_EXIT" if b['accumulated_pnl'] > 0.05 else "BREAKEVEN_SL"

                        # Check TP2 Hit (Structural Runner 1:1+)
                        if not closed_this_bar and not b['tp2_hit'] and cur_high >= tp2_p:
                            b['tp2_hit'] = True
                            if lot_p2 > 0:
                                p2_lots = min(lot_p2, b['remaining_lots'])
                                b['remaining_lots'] = round(max(0.0, b['remaining_lots'] - p2_lots), 4)
                                p2_pnl = self.convert_delta_to_usd(tp2_p - entry_p, sym, cur_close, contract_size, p2_lots, latest_prices)
                                b['accumulated_pnl'] += p2_pnl
                                balance += p2_pnl
                                b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p2_pnl
                            b['sl_price'] = max(b['sl_price'], tp1_p)

                            if b['remaining_lots'] <= 0.0001:
                                closed_this_bar = True
                                exit_reason = "TP2_RUNNER_WIN"
                                exit_price = tp2_p

                        # Check TP3 Hit (Macro Runner 2.20R)
                        if not closed_this_bar and b['tp2_hit'] and b['remaining_lots'] > 0.0001 and cur_high >= tp3_p:
                            p3_pnl = self.convert_delta_to_usd(tp3_p - entry_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += p3_pnl
                            balance += p3_pnl
                            b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p3_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "MACRO_TP3_WIN"
                            b['status'] = "WIN"
                            exit_price = tp3_p

                # SELL Trade Management (Exits evaluated at Ask = Bid + Spread)
                else:
                    b_spread = b.get('spread_applied', cur_spread)
                    cur_ask_high = cur_high + b_spread
                    cur_ask_low = cur_low + b_spread
                    cur_ask_close = cur_close + b_spread

                    profit_dist = entry_p - cur_ask_low
                    tp2_dist = entry_p - tp2_p if (tp2_p > 0 and tp2_p < entry_p) else (1.15 * (sl_p - entry_p))
                    tp1_dist = entry_p - tp1_p if (tp1_p > 0 and tp1_p < entry_p) else (0.55 * cur_atr)

                    hit_tp1_this_bar = False
                    # ── Trade Progression Logic ──
                    # Pre-News Defensive Shield: Advance floating profitable trades to Breakeven 15m ahead of High-Impact Macro releases
                    if news_filter_enabled and econ_manager and not b.get('is_breakeven') and be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                        try:
                            n_st = econ_manager.check_blackout_status(sym, asset_type, check_time=cur_time, blackout_minutes=15)
                            is_imminent = n_st.get('is_blackout', False)
                            if not is_imminent and n_st.get('upcoming_high_impact_events'):
                                next_ev = n_st['upcoming_high_impact_events'][0]
                                if float(next_ev.get('minutes_away', 99)) <= 15.0:
                                    is_imminent = True
                            if is_imminent and (cur_ask_close < entry_p or cur_ask_low < entry_p - (0.05 * cur_atr)):
                                b['sl_price'] = min(b['sl_price'], entry_p)
                                b['is_breakeven'] = True
                                b['news_shield_triggered'] = True
                                b['news_shield_bar_time'] = cur_time
                                news_shield_saves += 1
                        except Exception:
                            pass

                    # +1.25R Clean Breakeven Trigger (Momentum 1m Snipers only; never before +1.25R)
                    be_trig_r = float(b.get('be_trigger_r', 0.0) or 0.0)
                    orig_sl_d = float(b.get('orig_sl_dist', 0.0) or 0.0)
                    if be_trig_r > 0 and orig_sl_d > 0 and not b.get('is_breakeven'):
                        if profit_dist >= (be_trig_r * orig_sl_d):
                            b_sp_buf = b.get('spread_applied', cur_spread)
                            b['sl_price'] = min(b['sl_price'], entry_p - b_sp_buf)
                            b['is_breakeven'] = True

                    # Natural intra-candle exploration sequence for SELL:
                    # Red candle: Open -> High -> Low -> Close (Check High/SL first)
                    # Green candle: Open -> Low -> High -> Close (Check Low/TP1 first)
                    if not b['tp1_hit']:
                        if is_fill_bar:
                            # Same-bar limit-fill guard: NEVER allow TP1/TP2/TP3 on fill bar (no intra-bar lookahead).
                            # Only check conservative SELL SL breach at Ask = High + Spread; otherwise carry to bar i+1.
                            if cur_ask_high >= b['sl_price']:
                                if cur_ask_low <= tp1_p:
                                    b['ambiguous_same_bar_sl_tp'] = True
                                exit_price = b['sl_price']
                                _ex_slip = float(b.get('exit_slippage_dist', 0.0) or 0.0)
                                exit_pnl = self.convert_delta_to_usd(entry_p - (exit_price + _ex_slip), sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                                b['accumulated_pnl'] += exit_pnl
                                closed_this_bar = True
                                exit_reason = "FULL_SL"
                                b['status'] = "LOSS"
                        elif (not is_green) or worst_case_sl_first:
                            # 1. High checked first on red candle: Ask = High + Spread >= SL
                            if cur_ask_high >= b['sl_price']:
                                hit_sl = True
                                if b.get('news_shield_bar_time') == cur_time and cur_ask_high < (entry_p + 1.80 * cur_atr):
                                    hit_sl = False
                                if hit_sl:
                                    if cur_high >= tp1_p:
                                        b['ambiguous_same_bar_sl_tp'] = True
                                    exit_price = b['sl_price']
                                    _is_be_sl_tmp = b.get('is_breakeven', False) or abs(exit_price - entry_p) <= 0.0001
                                    _ex_slip = 0.0 if _is_be_sl_tmp else float(b.get('exit_slippage_dist', 0.0) or 0.0)
                                    exit_pnl = self.convert_delta_to_usd(entry_p - (exit_price + _ex_slip), sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                                    b['accumulated_pnl'] += exit_pnl
                                    is_be_sl = _is_be_sl_tmp
                                    closed_this_bar = True
                                    exit_reason = "BREAKEVEN_SL" if is_be_sl else "FULL_SL"
                                    b['status'] = "BREAKEVEN" if is_be_sl else "LOSS"
                            elif cur_ask_low <= tp1_p:
                                b['tp1_hit'] = True
                                hit_tp1_this_bar = True
                                p1_lots = min(lot_p1, b['remaining_lots'])
                                b['remaining_lots'] = round(max(0.0, b['remaining_lots'] - p1_lots), 4)
                                p1_pnl = self.convert_delta_to_usd(entry_p - tp1_p, sym, cur_close, contract_size, p1_lots, latest_prices)
                                b['accumulated_pnl'] += p1_pnl
                                balance += p1_pnl
                                b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p1_pnl
                                if be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                                    b['is_breakeven'] = True
                                    if b.get('strategy_used') in MICRO_SCALP_KEYS:
                                        b['sl_price'] = min(b['sl_price'], entry_p - (0.15 * cur_atr))
                                    else:
                                        b['sl_price'] = min(b['sl_price'], entry_p)

                                if b['remaining_lots'] <= 0.0001:
                                    closed_this_bar = True
                                    exit_reason = "TP1_SCALP_WIN"
                                    b['status'] = "WIN"
                                    exit_price = tp1_p
                        else:
                            # 1. Low checked first on green candle (drop to TP1 before rallying)
                            if cur_ask_low <= tp1_p:
                                b['tp1_hit'] = True
                                hit_tp1_this_bar = True
                                p1_lots = min(lot_p1, b['remaining_lots'])
                                b['remaining_lots'] = round(max(0.0, b['remaining_lots'] - p1_lots), 4)
                                p1_pnl = self.convert_delta_to_usd(entry_p - tp1_p, sym, cur_close, contract_size, p1_lots, latest_prices)
                                b['accumulated_pnl'] += p1_pnl
                                balance += p1_pnl
                                b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p1_pnl
                                if be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                                    b['is_breakeven'] = True
                                    if b.get('strategy_used') in MICRO_SCALP_KEYS:
                                        b['sl_price'] = min(b['sl_price'], entry_p - (0.15 * cur_atr))
                                    else:
                                        b['sl_price'] = min(b['sl_price'], entry_p)

                                if b['remaining_lots'] <= 0.0001:
                                    closed_this_bar = True
                                    exit_reason = "TP1_SCALP_WIN"
                                    b['status'] = "WIN"
                                    exit_price = tp1_p
                            else:
                                hit_sl = (cur_ask_high >= b['sl_price'])
                                if hit_sl and b.get('news_shield_bar_time') == cur_time and cur_ask_high < (entry_p + 1.80 * cur_atr):
                                    hit_sl = False
                                if hit_sl:
                                    if cur_ask_low <= tp1_p:
                                        b['ambiguous_same_bar_sl_tp'] = True
                                    exit_price = b['sl_price']
                                    _is_be_sl_tmp = b.get('is_breakeven', False) or abs(exit_price - entry_p) <= 0.0001
                                    _ex_slip = 0.0 if _is_be_sl_tmp else float(b.get('exit_slippage_dist', 0.0) or 0.0)
                                    exit_pnl = self.convert_delta_to_usd(entry_p - (exit_price + _ex_slip), sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                                    b['accumulated_pnl'] += exit_pnl
                                    is_be_sl = _is_be_sl_tmp
                                    closed_this_bar = True
                                    exit_reason = "BREAKEVEN_SL" if is_be_sl else "FULL_SL"
                                    b['status'] = "BREAKEVEN" if is_be_sl else "LOSS"

                    if not closed_this_bar and b['tp1_hit']:
                        # ── Runner Management (TP1 already locked in bank) ──
                        # Stage 2 Trailing Breakeven advancement on expansion toward TP2 (disabled for NO_EARLY_BE)
                        if be_mode != 'no_early_be' and b.get('strategy_used') not in BOOK_1M_SCALPER_KEYS:
                            if profit_dist >= (0.45 * tp2_dist):
                                b['sl_price'] = min(b['sl_price'], entry_p - (0.02 * cur_atr))
                            else:
                                b['sl_price'] = min(b['sl_price'], entry_p)

                        # Check Runner Stop (Breakeven or Trailing Stop) evaluated at Ask = High + Spread
                        if not hit_tp1_this_bar and cur_ask_high >= b['sl_price']:
                            exit_price = b['sl_price']
                            exit_pnl = self.convert_delta_to_usd(entry_p - exit_price, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += exit_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "TP1_BANKED_BE_EXIT" if b['accumulated_pnl'] > 0.05 else "BREAKEVEN_SL"
                        elif hit_tp1_this_bar and ((is_green and cur_ask_high >= b['sl_price']) or cur_ask_close >= b['sl_price']):
                            # Intra-bar reversal on TP1 bar: short spiked to TP1 but collapsed up & hit breakeven SL
                            exit_price = b['sl_price']
                            exit_pnl = self.convert_delta_to_usd(entry_p - exit_price, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += exit_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "TP1_BANKED_BE_EXIT" if b['accumulated_pnl'] > 0.05 else "BREAKEVEN_SL"

                        # Check TP2 Hit (Structural Runner 1:1+) evaluated at Ask = Low + Spread
                        if not closed_this_bar and not b['tp2_hit'] and cur_ask_low <= tp2_p:
                            b['tp2_hit'] = True
                            if lot_p2 > 0:
                                p2_lots = min(lot_p2, b['remaining_lots'])
                                b['remaining_lots'] = round(max(0.0, b['remaining_lots'] - p2_lots), 4)
                                p2_pnl = self.convert_delta_to_usd(entry_p - tp2_p, sym, cur_close, contract_size, p2_lots, latest_prices)
                                b['accumulated_pnl'] += p2_pnl
                                balance += p2_pnl
                                b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p2_pnl
                            b['sl_price'] = min(b['sl_price'], tp1_p)

                            if b['remaining_lots'] <= 0.0001:
                                closed_this_bar = True
                                exit_reason = "TP2_RUNNER_WIN"
                                exit_price = tp2_p

                        # Check TP3 Hit (Macro Runner 2.20R) evaluated at Ask = Low + Spread
                        if not closed_this_bar and b['tp2_hit'] and b['remaining_lots'] > 0.0001 and cur_ask_low <= tp3_p:
                            p3_pnl = self.convert_delta_to_usd(entry_p - tp3_p, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += p3_pnl
                            balance += p3_pnl
                            b['realized_balance_credited'] = b.get('realized_balance_credited', 0.0) + p3_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "MACRO_TP3_WIN"
                            b['status'] = "WIN"
                            exit_price = tp3_p

                # Time Stop (Stale Trade Exit for Mean-Reversion / Snapback / B2 Strategies)
                if not closed_this_bar and int(b.get('max_hold_bars', 0) or 0) > 0:
                    max_hb = int(b['max_hold_bars'])
                    if str(b.get('timeframe', '')).lower() == str(tf).lower():
                        _bars_offset = 1 if b.get('strategy_used') == 'B2_HTF_TREND_MICRO_PULLBACK' else 0
                        bars_held = (idx - int(b.get('entry_bar_idx', idx))) + _bars_offset
                        if bars_held >= max_hb:
                            b_sp_ts = b.get('spread_applied', cur_spread)
                            exit_price = cur_close if act == 'BUY' else (cur_close + b_sp_ts)
                            delta_ts = (exit_price - entry_p) if act == 'BUY' else (entry_p - exit_price)
                            ts_pnl = self.convert_delta_to_usd(delta_ts, sym, cur_close, contract_size, b['remaining_lots'], latest_prices)
                            b['accumulated_pnl'] += ts_pnl
                            b['remaining_lots'] = 0.0
                            closed_this_bar = True
                            exit_reason = "TIME_STOP"

                if closed_this_bar:
                    # Deduct authentic transaction costs (broker round-trip commission + overnight swaps)
                    b_lots = float(b.get('total_lots', b.get('remaining_lots', 0.03)))
                    b_comm_rate = float(b.get('commission_rate', comm_per_lot) if b.get('commission_rate') is not None else comm_per_lot)
                    comm_usd = round(b_comm_rate * b_lots, 2)
                    swap_usd = self.compute_swap_fee(b.get('executed_at'), cur_time.isoformat(), b_lots, sym) if enable_swaps else 0.0
                    costs_usd = round(comm_usd + swap_usd, 2)

                    b['commission'] = comm_usd
                    b['swap'] = swap_usd
                    b['costs_usd'] = costs_usd
                    b['accumulated_pnl'] -= costs_usd

                    final_pnl = round(b['accumulated_pnl'], 2)
                    already_credited = round(b.get('realized_balance_credited', 0.0), 2)
                    balance += round(final_pnl - already_credited, 2)
                    b['realized_balance_credited'] = final_pnl
                    b['profit'] = final_pnl
                    b['closed_at'] = cur_time.isoformat()
                    b['exit_price'] = round(exit_price, 5)
                    b['exit_reason'] = exit_reason

                    # Institutional True-PnL Status Classification
                    if final_pnl > 0.05:
                        b['status'] = "WIN"
                    elif 'BE' in str(exit_reason) or b.get('is_breakeven'):
                        b['status'] = "BREAKEVEN"
                    elif final_pnl < -0.05:
                        b['status'] = "LOSS"
                    else:
                        b['status'] = "BREAKEVEN"

                    # Track Daily Loss Circuit Breaker on closed batch PnL
                    if enforce_daily_cb_all or b.get('strategy_used') in MICRO_SCALP_KEYS:
                        daily_realized_pnl += final_pnl
                        if max_daily_loss_pct > 0 and day_start_balance > 0:
                            if daily_realized_pnl <= -(day_start_balance * (max_daily_loss_pct / 100.0)):
                                if not daily_cb_active:
                                    daily_cb_active = True
                                    daily_cb_triggered_days.add(cur_time.date().isoformat())

                    # Anti-Revenge Cooldown Tracker for Micro-Scalp Strategies (2 consecutive SLs -> 20m pause)
                    b_sk = b.get('strategy_used', 'DEFAULT')
                    b['tp1_hit'] = bool(b.get('tp1_hit', False))
                    if max_consec_sl_strat_day > 0:
                        _sl_cls = classify_batch_sl_lockout_outcome(b)
                        if _sl_cls == "SL":
                            strategy_daily_sl_streaks[b_sk] = strategy_daily_sl_streaks.get(b_sk, 0) + 1
                            if strategy_daily_sl_streaks[b_sk] >= max_consec_sl_strat_day and b_sk not in strategy_daily_sl_locked:
                                strategy_daily_sl_locked.add(b_sk)
                                strategy_daily_sl_lockouts_triggered[b_sk] = strategy_daily_sl_lockouts_triggered.get(b_sk, 0) + 1
                                strategy_daily_sl_lockout_days.setdefault(b_sk, []).append(cur_time.date().isoformat())
                        elif _sl_cls == "RESET":
                            strategy_daily_sl_streaks[b_sk] = 0
                    if b_sk in MOMENTUM_1M_SNIPER_KEYS or b_sk in BOOK_1M_SCALPER_KEYS:
                        mom_1m_last_close_bar[(b_sk, sym, str(b.get('timeframe', '1m')))] = idx
                    if b_sk in MICRO_SCALP_KEYS:
                        cd_pair = (b_sk, sym)
                        if b['status'] == "LOSS":
                            micro_cons_sl[cd_pair] = micro_cons_sl.get(cd_pair, 0) + 1
                            if micro_cons_sl[cd_pair] >= 2:
                                micro_cooldown_until[cd_pair] = cur_time + timedelta(minutes=20)
                        else:
                            micro_cons_sl[cd_pair] = 0

                    closed_batches.append(b)
                else:
                    surviving_batches.append(b)

            open_batches = surviving_batches

            # ── B. Scan for New Batch Entries on Current Candle ───────────────
            # Filter 1: Max active batches limit
            can_open = len(open_batches) < max_active_batches

            # Filter 1b: Target Batches / Trades per pair reached
            if can_open and target_trades_per_symbol > 0:
                if trades_by_symbol.get(sym, 0) >= target_trades_per_symbol:
                    can_open = False

            # Filter 1c: Scan Delay / Cooldown (effective when scan_delay_mins > bar duration)
            if can_open and scan_delay_mins > 0:
                _last_sym_t = last_entry_time_by_symbol.get(sym)
                if _last_sym_t is not None and (cur_time - _last_sym_t) < timedelta(minutes=scan_delay_mins):
                    can_open = False

            if can_open:
                _relax_sym_cap = bool(_ov_meta_bt['relax_symbol_cap'])
                if (not _relax_sym_cap) and max_open_per_symbol > 0 and sum(1 for b in open_batches if b['symbol'] == sym) >= max_open_per_symbol:
                    can_open = False

            if can_open:
                # Filter 2: Same TF and Strategy Stacking Rules
                batches_on_sym_tf = [b for b in open_batches if b['symbol'] == sym and b['timeframe'] == tf]
                if batches_on_sym_tf and not allow_same_tf and not allow_diff_strat:
                    can_open = False

                if can_open:
                    candidate_strats = [s for s in strategies if (s, sym, tf) not in incompatible_cache]
                    if not candidate_strats:
                        can_open = False

                if can_open:
                    slice_start = max(0, idx - 250)
                    historical_slice = df.iloc[slice_start:idx + 1]

                    # Pre-calculate Choppiness Index (CI) only when legacy CI strategies are active
                    _ci_strats = {
                        'DEFAULT', 'ARIEL_ZWECHER', 'ADAM_KHOO', 'ICT', 'KRISTJAN_QULLAMAGGIE',
                        'TRADE_PRO', 'MARK_MINERVINI', 'RAYNER_TEO', 'BERND_SKORUPINSKI',
                        'LARRY_WILLIAMS', 'TOM_HOUGAARD', 'WAQAR_ASIM', 'OLIVER_VELEZ',
                        'BOB_VOLMAN', 'NDEMAZEAH_GODLOVE', 'PAUL_FTMO', 'NICOLAS_DARVAS'
                    }
                    cur_ci = 50.0
                    if regime_filter_enabled and len(historical_slice) >= 15 and any(s in _ci_strats for s in candidate_strats):
                        cur_ci = self.compute_choppiness_index(
                            historical_slice['high'].to_numpy(dtype=float),
                            historical_slice['low'].to_numpy(dtype=float),
                            historical_slice['close'].to_numpy(dtype=float),
                            period=14
                        )

                    # Pre-calculate news blackout once per candle
                    is_cur_news_blackout = False
                    is_cur_micro_news_blackout = False
                    if news_filter_enabled and econ_manager:
                        try:
                            n_st = econ_manager.check_blackout_status(sym, asset_type, check_time=cur_time, blackout_minutes=30)
                            is_cur_news_blackout = bool(n_st.get('is_blackout', False))
                            m_st = econ_manager.check_blackout_status(sym, asset_type, check_time=cur_time, blackout_minutes=10)
                            is_cur_micro_news_blackout = bool(m_st.get('is_blackout', False))
                        except Exception:
                            pass

                    # Optional 5m & 15m HTF slices for micro-scalp strategies (O(log N) searchsorted, strictly closed-bar)
                    cur_ts_int = int(pd.Timestamp(cur_time).tz_convert('UTC').value) if getattr(cur_time, 'tzinfo', None) else int(pd.Timestamp(cur_time, tz='UTC').value)
                    _tf_mins_cur = {'1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30, '1h': 60, '4h': 240, '1d': 1440}.get(str(tf).lower().strip(), 1)
                    _cur_close_ns = cur_ts_int + (_tf_mins_cur * 60_000_000_000)
                    df_5m_slice = None
                    if '5m' in data_feeds.get(sym, {}) and tf != '5m':
                        ts5_arr = feed_arrays[sym]['5m']['ts_int']
                        pos5 = int(np.searchsorted(ts5_arr, _cur_close_ns - (5 * 60_000_000_000), side='right'))
                        if pos5 > 0:
                            df_5m_slice = data_feeds[sym]['5m'].iloc[max(0, pos5 - 80):pos5]
                    df_15m_slice = None
                    if '15m' in data_feeds.get(sym, {}) and tf != '15m':
                        ts15_arr = feed_arrays[sym]['15m']['ts_int']
                        pos15 = int(np.searchsorted(ts15_arr, _cur_close_ns - (15 * 60_000_000_000), side='right'))
                        if pos15 > 0:
                            df_15m_slice = data_feeds[sym]['15m'].iloc[max(0, pos15 - 80):pos15]
                    df_1h_slice = None
                    if '1h' in data_feeds.get(sym, {}) and tf != '1h':
                        ts1h_arr = feed_arrays[sym]['1h']['ts_int']
                        pos1h = int(np.searchsorted(ts1h_arr, _cur_close_ns - (60 * 60_000_000_000), side='right'))
                        if pos1h > 0:
                            _h1_lookback = 600 if 'B2_HTF_TREND_MICRO_PULLBACK' in strategies else 100
                            df_1h_slice = data_feeds[sym]['1h'].iloc[max(0, pos1h - _h1_lookback):pos1h]
                    df_4h_slice = None
                    if '4h' in data_feeds.get(sym, {}) and tf != '4h':
                        ts4h_arr = feed_arrays[sym]['4h']['ts_int']
                        pos4h = int(np.searchsorted(ts4h_arr, _cur_close_ns - (240 * 60_000_000_000), side='right'))
                        if pos4h > 0:
                            df_4h_slice = data_feeds[sym]['4h'].iloc[max(0, pos4h - 600):pos4h]
                    df_1d_slice = None
                    if '1d' in data_feeds.get(sym, {}) and tf != '1d':
                        ts1d_arr = feed_arrays[sym]['1d']['ts_int']
                        pos1d = int(np.searchsorted(ts1d_arr, _cur_close_ns - (1440 * 60_000_000_000), side='right'))
                        if pos1d > 0:
                            df_1d_slice = data_feeds[sym]['1d'].iloc[max(0, pos1d - 600):pos1d]

                    # Evaluate only the active strategies selected in settings
                    triggered_candidates = []
                    for s_k in strategies:
                        # 0. Incompatible asset/timeframe cache check (Instant O(1) skip)
                        if (s_k, sym, tf) in incompatible_cache:
                            continue
                        if s_k in strategy_symbol_whitelist and sym not in strategy_symbol_whitelist[s_k]:
                            incompatible_cache.add((s_k, sym, tf))
                            continue
                        if s_k in strategy_pair_whitelist:
                            _tf_l = str(tf).lower().strip()
                            _wl = strategy_pair_whitelist[s_k]
                            if (sym, _tf_l) not in _wl and (sym.upper().replace('/', ''), _tf_l) not in _wl:
                                incompatible_cache.add((s_k, sym, tf))
                                continue

                        is_micro_s = s_k in MICRO_SCALP_KEYS
                        if enforce_daily_cb_all and daily_cb_active:
                            continue

                        # 1. HARD GUARD: Macroeconomic News Blackout (10m for micro-scalp, 30m for swing, WAQAR_ZAKA trades news)
                        if is_micro_s:
                            # 1a. Strict Concurrency: Max 1 Open Trade/Symbol & Max 2 Total Concurrent Micro-Scalp Positions
                            if any(b['symbol'] == sym and b['strategy_used'] in MICRO_SCALP_KEYS for b in open_batches):
                                continue
                            if sum(1 for b in open_batches if b['strategy_used'] in MICRO_SCALP_KEYS) >= max_micro_concurrent:
                                continue
                            # 1b. Global Daily Loss Circuit Breaker (-3.0% default)
                            if daily_cb_active:
                                continue
                            if is_cur_micro_news_blackout:
                                news_blackout_blocks += 1
                                continue
                            # 1b. Anti-Revenge Cooldown (20m pause after 2 consecutive SLs)
                            cd_until = micro_cooldown_until.get((s_k, sym))
                            if cd_until is not None and cur_time < cd_until:
                                continue
                            # 1c. Dynamic Spread Guard (Price/Percentage units: $0.40 Gold, 2.0 pips FX, 0.08% Crypto)
                            sp_ok, _ = check_micro_spread_limit(
                                symbol=sym,
                                spread_price=cur_spread,
                                current_price=cur_close,
                            )
                            if not sp_ok:
                                continue
                            # 1d. Per-strategy cooldowns
                            if s_k == 'VELOCITY_EMA_RIBBON_SCALPER':
                                if (idx - velocity_last_bar.get((sym, tf), -999)) < 10:
                                    continue
                            elif s_k == 'APEX_VWAP_MICRO_PULLBACK':
                                if (idx - apex_last_bar.get((sym, tf), -999)) < 6:
                                    continue
                            elif s_k in QUANT_1M_HIGH_WR_KEYS:
                                if (idx - quant_1m_last_bar.get((s_k, sym, tf), -999)) < 5:
                                    continue
                            elif s_k in MOMENTUM_1M_SNIPER_KEYS:
                                if (idx - mom_1m_last_close_bar.get((s_k, sym, tf), -999)) < 10:
                                    continue
                            elif s_k in BOOK_1M_SCALPER_KEYS:
                                if (idx - mom_1m_last_close_bar.get((s_k, sym, tf), -999)) < 5:
                                    continue
                        elif is_cur_news_blackout and s_k not in ('WAQAR_ZAKA', 'NEWS_POST_T1M_PULLBACK_SNIPER'):
                            news_blackout_blocks += 1
                            continue

                        # 2. Check Diff-Strat Same-TF Rule
                        if allow_diff_strat:
                            if any(b['strategy_used'] == s_k for b in batches_on_sym_tf):
                                continue

                        # 3. Check Strategy Killzones & Session Rules
                        is_sess_ok, _ = SessionManager.is_strategy_session_allowed(
                            strategy_key=s_k,
                            dt=cur_time,
                            generic_allowed_sessions=allowed_sessions,
                            asset_type=asset_type,
                            user_session_override=bool(_ov_meta_bt['user_session_override']),
                        )
                        if not is_sess_ok:
                            continue

                        # 4. Universal Market Regime Filter (Dreiss Choppiness Index)
                        # When CI > 61.8, the market is severely consolidative/choppy.
                        # Breakout and trend-following setups generate false wicks; suppress entries during high chop.
                        if regime_filter_enabled and cur_ci > 61.8:
                            if s_k in ['DEFAULT', 'ARIEL_ZWECHER', 'ADAM_KHOO', 'ICT', 'KRISTJAN_QULLAMAGGIE',
                                       'TRADE_PRO', 'MARK_MINERVINI', 'RAYNER_TEO', 'BERND_SKORUPINSKI',
                                       'LARRY_WILLIAMS', 'TOM_HOUGAARD', 'WAQAR_ASIM', 'OLIVER_VELEZ',
                                       'BOB_VOLMAN', 'NDEMAZEAH_GODLOVE', 'PAUL_FTMO', 'NICOLAS_DARVAS']:
                                continue

                        st_res = None
                        if s_k in MasterStreamerPlaybook.STRATEGY_MAP:
                            strat_cls = MasterStreamerPlaybook.STRATEGY_MAP[s_k]
                            try:
                                sym_comm_rate = float(commission_by_symbol.get(sym, comm_per_lot))
                                ov = symbol_strategy_overrides.get(f"{sym}::{s_k}") or symbol_strategy_overrides.get(sym) or {}
                                _eval_kw = {
                                    "atr": cur_atr,
                                    "timeframe": tf,
                                    "symbol": sym,
                                    "df_5m": df_5m_slice,
                                    "df_15m": df_15m_slice,
                                    "df_1h": df_1h_slice,
                                    "df_4h": df_4h_slice,
                                    "df_1d": df_1d_slice,
                                    "spread_price": cur_spread,
                                    "orb_vol_regime_enabled": bool(cfg.get('orb_vol_regime_enabled', True)),
                                    "orb_vol_regime_mult": float(cfg.get('orb_vol_regime_mult', 1.00)),
                                    "scalp_exit_mode": str(ov.get('scalp_exit_mode', cfg.get('scalp_exit_mode', 'PATS_HIGH_WR'))),
                                    "commission_per_lot": sym_comm_rate,
                                    "max_hold_bars": ov.get('max_hold_bars', cfg.get('max_hold_bars')),
                                    "tp_atr_mult": ov.get('tp_atr_mult', cfg.get('tp_atr_mult')),
                                    "pats_min_15m_adx": ov.get('pats_min_15m_adx', cfg.get('pats_min_15m_adx')),
                                    "pats_vol_regime_enabled": ov.get('pats_vol_regime_enabled', cfg.get('pats_vol_regime_enabled', False)),
                                    "pats_vol_regime_mult": ov.get('pats_vol_regime_mult', cfg.get('pats_vol_regime_mult', 0.90)),
                                    "tom_allow_all_assets": True if _ov_meta_bt['user_symbol_override'] else ov.get('tom_allow_all_assets', cfg.get('tom_allow_all_assets', False)),
                                    "tom_allowed_tfs": (
                                        sorted(set(ov.get('tom_allowed_tfs') or cfg.get('tom_allowed_tfs') or ['30m']) | set(_ov_meta_bt['added_tfs']))
                                        if _ov_meta_bt['user_tf_override'] and _ov_meta_bt['added_tfs']
                                        else ov.get('tom_allowed_tfs', cfg.get('tom_allowed_tfs'))
                                    ),
                                }
                                if s_k == 'NEWS_POST_T1M_PULLBACK_SNIPER' and econ_manager:
                                    try:
                                        _sn_st = econ_manager.check_blackout_status(sym, asset_type, check_time=cur_time, blackout_minutes=10)
                                        _sn_ev = _sn_st.get('active_event') or {}
                                        _m_away = _sn_ev.get('minutes_away')
                                        if _m_away is not None and float(_m_away) < 0:
                                            _eval_kw["minutes_since_high_impact_news"] = abs(float(_m_away))
                                    except Exception:
                                        pass
                                for _ok, _ov in (ov or {}).items():
                                    if _ok not in _eval_kw:
                                        _eval_kw[_ok] = _ov
                                if s_k == 'B2_HTF_TREND_MICRO_PULLBACK':
                                    _exec_mode_u = str(cfg.get('execution_mode', 'NATIVE') or 'NATIVE').upper().strip()
                                    if _exec_mode_u == 'MARKET':
                                        _eval_kw['entry_mode'] = 'MARKET'
                                    elif _exec_mode_u == 'LIMIT':
                                        _eval_kw['entry_mode'] = 'LIMIT_500'
                                    if _ov_meta_bt['user_session_override']:
                                        _eval_kw['user_session_override'] = True
                                    if _ov_meta_bt['user_symbol_override']:
                                        _eval_kw['user_symbol_override'] = True
                                    if _ov_meta_bt['user_tf_override']:
                                        _eval_kw['user_tf_override'] = True
                                st_res = strat_cls.evaluate(historical_slice, **_eval_kw)
                                if st_res:
                                    st_status = str(st_res.get('status', ''))
                                    if 'ASSET_INCOMPATIBLE' in st_status or 'TIMEFRAME_INCOMPATIBLE' in st_status:
                                        incompatible_cache.add((s_k, sym, tf))
                                        continue
                                    if 'SESSION_INCOMPATIBLE' in st_status:
                                        continue
                                    if is_micro_s and st_res.get('action') in ['BUY', 'SELL']:
                                        ms_setup = st_res.get('trade_setup') or {}
                                        ms_tp1 = float(ms_setup.get('tp1', 0.0))
                                        tp1_dist = abs(ms_tp1 - cur_close) if ms_tp1 > 0 else (1.5 * cur_atr)
                                        if s_k in MOMENTUM_1M_SNIPER_KEYS:
                                            ms_sl = float(ms_setup.get('stop_loss', 0.0))
                                            ms_sl_dist = abs(cur_close - ms_sl) if ms_sl > 0 else (2.5 * cur_atr)
                                            vol_ok, _ = check_spread_resistant_1m_gate(
                                                symbol=sym, sl_distance=ms_sl_dist, spread_price=cur_spread, current_price=cur_close
                                            )
                                            if vol_ok:
                                                sess_cap_id = ms_setup.get('session_cap_id')
                                                if sess_cap_id and mom_1m_session_counts.get((s_k, sym, sess_cap_id), 0) >= 3:
                                                    vol_ok = False
                                        elif s_k in QUANT_1M_HIGH_WR_KEYS:
                                            vol_ok, _ = check_micro_1m_spread_and_vol_gate(
                                                symbol=sym, atr=cur_atr, tp_dist=tp1_dist, spread_price=cur_spread, current_price=cur_close
                                            )
                                        else:
                                            vol_ok, _ = check_micro_volatility_and_tp_gate(atr=cur_atr, tp1_dist=tp1_dist, spread_price=cur_spread)
                                        if not vol_ok:
                                            continue
                                    if s_k == 'SESSION_MICRO_ORB_BREAKOUT' and st_res.get('action') in ['BUY', 'SELL']:
                                        orb_sid = (st_res.get('trade_setup') or {}).get('orb_session_id')
                                        if orb_sid and (sym, orb_sid) in micro_orb_traded:
                                            continue
                            except Exception:
                                pass
                        elif s_k == 'DEFAULT':
                            # Asset & Timeframe Guard: Institutional Core operates on 15m, 30m, 1h, 4h
                            if tf not in ['15m', '30m', '1h', '4h']:
                                incompatible_cache.add((s_k, sym, tf))
                                continue
                            if any(m in sym.upper() for m in ['XAU', 'GOLD', 'BTC', 'ETH', 'XAG', 'SILVER']):
                                incompatible_cache.add((s_k, sym, tf))
                                continue

                            # Institutional Core 5-Pillar Confluence (Trend, Pullback/Breakout, Candle, RSI, ATR)
                            if len(historical_slice) >= 100:
                                c_s = historical_slice['close']
                                o_s = historical_slice['open']
                                l_s = historical_slice['low']
                                h_s = historical_slice['high']
                                ema20_series = c_s.ewm(span=20, adjust=False).mean()
                                ema20 = float(ema20_series.iloc[-1])
                                ema20_prev = float(ema20_series.iloc[-2]) if len(ema20_series) >= 2 else ema20
                                ema50 = float(c_s.ewm(span=50, adjust=False).mean().iloc[-1])

                                # RSI 14 calculation
                                delta = c_s.diff()
                                gain = (delta.where(delta > 0, 0)).rolling(14).mean()
                                loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
                                rs = gain / (loss.replace(0, np.nan) + 1e-9)
                                rsi_series = 100 - (100 / (1 + rs))
                                rsi_val = float(rsi_series.iloc[-1]) if len(rsi_series) > 0 and not np.isnan(rsi_series.iloc[-1]) else 50.0
                                sma200_series = c_s.rolling(min(len(c_s), 200), min_periods=50).mean()
                                sma200 = float(sma200_series.iloc[-1])
                                sma200_prev = float(sma200_series.iloc[-4]) if len(sma200_series) >= 4 else sma200
                                slope_up_200 = sma200 >= sma200_prev * 0.9998
                                slope_down_200 = sma200 <= sma200_prev * 1.0002

                                # ADX 14 Trend Strength
                                up_m = h_s.diff()
                                down_m = -l_s.diff()
                                p_dm = pd.Series(np.where((up_m > down_m) & (up_m > 0), up_m, 0.0), index=c_s.index)
                                m_dm = pd.Series(np.where((down_m > up_m) & (down_m > 0), down_m, 0.0), index=c_s.index)
                                tr_d = pd.concat([h_s - l_s, (h_s - c_s.shift(1)).abs(), (l_s - c_s.shift(1)).abs()], axis=1).max(axis=1)
                                sm_tr = tr_d.rolling(14).mean()
                                p_di = (p_dm.rolling(14).mean() / sm_tr.replace(0, np.nan)) * 100.0
                                m_di = (m_dm.rolling(14).mean() / sm_tr.replace(0, np.nan)) * 100.0
                                dx_v = (abs(p_di - m_di) / (p_di + m_di).replace(0, np.nan)) * 100.0
                                adx_s = dx_v.rolling(14).mean()
                                adx_val = float(adx_s.iloc[-1]) if not np.isnan(adx_s.iloc[-1]) else 20.0

                                is_gold = any(m in sym.upper() for m in ['XAU', 'GOLD'])
                                req_adx = 24.0 if is_gold else 21.0
                                req_cand_body = 0.35 * cur_atr if is_gold else 0.25 * cur_atr

                                cand_act = None
                                cand_rng = max(h_s.iloc[-1] - l_s.iloc[-1], 1e-6)
                                cand_body = abs(cur_close - o_s.iloc[-1])
                                is_buy_trend = (ema20 > ema50) and (ema50 > sma200) and ((ema20 - ema50) >= 0.20 * cur_atr) and (ema20 >= ema20_prev * 0.9999) and (cur_close > sma200) and slope_up_200 and (adx_val >= req_adx)
                                is_buy_trigger = (l_s.iloc[-1] <= ema20 * 1.001 and cur_close >= ema20) or (c_s.iloc[-2] <= ema20 and cur_close > ema20)
                                is_buy_candle = cur_close > o_s.iloc[-1] and cur_close >= c_s.iloc[-2] and ((cur_close - l_s.iloc[-1]) >= 0.58 * cand_rng) and (cand_rng >= 0.45 * cur_atr) and (cand_body >= req_cand_body)
                                is_buy_rsi = (45.0 <= rsi_val <= 62.0)

                                is_sell_trend = (ema20 < ema50) and (ema50 < sma200) and ((ema50 - ema20) >= 0.20 * cur_atr) and (ema20 <= ema20_prev * 1.0001) and (cur_close < sma200) and slope_down_200 and (adx_val >= req_adx)
                                is_sell_trigger = (h_s.iloc[-1] >= ema20 * 0.999 and cur_close <= ema20) or (c_s.iloc[-2] >= ema20 and cur_close < ema20)
                                is_sell_candle = cur_close < o_s.iloc[-1] and cur_close <= c_s.iloc[-2] and ((cur_close - l_s.iloc[-1]) <= 0.28 * cand_rng) and (cand_rng >= 0.45 * cur_atr) and (cand_body >= req_cand_body)
                                is_sell_rsi = (38.0 <= rsi_val <= 55.0)

                                if is_buy_trend and is_buy_trigger and is_buy_candle and is_buy_rsi:
                                    cand_act = 'BUY'
                                elif is_sell_trend and is_sell_trigger and is_sell_candle and is_sell_rsi:
                                    cand_act = 'SELL'

                                if cand_act and htf_filter_enabled and len(historical_slice) >= 40:
                                    htf_span = min(200, len(historical_slice))
                                    ema_htf = float(c_s.ewm(span=htf_span, adjust=False).mean().iloc[-1])
                                    if cand_act == 'BUY' and (cur_close < ema_htf or cur_close < sma200):
                                        cand_act = None
                                    elif cand_act == 'SELL' and (cur_close > ema_htf or cur_close > sma200):
                                        cand_act = None

                                if cand_act == 'BUY':
                                    st_res = {
                                        'strategy_key': 'DEFAULT',
                                        'strategy_name': 'Institutional Core 5/5 Pillar',
                                        'action': 'BUY',
                                        'confidence': 88.0,
                                        'breakeven_mode': breakeven_mode,
                                        'trade_setup': {'stop_loss': cur_close - 1.80 * cur_atr}
                                    }
                                elif cand_act == 'SELL':
                                    st_res = {
                                        'strategy_key': 'DEFAULT',
                                        'strategy_name': 'Institutional Core 5/5 Pillar',
                                        'action': 'SELL',
                                        'confidence': 88.0,
                                        'breakeven_mode': breakeven_mode,
                                        'trade_setup': {'stop_loss': cur_close + 1.80 * cur_atr}
                                    }

                        if not st_res or st_res.get('action') not in ['BUY', 'SELL']:
                            continue

                        if max_consec_sl_strat_day > 0 and s_k in strategy_daily_sl_locked:
                            strategy_daily_sl_signals_blocked[s_k] = strategy_daily_sl_signals_blocked.get(s_k, 0) + 1
                            continue

                        # UNIVERSAL HTF (Higher Timeframe) Trend Confluence Guard (Matching Autonomous Engine lines 2301-2303)
                        # Streamers evaluate their own native trend/fanning rules; generic HTF guard only applies to DEFAULT
                        if htf_filter_enabled and s_k == 'DEFAULT':
                            clean_dir = 'BUY' if 'BUY' in str(st_res.get('action', '')).upper() else ('SELL' if 'SELL' in str(st_res.get('action', '')).upper() else '')
                            if clean_dir:
                                htf_tf = HTFConfluenceChecker.get_htf_timeframe(tf)
                                df_htf_feed = data_feeds.get(sym, {}).get(htf_tf)
                                if df_htf_feed is None:
                                    for alt_htf in ['4h', '1h']:
                                        if alt_htf in data_feeds.get(sym, {}) and alt_htf != tf:
                                            df_htf_feed = data_feeds[sym][alt_htf]
                                            break
                                if df_htf_feed is not None and len(df_htf_feed) > 0:
                                    htf_slice = df_htf_feed[df_htf_feed['timestamp'] <= cur_time]
                                    if len(htf_slice) >= 15:
                                        is_htf_ok, _, _ = HTFConfluenceChecker.check_alignment(sym, tf, clean_dir, df_htf=htf_slice)
                                        if not is_htf_ok:
                                            continue
                                elif len(historical_slice) >= 40:
                                    c_sma200 = float(historical_slice['close'].rolling(min(len(historical_slice), 200), min_periods=20).mean().iloc[-1])
                                    if clean_dir == 'BUY' and cur_close < c_sma200 * 0.995:
                                        continue
                                    elif clean_dir == 'SELL' and cur_close > c_sma200 * 1.005:
                                        continue

                        conf = float(st_res.get('confidence', 50.0))
                        # Enforce Minimum Pillars / Confidence Threshold (DEFAULT only, matching Autonomous Manager lines 2204-2205)
                        if s_k == 'DEFAULT':
                            min_conf = 85.0 if min_pillars == 5 else (75.0 if min_pillars == 4 else (65.0 if min_pillars == 3 else 50.0))
                            if conf < min_conf:
                                continue

                        triggered_candidates.append(st_res)

                    if triggered_candidates:
                        # Select highest-conviction setup
                        best_candidate = max(triggered_candidates, key=lambda x: float(x.get('confidence', 0)))
                        setup = best_candidate.get('trade_setup') or {}

                        c_act = best_candidate.get('action')
                        c_strat_key = best_candidate.get('strategy_key', 'DEFAULT')
                        c_strat_name = best_candidate.get('strategy_name', c_strat_key)
                        _user_loose_be = bool(cfg.get('loose_breakeven', False)) or str(cfg.get('breakeven_mode', '')).lower().strip() == 'loose'
                        if c_strat_key in BOOK_1M_SCALPER_KEYS:
                            c_be_mode = 'no_early_be'
                        elif str(best_candidate.get('breakeven_mode') or '').upper() == 'NO_EARLY_BE':
                            if _user_loose_be:
                                c_be_mode = 'loose'
                            elif smart_solution_enabled:
                                c_be_mode = 'smart_breathing_be'
                            else:
                                c_be_mode = 'no_early_be'
                        elif smart_solution_enabled:
                            c_be_mode = 'smart_breathing_be'
                        elif breakeven_mode in ('tight', 'loose'):
                            c_be_mode = breakeven_mode
                        else:
                            c_be_mode = str(best_candidate.get('breakeven_mode') or 'tight').lower().strip()

                        cand_rng = cur_high - cur_low
                        slippage_dist = self.compute_slippage_distance(sym, slippage_pips, candle_range=cand_rng, atr=cur_atr)
                        _exec_mode_cfg_u = str(settings.get('execution_mode', 'NATIVE') or 'NATIVE').upper().strip()
                        if _exec_mode_cfg_u == 'MARKET':
                            setup_entry_type = 'MARKET'
                        elif _exec_mode_cfg_u == 'LIMIT':
                            setup_entry_type = 'LIMIT'
                        else:
                            setup_entry_type = str(setup.get('entry_type', 'MARKET')).upper().strip()
                        setup_stop_price = float(setup.get('stop_price', 0.0) or 0.0)
                        setup_limit_price = float(setup.get('limit_price', 0.0) or 0.0)
                        is_limit_order = (setup_entry_type == 'LIMIT' and setup_limit_price > 0)
                        is_stop_limit_order = (setup_entry_type == 'STOP_LIMIT' and setup_stop_price > 0 and setup_limit_price > 0)
                        # Limit / Stop-Limit orders anchor at trigger price and pay exit slippage on SL only.
                        # Market orders pay full entry slippage immediately.
                        if is_limit_order:
                            c_entry = setup_limit_price
                            _entry_slip_applied = 0.0
                            _exit_slip_dist = slippage_dist
                        elif is_stop_limit_order:
                            c_entry = (setup_stop_price + cur_spread) if c_act == 'BUY' else setup_stop_price
                            _entry_slip_applied = 0.0
                            _exit_slip_dist = slippage_dist
                        else:
                            # Enforce Bid/Ask Execution Geometry & Slippage: BUY at Ask = Close + Spread + Slippage; SELL at Bid = Close - Slippage
                            c_entry = (cur_close + cur_spread + slippage_dist) if c_act == 'BUY' else (cur_close - slippage_dist)
                            _entry_slip_applied = slippage_dist
                            _exit_slip_dist = 0.0
                        setup_sl = float(setup.get('stop_loss', 0.0))
                        setup_tp1 = float(setup.get('tp1', 0.0))
                        setup_tp2 = float(setup.get('tp2', 0.0))
                        setup_tp3 = float(setup.get('tp3', 0.0))

                        # Load Dynamic Multipliers and Booking Percentages
                        bt_sl_mult = float(cfg.get('sl_atr_mult', 1.80) or 1.80)
                        bt_tp1_mult = float(cfg.get('tp1_atr_mult', 0.55) or 0.55)
                        bt_tp2_mult = float(cfg.get('tp2_rr_mult', 1.15) or 1.15)
                        bt_tp3_mult = float(cfg.get('tp3_rr_mult', 2.20) or 2.20)
                        bt_tp1_bk = float(cfg['tp1_booking_pct']) if cfg.get('tp1_booking_pct') is not None else 65.0
                        bt_tp2_bk = float(cfg['tp2_booking_pct']) if cfg.get('tp2_booking_pct') is not None else 20.0
                        bt_tp3_bk = float(cfg['tp3_booking_pct']) if cfg.get('tp3_booking_pct') is not None else 15.0
                        booking_pcts = (bt_tp1_bk, bt_tp2_bk, bt_tp3_bk)

                        has_custom_geom = (
                            abs(bt_sl_mult - 1.80) > 0.01 or
                            abs(bt_tp1_mult - 0.55) > 0.01 or
                            abs(bt_tp2_mult - 1.15) > 0.01 or
                            abs(bt_tp3_mult - 2.20) > 0.01
                        )
                        has_custom_booking = (
                            abs(bt_tp1_bk - 65.0) > 0.1 or
                            abs(bt_tp2_bk - 20.0) > 0.1 or
                            abs(bt_tp3_bk - 15.0) > 0.1
                        )

                        if c_strat_key in MICRO_SCALP_KEYS:
                            if c_strat_key == 'SESSION_MICRO_ORB_BREAKOUT' and setup.get('orb_session_id'):
                                micro_orb_traded.add((sym, setup.get('orb_session_id')))
                            if c_strat_key == 'VELOCITY_EMA_RIBBON_SCALPER':
                                velocity_last_bar[(sym, tf)] = idx
                            elif c_strat_key == 'APEX_VWAP_MICRO_PULLBACK':
                                apex_last_bar[(sym, tf)] = idx
                            elif c_strat_key in QUANT_1M_HIGH_WR_KEYS:
                                quant_1m_last_bar[(c_strat_key, sym, tf)] = idx
                            elif c_strat_key in MOMENTUM_1M_SNIPER_KEYS and setup.get('session_cap_id'):
                                sk_cap = (c_strat_key, sym, setup.get('session_cap_id'))
                                mom_1m_session_counts[sk_cap] = mom_1m_session_counts.get(sk_cap, 0) + 1
                            # Strict UI authority: if UI/cfg explicitly supplies booking_pcts, ALWAYS honor them unconditionally.
                            if ('tp1_booking_pct' not in cfg) and ('tp2_booking_pct' not in cfg) and ('tp3_booking_pct' not in cfg):
                                if isinstance(setup.get('booking_pcts'), (tuple, list)) and len(setup.get('booking_pcts')) == 3:
                                    booking_pcts = tuple(float(x) for x in setup['booking_pcts'])

                        if c_strat_key == 'NEWS_POST_T1M_PULLBACK_SNIPER' and setup_sl > 0:
                            # Isolated Post-News Sniper always preserves its verified 1.0R TP / 100% booking
                            c_sl = setup_sl
                            sl_dist = abs(c_entry - c_sl) or cur_atr
                            c_tp1 = setup_tp1 if setup_tp1 > 0 else ((c_entry + sl_dist) if c_act == 'BUY' else (c_entry - sl_dist))
                            c_tp2 = c_tp1
                            c_tp3 = c_tp1
                            booking_pcts = (100.0, 0.0, 0.0)
                        elif c_strat_key == 'B2_HTF_TREND_MICRO_PULLBACK' and setup_sl > 0:
                            _b2_custom_geom = (
                                abs(bt_sl_mult - 1.00) > 0.01 or
                                abs(bt_tp1_mult - 2.00) > 0.01 or
                                abs(bt_tp2_mult - 2.00) > 0.01 or
                                abs(bt_tp3_mult - 2.00) > 0.01
                            )
                            _b2_custom_bk = (
                                abs(bt_tp1_bk - 100.0) > 0.1 or
                                abs(bt_tp2_bk - 0.0) > 0.1 or
                                abs(bt_tp3_bk - 0.0) > 0.1
                            )
                            if _b2_custom_geom:
                                eff_atr_geom = float(setup.get('atr_14_signal', 0.0) or cur_atr)
                                sl_dist = bt_sl_mult * eff_atr_geom
                                if c_act == 'BUY':
                                    c_sl = c_entry - sl_dist
                                    c_tp1 = c_entry + (bt_tp1_mult * eff_atr_geom)
                                    c_tp2 = c_entry + (bt_tp2_mult * sl_dist)
                                    c_tp3 = c_entry + (bt_tp3_mult * sl_dist)
                                else:
                                    c_sl = c_entry + sl_dist
                                    c_tp1 = max(c_entry * 0.001, c_entry - (bt_tp1_mult * eff_atr_geom))
                                    c_tp2 = max(c_entry * 0.001, c_entry - (bt_tp2_mult * sl_dist))
                                    c_tp3 = max(c_entry * 0.001, c_entry - (bt_tp3_mult * sl_dist))
                            else:
                                # Untouched B2 Sniper preserves exact 4-bar swing SL (1.0-1.8 ATR) & fixed 2.0R TP
                                c_sl = setup_sl
                                sl_dist = abs(c_entry - c_sl) or cur_atr
                                c_tp1 = setup_tp1
                                c_tp2 = setup_tp1
                                c_tp3 = setup_tp1
                            booking_pcts = (bt_tp1_bk, bt_tp2_bk, bt_tp3_bk) if _b2_custom_bk else (100.0, 0.0, 0.0)
                            if not _user_loose_be and not smart_solution_enabled:
                                c_be_mode = 'no_early_be'
                        elif c_strat_key == 'TOM_HOUGAARD' and setup_sl > 0 and (
                            (symbol_strategy_overrides.get(f"{sym}::TOM_HOUGAARD") or {}).get('override_tp_r')
                        ):
                            _th_ov = symbol_strategy_overrides.get(f"{sym}::TOM_HOUGAARD") or {}
                            _th_custom_geom = (
                                abs(bt_sl_mult - 1.00) > 0.01 or
                                abs(bt_tp1_mult - 2.00) > 0.01 or
                                abs(bt_tp2_mult - 2.00) > 0.01 or
                                abs(bt_tp3_mult - 2.00) > 0.01
                            )
                            _th_custom_bk = (
                                abs(bt_tp1_bk - 100.0) > 0.1 or
                                abs(bt_tp2_bk - 0.0) > 0.1 or
                                abs(bt_tp3_bk - 0.0) > 0.1
                            )
                            _th_sl_m = bt_sl_mult if _th_custom_geom else float(_th_ov.get('override_sl_atr_mult', 1.50))
                            eff_atr_th = cur_atr if cur_atr > 0 else (abs(c_entry - setup_sl) / 1.80)
                            sl_dist = _th_sl_m * eff_atr_th
                            if _th_custom_geom:
                                if c_act == 'BUY':
                                    c_sl = c_entry - sl_dist
                                    c_tp1 = c_entry + (bt_tp1_mult * eff_atr_th)
                                    c_tp2 = c_entry + (bt_tp2_mult * sl_dist)
                                    c_tp3 = c_entry + (bt_tp3_mult * sl_dist)
                                else:
                                    c_sl = c_entry + sl_dist
                                    c_tp1 = max(c_entry * 0.001, c_entry - (bt_tp1_mult * eff_atr_th))
                                    c_tp2 = max(c_entry * 0.001, c_entry - (bt_tp2_mult * sl_dist))
                                    c_tp3 = max(c_entry * 0.001, c_entry - (bt_tp3_mult * sl_dist))
                            else:
                                _th_rr = float(_th_ov.get('override_tp_r', 1.0))
                                if c_act == 'BUY':
                                    c_sl = c_entry - sl_dist
                                    c_tp1 = c_tp2 = c_tp3 = c_entry + (_th_rr * sl_dist)
                                else:
                                    c_sl = c_entry + sl_dist
                                    c_tp1 = c_tp2 = c_tp3 = max(c_entry * 0.001, c_entry - (_th_rr * sl_dist))
                            booking_pcts = (bt_tp1_bk, bt_tp2_bk, bt_tp3_bk) if _th_custom_bk else (100.0, 0.0, 0.0)
                            if str(_th_ov.get('override_be_mode', '')).upper() == 'NO_EARLY_BE' and not _user_loose_be and not smart_solution_enabled:
                                c_be_mode = 'no_early_be'
                        elif c_strat_key == 'DEFAULT' or setup_sl <= 0 or has_custom_geom:
                            # Institutional Golden SL Geometry with customizable multiplier support (applies to ALL strategies incl. MICRO_SCALP_KEYS)
                            eff_atr_geom = cur_atr if cur_atr > 0 else (abs(c_entry - setup_sl) / 1.80 if setup_sl > 0 else 0.0)
                            sl_dist = bt_sl_mult * eff_atr_geom
                            if c_act == 'BUY':
                                c_sl = c_entry - sl_dist
                                c_tp1 = c_entry + (bt_tp1_mult * eff_atr_geom)
                                c_tp2 = c_entry + (bt_tp2_mult * sl_dist)
                                c_tp3 = c_entry + (bt_tp3_mult * sl_dist)
                            else:
                                c_sl = c_entry + sl_dist
                                c_tp1 = max(c_entry * 0.001, c_entry - (bt_tp1_mult * eff_atr_geom))
                                c_tp2 = max(c_entry * 0.001, c_entry - (bt_tp2_mult * sl_dist))
                                c_tp3 = max(c_entry * 0.001, c_entry - (bt_tp3_mult * sl_dist))
                        elif c_strat_key in MICRO_SCALP_KEYS and setup_sl > 0:
                            # Micro-Scalp Exact Strategy Geometry (unmodified default UI geometry)
                            c_sl = setup_sl
                            sl_dist = abs(c_entry - c_sl)
                            if sl_dist <= 0:
                                sl_dist = 1.5 * cur_atr
                            if c_act == 'BUY':
                                c_tp1 = setup_tp1 if setup_tp1 > c_entry else (c_entry + (1.5 * sl_dist))
                                c_tp2 = setup_tp2 if setup_tp2 > c_entry else (c_entry + (2.2 * sl_dist))
                                c_tp3 = setup_tp3 if setup_tp3 > c_entry else (c_entry + (3.0 * sl_dist))
                            else:
                                c_tp1 = setup_tp1 if (setup_tp1 > 0 and setup_tp1 < c_entry) else (c_entry - (1.5 * sl_dist))
                                c_tp2 = setup_tp2 if (setup_tp2 > 0 and setup_tp2 < c_entry) else (c_entry - (2.2 * sl_dist))
                                c_tp3 = setup_tp3 if (setup_tp3 > 0 and setup_tp3 < c_entry) else (c_entry - (3.0 * sl_dist))
                        else:
                            # Streamer Playbook Exact Geometry (Waqar Asim 5 pips, Ariel ORB, Steven Hart 1:2 R:R, Qullamaggie LOD, etc.)
                            c_sl = setup_sl
                            sl_dist = abs(c_entry - c_sl)
                            if sl_dist <= 0:
                                sl_dist = bt_sl_mult * cur_atr

                            min_tp1_dist = 0.33 * cur_atr
                            if c_act == 'BUY':
                                c_tp1 = setup_tp1 if setup_tp1 >= (c_entry + min_tp1_dist) else (c_entry + (bt_tp1_mult * cur_atr))
                                c_tp2 = setup_tp2 if setup_tp2 > c_entry else (c_entry + (bt_tp2_mult * sl_dist))
                                c_tp3 = setup_tp3 if setup_tp3 > c_entry else (c_entry + (bt_tp3_mult * sl_dist))
                            else:
                                c_tp1 = setup_tp1 if (setup_tp1 > 0 and setup_tp1 <= (c_entry - min_tp1_dist)) else (c_entry - (bt_tp1_mult * cur_atr))
                                c_tp2 = setup_tp2 if (setup_tp2 > 0 and setup_tp2 < c_entry) else (c_entry - (bt_tp2_mult * sl_dist))
                                c_tp3 = setup_tp3 if (setup_tp3 > 0 and setup_tp3 < c_entry) else (c_entry - (bt_tp3_mult * sl_dist))

                        # Determine symbol minimum volume (e.g. 0.10 for ETH, 0.01 for others)
                        sym_vol_min = self.compute_symbol_vol_min(sym)

                        # Lot Sizing: Batch Lot + Max Risk Cap ($) Auto-Scale Mode by default; Dynamic % sizing is opt-in only
                        effective_batch_lot = max(sym_vol_min, batch_lot_size)
                        unit_risk = self.convert_delta_to_usd(sl_dist, sym, cur_close, contract_size, 1.0, latest_prices)

                        use_dynamic_risk_sizing = bool(_ov_meta_bt.get('effective_use_dynamic_risk', cfg.get('use_dynamic_risk_sizing', False)))
                        dyn_allowed = use_dynamic_risk_sizing
                        micro_risk_pct = float(cfg.get('micro_risk_pct', 0.75) if cfg.get('micro_risk_pct') is not None else 0.75)
                        explicit_strat_risk = risk_pct_by_strategy.get(c_strat_key)
                        eff_risk_pct = 0.0
                        if dyn_allowed:
                            if bool(_ov_meta_bt.get('user_dynamic_risk_override', False)) and dynamic_risk_pct > 0:
                                eff_risk_pct = dynamic_risk_pct
                            elif explicit_strat_risk is not None and float(explicit_strat_risk) > 0:
                                eff_risk_pct = float(explicit_strat_risk)
                            elif c_strat_key in MICRO_SCALP_KEYS and micro_risk_pct > 0:
                                eff_risk_pct = micro_risk_pct
                            elif dynamic_risk_pct > 0:
                                eff_risk_pct = dynamic_risk_pct

                        if dyn_allowed and eff_risk_pct > 0 and unit_risk > 0:
                            target_risk_usd = max(0.0, balance) * (eff_risk_pct / 100.0)
                            if max_dollar_risk > 0:
                                target_risk_usd = min(target_risk_usd, max_dollar_risk)
                            dyn_lots = math.floor(((target_risk_usd / unit_risk) + 1e-9) / sym_vol_min) * sym_vol_min
                            effective_batch_lot = max(sym_vol_min, round(dyn_lots, 4))
                        elif max_dollar_risk > 0 and unit_risk > 0:
                            # Batch Lot + Max Risk Cap ($) Auto-Scale Mode: min(batch_lot_size, max_dollar_risk / unit_risk) floored to step
                            allowed_lots = max_dollar_risk / unit_risk
                            if effective_batch_lot > allowed_lots:
                                scaled_down = math.floor((allowed_lots + 1e-9) / sym_vol_min) * sym_vol_min
                                effective_batch_lot = max(sym_vol_min, round(scaled_down, 4))

                        lot_p1, lot_p2, lot_p3 = self.compute_batch_lot_split(effective_batch_lot, vol_min=sym_vol_min, vol_step=sym_vol_min, booking_pcts=booking_pcts)
                        tot_lots = round(lot_p1 + lot_p2 + lot_p3, 4)

                        # Calculate Dollar Risk with effective lots
                        dollar_risk = tot_lots * unit_risk

                        # Strict Dollar Risk Cap Enforcement: Never allow trade to exceed user-specified max_dollar_risk
                        if max_dollar_risk > 0 and dollar_risk > (max_dollar_risk + 1e-4):
                            continue

                        tf_mins_map = {
                            '1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30,
                            '1h': 60, '4h': 240, '1d': 1440, 'daily': 1440
                        }
                        tf_mins = tf_mins_map.get(str(tf).lower().strip(), 15)
                        entry_bar_close_time = cur_time + timedelta(minutes=tf_mins)

                        new_batch = {
                            'batch_id': next_trade_id,
                            'symbol': sym,
                            'broker_sym': broker_symbols.get(sym, sym),
                            'timeframe': tf,
                            'strategy_used': c_strat_key,
                            'strategy_name': c_strat_name,
                            'action': c_act,
                            'entry_price': round(c_entry, 5),
                            'spread_applied': round(cur_spread, 5),
                            'slippage_applied': round(_entry_slip_applied, 5),
                            'exit_slippage_dist': float(_exit_slip_dist),
                            'commission_rate': float(commission_by_symbol.get(sym, comm_per_lot)),
                            'entry_type': 'STOP_LIMIT' if is_stop_limit_order else ('LIMIT' if is_limit_order else ('ASK (Close+Spread)' if c_act == 'BUY' else 'BID (Close)')),
                            'stop_price': round(setup_stop_price, 5) if is_stop_limit_order else 0.0,
                            'limit_price': round(setup_limit_price, 5) if (is_limit_order or is_stop_limit_order) else 0.0,
                            'limit_expiry_bars': int(setup.get('limit_expiry_bars', 12 if is_stop_limit_order else 3) or (12 if is_stop_limit_order else 3)) if (is_limit_order or is_stop_limit_order) else 0,
                            'limit_placed_bar_idx': idx if (is_limit_order or is_stop_limit_order) else -1,
                            'total_lots': tot_lots,
                            'sl_price': round(c_sl, 5),
                            'tp1_price': round(c_tp1, 5),
                            'tp2_price': round(c_tp2, 5),
                            'tp3_price': round(c_tp3, 5),
                            'risk_usd': round(dollar_risk, 2),
                            'breakeven_mode': c_be_mode,
                            'smart_solution': smart_solution_enabled,
                            'breakeven_sl': round(c_entry, 5),
                            'soft_breakeven_sl': round(c_entry - (0.25 * cur_atr), 5) if c_act == 'BUY' else round(c_entry + (0.25 * cur_atr), 5),
                            'lot_tp1': lot_p1,
                            'lot_tp2': lot_p2,
                            'lot_tp3': lot_p3,
                            'remaining_lots': tot_lots,
                            'is_breakeven': False,
                            'tp1_hit': False,
                            'tp2_hit': False,
                            'accumulated_pnl': 0.0,
                            'realized_balance_credited': 0.0,
                            'executed_at': cur_time.isoformat(),
                            'entry_time': cur_time.isoformat(),
                            'entry_bar_close_time': entry_bar_close_time,
                            'entry_bar_idx': idx,
                            'max_hold_bars': int(setup.get('max_hold_bars', 0) or 0),
                            'max_hold_minutes': int(setup.get('max_hold_minutes', 0) or 0),
                            'sl_swing_ref': float(setup.get('sl_swing_ref', 0.0) or 0.0),
                            'atr_14_signal': float(setup.get('atr_14_signal', 0.0) or 0.0),
                            'tp_r': float(setup.get('tp_r', 2.0) or 2.0),
                            'min_sl_spread_mult': float(setup.get('min_sl_spread_mult', cfg.get('min_sl_spread_mult', 4.0)) or 4.0),
                            'dyn_risk_pct': float(eff_risk_pct) if (dyn_allowed and eff_risk_pct > 0) else 0.0,
                            'booking_pcts_used': tuple(booking_pcts),
                            'has_custom_geom': bool(c_strat_key == 'B2_HTF_TREND_MICRO_PULLBACK' and (
                                abs(bt_sl_mult - 1.00) > 0.01 or abs(bt_tp1_mult - 2.00) > 0.01 or
                                abs(bt_tp2_mult - 2.00) > 0.01 or abs(bt_tp3_mult - 2.00) > 0.01
                            )),
                            'custom_tp1_dist': float(abs(c_tp1 - c_entry)),
                            'custom_tp2_dist': float(abs(c_tp2 - c_entry)),
                            'custom_tp3_dist': float(abs(c_tp3 - c_entry)),
                            'be_trigger_r': float(setup.get('be_trigger_r', 0.0) or 0.0),
                            'orig_sl_dist': float(sl_dist),
                            'last_eval_time': cur_time,
                            'status': 'PENDING_MARKET_NEXT_OPEN' if (c_strat_key == 'B2_HTF_TREND_MICRO_PULLBACK' and setup.get('next_bar_open_entry') and not is_limit_order) else ('PENDING_STOP_LIMIT' if is_stop_limit_order else ('PENDING_LIMIT' if is_limit_order else 'OPEN'))
                        }
                        open_batches.append(new_batch)
                        strat_trade_counts[c_strat_key] = strat_trade_counts.get(c_strat_key, 0) + 1
                        trades_by_symbol[sym] = trades_by_symbol.get(sym, 0) + 1
                        last_entry_time_by_symbol[sym] = cur_time
                        next_trade_id += 1

            # ── C. Track Equity & Drawdown ────────────────────────────────────
            unrealized_pnl = 0.0
            for b in open_batches:
                if b.get('status') in ('PENDING_LIMIT', 'PENDING_STOP_LIMIT', 'PENDING_MARKET_NEXT_OPEN'):
                    continue
                b_sym = b['symbol']
                b_price = latest_prices.get(b_sym, b['entry_price'])
                b_c_size = self.compute_contract_size(b_sym)
                b_is_jpy = ('JPY' in b_sym.upper())
                b_sp = b.get('spread_applied', self.get_symbol_spread(b_sym, spread_maps))
                if b['action'] == 'BUY':
                    delta_p = b_price - b['entry_price']
                else:
                    delta_p = b['entry_price'] - (b_price + b_sp)
                u_val = self.convert_delta_to_usd(delta_p, b_sym, b_price, b_c_size, b['remaining_lots'], latest_prices)
                unrealized_pnl += u_val

            current_equity = balance + unrealized_pnl
            if current_equity > peak_equity:
                peak_equity = current_equity
            if balance > peak_balance:
                peak_balance = round(balance, 2)
            if balance < lowest_balance_ever:
                lowest_balance_ever = round(balance, 2)
                lowest_balance_time = cur_time.strftime("%Y-%m-%d %H:%M")
            if current_equity < lowest_equity_ever:
                lowest_equity_ever = round(current_equity, 2)

            dd_usd = peak_equity - current_equity
            dd_pct = (dd_usd / peak_equity * 100.0) if peak_equity > 0 else 0.0
            if dd_usd > max_drawdown_usd:
                max_drawdown_usd = dd_usd
            if dd_pct > max_drawdown_pct:
                max_drawdown_pct = dd_pct

            if (e_idx % 200 == 0) or (e_idx == total_events - 1):
                equity_curve.append((cur_time.strftime("%Y-%m-%d %H:%M"), round(current_equity, 2)))

            # Update progress & emit real-time live simulation stats
            current_prog = 0.35 + (0.60 * ((e_idx + 1) / max(total_events, 1)))
            now_perf = time.time()
            is_final_bar = (e_idx == total_events - 1)
            if progress_callback and ((now_perf - last_ui_update_time >= 2.5) or is_final_bar):
                comp_c = len(closed_batches)
                wins_c = sum(1 for b in closed_batches if float(b.get('profit', 0.0)) > 0.05)
                losses_c = sum(1 for b in closed_batches if float(b.get('profit', 0.0)) < -0.05)
                be_c = max(0, comp_c - wins_c - losses_c)
                prof_c = wins_c
                wr_c = round((prof_c / max(comp_c, 1)) * 100.0, 1) if comp_c > 0 else 0.0
                net_pnl_c = round(current_equity - initial_balance, 2)
                roi_c = round((net_pnl_c / initial_balance) * 100.0, 2)

                # Open batches preview (last 6 open positions with floating PnL using their own symbol price)
                open_preview = []
                for ob in open_batches[-6:]:
                    sym_c = ob['symbol']
                    c_size = self.compute_contract_size(sym_c)
                    c_is_jpy = ('JPY' in sym_c.upper())
                    sym_price = latest_prices.get(sym_c, ob['entry_price'])
                    ob_sp = ob.get('spread_applied', self.get_symbol_spread(sym_c, spread_maps))
                    delta_p = (sym_price - ob['entry_price']) if ob['action'] == 'BUY' else (ob['entry_price'] - (sym_price + ob_sp))
                    flt_rem = self.convert_delta_to_usd(delta_p, sym_c, sym_price, c_size, ob['remaining_lots'], latest_prices)
                    flt_pnl = round(ob.get('accumulated_pnl', 0.0) + flt_rem, 2)
                    open_preview.append({
                        'trade_id': ob.get('trade_id', ob.get('batch_id')),
                        'time': str(ob.get('executed_at', ''))[5:16],
                        'symbol': sym_c,
                        'timeframe': ob.get('timeframe'),
                        'strategy_name': ob.get('strategy_name', ob.get('strategy_used', 'DEFAULT')),
                        'action': ob.get('action'),
                        'entry_price': ob.get('entry_price'),
                        'sl_price': ob.get('sl_price'),
                        'floating_pnl': flt_pnl
                    })

                # Recent closed preview (last 8 closed trades)
                recent_closed_preview = []
                for cb in reversed(closed_batches[-8:]):
                    cb_stt = 'BREAKEVEN' if (cb.get('status') == 'BREAKEVEN' or cb.get('exit_reason') == 'BREAKEVEN_SL') else cb.get('status')
                    recent_closed_preview.append({
                        'trade_id': cb.get('trade_id', cb.get('batch_id')),
                        'time': str(cb.get('closed_at', cur_time))[:16],
                        'symbol': cb.get('symbol'),
                        'timeframe': cb.get('timeframe'),
                        'strategy_name': cb.get('strategy_name', cb.get('strategy_used', 'DEFAULT')),
                        'action': cb.get('action'),
                        'status': cb_stt,
                        'profit': round(cb.get('profit', 0.0), 2)
                    })

                # Real-time Strategy Performance Leaderboard
                live_leaderboard = self.compute_backtest_strategy_leaderboard(closed_batches, strategies)

                live_stats = {
                    'current_bar': e_idx + 1,
                    'total_bars': total_events,
                    'progress_pct': current_prog,
                    'date_from': d_from.strftime("%Y-%m-%d"),
                    'date_to': d_to.strftime("%Y-%m-%d"),
                    'cur_time': cur_time.strftime("%Y-%m-%d %H:%M"),
                    'balance': round(balance, 2),
                    'equity': round(current_equity, 2),
                    'net_pnl': net_pnl_c,
                    'roi_pct': roi_c,
                    'total_trades': len(closed_batches) + len(open_batches),
                    'completed_trades': comp_c,
                    'open_trades': len(open_batches),
                    'wins': wins_c,
                    'losses': losses_c,
                    'breakevens': be_c,
                    'win_rate': wr_c,
                    'strategy_counts': dict(strat_trade_counts),
                    'open_preview': open_preview,
                    'recent_closed': recent_closed_preview,
                    'leaderboard': live_leaderboard
                }
                self._live_stats = live_stats

                if progress_callback:
                    msg = f"Simulated {e_idx + 1}/{total_events} historical bars... ({cur_time.strftime('%Y-%m-%d %H:%M')})"
                    try:
                        progress_callback(current_prog, msg, live_stats)
                    except TypeError:
                        progress_callback(current_prog, msg)
                last_ui_update_time = now_perf

        # 4. Finalize Open Batches at End of Backtest Period or when stopped early
        sim_end_time = last_sim_time if ('last_sim_time' in locals() and last_sim_time) else d_to
        exit_reason = "USER_STOPPED" if self._stop_requested.is_set() else "END_OF_TEST_PERIOD"

        for b in open_batches:
            sym = b['symbol']
            tf = b['timeframe']
            df = data_feeds.get(sym, {}).get(tf)
            end_price = float(df['close'].iloc[-1]) if df is not None and len(df) > 0 else b['entry_price']
            contract_size = self.compute_contract_size(sym)
            delta_p = (end_price - b['entry_price']) if b['action'] == 'BUY' else (b['entry_price'] - end_price)
            rem_pnl = self.convert_delta_to_usd(delta_p, sym, end_price, contract_size, b['remaining_lots'], latest_prices)
            total_pnl = round(b['accumulated_pnl'] + rem_pnl, 2)
            already_credited = round(b.get('realized_balance_credited', 0.0), 2)
            balance += round(total_pnl - already_credited, 2)
            b['realized_balance_credited'] = total_pnl
            b['profit'] = total_pnl
            b['exit_price'] = round(end_price, 5)
            b['closed_at'] = sim_end_time.isoformat() if hasattr(sim_end_time, 'isoformat') else str(sim_end_time)
            b['exit_reason'] = exit_reason
            if b.get('is_breakeven'):
                b['status'] = "WIN" if total_pnl > 0 else "BREAKEVEN"
            elif total_pnl > 0:
                b['status'] = "WIN"
            else:
                b['status'] = "LOSS"
            closed_batches.append(b)

        open_batches = []
        equity = round(balance, 2)
        net_profit = round(equity - initial_balance, 2)
        roi_pct = round((net_profit / initial_balance) * 100.0, 2)

        # 5. Compute Detailed Analytics & Strategy Leaderboard
        total_trades = len(closed_batches)
        # User Trading Invariant & Tri-State Classification:
        # 1. BREAKEVEN (BE): Any trade where status is BREAKEVEN or exit_reason is TP1_BANKED_BE_EXIT or BREAKEVEN_SL or pure scratch
        # 2. LOSS (L): Any trade where status is LOSS or exit_reason is FULL_SL or (not tp1_hit and pnl < -0.15)
        # 3. WIN (W): Full runner expansion target reached (TP2/TP3 hit, status == 'WIN')
        # 4. Overall Win Rate: Percentage of all trades that locked positive profit (> $0.15 or TP1 banked)
        def _is_batch_be(batch_obj):
            p = float(batch_obj.get('profit', 0.0))
            return abs(p) <= 0.05

        def _is_batch_loss(batch_obj):
            p = float(batch_obj.get('profit', 0.0))
            return p < -0.05

        def _is_batch_win(batch_obj):
            p = float(batch_obj.get('profit', 0.0))
            return p > 0.00

        wins = sum(1 for b in closed_batches if _is_batch_win(b))
        losses = sum(1 for b in closed_batches if _is_batch_loss(b))
        breakevens = max(0, total_trades - wins - losses)

        # Institutional True-PnL Win Rate: strictly trades that closed in net positive dollar profit (> $0.05)
        profitable_trades = wins
        win_rate = round((profitable_trades / max(total_trades, 1)) * 100.0, 1) if total_trades > 0 else 0.0

        gross_profit = sum(b.get('profit', 0) for b in closed_batches if b.get('profit', 0) > 0)
        gross_loss = sum(abs(b.get('profit', 0)) for b in closed_batches if b.get('profit', 0) < 0)
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)

        # Calculate Biggest SL Loss, Biggest TP Win, SL Hits, and Max Consecutive Losses
        biggest_sl_loss = 0.0
        biggest_tp_win = 0.0
        sl_hits = 0
        cur_cons_losses = 0
        cur_cons_loss_usd = 0.0
        max_cons_losses = 0
        max_cons_loss_usd = 0.0

        sorted_closed_for_run = sorted(
            closed_batches,
            key=lambda b: str(b.get('closed_at') or b.get('executed_at') or '')
        )
        for b in sorted_closed_for_run:
            pnl = float(b.get('profit', 0.0))
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            tp1_hit = bool(b.get('tp1_hit', False))
            is_be = (stt == 'BREAKEVEN') or ('BE' in exit_r) or (abs(pnl) <= 0.15)
            is_loss = (not is_be) and ((stt == 'LOSS') or ('FULL_SL' in exit_r) or (not tp1_hit and pnl < -0.15))

            if is_loss:
                sl_hits += 1
                if abs(pnl) > biggest_sl_loss:
                    biggest_sl_loss = round(abs(pnl), 2)
                cur_cons_losses += 1
                cur_cons_loss_usd += abs(pnl)
                if cur_cons_losses > max_cons_losses:
                    max_cons_losses = cur_cons_losses
                if cur_cons_loss_usd > max_cons_loss_usd:
                    max_cons_loss_usd = cur_cons_loss_usd
            else:
                cur_cons_losses = 0
                cur_cons_loss_usd = 0.0

            if pnl > 0.15 and pnl > biggest_tp_win:
                biggest_tp_win = round(pnl, 2)

        # 6. Compute Granular Reports: Weekly Breakdown, Daily Breakdown, Pair Breakdown, and Capital Preservation
        weekly_breakdown = self.compute_weekly_breakdown(closed_batches, d_from, d_to)
        daily_breakdown = self.compute_daily_breakdown(closed_batches, d_from, d_to)
        pair_breakdown = self.compute_pair_breakdown(closed_batches, symbols)
        standalone_sims = self.compute_standalone_strategy_simulations(closed_batches, initial_balance, strategies)
        capital_safety = self.compute_capital_safety(
            initial_balance=initial_balance,
            peak_balance=peak_balance,
            lowest_balance_ever=lowest_balance_ever,
            lowest_balance_time=lowest_balance_time,
            lowest_equity_ever=lowest_equity_ever,
            final_balance=equity,
            news_shield_saves=news_shield_saves
        )

        # 7. Compute Backtest Strategy Leaderboard
        leaderboard = self.compute_backtest_strategy_leaderboard(closed_batches, strategies)

        results = {
            'status': 'STOPPED' if self._stop_requested.is_set() else 'COMPLETED',
            'is_synthetic_feed': is_synthetic_feed,
            'data_warnings': data_warnings,
            'backtest_executed_at': datetime.now(timezone.utc).isoformat(),
            'date_from': d_from.strftime("%Y-%m-%d"),
            'date_to': d_to.strftime("%Y-%m-%d"),
            'simulated_until': sim_end_time.strftime("%Y-%m-%d %H:%M") if hasattr(sim_end_time, 'strftime') else str(sim_end_time),
            'initial_balance': initial_balance,
            'final_balance': equity,
            'net_profit': net_profit,
            'roi_pct': roi_pct,
            'total_trades': total_trades,
            'wins': wins,
            'losses': losses,
            'breakevens': breakevens,
            'win_rate': win_rate,
            'gross_profit': round(gross_profit, 2),
            'gross_loss': round(gross_loss, 2),
            'profit_factor': profit_factor,
            'max_drawdown_usd': round(max_drawdown_usd, 2),
            'max_drawdown_pct': round(max_drawdown_pct, 2),
            'biggest_sl_loss': biggest_sl_loss,
            'biggest_tp_win': biggest_tp_win,
            'sl_hits': sl_hits,
            'max_cons_losses': max_cons_losses,
            'max_cons_loss_usd': round(max_cons_loss_usd, 2),
            'weekly_breakdown': weekly_breakdown,
            'daily_breakdown': daily_breakdown,
            'pair_breakdown': pair_breakdown,
            'standalone_strategy_simulations': standalone_sims,
            'capital_safety': capital_safety,
            'lowest_balance_ever': lowest_balance_ever,
            'lowest_balance_time': lowest_balance_time,
            'peak_balance': peak_balance,
            'is_account_zeroed': capital_safety['is_account_zeroed'],
            'news_shield_saves': news_shield_saves,
            'news_blackout_blocks': news_blackout_blocks,
            'daily_cb_triggered_days': sorted(daily_cb_triggered_days),
            'daily_cb_trigger_count': len(daily_cb_triggered_days),
            'max_daily_loss_pct': max_daily_loss_pct,
            'max_consecutive_sl_per_strategy_day': max_consec_sl_strat_day,
            'strategy_daily_sl_lockouts_triggered': strategy_daily_sl_lockouts_triggered,
            'strategy_daily_sl_lockout_days': strategy_daily_sl_lockout_days,
            'strategy_daily_sl_signals_blocked': strategy_daily_sl_signals_blocked,
            'is_synthetic_feed': is_synthetic_feed,
            'equity_curve': equity_curve,
            'leaderboard': leaderboard,
            'closed_batches': closed_batches,
            'settings_used': {k: v for k, v in cfg.items() if k != 'preloaded_feeds'}
        }

        # Save to disk unless explicitly skipped (parallel research sweeps)
        if not cfg.get('skip_state_save', False):
            self.save_results(results)
        self._is_running = False

        if progress_callback:
            progress_callback(1.0, f"Backtest complete! Net Profit: ${net_profit:+,.2f} ({win_rate}% Win Rate)")

        return results

    @classmethod
    def compute_standalone_strategy_simulations(
        cls,
        closed_batches: List[Dict[str, Any]],
        initial_balance: float = 100.0,
        active_strategy_keys: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """
        Simulates each strategy operating on its own independent, isolated account
        starting with initial_balance. Computes Initial Balance, Lowest Balance Ever (Trough),
        Peak Balance Reached, Balance Remaining, Net PnL, ROI, Max Drawdown ($ / %),
        Capital Survival, Trades, Win Rate, Consecutive Losses, and Best Timeframes / Pairs.
        """
        if not active_strategy_keys:
            active_strategy_keys = sorted(list({b.get('strategy_used') for b in closed_batches if b.get('strategy_used')}))
        if not active_strategy_keys:
            active_strategy_keys = ['DEFAULT']

        sorted_batches = sorted(
            closed_batches,
            key=lambda b: str(b.get('closed_at') or b.get('executed_at') or '')
        )

        def _is_be(b):
            p = float(b.get('profit', 0.0))
            return abs(p) <= 0.05

        def _is_loss(b):
            p = float(b.get('profit', 0.0))
            return p < -0.05

        def _is_win(b):
            p = float(b.get('profit', 0.0))
            return p > 0.00

        results = []
        for k in active_strategy_keys:
            s_name = AVAILABLE_STRATEGIES.get(k, k)
            s_batches = [b for b in sorted_batches if b.get('strategy_used') == k]

            cur_bal = float(initial_balance)
            peak_bal = float(initial_balance)
            lowest_bal = float(initial_balance)
            lowest_time = '-'
            peak_time = '-'
            max_dd_usd = 0.0
            max_dd_pct = 0.0
            account_blown = False

            cur_c = 0
            cur_usd = 0.0
            max_c = 0
            max_usd = 0.0
            wins = 0
            losses = 0
            bes = 0
            gp = 0.0
            gl = 0.0
            biggest_sl = 0.0
            biggest_tp = 0.0
            strat_tfs: Dict[str, Dict[str, Any]] = {}
            strat_pairs: Dict[str, Dict[str, Any]] = {}

            for b in s_batches:
                pnl = float(b.get('profit', 0.0))
                c_time = str(b.get('closed_at') or b.get('executed_at') or '')
                tf = str(b.get('timeframe', ''))
                sym = str(b.get('symbol', ''))
                tp1_hit = bool(b.get('tp1_hit', False))

                cur_bal += pnl
                if cur_bal > peak_bal:
                    peak_bal = round(cur_bal, 2)
                    peak_time = c_time[:16] if c_time else '-'
                if cur_bal < lowest_bal:
                    lowest_bal = round(cur_bal, 2)
                    lowest_time = c_time[:16] if c_time else '-'

                dd_usd = peak_bal - cur_bal
                if dd_usd > max_dd_usd:
                    max_dd_usd = round(dd_usd, 2)
                dd_pct = (dd_usd / peak_bal) * 100.0 if peak_bal > 0 else 100.0
                if dd_pct > max_dd_pct:
                    max_dd_pct = round(dd_pct, 2)

                if cur_bal <= 0:
                    account_blown = True

                is_b = _is_be(b)
                is_l = _is_loss(b)
                is_w = (not is_b) and (not is_l)
                is_prof = (pnl > 0.15) or tp1_hit or is_w

                if is_b:
                    bes += 1
                    if pnl > 0: gp += pnl
                    elif pnl < 0: gl += abs(pnl)
                    cur_c = 0
                    cur_usd = 0.0
                elif is_l:
                    losses += 1
                    gl += abs(pnl)
                    if abs(pnl) > biggest_sl:
                        biggest_sl = round(abs(pnl), 2)
                    cur_c += 1
                    cur_usd += abs(pnl)
                    if cur_c > max_c:
                        max_c = cur_c
                    if cur_usd > max_usd:
                        max_usd = cur_usd
                else:
                    wins += 1
                    gp += pnl
                    if pnl > biggest_tp:
                        biggest_tp = round(pnl, 2)
                    cur_c = 0
                    cur_usd = 0.0

                if tf:
                    t_entry = strat_tfs.setdefault(tf, {'trades': 0, 'wins': 0, 'pnl': 0.0})
                    t_entry['trades'] += 1
                    t_entry['pnl'] += pnl
                    if is_prof:
                        t_entry['wins'] += 1

                if sym:
                    p_entry = strat_pairs.setdefault(sym, {'trades': 0, 'wins': 0, 'pnl': 0.0})
                    p_entry['trades'] += 1
                    p_entry['pnl'] += pnl
                    if is_prof:
                        p_entry['wins'] += 1

            trades = len(s_batches)
            net_pnl = round(cur_bal - initial_balance, 2)
            roi_pct = round((net_pnl / initial_balance) * 100.0, 2) if initial_balance > 0 else 0.0
            prof_cnt = sum(1 for b in s_batches if float(b.get('profit', 0.0)) > 0.00)
            win_rate = round((prof_cnt / max(trades, 1)) * 100.0, 1) if trades > 0 else 0.0
            pf = round(gp / gl, 2) if gl > 0 else (99.9 if gp > 0 else 0.0)

            def _rank_best(entries_dict):
                valid = []
                for name, d in entries_dict.items():
                    tr = d.get('trades', 0)
                    if tr <= 0: continue
                    w = d.get('wins', 0)
                    p = round(float(d.get('pnl', 0.0)), 2)
                    wr = round((w / max(tr, 1)) * 100.0, 1)
                    d['win_rate'] = wr
                    d['pnl'] = p
                    is_p = 1 if p > 0.05 else (0 if p >= -0.05 else -1)
                    score = p * (wr / 100.0) if p > 0 else p * (2.0 - (wr / 100.0))
                    valid.append((name, d, is_p, score, p, wr, tr))
                valid.sort(key=lambda x: (x[2], x[3], x[4], x[5], x[6]), reverse=True)
                return valid

            t_ranked = _rank_best(strat_tfs)
            btf = ', '.join([f"{t[0]} ({t[1]['win_rate']:.0f}%)" for t in t_ranked[:2]]) if t_ranked else '-'
            btf_tip = ' | '.join([f"{t[0]}: ${t[1]['pnl']:+,.2f} PnL ({t[1]['win_rate']:.1f}% WR, {t[1]['trades']}T)" for t in t_ranked[:2]]) if t_ranked else 'No trades'

            p_ranked = _rank_best(strat_pairs)
            bpr = ', '.join([f"{p[0]} ({p[1]['win_rate']:.0f}%)" for p in p_ranked[:2]]) if p_ranked else '-'
            bpr_tip = ' | '.join([f"{p[0]}: ${p[1]['pnl']:+,.2f} PnL ({p[1]['win_rate']:.1f}% WR, {p[1]['trades']}T)" for p in p_ranked[:2]]) if p_ranked else 'No trades'

            if trades == 0:
                badge = "💤 NO TRADES"
                badge_color = "#64748b"
            elif account_blown or cur_bal <= 0:
                badge = "💀 BLOWN"
                badge_color = "#ef4444"
            elif cur_bal >= initial_balance * 2.0:
                badge = "🚀 2x+ CAPITAL"
                badge_color = "#10b981"
            elif cur_bal >= initial_balance * 1.5:
                badge = "💎 +50% GAIN"
                badge_color = "#10b981"
            elif cur_bal > initial_balance:
                badge = "✅ PROFITABLE"
                badge_color = "#34d399"
            elif cur_bal == initial_balance:
                badge = "⚖️ BREAKEVEN"
                badge_color = "#f59e0b"
            elif lowest_bal < initial_balance * 0.5:
                badge = "⚠️ HIGH DD"
                badge_color = "#f97316"
            else:
                badge = "🔴 DRAWDOWN"
                badge_color = "#f87171"

            results.append({
                'strategy_key': k,
                'strategy_name': s_name,
                'initial_balance': round(initial_balance, 2),
                'lowest_balance': round(lowest_bal, 2),
                'lowest_time': lowest_time,
                'peak_balance': round(peak_bal, 2),
                'peak_time': peak_time,
                'final_balance': round(cur_bal, 2),
                'net_pnl': net_pnl,
                'roi_pct': roi_pct,
                'max_drawdown_usd': max_dd_usd,
                'max_drawdown_pct': max_dd_pct,
                'survival_badge': badge,
                'survival_color': badge_color,
                'trades': trades,
                'wins': wins,
                'losses': losses,
                'breakevens': bes,
                'win_rate': win_rate,
                'profit_factor': pf,
                'max_cons_losses': max_c,
                'max_cons_loss_usd': round(max_usd, 2),
                'biggest_sl': biggest_sl,
                'biggest_tp': biggest_tp,
                'best_timeframes': btf,
                'best_timeframes_tooltip': btf_tip,
                'best_pairs': bpr,
                'best_pairs_tooltip': bpr_tip
            })

        results.sort(key=lambda x: (x['net_pnl'], x['roi_pct']), reverse=True)
        return results

    @classmethod
    def compute_weekly_breakdown(
        cls,
        closed_batches: List[Dict[str, Any]],
        d_from: Any,
        d_to: Any
    ) -> List[Dict[str, Any]]:
        """
        Generates granular chronological week-by-week performance analytics,
        mirroring audit reports with Trades, W/L/BE, WR%, Net PnL, PF,
        TP1, TP2, TP3, SL, Max Single SL Hit, and Max Single TP Win.
        """
        def _is_be(b):
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            p = float(b.get('profit', 0.0))
            return (stt == 'BREAKEVEN') or ('BE' in exit_r) or (abs(p) <= 0.05)

        def _is_loss(b):
            if _is_be(b):
                return False
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            p = float(b.get('profit', 0.0))
            return (p < -0.05) or (stt == 'LOSS') or ('FULL_SL' in exit_r)

        def _is_win(b):
            return not _is_be(b) and not _is_loss(b)

        # Standardize dates
        try:
            start_dt = d_from if isinstance(d_from, datetime) else datetime.fromisoformat(str(d_from))
        except Exception:
            start_dt = datetime.now() - timedelta(days=30)
        try:
            end_dt = d_to if isinstance(d_to, datetime) else datetime.fromisoformat(str(d_to))
        except Exception:
            end_dt = datetime.now()

        if start_dt.tzinfo is not None:
            start_dt = start_dt.replace(tzinfo=None)
        if end_dt.tzinfo is not None:
            end_dt = end_dt.replace(tzinfo=None)

        weekly_rows = []
        cur_w_start = start_dt
        week_idx = 1

        while cur_w_start < end_dt:
            cur_w_end = min(cur_w_start + timedelta(days=7), end_dt)
            w_batches = []
            for b in closed_batches:
                c_str = b.get('closed_at') or b.get('executed_at')
                if not c_str:
                    continue
                try:
                    c_dt = datetime.fromisoformat(str(c_str).replace('Z', '+00:00'))
                    if c_dt.tzinfo is not None:
                        c_dt = c_dt.replace(tzinfo=None)
                except Exception:
                    continue

                if cur_w_end >= end_dt:
                    if cur_w_start <= c_dt <= cur_w_end:
                        w_batches.append(b)
                else:
                    if cur_w_start <= c_dt < cur_w_end:
                        w_batches.append(b)

            w_trades = len(w_batches)
            w_bes = sum(1 for b in w_batches if _is_be(b))
            w_losses = sum(1 for b in w_batches if _is_loss(b))
            w_wins = sum(1 for b in w_batches if _is_win(b))
            w_prof = sum(1 for b in w_batches if float(b.get('profit', 0.0)) > 0.05)
            w_wr = round((w_prof / max(w_trades, 1)) * 100.0, 1) if w_trades > 0 else 0.0
            w_pnl = round(sum(b.get('profit', 0.0) for b in w_batches), 2)

            w_gp = sum(b.get('profit', 0.0) for b in w_batches if b.get('profit', 0.0) > 0)
            w_gl = sum(abs(b.get('profit', 0.0)) for b in w_batches if b.get('profit', 0.0) < 0)
            w_pf = round(w_gp / w_gl, 2) if w_gl > 0 else (99.9 if w_gp > 0 else 0.0)

            w_tp1 = sum(1 for b in w_batches if b.get('tp1_hit') or 'TP1' in str(b.get('exit_reason', '')).upper())
            w_tp2 = sum(1 for b in w_batches if b.get('tp2_hit') or 'TP2' in str(b.get('exit_reason', '')).upper())
            w_tp3 = sum(1 for b in w_batches if 'TP3' in str(b.get('exit_reason', '')).upper())
            w_sl = sum(1 for b in w_batches if _is_loss(b))

            w_max_sl = 0.0
            w_max_tp = 0.0
            w_cur_c = 0
            w_cur_usd = 0.0
            w_max_c = 0
            w_max_usd = 0.0
            w_sorted = sorted(w_batches, key=lambda b: str(b.get('closed_at') or b.get('executed_at') or ''))

            for b in w_sorted:
                p = float(b.get('profit', 0.0))
                if p < -0.15 and abs(p) > w_max_sl:
                    w_max_sl = round(abs(p), 2)
                if p > 0.15 and p > w_max_tp:
                    w_max_tp = round(p, 2)
                if _is_loss(b):
                    w_cur_c += 1
                    w_cur_usd += abs(p)
                    if w_cur_c > w_max_c:
                        w_max_c = w_cur_c
                    if w_cur_usd > w_max_usd:
                        w_max_usd = w_cur_usd
                else:
                    w_cur_c = 0
                    w_cur_usd = 0.0

            weekly_rows.append({
                'week_number': week_idx,
                'week_label': f"Week {week_idx} ({cur_w_start.strftime('%b %d')} - {cur_w_end.strftime('%b %d')})",
                'start_date': cur_w_start.strftime("%Y-%m-%d"),
                'end_date': cur_w_end.strftime("%Y-%m-%d"),
                'trades': w_trades,
                'wins': w_wins,
                'losses': w_losses,
                'breakevens': w_bes,
                'win_rate': w_wr,
                'net_pnl': w_pnl,
                'profit_factor': w_pf,
                'tp1_hits': w_tp1,
                'tp2_hits': w_tp2,
                'tp3_hits': w_tp3,
                'sl_hits': w_sl,
                'max_sl': w_max_sl,
                'max_tp': w_max_tp,
                'max_cons_losses': w_max_c,
                'max_cons_loss_usd': round(w_max_usd, 2)
            })

            week_idx += 1
            cur_w_start = cur_w_end

        return weekly_rows

    @classmethod
    def compute_daily_breakdown(
        cls,
        closed_batches: List[Dict[str, Any]],
        d_from: Any,
        d_to: Any,
        exclude_weekends: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Generates granular chronological day-by-day performance analytics,
        mirroring audit reports with Date, Day Name, Trades, W/L/BE, WR%, Net PnL, PF,
        TP1, TP2, TP3, SL, Max Single SL Hit, and Max Single TP Win.
        """
        def _is_be(b):
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            p = float(b.get('profit', 0.0))
            return (stt == 'BREAKEVEN') or ('BE' in exit_r) or (abs(p) <= 0.05)

        def _is_loss(b):
            if _is_be(b):
                return False
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            p = float(b.get('profit', 0.0))
            return (p < -0.05) or (stt == 'LOSS') or ('FULL_SL' in exit_r)

        def _is_win(b):
            return not _is_be(b) and not _is_loss(b)

        # Standardize dates
        try:
            start_dt = d_from if isinstance(d_from, datetime) else datetime.fromisoformat(str(d_from))
        except Exception:
            start_dt = datetime.now() - timedelta(days=30)
        try:
            end_dt = d_to if isinstance(d_to, datetime) else datetime.fromisoformat(str(d_to))
        except Exception:
            end_dt = datetime.now()

        if start_dt.tzinfo is not None:
            start_dt = start_dt.replace(tzinfo=None)
        if end_dt.tzinfo is not None:
            end_dt = end_dt.replace(tzinfo=None)

        start_date = start_dt.date()
        end_date = end_dt.date()

        # Pre-index batches by date string (YYYY-MM-DD) for blazing O(1) daily lookup
        batches_by_date: Dict[str, List[Dict[str, Any]]] = {}
        for b in closed_batches:
            c_str = b.get('closed_at') or b.get('executed_at')
            if not c_str:
                continue
            try:
                c_d = datetime.fromisoformat(str(c_str).replace('Z', '+00:00')).date()
                if c_d < start_date:
                    start_date = c_d
                if c_d > end_date:
                    end_date = c_d
                d_key = c_d.strftime("%Y-%m-%d")
            except Exception:
                d_key = str(c_str)[:10]
            batches_by_date.setdefault(d_key, []).append(b)

        daily_rows = []
        cur_d = start_date

        while cur_d <= end_date:
            if exclude_weekends and cur_d.weekday() in (5, 6):
                cur_d += timedelta(days=1)
                continue
            d_key = cur_d.strftime("%Y-%m-%d")
            d_batches = batches_by_date.get(d_key, [])

            d_trades = len(d_batches)
            d_bes = sum(1 for b in d_batches if _is_be(b))
            d_losses = sum(1 for b in d_batches if _is_loss(b))
            d_wins = sum(1 for b in d_batches if _is_win(b))
            d_prof = sum(1 for b in d_batches if float(b.get('profit', 0.0)) > 0.00)
            d_wr = round((d_prof / max(d_trades, 1)) * 100.0, 1) if d_trades > 0 else 0.0
            d_pnl = round(sum(b.get('profit', 0.0) for b in d_batches), 2)

            d_gp = sum(b.get('profit', 0.0) for b in d_batches if b.get('profit', 0.0) > 0)
            d_gl = sum(abs(b.get('profit', 0.0)) for b in d_batches if b.get('profit', 0.0) < 0)
            d_pf = round(d_gp / d_gl, 2) if d_gl > 0 else (99.9 if d_gp > 0 else 0.0)

            d_tp1 = sum(1 for b in d_batches if b.get('tp1_hit') or 'TP1' in str(b.get('exit_reason', '')).upper())
            d_tp2 = sum(1 for b in d_batches if b.get('tp2_hit') or 'TP2' in str(b.get('exit_reason', '')).upper())
            d_tp3 = sum(1 for b in d_batches if 'TP3' in str(b.get('exit_reason', '')).upper())
            d_sl = sum(1 for b in d_batches if _is_loss(b))

            d_max_sl = 0.0
            d_max_tp = 0.0
            d_cur_c = 0
            d_cur_usd = 0.0
            d_max_c = 0
            d_max_usd = 0.0
            d_sorted = sorted(d_batches, key=lambda b: str(b.get('closed_at') or b.get('executed_at') or ''))

            for b in d_sorted:
                p = float(b.get('profit', 0.0))
                if p < -0.15 and abs(p) > d_max_sl:
                    d_max_sl = round(abs(p), 2)
                if p > 0.15 and p > d_max_tp:
                    d_max_tp = round(p, 2)
                if _is_loss(b):
                    d_cur_c += 1
                    d_cur_usd += abs(p)
                    if d_cur_c > d_max_c:
                        d_max_c = d_cur_c
                    if d_cur_usd > d_max_usd:
                        d_max_usd = d_cur_usd
                else:
                    d_cur_c = 0
                    d_cur_usd = 0.0

            daily_rows.append({
                'date': d_key,
                'day_name': cur_d.strftime("%A"),
                'day_label': f"{d_key} ({cur_d.strftime('%A')})",
                'trades': d_trades,
                'wins': d_wins,
                'losses': d_losses,
                'breakevens': d_bes,
                'win_rate': d_wr,
                'net_pnl': d_pnl,
                'profit_factor': d_pf,
                'tp1_hits': d_tp1,
                'tp2_hits': d_tp2,
                'tp3_hits': d_tp3,
                'sl_hits': d_sl,
                'max_sl': d_max_sl,
                'max_tp': d_max_tp,
                'max_cons_losses': d_max_c,
                'max_cons_loss_usd': round(d_max_usd, 2)
            })

            cur_d += timedelta(days=1)

        return daily_rows


    @classmethod
    def compute_pair_breakdown(
        cls,
        closed_batches: List[Dict[str, Any]],
        symbols: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """
        Computes granular per-trading-pair performance table with
        Trades, W/L/BE, Win Rate %, Net PnL, Profit Factor,
        Max Single SL Hit, and Max Single TP Win.
        """
        def _is_be(b):
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            p = float(b.get('profit', 0.0))
            return (stt == 'BREAKEVEN') or ('BE' in exit_r) or (abs(p) <= 0.05)

        def _is_loss(b):
            if _is_be(b):
                return False
            stt = str(b.get('status', '')).upper()
            exit_r = str(b.get('exit_reason', '')).upper()
            p = float(b.get('profit', 0.0))
            return (p < -0.05) or (stt == 'LOSS') or ('FULL_SL' in exit_r)

        def _is_win(b):
            return not _is_be(b) and not _is_loss(b)

        if not symbols:
            symbols = sorted(list({b.get('symbol') for b in closed_batches if b.get('symbol')}))

        pair_rows = []
        for s in symbols:
            s_batches = [b for b in closed_batches if b.get('symbol') == s]
            s_trades = len(s_batches)
            if s_trades == 0:
                continue

            s_bes = sum(1 for b in s_batches if _is_be(b))
            s_losses = sum(1 for b in s_batches if _is_loss(b))
            s_wins = sum(1 for b in s_batches if _is_win(b))
            s_prof = sum(1 for b in s_batches if float(b.get('profit', 0.0)) > 0.05)
            s_wr = round((s_prof / max(s_trades, 1)) * 100.0, 1) if s_trades > 0 else 0.0
            s_pnl = round(sum(b.get('profit', 0.0) for b in s_batches), 2)

            s_gp = sum(b.get('profit', 0.0) for b in s_batches if b.get('profit', 0.0) > 0)
            s_gl = sum(abs(b.get('profit', 0.0)) for b in s_batches if b.get('profit', 0.0) < 0)
            s_pf = round(s_gp / s_gl, 2) if s_gl > 0 else (99.9 if s_gp > 0 else 0.0)

            s_max_sl = 0.0
            s_max_tp = 0.0
            s_cur_c = 0
            s_cur_usd = 0.0
            s_max_c = 0
            s_max_usd = 0.0
            s_sorted = sorted(s_batches, key=lambda b: str(b.get('closed_at') or b.get('executed_at') or ''))
            strat_pnl_map = {}

            for b in s_sorted:
                p = float(b.get('profit', 0.0))
                sk = b.get('strategy_used', 'DEFAULT')
                strat_pnl_map[sk] = strat_pnl_map.get(sk, 0.0) + p
                if p < -0.15 and abs(p) > s_max_sl:
                    s_max_sl = round(abs(p), 2)
                if p > 0.15 and p > s_max_tp:
                    s_max_tp = round(p, 2)
                if _is_loss(b):
                    s_cur_c += 1
                    s_cur_usd += abs(p)
                    if s_cur_c > s_max_c:
                        s_max_c = s_cur_c
                    if s_cur_usd > s_max_usd:
                        s_max_usd = s_cur_usd
                else:
                    s_cur_c = 0
                    s_cur_usd = 0.0

            top_sk = max(strat_pnl_map.items(), key=lambda x: x[1])[0] if strat_pnl_map else '-'
            top_strat_name = AVAILABLE_STRATEGIES.get(top_sk, top_sk)

            pair_rows.append({
                'symbol': s,
                'trades': s_trades,
                'wins': s_wins,
                'losses': s_losses,
                'breakevens': s_bes,
                'win_rate': s_wr,
                'net_pnl': s_pnl,
                'profit_factor': s_pf,
                'max_sl': s_max_sl,
                'max_tp': s_max_tp,
                'max_cons_losses': s_max_c,
                'max_cons_loss_usd': round(s_max_usd, 2),
                'top_strategy': top_strat_name
            })

        pair_rows.sort(key=lambda x: x['net_pnl'], reverse=True)
        return pair_rows

    @classmethod
    def compute_capital_safety(
        cls,
        initial_balance: float,
        peak_balance: float,
        lowest_balance_ever: float,
        lowest_balance_time: str,
        lowest_equity_ever: float,
        final_balance: float,
        news_shield_saves: int = 0
    ) -> Dict[str, Any]:
        """
        Assesses capital safety and account survival metrics to definitively
        confirm whether the account ever zeroed or sustained critical drawdown.
        """
        is_account_zeroed = (lowest_balance_ever <= 0.0) or (lowest_equity_ever <= 0.0)
        capital_preserved = (not is_account_zeroed) and (lowest_balance_ever >= initial_balance * 0.70)

        if is_account_zeroed:
            badge = "❌ CAPITAL ZEROED / BLOWN OUT"
            color = "#ef4444"
            desc = "Account balance breached $0.00 during historical simulation."
        elif lowest_balance_ever < (initial_balance * 0.50):
            badge = "⚠️ CRITICAL DRAWDOWN (>50% Capital Dipped)"
            color = "#f59e0b"
            desc = f"Account survived, but dipped heavily to ${lowest_balance_ever:,.2f}."
        elif lowest_balance_ever < (initial_balance * 0.70):
            badge = "⚡ MODERATE DRAWDOWN (30-50% Dip)"
            color = "#f59e0b"
            desc = f"Account dipped to ${lowest_balance_ever:,.2f} before recovering."
        else:
            badge = "✅ CAPITAL 100% PRESERVED (NO BLOWOUT RISK)"
            color = "#10b981"
            desc = f"Capital remained rock-solid. Lowest balance touched was ${lowest_balance_ever:,.2f}."

        return {
            'initial_balance': round(initial_balance, 2),
            'peak_balance': round(peak_balance, 2),
            'lowest_balance_ever': round(lowest_balance_ever, 2),
            'lowest_balance_time': lowest_balance_time,
            'lowest_equity_ever': round(lowest_equity_ever, 2),
            'final_balance': round(final_balance, 2),
            'is_account_zeroed': is_account_zeroed,
            'capital_preserved': capital_preserved,
            'preservation_badge': badge,
            'preservation_color': color,
            'preservation_desc': desc,
            'news_shield_saves': news_shield_saves
        }

    @classmethod
    def compute_backtest_strategy_leaderboard(
        cls,
        closed_batches: List[Dict[str, Any]],
        active_strategy_keys: List[str]
    ) -> List[Dict[str, Any]]:
        """
        Ranks all active strategies based on backtest performance,
        including Biggest SL Hit and SL Hits columns.
        """
        stats_map: Dict[str, Dict[str, Any]] = {}
        strat_tfs: Dict[str, Dict[str, Dict[str, Any]]] = {k: {} for k in active_strategy_keys}
        strat_pairs: Dict[str, Dict[str, Dict[str, Any]]] = {k: {} for k in active_strategy_keys}
        # Per-symbol breakdown per strategy: {strat_key: {sym: {wins,losses,breakevens,pnl}}}
        strat_sym_breakdown: Dict[str, Dict[str, Dict[str, Any]]] = {k: {} for k in active_strategy_keys}

        for k in active_strategy_keys:
            strat_full_name = AVAILABLE_STRATEGIES.get(k, k)
            stats_map[k] = {
                'strategy_key': k,
                'strategy_name': strat_full_name,
                'total_trades': 0,
                'wins': 0,
                'losses': 0,
                'breakevens': 0,
                'win_rate': 0.0,
                'net_pnl': 0.0,
                'net_loss': 0.0,
                'gross_profit': 0.0,
                'gross_loss': 0.0,
                'profit_factor': 0.0,
                'biggest_sl_loss': 0.0,
                'sl_hits': 0,
                'tp_hits': 0,
                'tp2_hits': 0,
                'biggest_tp': 0.0,
                'net_profit': 0.0,
                'active_trades': 0,
                'status_badge': '💤 NO TRADES',
                'best_timeframes': '-',
                'best_pairs': '-',
                'symbol_breakdown': {}
            }

        for b in closed_batches:
            k = b.get('strategy_used', 'DEFAULT')
            if k not in stats_map:
                continue

            pnl = float(b.get('profit', 0.0))
            stt = str(b.get('status', ''))
            tf = str(b.get('timeframe', ''))
            sym = str(b.get('symbol', ''))
            exit_r = str(b.get('exit_reason', ''))
            tp1_hit = bool(b.get('tp1_hit', False))

            stats_map[k]['total_trades'] += 1
            stats_map[k]['net_pnl'] += pnl

            # True Tri-State Classification:
            # 1. BREAKEVEN (BE): Any trade where status is BREAKEVEN or exit_reason is TP1_BANKED_BE_EXIT or BREAKEVEN_SL or pure scratch
            # 2. LOSS (L): Any trade where status is LOSS or exit_reason is FULL_SL or (not tp1_hit and pnl < -0.15)
            # 3. WIN (W): Full runner expansion target reached (TP2/TP3 hit, status == 'WIN')
            is_be = (stt == 'BREAKEVEN') or ('BE' in exit_r) or (abs(pnl) <= 0.15)
            is_loss = (not is_be) and ((stt == 'LOSS') or ('FULL_SL' in exit_r) or (not tp1_hit and pnl < -0.15))
            is_win = (not is_be) and (not is_loss)

            if is_be:
                stats_map[k]['breakevens'] += 1
                if pnl > 0:
                    stats_map[k]['gross_profit'] += pnl
                elif pnl < 0:
                    stats_map[k]['gross_loss'] += abs(pnl)
                if tp1_hit or ('TP' in exit_r):
                    stats_map[k]['tp_hits'] += 1
            elif is_loss:
                stats_map[k]['losses'] += 1
                stats_map[k]['sl_hits'] += 1
                stats_map[k]['gross_loss'] += abs(pnl)
                stats_map[k]['net_loss'] += pnl
                if abs(pnl) > stats_map[k]['biggest_sl_loss']:
                    stats_map[k]['biggest_sl_loss'] = round(abs(pnl), 2)
            else:
                stats_map[k]['wins'] += 1
                stats_map[k]['gross_profit'] += pnl
                if 'TP' in exit_r or tp1_hit:
                    stats_map[k]['tp_hits'] += 1
                if bool(b.get('tp2_hit', False)) or ('TP2' in exit_r):
                    stats_map[k]['tp2_hits'] += 1
            if pnl > 0.15 and pnl > stats_map[k]['biggest_tp']:
                stats_map[k]['biggest_tp'] = round(pnl, 2)

            is_profitable = pnl > 0.00
            if tf:
                if tf not in strat_tfs[k]:
                    strat_tfs[k][tf] = {'trades': 0, 'wins': 0, 'losses': 0, 'breakevens': 0, 'pnl': 0.0}
                strat_tfs[k][tf]['trades'] += 1
                strat_tfs[k][tf]['pnl'] += pnl
                if is_profitable:
                    strat_tfs[k][tf]['wins'] += 1
                if is_be:
                    strat_tfs[k][tf]['breakevens'] += 1
                elif is_loss:
                    strat_tfs[k][tf]['losses'] += 1

            if sym:
                if sym not in strat_pairs[k]:
                    strat_pairs[k][sym] = {'trades': 0, 'wins': 0, 'losses': 0, 'breakevens': 0, 'pnl': 0.0}
                strat_pairs[k][sym]['trades'] += 1
                strat_pairs[k][sym]['pnl'] += pnl
                if is_profitable:
                    strat_pairs[k][sym]['wins'] += 1
                if is_be:
                    strat_pairs[k][sym]['breakevens'] += 1
                elif is_loss:
                    strat_pairs[k][sym]['losses'] += 1

                # Per-symbol detailed breakdown (wins / losses / breakevens / pnl per symbol per strategy)
                if sym not in strat_sym_breakdown[k]:
                    strat_sym_breakdown[k][sym] = {'wins': 0, 'losses': 0, 'breakevens': 0, 'pnl': 0.0}
                strat_sym_breakdown[k][sym]['pnl'] += pnl
                if is_be:
                    strat_sym_breakdown[k][sym]['breakevens'] += 1
                elif is_loss:
                    strat_sym_breakdown[k][sym]['losses'] += 1
                else:
                    strat_sym_breakdown[k][sym]['wins'] += 1

        # Sort batches chronologically for consecutive streak analysis
        sorted_closed_for_lb = sorted(
            closed_batches,
            key=lambda b: str(b.get('closed_at') or b.get('executed_at') or '')
        )

        leaderboard = []
        for k, item in stats_map.items():
            # Calculate Max Consecutive Losses (Count) & Max Consecutive Loss ($)
            strat_batches = [b for b in sorted_closed_for_lb if b.get('strategy_used') == k]
            s_cur_c = 0
            s_cur_usd = 0.0
            s_max_c = 0
            s_max_usd = 0.0
            for b in strat_batches:
                p = float(b.get('profit', 0.0))
                stt = str(b.get('status', '')).upper()
                exit_r = str(b.get('exit_reason', '')).upper()
                tp1_hit = bool(b.get('tp1_hit', False))
                is_be = (stt == 'BREAKEVEN') or ('BE' in exit_r) or (abs(p) <= 0.15)
                is_l = (not is_be) and ((stt == 'LOSS') or ('FULL_SL' in exit_r) or (not tp1_hit and p < -0.15))
                if is_l:
                    s_cur_c += 1
                    s_cur_usd += abs(p)
                    if s_cur_c > s_max_c:
                        s_max_c = s_cur_c
                    if s_cur_usd > s_max_usd:
                        s_max_usd = s_cur_usd
                else:
                    s_cur_c = 0
                    s_cur_usd = 0.0

            item['max_cons_losses'] = s_max_c
            item['max_cons_loss_usd'] = round(s_max_usd, 2)
            wins = item['wins']
            losses = item['losses']
            bes = item['breakevens']
            trades = item['total_trades']
            net_pnl = round(item['net_pnl'], 2)
            item['net_pnl'] = net_pnl
            item['net_profit'] = round(item['gross_profit'], 2)
            item['net_loss'] = round(item['net_loss'], 2)
            item['biggest_tp'] = round(item['biggest_tp'], 2)
            item['tp_hits'] = int(item['tp_hits'])
            item['tp2_hits'] = int(item['tp2_hits'])
            item['active_trades'] = 0

            # Institutional True-PnL Win Rate: strictly trades that closed in net positive dollar profit
            prof_cnt = sum(1 for b in closed_batches if b.get('strategy_used') == k and float(b.get('profit', 0.0)) > 0.00)
            item['win_rate'] = round((prof_cnt / max(trades, 1)) * 100.0, 1) if trades > 0 else 0.0

            # Profit Factor
            gross_loss = item['gross_loss']
            item['profit_factor'] = round(item['gross_profit'] / gross_loss, 2) if gross_loss > 0 else (99.9 if item['gross_profit'] > 0 else 0.0)

            def _rank_best_entries(entries_dict):
                valid_entries = []
                for name, d in entries_dict.items():
                    tr = d.get('trades', 0)
                    if tr <= 0:
                        continue
                    w = d.get('wins', 0)
                    p = round(float(d.get('pnl', 0.0)), 2)
                    wr = round((w / max(tr, 1)) * 100.0, 1)
                    d['win_rate'] = wr
                    d['pnl'] = p

                    is_prof = 1 if p > 0.05 else (0 if p >= -0.05 else -1)
                    if p > 0:
                        score = p * (wr / 100.0)
                    else:
                        score = p * (2.0 - (wr / 100.0))
                    valid_entries.append((name, d, is_prof, score, p, wr, tr))

                valid_entries.sort(key=lambda x: (x[2], x[3], x[4], x[5], x[6]), reverse=True)
                return valid_entries

            # Best Timeframes (Ranked by Profitability + Win Rate)
            t_ranked = _rank_best_entries(strat_tfs[k])
            if t_ranked:
                item['best_timeframes'] = ', '.join([f"{t[0]} ({t[1]['win_rate']:.0f}%)" for t in t_ranked[:2]])
                item['best_timeframes_tooltip'] = ' | '.join([
                    f"{t[0]}: ${t[1]['pnl']:+,.2f} PnL ({t[1]['win_rate']:.1f}% WR, {t[1]['trades']}T)"
                    for t in t_ranked[:2]
                ])
                item['best_timeframes_raw'] = [t[0] for t in t_ranked[:2]]
            else:
                item['best_timeframes'] = '-'
                item['best_timeframes_tooltip'] = 'No trades recorded'
                item['best_timeframes_raw'] = []

            # Best Pairs (Ranked by Profitability + Win Rate)
            p_ranked = _rank_best_entries(strat_pairs[k])
            if p_ranked:
                item['best_pairs'] = ', '.join([f"{p[0]} ({p[1]['win_rate']:.0f}%)" for p in p_ranked[:2]])
                item['best_pairs_tooltip'] = ' | '.join([
                    f"{p[0]}: ${p[1]['pnl']:+,.2f} PnL ({p[1]['win_rate']:.1f}% WR, {p[1]['trades']}T)"
                    for p in p_ranked[:2]
                ])
                item['best_pairs_raw'] = [p[0] for p in p_ranked[:2]]
            else:
                item['best_pairs'] = '-'
                item['best_pairs_tooltip'] = 'No trades recorded'
                item['best_pairs_raw'] = []

            # Attach per-symbol breakdown (wins/losses/breakevens/pnl + win_rate per symbol)
            sym_bd = strat_sym_breakdown.get(k, {})
            formatted_breakdown = {}
            for s, sd in sym_bd.items():
                s_w = sd['wins']
                s_l = sd['losses']
                s_be = sd['breakevens']
                s_tot = s_w + s_l + s_be
                s_prof = sum(1 for b in closed_batches if b.get('strategy_used') == k and b.get('symbol') == s and float(b.get('profit', 0.0)) > 0.05)
                s_wr = round((s_prof / max(s_tot, 1)) * 100.0, 1) if s_tot > 0 else 0.0
                formatted_breakdown[s] = {
                    'wins': s_w,
                    'losses': s_l,
                    'breakevens': s_be,
                    'pnl': round(sd['pnl'], 2),
                    'win_rate': s_wr
                }
            item['symbol_breakdown'] = formatted_breakdown

            # Badge
            if trades == 0:
                item['status_badge'] = '💤 No Triggers'
            elif net_pnl > 0 and item['win_rate'] >= 65:
                item['status_badge'] = '🔥 Alpha Beast'
            elif net_pnl > 0:
                item['status_badge'] = '🟢 Profitable'
            elif bes > 0 and losses == 0:
                item['status_badge'] = '🛡️ Capital Guard'
            elif net_pnl < 0:
                item['status_badge'] = '🔴 Drawdown'
            else:
                item['status_badge'] = '⚖️ Neutral'

            leaderboard.append(item)

        # Sort by Net PnL descending
        leaderboard.sort(key=lambda x: (x['net_pnl'], x['win_rate'], x['wins']), reverse=True)

        for idx, item in enumerate(leaderboard, start=1):
            item['rank'] = idx
            if idx == 1:
                item['rank_display'] = '🥇 1'
            elif idx == 2:
                item['rank_display'] = '🥈 2'
            elif idx == 3:
                item['rank_display'] = '🥉 3'
            else:
                item['rank_display'] = f'#{idx}'

        return leaderboard

    @classmethod
    def is_weekend_batch(cls, b: Dict[str, Any]) -> bool:
        """Determines whether a batch was executed or closed on a weekend (Saturday or Sunday)."""
        c_str = b.get('closed_at') or b.get('executed_at')
        if not c_str:
            return False
        try:
            c_clean = str(c_str).replace('Z', '+00:00')
            dt = datetime.fromisoformat(c_clean)
            return dt.weekday() in (5, 6)
        except Exception:
            try:
                dt = datetime.strptime(str(c_str)[:10], "%Y-%m-%d")
                return dt.weekday() in (5, 6)
            except Exception:
                return False

    @classmethod
    def recompute_filtered_results(
        cls,
        raw_results: Dict[str, Any],
        exclude_weekends: bool = False,
        allowed_strategies: Optional[List[str]] = None,
        allowed_timeframes: Optional[List[str]] = None,
        allowed_symbols: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Dynamically filters closed batches and recalculates all backtest KPIs,
        Week-by-Week, Day-by-Day, Pairs breakdown, Leaderboard, and Standalone
        Strategy Simulations (Dedicated accounts).
        """
        if not raw_results or not isinstance(raw_results, dict):
            return raw_results
        has_strat_flt = allowed_strategies is not None
        has_tf_flt = allowed_timeframes is not None
        has_sym_flt = allowed_symbols is not None
        if not exclude_weekends and not has_strat_flt and not has_tf_flt and not has_sym_flt:
            return raw_results

        raw_closed = raw_results.get('closed_batches', [])
        if not raw_closed:
            return raw_results

        weekend_trades_excluded = 0
        filtered_batches = list(raw_closed)
        if exclude_weekends:
            _no_wknd = [b for b in filtered_batches if not cls.is_weekend_batch(b)]
            weekend_trades_excluded = len(filtered_batches) - len(_no_wknd)
            filtered_batches = _no_wknd
        if has_strat_flt:
            _s_set = {str(s) for s in allowed_strategies}
            filtered_batches = [
                b for b in filtered_batches
                if str(b.get('strategy_used') or b.get('strategy_key') or 'DEFAULT') in _s_set
            ]
        if has_tf_flt:
            _tf_set = {str(t).lower().strip() for t in allowed_timeframes}
            filtered_batches = [
                b for b in filtered_batches
                if str(b.get('timeframe') or '').lower().strip() in _tf_set
            ]
        if has_sym_flt:
            _sym_set = {str(x).upper().replace('/', '').strip() for x in allowed_symbols}
            filtered_batches = [
                b for b in filtered_batches
                if str(b.get('symbol') or '').upper().replace('/', '').strip() in _sym_set
            ]

        init_bal = float(raw_results.get('initial_balance', 10000.0))
        d_from = raw_results.get('date_from')
        d_to = raw_results.get('date_to')
        settings_used = raw_results.get('settings_used', {})
        symbols = list(allowed_symbols) if has_sym_flt else settings_used.get('selected_symbols')
        active_strats = list(allowed_strategies) if has_strat_flt else (
            settings_used.get('active_strategies') or [x.get('strategy_key') for x in raw_results.get('leaderboard', [])] or ['DEFAULT']
        )

        sorted_batches = sorted(
            filtered_batches,
            key=lambda b: str(b.get('closed_at') or b.get('executed_at') or '')
        )

        cur_balance = init_bal
        peak_balance = init_bal
        lowest_balance_ever = init_bal
        lowest_balance_time = "-"
        max_drawdown_usd = 0.0
        max_drawdown_pct = 0.0

        biggest_sl_loss = 0.0
        biggest_tp_win = 0.0
        sl_hits = 0
        cur_cons_losses = 0
        cur_cons_loss_usd = 0.0
        max_cons_losses = 0
        max_cons_loss_usd = 0.0
        gross_profit = 0.0
        gross_loss = 0.0
        wins = 0
        losses = 0
        breakevens = 0
        profitable_trades = 0

        for b in sorted_batches:
            pnl = float(b.get('profit', 0.0))
            cur_balance += pnl
            c_time_str = str(b.get('closed_at') or b.get('executed_at') or '')[:16]

            if cur_balance > peak_balance:
                peak_balance = round(cur_balance, 2)
            if cur_balance < lowest_balance_ever:
                lowest_balance_ever = round(cur_balance, 2)
                lowest_balance_time = c_time_str

            dd_u = peak_balance - cur_balance
            dd_p = (dd_u / peak_balance * 100.0) if peak_balance > 0 else 0.0
            if dd_u > max_drawdown_usd:
                max_drawdown_usd = round(dd_u, 2)
            if dd_p > max_drawdown_pct:
                max_drawdown_pct = round(dd_p, 2)

            is_be = abs(pnl) <= 0.05
            is_loss = pnl < -0.05
            is_win = pnl > 0.05

            if is_be:
                breakevens += 1
            elif is_loss:
                losses += 1
            else:
                wins += 1

            if pnl > 0.05:
                profitable_trades += 1

            if pnl > 0:
                gross_profit += pnl
            elif pnl < 0:
                gross_loss += abs(pnl)

            if is_loss:
                sl_hits += 1
                if abs(pnl) > biggest_sl_loss:
                    biggest_sl_loss = round(abs(pnl), 2)
                cur_cons_losses += 1
                cur_cons_loss_usd += abs(pnl)
                if cur_cons_losses > max_cons_losses:
                    max_cons_losses = cur_cons_losses
                if cur_cons_loss_usd > max_cons_loss_usd:
                    max_cons_loss_usd = round(cur_cons_loss_usd, 2)
            else:
                cur_cons_losses = 0
                cur_cons_loss_usd = 0.0

            if pnl > 0.15 and pnl > biggest_tp_win:
                biggest_tp_win = round(pnl, 2)

        tot_trades = len(sorted_batches)
        net_profit = round(cur_balance - init_bal, 2)
        roi_pct = round((net_profit / init_bal) * 100.0, 2) if init_bal > 0 else 0.0
        win_rate = round((profitable_trades / max(tot_trades, 1)) * 100.0, 1) if tot_trades > 0 else 0.0
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)

        # Recompute breakdown tables
        weekly_breakdown = cls.compute_weekly_breakdown(sorted_batches, d_from, d_to)
        daily_breakdown = cls.compute_daily_breakdown(sorted_batches, d_from, d_to, exclude_weekends=True)
        pair_breakdown = cls.compute_pair_breakdown(sorted_batches, symbols)
        standalone_sims = cls.compute_standalone_strategy_simulations(sorted_batches, init_bal, active_strats)
        news_saves = int(raw_results.get('news_shield_saves', 0))
        capital_safety = cls.compute_capital_safety(
            initial_balance=init_bal,
            peak_balance=peak_balance,
            lowest_balance_ever=lowest_balance_ever,
            lowest_balance_time=lowest_balance_time,
            lowest_equity_ever=lowest_balance_ever,
            final_balance=round(cur_balance, 2),
            news_shield_saves=news_saves
        )
        leaderboard = cls.compute_backtest_strategy_leaderboard(sorted_batches, active_strats)

        filtered_results = dict(raw_results)
        filtered_results.update({
            'initial_balance': init_bal,
            'final_balance': round(cur_balance, 2),
            'net_profit': net_profit,
            'roi_pct': roi_pct,
            'total_trades': tot_trades,
            'wins': wins,
            'losses': losses,
            'breakevens': breakevens,
            'win_rate': win_rate,
            'gross_profit': round(gross_profit, 2),
            'gross_loss': round(gross_loss, 2),
            'profit_factor': profit_factor,
            'max_drawdown_usd': max_drawdown_usd,
            'max_drawdown_pct': max_drawdown_pct,
            'biggest_sl_loss': biggest_sl_loss,
            'biggest_tp_win': biggest_tp_win,
            'sl_hits': sl_hits,
            'max_cons_losses': max_cons_losses,
            'max_cons_loss_usd': max_cons_loss_usd,
            'weekly_breakdown': weekly_breakdown,
            'daily_breakdown': daily_breakdown,
            'pair_breakdown': pair_breakdown,
            'leaderboard': leaderboard,
            'closed_batches': sorted_batches,
            'standalone_strategy_simulations': standalone_sims,
            'capital_safety': capital_safety,
            'is_weekend_filtered': True,
            'weekend_trades_excluded': weekend_trades_excluded
        })
        return filtered_results

    run_simulation = run_backtest


_BACKTEST_ENGINE_INSTANCE: Optional[MT5BacktestEngine] = None

def get_backtest_engine() -> MT5BacktestEngine:
    global _BACKTEST_ENGINE_INSTANCE
    if _BACKTEST_ENGINE_INSTANCE is None:
        _BACKTEST_ENGINE_INSTANCE = MT5BacktestEngine()
    return _BACKTEST_ENGINE_INSTANCE
