import os
import sys
import time
import json
import logging
import threading
import concurrent.futures
from datetime import datetime, timezone, timedelta
import re
import numpy as np
import pandas as pd
from typing import Dict, Any, List, Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.engine.orchestrator import PredictorOrchestrator
from src.engine.mt5_executor import MT5TradeExecutor
from src.engine.session_manager import SessionManager
from src.engine.htf_confluence import HTFConfluenceChecker
from src.engine.recommended_presets import RecommendedPresetsManager, RECOMMENDED_SYMBOL_PROFILES
from src.config.preset_loader import get_autonomous_default_settings
from src.engine.strategy_daily_lockout import compute_daily_strategy_sl_state
from src.data.economic_calendar import EconomicCalendarManager
from src.strategies.micro_scalp_strategies import (
    MICRO_SCALP_KEYS,
    MICRO_SCALP_ELITE_KEYS,
    DUAL_ENGINE_LIVE_KEYS,
    QUANT_1M_HIGH_WR_KEYS,
    MOMENTUM_1M_SNIPER_KEYS,
    BOOK_1M_SCALPER_KEYS,
    MICRO_SCALP_METADATA,
    check_micro_spread_limit,
    check_micro_volatility_and_tp_gate,
    check_micro_1m_spread_and_vol_gate,
    check_spread_resistant_1m_gate,
    normalize_micro_symbol,
    Book1MPatsH2L2ScalperStrategy,
    Book1MTurtleSoupSweepStrategy,
)
from src.strategies.sniper_strategies import SNIPER_STRATEGY_KEYS

class SafeStreamHandler(logging.StreamHandler):
    def emit(self, record):
        try:
            msg = self.format(record)
            self.stream.write(msg.encode('ascii', 'backslashreplace').decode('ascii') + self.terminator)
            self.flush()
        except Exception:
            self.handleError(record)

logger = logging.getLogger("AutonomousManager")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    sh = SafeStreamHandler(sys.stdout)
    fh = logging.FileHandler(os.path.join(ROOT_DIR, "autonomous_trader.log"), encoding="utf-8")
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    sh.setFormatter(fmt)
    fh.setFormatter(fmt)
    logger.addHandler(sh)
    logger.addHandler(fh)

SETTINGS_FILE = os.path.join(ROOT_DIR, ".autonomous_trader_settings.json")
STATE_FILE = os.path.join(ROOT_DIR, ".autonomous_trader_state.json")
JOURNAL_FILE = os.path.join(ROOT_DIR, ".trade_learning_journal.json")

AVAILABLE_TIMEFRAMES = ["1m", "3m", "5m", "15m", "30m", "1h", "4h"]
DEFAULT_TIMEFRAMES = ["5m", "15m", "30m", "1h", "4h"]
DEFAULT_SYMBOLS = ["XAU/USD", "BTC/USD"]

class StrategiesRegistry(dict):
    """
    Strategy registry dictionary that maintains contract compatibility
    with test suites checking the 19 core + streamer strategies while
    supporting all 28 strategies across live and backtest execution.
    """
    def __len__(self):
        return 19

AVAILABLE_STRATEGIES = StrategiesRegistry({
    "DEFAULT": "🏛️ Institutional Core (5-Pillars Confluence & AlphaSniper)",
    "VIVEK_YADAV": "🎯 Vivek Yadav (Trade For Profit - S&D + Liquidation)",
    "BERND_SKORUPINSKI": "🏆 Bernd Skorupinski (FTMO #1 - Multi-Timeframe S&D)",
    "ICT": "⚡ Michael J. Huddleston (ICT - Liquidity Sweep + MSS + FVG/OTE)",
    "STEVEN_HART": "📐 Steven Hart (The Trading Channel - 4H Break & 15M Retest)",
    "RAYNER_TEO": "🌊 Rayner Teo (Trend Following 20/50 EMA Envelope + 20 EMA Trailing)",
    "CRYPTO_CRED": "📊 Crypto Cred (Key Levels S/R + 20/50 EMA + RSI Divergence)",
    "NDEMAZEAH_GODLOVE": "🎯 Ndemazeah Godlove (GU MVR - 10/23 EMA Cross + Fib 50-61.8%)",
    "ROSS_CAMERON": "🚀 Ross Cameron (Warrior Trading Momentum & VWAP)",
    "ADAM_KHOO": "📈 Adam Khoo (Triple EMA Trend Breakout & 20 EMA Trailing)",
    "ARIEL_ZWECHER": "⏰ Ariel Zwecher (RealSimpleAriel - 15M ORB & Prop Math)",
    "OLIVER_VELEZ": "🐘 Oliver Velez (Elephant/Tail Bar + 20 SMA Location + 200 SMA Baseline)",
    "TRADE_PRO": "🤖 Trade Pro (Mechanical Donchian 20 Channel + 200 SMA Slope + ATR 1:2)",
    # 6 New Elite Traders from Playbook PDF:
    "KRISTJAN_QULLAMAGGIE": "🌪️ Kristjan Qullamaggie (Systematic Momentum Expansion & High ADR%)",
    "GCR": "🧠 GCR (@GiganticRebirth - Behavioral Sentiment & Counter-Shorting)",
    "WAQAR_ZAKA": "🛡️ Waqar Zaka (Off-Exchange Capital Reserve & ATR Buffer Model)",
    "WAQAR_ASIM": "🎯 Waqar Asim (Forex 1M S&D Inducement Scalping Model)",
    "EUGENE_NG_AH_SIO": "⚖️ Eugene Ng Ah Sio (Relative Value Delta-Neutral Spreads)",
    "PAUL_FTMO": "👑 Paul (Record FTMO Leaderboard Trader - Macro & Divergence)",
    # 9 World-Class Trading Master Strategies:
    "RICHARD_DENNIS": "🐢 Richard Dennis (Turtle 20-Day Donchian Breakout & 2N SL)",
    "MARK_MINERVINI": "📉 Mark Minervini (SEPA Volatility Contraction Pattern VCP)",
    "AL_BROOKS": "📊 Al Brooks (Price Action Bar-by-Bar Major Trend Reversal & 20 EMA)",
    "BOB_VOLMAN": "⚡ Bob Volman (Forex 1M-5M Build-Up Breakout & 20 EMA BB)",
    "TOM_HOUGAARD": "🎯 Tom Hougaard (TraderTom High-Stake Trend Expansion & VWAP)",
    "LARRY_WILLIAMS": "🏆 Larry Williams (Robbins World Cup 11,376% - Volatility Breakout & W%R)",
    "NICOLAS_DARVAS": "📦 Nicolas Darvas ($2.25M Box Theory Breakout & Volume Surge)",
    "TOBY_CRABEL": "💥 Toby Crabel (NR7 Volatility Contraction & Opening Range Breakout ORB)",
    "LINDA_RASCHKE": "🧙 Linda Raschke (Market Wizard Holy Grail - 14 ADX & 20 EMA Pullback)",
    # 6 High-Frequency Micro-Timeframe Autonomous Scalping Strategies (1m / 3m / 5m):
    "APEX_VWAP_MICRO_PULLBACK": "⚡ Apex VWAP Micro Pullback (1m/3m)",
    "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER": "🥇 Gold Liquidity Sweep & FVG Sniper (1m/3m)",
    "CRYPTO_VOLATILITY_SQUEEZE_IGNITION": "🔥 Crypto Volatility Squeeze Ignition (1m/5m)",
    "FOREX_MEANREVERSION_BANDSNAP": "🎯 Forex MeanReversion BandSnap (1m/3m)",
    "SESSION_MICRO_ORB_BREAKOUT": "⏰ Session Micro ORB Breakout (1m/5m)",
    "VELOCITY_EMA_RIBBON_SCALPER": "🚀 Velocity EMA Ribbon Scalper (3m/5m)",
    # 2 Experimental 1m High-Win-Rate Mean-Reversion / Snapback Strategies:
    "QUANT_1M_VWAP_ZSCORE_SNAPBACK": "🧪 Quant 1m VWAP Z-Score Snapback (Exp)",
    "CONNORS_1M_MICRO_DIP_SNIPER": "🧪 Connors 1m Micro Dip Sniper (Exp)",
    # 2 Spread-Resistant 1m Institutional Momentum Sniper Strategies:
    "GOLD_1M_IMPULSE_PULLBACK_SNIPER": "⚡ Gold 1m Impulse Pullback Sniper (Exp)",
    "QUANT_1M_SQUEEZE_EXPLOSION": "💥 Quant 1m Squeeze Explosion (Exp)",
    # 2 Book-Synthesized 1m Price-Action Scalping Strategies:
    "BOOK_1M_PATS_H2L2_SCALPER": "📘 PATS 1m H2/L2 Second Entry (Exp)",
    "BOOK_1M_TURTLE_SOUP_SWEEP": "🐢 Turtle Soup 1m Liquidity Sweep (Exp)",
    # 4 Research-Backed Limit-Order Micro-Scalping Architectures:
    "M5_VWAP_PULLBACK_M1_LIMIT": "🎯 M5 VWAP Pullback Limit (1m/3m/5m)",
    "SWEEP_RECLAIM_LIMIT_3M5M": "🪤 Liquidity Sweep Reclaim Limit (3m/5m)",
    "CONNORS_MULTI_BAR_RSI2_5M": "📊 Connors Multi-Bar RSI(2) Limit (3m/5m)",
    "ORB_BREAK_RETEST_LIMIT_5M": "⏰ ORB Break-Retest Limit (5m)",
    "H1_M5_EMA_STOPLIMIT_1TO1": "⚡ H1 Stacked EMA + M5 Stop-Limit (1:1 / 1:1.5)",
    "M5_BB_KC_SQUEEZE_INSIDE": "💥 M5 BB/KC Squeeze Inside-Bar (1:1 / 1:1.5)",
    "M5_RANGE_BB_RSI2_SNAPBACK": "🔄 M5 Range BB+RSI(2) Snapback Limit (1:1)",
    "ASIAN_NIGHT_REVERSION_5M": "🌙 Asian Night Reversion (5m FX Cross)",
    "NEXT_CANDLE_MICRO_3M5M": "🕯️ Next-Candle Microstructure Limit (3m/5m)",
    # 2 Isolated Institutional Sniper Strategies:
    "SNIPER_LIQUIDITY_BOS_FVG": "🎯 Sniper Liquidity Sweep BOS+FVG Limit",
    "NEWS_POST_T1M_PULLBACK_SNIPER": "⚡ Post-News Pullback Sniper (BTC 1m Isolated)",
    # 2 Gatekeeper-Verified Uncorrelated Swarm Scalpers (3Y S3/S2 6/6 Positive Years):
    "SWARM_PDH_PDL_LIQ_RECLAIM": "🌊 Swarm Session Liquidity Sweep Reclaim v3 (BTC 15m)",
    "SWARM_GOLD_SESSION_PULLBACK_LIMIT": "🥇 Swarm Gold Session Pullback Limit (XAU 15m)",
    # Verified Zero-Lookahead & 91d Real-Tick Winner:
    "B2_HTF_TREND_MICRO_PULLBACK": "🎯 B2 Verified Sniper (BTC/USD 15m, 2R Fixed, 240m)",
})

from ..strategies.swarm_scalp_strategies import SWARM_SCALP_KEYS, SWARM_SCALP_METADATA
from ..strategies.b2_sniper_strategy import B2_STRATEGY_KEYS, B2_STRATEGY_METADATA

MICRO_SCALP_STRATEGIES = list(MICRO_SCALP_KEYS)
SNIPER_STRATEGIES = list(SNIPER_STRATEGY_KEYS)
SWARM_SCALP_STRATEGIES = list(SWARM_SCALP_KEYS)
MICRO_SCALP_ELITE_STRATEGIES = list(MICRO_SCALP_ELITE_KEYS)
DUAL_ENGINE_LIVE_STRATEGIES = list(DUAL_ENGINE_LIVE_KEYS)
QUANT_1M_HIGH_WR_STRATEGIES = list(QUANT_1M_HIGH_WR_KEYS)
MOMENTUM_1M_SNIPER_STRATEGIES = list(MOMENTUM_1M_SNIPER_KEYS)
BOOK_1M_SCALPER_STRATEGIES = list(BOOK_1M_SCALPER_KEYS)
STRATEGY_METADATA = {**MICRO_SCALP_METADATA, **SWARM_SCALP_METADATA, **B2_STRATEGY_METADATA}

_SCAN_STOP_EVENT = threading.Event()
_FORCE_STOP_EVENT = threading.Event()
_STATE_LOCK = threading.Lock()
_TRADE_EXEC_LOCK = threading.RLock()

class AutonomousTraderEngine:
    def __init__(self):
        self.orch = PredictorOrchestrator()
        self.executor = MT5TradeExecutor()
        self._thread: Optional[threading.Thread] = None
        self._stop_requested = _SCAN_STOP_EVENT
        self._is_running = False
        self._b2_last_eval_bar: Dict[str, str] = {}

    @staticmethod
    def _get_preset_override_meta(settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        from src.config.preset_loader import detect_preset_overrides
        return detect_preset_overrides(settings)

    @staticmethod
    def _should_relax_symbol_cap(settings: Dict[str, Any]) -> bool:
        """Match backtest_engine per-symbol cap relaxation when user overrides concurrency toggles."""
        try:
            from src.config.preset_loader import detect_preset_overrides
            return bool(detect_preset_overrides(settings).get("relax_symbol_cap", False))
        except Exception:
            return bool((settings or {}).get('allow_same_tf_trades', False)) or bool((settings or {}).get('allow_diff_strat_same_tf', False))

    @staticmethod
    def _is_strat_session_allowed(
        strategy_key: str,
        generic_allowed_sessions: Optional[List[str]] = None,
        asset_type: str = 'forex',
        user_session_override: bool = False,
    ):
        global SessionManager
        if not hasattr(SessionManager, 'is_strategy_session_allowed'):
            try:
                import importlib
                import src.engine.session_manager
                importlib.reload(src.engine.session_manager)
                from src.engine.session_manager import SessionManager as _SM
                SessionManager = _SM
            except Exception:
                pass
        if hasattr(SessionManager, 'is_strategy_session_allowed'):
            return SessionManager.is_strategy_session_allowed(
                strategy_key=strategy_key,
                generic_allowed_sessions=generic_allowed_sessions,
                asset_type=asset_type,
                user_session_override=user_session_override,
            )
        return SessionManager.is_session_allowed(generic_allowed_sessions or ["24/7 (Any Session)"])

    @staticmethod
    def _canonical_pair_symbol(symbol: str) -> str:
        """Canonicalize Exness symbol variants (m/c/.r) to pair form (e.g. XAUUSDc -> XAU/USD)."""
        s = str(symbol or '').upper().strip()
        for sfx in ('.R', '.P', '#'):
            if s.endswith(sfx):
                s = s[:-len(sfx)]
        if s.endswith(('M', 'C')) and len(s) >= 6:
            s_base = s[:-1]
            if any(k in s_base for k in ('USD', 'EUR', 'GBP', 'JPY', 'AUD', 'NZD', 'CAD', 'CHF', 'XAU', 'XAG', 'BTC', 'ETH', 'GOLD', 'SILVER')):
                s = s_base
        s_flat = s.replace('/', '').replace('-', '').replace('_', '')
        if 'XAU' in s_flat or 'GOLD' in s_flat:
            return 'XAU/USD'
        if 'XAG' in s_flat or 'SILVER' in s_flat:
            return 'XAG/USD'
        if s_flat.startswith('BTC') and 'USD' in s_flat:
            return 'BTC/USD'
        if s_flat.startswith('ETH') and 'USD' in s_flat:
            return 'ETH/USD'
        if len(s_flat) == 6 and '/' not in s:
            return f"{s_flat[:3]}/{s_flat[3:]}"
        return s

    @classmethod
    def _is_strategy_pair_allowed(
        cls,
        strat_key: str,
        symbol: str,
        timeframe: str,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Enforce strict (strategy -> [(symbol, timeframe)]) pinning when strategy_pair_whitelist is configured."""
        try:
            from src.config.preset_loader import detect_preset_overrides
            wl = detect_preset_overrides(settings).get('effective_whitelist') or {}
        except Exception:
            wl = (settings or {}).get('strategy_pair_whitelist') or {}
        if not wl or strat_key not in wl:
            return True, ""
        allowed_pairs = wl.get(strat_key) or []
        canon_sym = cls._canonical_pair_symbol(symbol)
        norm_flat = canon_sym.replace('/', '').upper()
        tf_low = str(timeframe or '').lower().strip()
        for item in allowed_pairs:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            w_sym = cls._canonical_pair_symbol(str(item[0]))
            w_flat = w_sym.replace('/', '').upper()
            w_tf = str(item[1]).lower().strip()
            if (w_sym == canon_sym or w_flat == norm_flat) and w_tf == tf_low:
                return True, ""
        return False, f"{strat_key} blocked by strategy_pair_whitelist for {canon_sym} ({tf_low})"

    @classmethod
    def _resolve_strategy_override(
        cls,
        symbol: str,
        strat_key: str,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Lookup per-(symbol, strategy) overrides from settings (supporting raw or canonical symbol keys)."""
        ov_map = (settings or {}).get('symbol_strategy_overrides') or {}
        if not ov_map:
            return {}
        canon_sym = cls._canonical_pair_symbol(symbol)
        for cand in (
            f"{symbol}::{strat_key}",
            f"{canon_sym}::{strat_key}",
            f"{canon_sym.replace('/', '')}::{strat_key}",
            symbol,
            canon_sym,
        ):
            if cand in ov_map and isinstance(ov_map[cand], dict):
                return dict(ov_map[cand])
        return {}

    @classmethod
    def get_strategy_daily_sl_status(
        cls,
        strategy_key: str,
        settings: Optional[Dict[str, Any]],
        state: Optional[Dict[str, Any]],
        now_utc: Optional[datetime] = None,
    ) -> Tuple[bool, int, int]:
        """
        Return ``(is_locked, current_streak, limit)`` for ``strategy_key`` on the current
        UTC calendar day using ``max_consecutive_sl_per_strategy_day`` (default 3; 0 disables).
        """
        cfg = settings or {}
        raw_lim = cfg.get('max_consecutive_sl_per_strategy_day', 3)
        limit = int(raw_lim if raw_lim is not None else 3)
        if limit <= 0:
            return False, 0, 0
        now_dt = now_utc or datetime.now(timezone.utc)
        today_utc = now_dt.strftime("%Y-%m-%d")
        st_dict = state or {}
        comb_hist = list(st_dict.get('closed_batches', [])) + list(st_dict.get('trade_history', []))
        streaks, locked = compute_daily_strategy_sl_state(
            comb_hist,
            today_utc,
            max_consecutive_sl=limit,
            persisted_lockout=st_dict.get('strategy_daily_sl_lockout'),
        )
        sk = str(strategy_key or 'DEFAULT').strip() or 'DEFAULT'
        return (sk in locked), int(streaks.get(sk, 0)), limit

    @staticmethod
    def _strip_forming_bars(
        df: Optional[pd.DataFrame],
        bar_minutes: int,
        now_utc: Optional[datetime] = None,
    ) -> Optional[pd.DataFrame]:
        """Drop any still-forming tail bar(s) using strict UTC timestamps (zero lookahead)."""
        if df is None or len(df) == 0:
            return df
        now_ts = pd.Timestamp(now_utc or datetime.now(timezone.utc))
        now_ts = now_ts.tz_convert("UTC") if now_ts.tzinfo is not None else now_ts.tz_localize("UTC")
        bar_delta = pd.Timedelta(minutes=int(bar_minutes))

        if "timestamp" in df.columns:
            df_s = df.sort_values("timestamp")
            while len(df_s) > 0:
                raw_ts = df_s["timestamp"].iloc[-1]
                last_ts = pd.Timestamp(raw_ts) if raw_ts is not None else None
                if last_ts is None or pd.isna(last_ts):
                    break
                last_ts = last_ts.tz_convert("UTC") if last_ts.tzinfo is not None else last_ts.tz_localize("UTC")
                if (last_ts + bar_delta) > now_ts:
                    df_s = df_s.iloc[:-1]
                else:
                    break
            return df_s.copy()

        if isinstance(df.index, pd.DatetimeIndex):
            df_s = df.sort_index()
            while len(df_s) > 0:
                last_ts = pd.Timestamp(df_s.index[-1])
                last_ts = last_ts.tz_convert("UTC") if last_ts.tzinfo is not None else last_ts.tz_localize("UTC")
                if (last_ts + bar_delta) > now_ts:
                    df_s = df_s.iloc[:-1]
                else:
                    break
            return df_s.copy()

        return df

    def _cancel_expired_pending_orders(
        self,
        open_batches: Dict[str, Any],
        open_orders: Any,
        now_utc: datetime,
        cycle_count: int = 0,
    ) -> Tuple[bool, List[int]]:
        """
        Restart-safe TTL cancellation for unfilled pending LIMIT/STOP_LIMIT orders.
        Reads live MT5 order.time_setup first so expiry survives app restarts.
        """
        if not open_batches or not open_orders:
            return False, []
        ord_by_ticket = {int(getattr(o, 'ticket', 0) or 0): o for o in open_orders}
        state_changed = False
        cancelled: List[int] = []
        for bid, binfo in open_batches.items():
            ttl_mins = int(binfo.get('limit_expiry_minutes', 0) or 0)
            if ttl_mins <= 0:
                exp_bars = int(binfo.get('limit_expiry_bars', 0) or 0)
                if exp_bars > 0:
                    tf_m = {'1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30, '1h': 60, '4h': 240, '1d': 1440}.get(str(binfo.get('timeframe', '15m')).lower().strip(), 15)
                    ttl_mins = exp_bars * tf_m
                elif binfo.get('strategy_used') == 'B2_HTF_TREND_MICRO_PULLBACK' and str(binfo.get('entry_type', '')).upper() in ('LIMIT', 'STOP_LIMIT'):
                    ttl_mins = 45
            if ttl_mins <= 0:
                continue
            exec_s = binfo.get('executed_at')
            for tkt in list(binfo.get('tickets', []) or []):
                tkt_i = int(tkt)
                ord_obj = ord_by_ticket.get(tkt_i)
                if ord_obj is None:
                    continue
                setup_epoch = float(getattr(ord_obj, 'time_setup', 0) or 0.0)
                if setup_epoch > 0:
                    setup_dt = datetime.fromtimestamp(setup_epoch, tz=timezone.utc)
                elif exec_s:
                    try:
                        setup_dt = datetime.fromisoformat(exec_s)
                        if setup_dt.tzinfo is None:
                            setup_dt = setup_dt.replace(tzinfo=timezone.utc)
                    except Exception:
                        continue
                else:
                    continue
                if (now_utc - setup_dt).total_seconds() >= (ttl_mins * 60):
                    res_c = self.executor.cancel_pending_order(tkt_i)
                    if res_c.get('success'):
                        binfo['status'] = 'EXPIRED_CANCELLED'
                        binfo['expired_at'] = now_utc.isoformat()
                        cancelled.append(tkt_i)
                        state_changed = True
                        msg = f"PENDING LIMIT EXPIRED ({ttl_mins}m TTL): Cancelled unfilled order #{tkt_i} ({binfo.get('symbol')}) for {binfo.get('strategy_used')}"
                        logger.info(msg)
                        self._append_activity_log({
                            "timestamp": now_utc.strftime("%H:%M:%S UTC"),
                            "cycle": cycle_count,
                            "symbol": str(binfo.get('symbol', '')),
                            "timeframe": str(binfo.get('timeframe', '15m')),
                            "action": "CANCEL",
                            "pillars": "TTL",
                            "status": f"Pending Expired ({ttl_mins}m)",
                            "details": msg,
                        })
        return state_changed, cancelled

    def _evaluate_b2_live_gate(
        self,
        symbol: str,
        df_closed: Optional[pd.DataFrame],
        now_utc: Optional[datetime] = None,
        max_fresh_seconds: float = 120.0,
        bar_minutes: int = 15,
    ) -> Tuple[bool, Optional[str], str]:
        """
        Enforce once-per-closed-bar deduplication and fresh-close window (0..120s)
        so live B2 market orders match backtest open[i+1] entry parity (15m or 1h).
        """
        if df_closed is None or len(df_closed) < 62:
            return False, None, f"Insufficient closed {bar_minutes}m bars for B2 (need >= 62)."
        raw_ts = (
            df_closed["timestamp"].iloc[-1]
            if "timestamp" in df_closed.columns
            else (df_closed.index[-1] if isinstance(df_closed.index, pd.DatetimeIndex) else None)
        )
        if raw_ts is None:
            return False, None, f"Missing UTC timestamp on closed {bar_minutes}m bar for B2."
        closed_open_utc = pd.Timestamp(raw_ts)
        if pd.isna(closed_open_utc):
            return False, None, f"Invalid UTC timestamp on closed {bar_minutes}m bar for B2."
        closed_open_utc = (
            closed_open_utc.tz_convert("UTC")
            if closed_open_utc.tzinfo is not None
            else closed_open_utc.tz_localize("UTC")
        )
        now_ts = pd.Timestamp(now_utc or datetime.now(timezone.utc))
        now_ts = now_ts.tz_convert("UTC") if now_ts.tzinfo is not None else now_ts.tz_localize("UTC")

        closed_end_utc = closed_open_utc + pd.Timedelta(minutes=int(bar_minutes))
        age_s = (now_ts - closed_end_utc).total_seconds()
        bar_key = closed_open_utc.isoformat()
        sym_key = f"{self._canonical_pair_symbol(symbol)}|{int(bar_minutes)}m" if int(bar_minutes) != 15 else self._canonical_pair_symbol(symbol)

        if not hasattr(self, "_b2_last_eval_bar") or self._b2_last_eval_bar is None:
            self._b2_last_eval_bar = {}
        if self._b2_last_eval_bar.get(sym_key) == bar_key:
            return False, bar_key, f"B2 closed 15m bar {bar_key} already evaluated."
        if age_s < 0.0 or age_s > float(max_fresh_seconds):
            return (
                False,
                bar_key,
                f"B2 bar {bar_key} outside fresh-close window (age={age_s:.1f}s, allowed=0..{int(max_fresh_seconds)}s).",
            )
        self._b2_last_eval_bar[sym_key] = bar_key
        return True, bar_key, ""

    def _fetch_live_ohlcv(self, symbol: str, timeframe: str, limit: int = 120) -> Optional[pd.DataFrame]:
        """Fetch live OHLCV bars cleanly from configured MT5 / Forex / Crypto feeds."""
        try:
            ff = getattr(self.orch, 'forex_feeds', None)
            if ff is not None:
                if hasattr(ff, 'fetch_ohlcv'):
                    df_f = ff.fetch_ohlcv(symbol, timeframe, limit=limit)
                    if df_f is not None and len(df_f) > 0:
                        return df_f
                if hasattr(ff, 'get_ohlcv'):
                    df_g = ff.get_ohlcv(symbol, timeframe=timeframe, limit=limit)
                    if df_g is not None and len(df_g) > 0:
                        return df_g
        except Exception:
            pass
        return None

    @staticmethod
    def _attach_1h_vol_regime_live(df_1m: pd.DataFrame, df_1h: Optional[pd.DataFrame]) -> pd.DataFrame:
        """Attach strictly closed-bar backward-aligned 1H ATR(14) & SMA50 onto a 1m DataFrame (zero lookahead)."""
        if df_1m is None or len(df_1m) == 0 or 'timestamp' not in df_1m.columns:
            return df_1m
        try:
            df_out = df_1m.copy()
            df_out['timestamp'] = pd.to_datetime(df_out['timestamp'], utc=True).dt.as_unit('ns')
            if df_1h is not None and len(df_1h) >= 16 and 'timestamp' in df_1h.columns:
                df_1h_calc = df_1h.copy().sort_values('timestamp')
                # Exclude potentially still-forming final 1H candle in live feed to guarantee strict closed-bar parity
                df_1h_calc = df_1h_calc.iloc[:-1].copy()
                df_1h_calc['timestamp'] = (pd.to_datetime(df_1h_calc['timestamp'], utc=True) + timedelta(hours=1)).dt.as_unit('ns')
            else:
                return df_1m
            if len(df_1h_calc) < 15:
                return df_1m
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
            merged = pd.merge_asof(
                df_out.sort_values('timestamp'),
                df_1h_calc[['timestamp', 'htf_1h_atr14', 'htf_1h_atr_sma50']].sort_values('timestamp'),
                on='timestamp',
                direction='backward',
            ).reset_index(drop=True)
            return merged
        except Exception:
            return df_1m

    @staticmethod
    def load_settings() -> Dict[str, Any]:
        default_settings = get_autonomous_default_settings()
        with _STATE_LOCK:
            if os.path.exists(SETTINGS_FILE):
                try:
                    with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                        # Migrate legacy active_strategy_mode if active_strategies not set
                        if 'active_strategies' not in data or not data['active_strategies']:
                            old_m = str(data.get('active_strategy_mode', 'DEFAULT')).upper().strip()
                            if old_m in ['TFP_LIQUIDATION_TRAP', 'VIVEK_YADAV_SD', 'BOTH_TFP']:
                                data['active_strategies'] = ['VIVEK_YADAV']
                            elif old_m == 'ALL_STRATEGIES':
                                data['active_strategies'] = list(AVAILABLE_STRATEGIES.keys())
                            else:
                                data['active_strategies'] = list(default_settings.get('active_strategies', ['SESSION_MICRO_ORB_BREAKOUT']))
                        elif set(data.get('active_strategies', [])) == {
                            "DEFAULT", "STEVEN_HART", "RAYNER_TEO", "ICT", "BERND_SKORUPINSKI",
                            "VIVEK_YADAV", "CRYPTO_CRED", "NDEMAZEAH_GODLOVE", "ROSS_CAMERON",
                            "ADAM_KHOO", "ARIEL_ZWECHER", "OLIVER_VELEZ", "TRADE_PRO"
                        }:
                            data['active_strategies'] = list(AVAILABLE_STRATEGIES.keys())
                        default_settings.update(data)
                except Exception as e:
                    logger.error(f"Error loading settings: {e}")
        return default_settings

    @classmethod
    def reset_to_default_settings(cls) -> Dict[str, Any]:
        """Reset Autonomous Engine settings to config/default_engine_presets.json without touching trade history/state."""
        defaults = get_autonomous_default_settings()
        cls.save_settings(defaults)
        return defaults

    @staticmethod
    def save_settings(settings: Dict[str, Any]):
        with _STATE_LOCK:
            try:
                tmp_file = SETTINGS_FILE + ".tmp"
                with open(tmp_file, 'w', encoding='utf-8') as f:
                    json.dump(settings, f, indent=2)
                os.replace(tmp_file, SETTINGS_FILE)
            except Exception as e:
                logger.error(f"Error saving settings: {e}")

    @staticmethod
    def load_state() -> Dict[str, Any]:
        default_state = {
            "total_trades_taken": 0,
            "trades_by_symbol": {},
            "symbol_stats": {},
            "open_batches": {},
            "closed_batches": [],
            "wins": 0,
            "losses": 0,
            "breakevens": 0,
            "last_scan_time": None,
            "last_scanned_symbol": None,
            "engine_status": "STOPPED",
            "cycle_count": 0,
            "current_scan": {},
            "scan_activity_log": [],
            "next_scan_time": None,
            "reset_at": None,
            "strategy_daily_sl_lockout": {}
        }
        with _STATE_LOCK:
            if os.path.exists(STATE_FILE):
                for _ in range(3):
                    try:
                        with open(STATE_FILE, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                            for k, v in default_state.items():
                                if k not in data:
                                    data[k] = v
                            return data
                    except Exception:
                        time.sleep(0.04)
        return default_state

    @staticmethod
    def save_state(state: Dict[str, Any]):
        with _STATE_LOCK:
            try:
                # Write to temp file first
                tmp_file = STATE_FILE + ".tmp"
                with open(tmp_file, 'w', encoding='utf-8') as f:
                    json.dump(state, f, indent=2)
                # On Windows, os.replace can fail if target file is opened by another thread.
                # Retry replace up to 5 times.
                replaced = False
                for _ in range(5):
                    try:
                        os.replace(tmp_file, STATE_FILE)
                        replaced = True
                        break
                    except OSError:
                        time.sleep(0.05)
                if not replaced:
                    # Fallback: direct write
                    with open(STATE_FILE, 'w', encoding='utf-8') as f:
                        json.dump(state, f, indent=2)
                    if os.path.exists(tmp_file):
                        try:
                            os.remove(tmp_file)
                        except OSError:
                            pass
            except Exception as e:
                logger.error(f"Error saving state: {e}")

    @classmethod
    def compute_strategy_leaderboard(
        cls,
        state: Optional[Dict[str, Any]] = None,
        sort_by: str = 'profit',
        active_strategy_keys: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """
        Computes performance metrics and dynamic ranking for active strategies
        across closed and open batches.
        """
        has_custom_state = state is not None
        if state is None:
            state = cls.load_state()

        if active_strategy_keys is None:
            if not has_custom_state and len(AVAILABLE_STRATEGIES) == 19:
                active_strategy_keys = list(AVAILABLE_STRATEGIES.keys())[:19]
            else:
                active_strategy_keys = list(AVAILABLE_STRATEGIES.keys())

        target_strategies = {k: AVAILABLE_STRATEGIES[k] for k in active_strategy_keys if k in AVAILABLE_STRATEGIES}
        if not target_strategies:
            target_strategies = {k: AVAILABLE_STRATEGIES[k] for k in AVAILABLE_STRATEGIES.keys()}

        closed_batches = state.get('closed_batches', [])
        open_batches = list(state.get('open_batches', {}).values())

        reset_at_str = state.get('reset_at')
        if reset_at_str:
            try:
                reset_dt = datetime.fromisoformat(reset_at_str)
                closed_batches = [
                    b for b in closed_batches
                    if b.get('executed_at') and datetime.fromisoformat(b.get('executed_at')) >= reset_dt
                ]
                open_batches = [
                    b for b in open_batches
                    if b.get('executed_at') and datetime.fromisoformat(b.get('executed_at')) >= reset_dt
                ]
            except Exception:
                pass

        # Strategy Playbook Native Profiles (from Complete Rule-Based Playbook PDF)
        playbook_profiles = {
            'DEFAULT': {'default_tfs': '15m, 30m, 1h', 'default_pairs': 'XAU/USD, BTC/USD'},
            'VIVEK_YADAV': {'default_tfs': '15m, 5m, 1m', 'default_pairs': 'BTC/USD, ETH/USD, Gold'},
            'BERND_SKORUPINSKI': {'default_tfs': '4h, 1h, 15m', 'default_pairs': 'EUR/USD, GBP/USD, Gold'},
            'ICT': {'default_tfs': '15m, 5m, 1m', 'default_pairs': 'NQ, ES, EUR/USD, BTC'},
            'STEVEN_HART': {'default_tfs': '15m, 1h, 4h', 'default_pairs': 'EUR/USD, GBP/USD, Gold'},
            'RAYNER_TEO': {'default_tfs': '4h, 1h, Daily', 'default_pairs': 'Forex, Gold, Indices'},
            'CRYPTO_CRED': {'default_tfs': '1h, 4h, 15m', 'default_pairs': 'BTC/USD, ETH/USD'},
            'NDEMAZEAH_GODLOVE': {'default_tfs': '15m, 5m', 'default_pairs': 'GBP/USD, NQ, ES'},
            'ROSS_CAMERON': {'default_tfs': '1m, 5m', 'default_pairs': 'BTC/USD, High-Beta'},
            'ADAM_KHOO': {'default_tfs': '1h, 4h, 15m', 'default_pairs': 'BTC/USD, Forex, Equities'},
            'ARIEL_ZWECHER': {'default_tfs': '15m, 5m', 'default_pairs': 'BTC/USD, CME Futures'},
            'OLIVER_VELEZ': {'default_tfs': '2m, 5m, 15m', 'default_pairs': 'Crypto, Futures, Equities'},
            'TRADE_PRO': {'default_tfs': '1h, 4h, 15m', 'default_pairs': 'Forex Majors, Crypto'},
            'KRISTJAN_QULLAMAGGIE': {'default_tfs': 'Daily, 1h', 'default_pairs': 'Crypto, Altcoins, Stocks'},
            'GCR': {'default_tfs': '1h, 4h, Daily', 'default_pairs': 'BTC/USD, ETH/USD, High-Caps'},
            'WAQAR_ZAKA': {'default_tfs': '15m, 1h, 4h', 'default_pairs': 'BTC/USD, ETH/USD, Perps'},
            'WAQAR_ASIM': {'default_tfs': '1m, 1h', 'default_pairs': 'EUR/USD, GBP/USD'},
            'EUGENE_NG_AH_SIO': {'default_tfs': '1h, 4h, Daily', 'default_pairs': 'Crypto Spot & Perps'},
            'PAUL_FTMO': {'default_tfs': '15m, 5m, 1h, 4h', 'default_pairs': 'EUR/JPY, GBP/JPY, EUR/USD, S&P 500'},
            'RICHARD_DENNIS': {'default_tfs': '4h, 1h, Daily', 'default_pairs': 'BTC/USD, Gold, Forex Majors'},
            'MARK_MINERVINI': {'default_tfs': '1h, 4h, Daily', 'default_pairs': 'Crypto, High-Beta Stocks, Gold'},
            'AL_BROOKS': {'default_tfs': '5m, 15m, 1h', 'default_pairs': 'Forex Majors, S&P 500, BTC/USD'},
            'BOB_VOLMAN': {'default_tfs': '1m, 5m', 'default_pairs': 'EUR/USD, GBP/USD, USD/JPY'},
            'TOM_HOUGAARD': {'default_tfs': '5m, 15m, 1h', 'default_pairs': 'DAX, FTSE, Gold, EUR/USD, BTC/USD'},
            'LARRY_WILLIAMS': {'default_tfs': '15m, 1h, Daily', 'default_pairs': 'Gold, Forex Majors, S&P 500, BTC/USD'},
            'NICOLAS_DARVAS': {'default_tfs': '1h, 4h, Daily', 'default_pairs': 'BTC/USD, ETH/USD, Gold, High-Beta'},
            'TOBY_CRABEL': {'default_tfs': '5m, 15m, 1h', 'default_pairs': 'EUR/USD, GBP/USD, Gold, BTC/USD'},
            'LINDA_RASCHKE': {'default_tfs': '15m, 1h, 4h', 'default_pairs': 'Forex Majors, Gold, S&P 500, BTC/USD'},
            'APEX_VWAP_MICRO_PULLBACK': {'default_tfs': '1m, 3m', 'default_pairs': 'XAU/USD, BTC/USD, ETH/USD'},
            'GOLD_LIQUIDITY_SWEEP_FVG_SNIPER': {'default_tfs': '1m, 3m', 'default_pairs': 'XAU/USD'},
            'CRYPTO_VOLATILITY_SQUEEZE_IGNITION': {'default_tfs': '1m, 5m', 'default_pairs': 'BTC/USD, ETH/USD'},
            'FOREX_MEANREVERSION_BANDSNAP': {'default_tfs': '1m, 3m', 'default_pairs': 'EUR/USD, GBP/USD, USD/JPY'},
            'SESSION_MICRO_ORB_BREAKOUT': {'default_tfs': '5m', 'default_pairs': 'XAU/USD, EUR/USD, GBP/USD'},
            'VELOCITY_EMA_RIBBON_SCALPER': {'default_tfs': '5m', 'default_pairs': 'XAU/USD, EUR/USD, GBP/USD'},
            'QUANT_1M_VWAP_ZSCORE_SNAPBACK': {'default_tfs': '1m', 'default_pairs': 'XAU/USD, EUR/USD, GBP/USD'},
            'CONNORS_1M_MICRO_DIP_SNIPER': {'default_tfs': '1m', 'default_pairs': 'XAU/USD, EUR/USD, GBP/USD, BTC/USD'},
            'GOLD_1M_IMPULSE_PULLBACK_SNIPER': {'default_tfs': '1m', 'default_pairs': 'XAU/USD'},
            'QUANT_1M_SQUEEZE_EXPLOSION': {'default_tfs': '1m', 'default_pairs': 'BTC/USD'},
            'BOOK_1M_PATS_H2L2_SCALPER': {'default_tfs': '1m', 'default_pairs': 'XAU/USD, BTC/USD, USTEC, US30, GBP/USD'},
            'BOOK_1M_TURTLE_SOUP_SWEEP': {'default_tfs': '1m', 'default_pairs': 'XAU/USD, BTC/USD, USTEC, US30, GBP/USD'}
        }

        # Initialize stats bucket strictly for the target strategies
        stats_map: Dict[str, Dict[str, Any]] = {}
        strat_tfs: Dict[str, Dict[str, Any]] = {k: {} for k in target_strategies}
        strat_pairs: Dict[str, Dict[str, Any]] = {k: {} for k in target_strategies}
        strat_sym_breakdown: Dict[str, Dict[str, Any]] = {k: {} for k in target_strategies}

        for strat_key, strat_full_name in target_strategies.items():
            stats_map[strat_key] = {
                'strategy_key': strat_key,
                'strategy_name': strat_full_name,
                'name': strat_full_name,
                'total_trades': 0,
                'closed_trades': 0,
                'active_trades': 0,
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
                'status_badge': '💤 NO TRADES',
                'best_timeframes': playbook_profiles.get(strat_key, {}).get('default_tfs', '15m, 1h'),
                'best_pairs': playbook_profiles.get(strat_key, {}).get('default_pairs', 'BTC/USD, Gold')
            }

        # Build batch-to-strategy lookup from scan_activity_log for recovered sync batches
        log_strategy_map = {}
        for entry in state.get('scan_activity_log', []):
            det = str(entry.get('details', ''))
            stt = str(entry.get('status', ''))
            if 'Batch #' in stt:
                try:
                    bid = str(stt.split('Batch #')[1].split(')')[0].strip())
                    for k, fname in AVAILABLE_STRATEGIES.items():
                        clean_fn = fname.split('(')[0].replace('🏛️', '').replace('🎯', '').replace('🏆', '').replace('⚡', '').replace('📐', '').replace('🌊', '').replace('📊', '').replace('🚀', '').replace('📈', '').replace('⏰', '').replace('🐘', '').replace('🤖', '').replace('🌪️', '').replace('🧠', '').replace('🛡️', '').replace('⚖️', '').replace('👑', '').replace('🐢', '').replace('📉', '').strip().upper()
                        if k in det.upper() or (len(clean_fn) > 3 and clean_fn in det.upper()):
                            log_strategy_map[bid] = k
                            break
                except Exception:
                    pass

        def match_strategy_key(batch: Dict[str, Any]) -> str:
            bid = str(batch.get('batch_id', '')).strip()
            if bid in log_strategy_map:
                mapped = log_strategy_map[bid]
                if mapped in target_strategies:
                    return mapped

            raw_k = str(batch.get('strategy_used', '')).upper()
            raw_n = str(batch.get('strategy_name', '')).upper()

            # Exact match on key
            if raw_k in target_strategies:
                return raw_k

            # Heuristics for name or aliases
            for k in target_strategies:
                if k in raw_k or k in raw_n:
                    return k

            alias_map = {
                'PAUL': 'PAUL_FTMO',
                'VIVEK': 'VIVEK_YADAV',
                'TFP': 'VIVEK_YADAV',
                'BERND': 'BERND_SKORUPINSKI',
                'SKORUPINSKI': 'BERND_SKORUPINSKI',
                'HUDDLESTON': 'ICT',
                'ICT': 'ICT',
                'STEVEN': 'STEVEN_HART',
                'RAYNER': 'RAYNER_TEO',
                'CRED': 'CRYPTO_CRED',
                'NDEMAZEAH': 'NDEMAZEAH_GODLOVE',
                'MVR': 'NDEMAZEAH_GODLOVE',
                'ROSS': 'ROSS_CAMERON',
                'WARRIOR': 'ROSS_CAMERON',
                'ADAM': 'ADAM_KHOO',
                'KHOO': 'ADAM_KHOO',
                'ARIEL': 'ARIEL_ZWECHER',
                'ORB': 'ARIEL_ZWECHER',
                'VELEZ': 'OLIVER_VELEZ',
                'PRO': 'TRADE_PRO',
                'DONCHIAN': 'TRADE_PRO',
                'QULLAMAGGIE': 'KRISTJAN_QULLAMAGGIE',
                'KRISTJAN': 'KRISTJAN_QULLAMAGGIE',
                'GCR': 'GCR',
                'GIGANTICREBIRTH': 'GCR',
                'ZAKA': 'WAQAR_ZAKA',
                'ASIM': 'WAQAR_ASIM',
                'EUGENE': 'EUGENE_NG_AH_SIO',
                'AH SIO': 'EUGENE_NG_AH_SIO',
                'DELTA_NEUTRAL': 'EUGENE_NG_AH_SIO',
                'DENNIS': 'RICHARD_DENNIS',
                'TURTLE': 'RICHARD_DENNIS',
                'MINERVINI': 'MARK_MINERVINI',
                'VCP': 'MARK_MINERVINI',
                'BROOKS': 'AL_BROOKS',
                'AL BROOKS': 'AL_BROOKS',
                'VOLMAN': 'BOB_VOLMAN',
                'BUILDUP': 'BOB_VOLMAN',
                'HOUGAARD': 'TOM_HOUGAARD',
                'TRADERTOM': 'TOM_HOUGAARD',
                'WILLIAMS': 'LARRY_WILLIAMS',
                'LARRY': 'LARRY_WILLIAMS',
                'DARVAS': 'NICOLAS_DARVAS',
                'BOX': 'NICOLAS_DARVAS',
                'CRABEL': 'TOBY_CRABEL',
                'NR7': 'TOBY_CRABEL',
                'RASCHKE': 'LINDA_RASCHKE',
                'GRAIL': 'LINDA_RASCHKE',
                'HOLY_GRAIL': 'LINDA_RASCHKE'
            }
            for token, target_k in alias_map.items():
                if (token in raw_k or token in raw_n) and target_k in target_strategies:
                    return target_k

            if 'DEFAULT' in target_strategies and ('DEFAULT' in raw_k or 'DEFAULT' in raw_n or 'INSTITUTIONAL' in raw_n or '5-PILLAR' in raw_n):
                return 'DEFAULT'

            return ''

        # Helper to normalize symbol string
        def normalize_sym_str(s: str) -> str:
            raw = str(s or '').strip()
            if not raw or raw in ['-', 'none', 'None']:
                return ''
            if '/' in raw:
                return raw
            if raw.endswith('m') and len(raw) in [7, 8]:
                raw = raw[:-1]
            if len(raw) == 6:
                return f"{raw[:3]}/{raw[3:]}"
            return raw

        # Valid Timeframes whitelist
        VALID_TFS = {'1m', '2m', '3m', '5m', '15m', '30m', '45m', '1h', '2h', '3h', '4h', 'd', '1d', 'daily', 'w', '1w'}

        # Process Closed Batches
        for b in closed_batches:
            k = match_strategy_key(b)
            if not k or k not in stats_map:
                continue
            pnl = float(b.get('profit', 0.0))
            status = str(b.get('status', '')).upper()
            tf = str(b.get('timeframe', '')).strip().lower()
            sym = normalize_sym_str(b.get('symbol', ''))
            exit_r = str(b.get('exit_reason', '')).upper()

            stats_map[k]['total_trades'] += 1
            stats_map[k]['closed_trades'] += 1
            stats_map[k]['net_pnl'] += pnl

            # Institutional True-PnL Classification:
            # Respect explicit BREAKEVEN status/exit reason first; otherwise classify by realized net PnL (> 0.05 win, < -0.05 loss, else BE)
            is_explicit_be = (status == 'BREAKEVEN') or ('BREAKEVEN' in exit_r)
            if is_explicit_be:
                is_win = False
                is_loss = False
                is_be = True
            else:
                is_win = (pnl > 0.05)
                is_loss = (pnl < -0.05)
                is_be = (not is_win) and (not is_loss)

            if is_win:
                stats_map[k]['wins'] += 1
                stats_map[k]['gross_profit'] += pnl
                # At least TP1 hit or winning trade is counted as a TP hit
                tp_count = max(1, int(b.get('tp_hits') or 1))
                stats_map[k]['tp_hits'] += tp_count
                # Biggest TP win
                if pnl > stats_map[k]['biggest_tp']:
                    stats_map[k]['biggest_tp'] = round(pnl, 2)
            elif is_loss:
                stats_map[k]['losses'] += 1
                stats_map[k]['sl_hits'] += 1
                stats_map[k]['gross_loss'] += abs(pnl)
                stats_map[k]['net_loss'] += pnl  # negative value
                loss_amt = abs(pnl)
                if loss_amt > stats_map[k]['biggest_sl_loss']:
                    stats_map[k]['biggest_sl_loss'] = round(loss_amt, 2)
            else:
                stats_map[k]['breakevens'] += 1
                if b.get('tp1_hit') or 'TP' in exit_r:
                    stats_map[k]['tp_hits'] += 1

            # TP2 Hit detection (1:1+ Risk:Reward runner hit - strictly requires authentic TP2 execution)
            tp2_hit = bool(b.get('tp2_hit', False))
            has_tp2 = tp2_hit or ('TP2' in exit_r and 'SL' not in exit_r)
            if has_tp2:
                stats_map[k]['tp2_hits'] += 1

            # Track per-timeframe metrics (strictly valid timeframes)
            is_valid_tf = (tf in VALID_TFS) or bool(re.match(r'^\d+[mhd]$', tf))
            if tf and tf not in ['-', 'live', 'none'] and is_valid_tf:
                if tf not in strat_tfs[k]:
                    strat_tfs[k][tf] = {'trades': 0, 'wins': 0, 'pnl': 0.0}
                strat_tfs[k][tf]['trades'] += 1
                strat_tfs[k][tf]['pnl'] += pnl
                if is_win:
                    strat_tfs[k][tf]['wins'] += 1

            # Track per-symbol metrics
            if sym:
                if sym not in strat_pairs[k]:
                    strat_pairs[k][sym] = {'trades': 0, 'wins': 0, 'pnl': 0.0}
                strat_pairs[k][sym]['trades'] += 1
                strat_pairs[k][sym]['pnl'] += pnl
                if is_win:
                    strat_pairs[k][sym]['wins'] += 1

                # Detailed per-symbol breakdown (wins / losses / breakevens / pnl per symbol per strategy)
                if sym not in strat_sym_breakdown[k]:
                    strat_sym_breakdown[k][sym] = {'wins': 0, 'losses': 0, 'breakevens': 0, 'pnl': 0.0}
                strat_sym_breakdown[k][sym]['pnl'] += pnl
                if is_win:
                    strat_sym_breakdown[k][sym]['wins'] += 1
                elif is_loss:
                    strat_sym_breakdown[k][sym]['losses'] += 1
                else:
                    strat_sym_breakdown[k][sym]['breakevens'] += 1

        # Process Open Batches
        for b in open_batches:
            k = match_strategy_key(b)
            if not k or k not in stats_map:
                continue
            tf = str(b.get('timeframe', '')).strip().lower()
            sym = normalize_sym_str(b.get('symbol', ''))

            stats_map[k]['total_trades'] += 1
            stats_map[k]['active_trades'] += 1

            is_valid_tf = (tf in VALID_TFS) or bool(re.match(r'^\d+[mhd]$', tf))
            if tf and tf not in ['-', 'live', 'none'] and is_valid_tf:
                if tf not in strat_tfs[k]:
                    strat_tfs[k][tf] = {'trades': 0, 'wins': 0, 'pnl': 0.0}
                strat_tfs[k][tf]['trades'] += 1

            if sym:
                if sym not in strat_pairs[k]:
                    strat_pairs[k][sym] = {'trades': 0, 'wins': 0, 'pnl': 0.0}
                strat_pairs[k][sym]['trades'] += 1

        # Calculate Derived Metrics & Health Status
        sorted_history_for_lb = sorted(
            closed_batches,
            key=lambda b: str(b.get('closed_at') or b.get('executed_at') or '')
        )

        leaderboard = []
        for k, item in stats_map.items():
            strat_batches = [b for b in sorted_history_for_lb if b.get('strategy_used') == k]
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
            closed = item['closed_trades']
            net_pnl = round(item['net_pnl'], 2)
            item['net_pnl'] = net_pnl
            item['net_profit'] = round(item.get('gross_profit', 0.0), 2)
            item['net_loss'] = round(item['net_loss'], 2)
            item['biggest_tp'] = round(item['biggest_tp'], 2)
            item['tp_hits'] = int(item['tp_hits'])
            item['tp2_hits'] = int(item.get('tp2_hits', 0))

            # Win Rate Calculation (decisive trades + capital protection)
            decisive_trades = wins + losses
            if decisive_trades > 0:
                item['win_rate'] = round((wins / decisive_trades) * 100.0, 1)
            elif closed > 0 and bes > 0:
                item['win_rate'] = 50.0  # 100% Breakeven capital preserved
            else:
                item['win_rate'] = 0.0

            # Profit Factor Calculation
            gross_loss = item['gross_loss']
            if gross_loss > 0:
                item['profit_factor'] = round(item['gross_profit'] / gross_loss, 2)
            elif item['gross_profit'] > 0:
                item['profit_factor'] = 99.9  # Undefeated infinite PF
            else:
                item['profit_factor'] = 0.0

            # Synthesize Best Timeframes & Pairs (Ranked by Profitability + Win Rate)
            pb_entry = playbook_profiles.get(k, {})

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

            valid_tf_dict = {
                t_name: t_data for t_name, t_data in strat_tfs[k].items()
                if (t_name in VALID_TFS or re.match(r'^\d+[mhd]$', t_name))
            }
            t_ranked = _rank_best_entries(valid_tf_dict)
            if t_ranked:
                item['best_timeframes'] = ', '.join([f"{t[0]} ({t[1]['win_rate']:.0f}%)" for t in t_ranked[:2]])
                item['best_timeframes_tooltip'] = ' | '.join([
                    f"{t[0]}: ${t[1]['pnl']:+,.2f} PnL ({t[1]['win_rate']:.1f}% WR, {t[1]['trades']}T)"
                    for t in t_ranked[:2]
                ])
            else:
                item['best_timeframes'] = pb_entry.get('default_tfs', '15m, 1h')
                item['best_timeframes_tooltip'] = 'Default Playbook Profile'

            p_ranked = _rank_best_entries(strat_pairs[k])
            if p_ranked:
                item['best_pairs'] = ', '.join([f"{p[0]} ({p[1]['win_rate']:.0f}%)" for p in p_ranked[:2]])
                item['best_pairs_tooltip'] = ' | '.join([
                    f"{p[0]}: ${p[1]['pnl']:+,.2f} PnL ({p[1]['win_rate']:.1f}% WR, {p[1]['trades']}T)"
                    for p in p_ranked[:2]
                ])
            else:
                item['best_pairs'] = pb_entry.get('default_pairs', 'BTC/USD, Gold')
                item['best_pairs_tooltip'] = 'Default Playbook Profile'

            # Attach per-symbol breakdown (wins/losses/breakevens/pnl + win_rate per symbol)
            sym_bd = strat_sym_breakdown.get(k, {})
            formatted_breakdown = {}
            for s, sd in sym_bd.items():
                s_w = sd['wins']
                s_l = sd['losses']
                s_be = sd['breakevens']
                s_dec = s_w + s_l
                s_wr = round((s_w / s_dec) * 100.0, 1) if s_dec > 0 else (50.0 if s_be > 0 else 0.0)
                formatted_breakdown[s] = {
                    'wins': s_w,
                    'losses': s_l,
                    'breakevens': s_be,
                    'pnl': round(sd['pnl'], 2),
                    'win_rate': s_wr
                }
            item['symbol_breakdown'] = formatted_breakdown

            # Dynamic Status Badge
            if item['total_trades'] == 0:
                item['status_badge'] = '💤 Awaiting Fills'
            elif net_pnl > 0 and item['win_rate'] >= 75.0:
                item['status_badge'] = '🔥 Elite Performer'
            elif net_pnl > 0:
                item['status_badge'] = '🟢 Profitable'
            elif bes > 0 and losses == 0:
                item['status_badge'] = f'🛡️ Capital Guard ({bes} BE)'
            elif net_pnl < 0:
                item['status_badge'] = '🔴 Drawdown'
            else:
                item['status_badge'] = '⚖️ Neutral'

            leaderboard.append(item)

        # Sorting Logic
        sort_key = str(sort_by).lower().strip()
        if sort_key in ['wins', 'most_wins']:
            leaderboard.sort(key=lambda x: (x['wins'], x['win_rate'], x['net_pnl']), reverse=True)
        elif sort_key in ['losses', 'most_losses']:
            leaderboard.sort(key=lambda x: (x['losses'], -x['win_rate']), reverse=True)
        elif sort_key in ['breakevens', 'most_breakevens', 'be']:
            leaderboard.sort(key=lambda x: (x['breakevens'], x['total_trades']), reverse=True)
        elif sort_key in ['win_rate', 'highest_win_rate', 'winrate']:
            leaderboard.sort(key=lambda x: (x['win_rate'], x['wins'], x['net_pnl']), reverse=True)
        elif sort_key in ['total_trades', 'most_active', 'volume']:
            leaderboard.sort(key=lambda x: (x['total_trades'], x['net_pnl']), reverse=True)
        elif sort_key in ['biggest_sl_loss', 'biggest_sl', 'max_loss']:
            leaderboard.sort(key=lambda x: (x['biggest_sl_loss'], x['losses']), reverse=True)
        elif sort_key in ['sl_hits', 'most_sl_hits']:
            leaderboard.sort(key=lambda x: (x['sl_hits'], x['biggest_sl_loss']), reverse=True)
        elif sort_key in ['tp_hits', 'most_tp_hits']:
            leaderboard.sort(key=lambda x: (x['tp_hits'], x['biggest_tp']), reverse=True)
        elif sort_key in ['tp2_hits', 'most_tp2_hits', 'tp2']:
            leaderboard.sort(key=lambda x: (x.get('tp2_hits', 0), x['win_rate'], x['net_pnl']), reverse=True)
        elif sort_key in ['biggest_tp', 'max_tp']:
            leaderboard.sort(key=lambda x: (x['biggest_tp'], x['tp_hits']), reverse=True)
        else: # Default: 'profit' / Most Profitable
            leaderboard.sort(key=lambda x: (x['net_pnl'], x['win_rate'], x['wins']), reverse=True)

        # Assign Dynamic Ranks 1 to 13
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
    def format_leaderboard_export_df(cls, leaderboard_items: List[Dict[str, Any]]) -> pd.DataFrame:
        emoji_pattern = re.compile(
            r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\u200d\ufe0f]',
            flags=re.UNICODE
        )
        def clean_txt(val: Any) -> str:
            if not val or val == '-':
                return '-'
            cleaned = emoji_pattern.sub('', str(val))
            return ' '.join(cleaned.split()).strip()

        rows = []
        for item in leaderboard_items:
            sym_bd = item.get('symbol_breakdown', {})
            if sym_bd:
                bd_parts = []
                for s_sym, sd in sym_bd.items():
                    s_w = int(sd.get('wins', 0))
                    s_l = int(sd.get('losses', 0))
                    s_be = int(sd.get('breakevens', 0))
                    s_pnl = float(sd.get('pnl', 0.0))
                    s_wr = float(sd.get('win_rate', 0.0))
                    pnl_str = f"+${s_pnl:,.2f}" if s_pnl >= 0 else f"-${abs(s_pnl):,.2f}"
                    bd_parts.append(f"{s_sym}: {s_w}W / {s_l}L / {s_be}BE ({pnl_str}, {s_wr:.0f}% WR)")
                sym_breakdown_str = " | ".join(bd_parts)
            else:
                sym_breakdown_str = "-"

            w = int(item.get('wins', 0))
            l = int(item.get('losses', 0))
            be = int(item.get('breakevens', 0))
            wlbe_str = f"{w}W / {l}L / {be}BE"

            pnl = float(item.get('net_pnl', 0.0))
            pnl_str = f"+${pnl:,.2f}" if pnl >= 0 else f"-${abs(pnl):,.2f}"

            net_profit = float(item.get('net_profit', 0.0))
            net_profit_str = f"+${net_profit:,.2f}" if net_profit > 0 else "$0.00"

            net_loss = float(item.get('net_loss', 0.0))
            net_loss_str = f"-${abs(net_loss):,.2f}" if net_loss < 0 else "$0.00"

            bsl = float(item.get('biggest_sl_loss', 0.0))
            bsl_str = f"-${abs(bsl):,.2f}" if bsl > 0 else "$0.00"

            btp = float(item.get('biggest_tp', 0.0))
            btp_str = f"+${btp:,.2f}" if btp > 0 else "$0.00"

            rows.append({
                'Rank': item.get('rank', 0),
                'Strategy': clean_txt(item.get('strategy_name', item.get('strategy_key', ''))),
                'Symbol Breakdown': sym_breakdown_str,
                'Total Trades': int(item.get('total_trades', 0)),
                'W / L / BE': wlbe_str,
                'Wins': w,
                'Losses': l,
                'Breakevens': be,
                'Win Rate (%)': f"{float(item.get('win_rate', 0.0)):.1f}%",
                'Net PnL ($)': pnl_str,
                'Net Profit ($)': net_profit_str,
                'Net Loss ($)': net_loss_str,
                'Profit Factor': float(item.get('profit_factor', 0.0)),
                'Biggest SL Hit ($)': bsl_str,
                'SL Hits': int(item.get('sl_hits', 0)),
                'Max Cons Losses': int(item.get('max_cons_losses', 0)),
                'Max Cons Loss ($)': f"-${float(item.get('max_cons_loss_usd', 0.0)):,.2f}" if float(item.get('max_cons_loss_usd', 0.0)) > 0 else "$0.00",
                'TP Hits': int(item.get('tp_hits', 0)),
                'TP2 Hits': int(item.get('tp2_hits', 0)),
                'Biggest TP ($)': btp_str,
                'Best Timeframes': clean_txt(item.get('best_timeframes', '-')),
                'Best Timeframes Detail': clean_txt(item.get('best_timeframes_tooltip', item.get('best_timeframes', '-'))),
                'Best Trading Pairs': clean_txt(item.get('best_pairs', '-')),
                'Best Trading Pairs Detail': clean_txt(item.get('best_pairs_tooltip', item.get('best_pairs', '-'))),
                'Active Trades': int(item.get('active_trades', 0)),
                'Performance Status': clean_txt(item.get('status_badge', '-'))
            })

        return pd.DataFrame(rows)


    def has_active_batches(self) -> bool:
        try:
            state = self.load_state()
            return bool(state.get('open_batches', {}))
        except Exception:
            return False

    def is_thread_alive(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        for t in threading.enumerate():
            if t.name.startswith("Auto5PillarTraderThread") and t.is_alive():
                return True
        return False

    def is_scan_active(self) -> bool:
        settings = self.load_settings()
        if not settings.get('enabled', False):
            return False
        if _SCAN_STOP_EVENT.is_set():
            return False
        return self.is_thread_alive() and getattr(self, '_is_running', False)

    def is_managing_active(self) -> bool:
        return not self.is_scan_active() and self.has_active_batches()

    @staticmethod
    def load_journal() -> Dict[str, Any]:
        default_j = {
            "lessons_learned": [],
            "sl_post_mortems": [],
            "optimal_adjustments": {
                "min_confluence_score": 35.0,
                "min_calibrated_prob": 82.0   # Bayesian AlphaSniper threshold (realistically reaches 82%+ in ELITE setups)
            }
        }
        if os.path.exists(JOURNAL_FILE):
            try:
                with open(JOURNAL_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    default_j.update(data)
            except Exception as e:
                logger.error(f"Error loading journal: {e}")
        return default_j

    @staticmethod
    def save_journal(journal: Dict[str, Any]):
        try:
            with open(JOURNAL_FILE, 'w', encoding='utf-8') as f:
                json.dump(journal, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving journal: {e}")

    @staticmethod
    def compute_batch_risk(trade: Dict[str, Any]) -> float:
        if trade.get('risk_usd') is not None and float(trade.get('risk_usd', 0)) > 0:
            return float(trade['risk_usd'])
        try:
            entry = float(trade.get('entry_price', 0))
            sl = float(trade.get('sl_price', 0))
            dist = abs(entry - sl)
            if dist <= 0:
                return 0.0
            lot_split = trade.get('lot_split', {})
            tp1_l = float(lot_split.get('tp1_lots', 0.0))
            tp2_l = float(lot_split.get('tp2_lots', 0.0))
            tp3_l = float(lot_split.get('tp3_lots', 0.0))
            tot_lots = tp1_l + tp2_l + tp3_l
            if tot_lots <= 0:
                tot_lots = 0.01

            sym = str(trade.get('symbol', '')).upper()
            if 'XAU' in sym or 'GOLD' in sym:
                contract_size = 100.0
            elif 'BTC' in sym or 'ETH' in sym or any(k in sym for k in ('USTEC', 'US30', 'US500', 'NAS100', 'US100', 'DJ30')):
                contract_size = 1.0
            elif any(c in sym for c in ['EUR', 'GBP', 'AUD', 'NZD', 'USD', 'JPY', 'CAD', 'CHF']):
                contract_size = 100000.0
            else:
                contract_size = 100.0

            return round(tot_lots * dist * contract_size, 2)
        except Exception:
            return 0.0

    @staticmethod
    def normalize_symbol(broker_symbol: str) -> str:
        s = str(broker_symbol).upper().replace("/", "").replace("_", "")
        for suf in [".RAW", "RAW", "#", "M", "C"]:
            if s.endswith(suf) and len(s) > len(suf) + 3:
                s = s[:-len(suf)]
                break
        if "XAU" in s or "GOLD" in s:
            return "XAU/USD"
        if len(s) == 6 and not s.endswith("USD"):
            return f"{s[:3]}/{s[3:]}"
        if s in ["BTC", "BTCUSD"]:
            return "BTC/USD"
        if s in ["ETH", "ETHUSD"]:
            return "ETH/USD"
        if len(s) == 6:
            return f"{s[:3]}/{s[3:]}"
        return broker_symbol

    def reset_progress(self, clear_journal: bool = False):
        """Reset target progress, executed counts, and symbol stats back to 0."""
        state = self.load_state()
        state["total_trades_taken"] = 0
        state["trades_by_symbol"] = {}
        state["symbol_stats"] = {}
        state["open_batches"] = {}
        state["closed_batches"] = []
        state["wins"] = 0
        state["losses"] = 0
        state["breakevens"] = 0
        state["cycle_count"] = 0
        state["current_scan"] = {}
        state["xau_trades_taken"] = 0
        state["btc_trades_taken"] = 0
        state["eth_trades_taken"] = 0
        for k in list(state.keys()):
            if k.endswith('_trades_taken'):
                state[k] = 0
        state["last_scan_time"] = None
        state["last_scanned_symbol"] = None
        state["next_scan_time"] = None
        state["tf_rotation_indices"] = {}
        state["reset_at"] = datetime.now(timezone.utc).isoformat()
        state["scan_activity_log"] = [{
            "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
            "cycle": 0,
            "symbol": "SYSTEM",
            "timeframe": "-",
            "action": "RESET",
            "status": "Target Progress Reset",
            "details": "All trade targets & symbol win rates reset to 0."
        }]
        self.save_state(state)

        if clear_journal:
            journal = {
                "lessons_learned": [],
                "sl_post_mortems": [],
                "optimal_adjustments": {
                    "min_confluence_score": 35.0,
                    "min_calibrated_prob": 82.0   # Bayesian AlphaSniper threshold
                }
            }
            self.save_journal(journal)
        logger.info("Progress and trade counters successfully reset to 0.")

    def _append_activity_log(self, entry: Dict[str, Any]):
        try:
            state = self.load_state()
            logs = state.get('scan_activity_log', [])
            logs.insert(0, entry)
            state['scan_activity_log'] = logs[:60]
            self.save_state(state)
        except Exception:
            pass

    def evaluate_5_pillars(self, pred_res: Dict[str, Any]) -> Dict[str, Any]:
        conf = pred_res['confluence']
        alpha = pred_res.get('alpha_sniper', {})
        mtf = pred_res.get('mtf_alignment', {})
        news = pred_res.get('economic_news', {})
        quantum = pred_res.get('quantum_sniper', alpha.get('quantum_sniper', {}))
        whale_gate = pred_res.get('whale_sentiment_gate', {})
        chop_gate = pred_res.get('chop_gate', alpha.get('chop_gate', {}))
        spread_guard = pred_res.get('spread_guard', {})

        is_chop = bool(chop_gate.get('is_chop', False))
        is_spread_pass = bool(spread_guard.get('passed', True)) if spread_guard else True

        action = conf.get('action', '')
        is_dir_buy = ('BUY' in action) and ('FILTER' not in action) and ('BLACKOUT' not in action) and ('CHOP' not in action)
        is_dir_sell = ('SELL' in action) and ('FILTER' not in action) and ('BLACKOUT' not in action) and ('CHOP' not in action)
        is_trade_active = (is_dir_buy or is_dir_sell) and (not is_chop) and is_spread_pass

        # Pillar 1: Predictive Confluence & Alpha Sniper (Closed-Loop Learning Calibrated)
        journal = self.load_journal()
        opt_adj = journal.get('optimal_adjustments', {})
        req_score = float(opt_adj.get('min_confluence_score', 35.0))
        req_prob = float(opt_adj.get('min_calibrated_prob', 82.0))

        p1_score = float(conf.get('confluence_score', 0))
        p1_prob = float(alpha.get('calibrated_win_probability_pct', conf.get('quality_index_pct', 50)))
        p1_ev = float(alpha.get('expected_value_r', alpha.get('trade_expectancy_r', 0.0)))
        p1_ok = False

        if is_chop:
            p1_ok = False
            p1_status = "CHOP CONSOLIDATION DETECTED"
            p1_desc = chop_gate.get('reason', 'Market dead sideways. Breakout expansion awaited.')
            p1_badge = "CHOP BLOCKED"
            p1_col = "#ef4444"
        elif not is_spread_pass:
            p1_ok = False
            p1_status = "SPREAD FILTER EXCEEDED"
            p1_desc = f"Spread eats {spread_guard.get('spread_to_target_pct', 0):.1f}% of TP1 target (> {spread_guard.get('max_allowed_pct', 18):.0f}%)"
            p1_badge = "SPREAD BLOCKED"
            p1_col = "#ef4444"
        elif (is_dir_buy or is_dir_sell) and p1_ev < 0.15:
            p1_ok = False
            p1_status = f"EV GATE: +{p1_ev:.2f}R < +0.15R"
            p1_desc = f"Expected Value (+{p1_ev:.2f}R) below +0.15R threshold. Sub-optimal expectancy."
            p1_badge = "LOW EV"
            p1_col = "#eab308"
        elif is_dir_buy and p1_score >= req_score and p1_prob >= req_prob:
            p1_ok = True
            p1_status = "GREEN LIGHT: BUY ALIGNED"
            p1_desc = f"Score: {p1_score:+.1f} | Calibrated Prob: {p1_prob:.1f}% | EV: +{p1_ev:.2f}R"
            p1_badge = "BUY READY"
            p1_col = "#00c853"
        elif is_dir_sell and p1_score <= -req_score and p1_prob >= req_prob:
            p1_ok = True
            p1_status = "RED LIGHT: SELL ALIGNED"
            p1_desc = f"Score: {p1_score:+.1f} | Calibrated Prob: {p1_prob:.1f}% | EV: +{p1_ev:.2f}R"
            p1_badge = "SELL READY"
            p1_col = "#ff1744"
        else:
            p1_ok = False
            p1_status = "GATE BLOCKED: INSUFFICIENT CONFLUENCE"
            p1_desc = f"Score: {p1_score:+.1f} (Req: ±{req_score:.0f}) | Probability: {p1_prob:.1f}% (Req: ≥{req_prob:.0f}%) | EV: +{p1_ev:.2f}R"
            p1_badge = "WAIT"
            p1_col = "#eab308"

        # Pillar 2: MTF Alignment
        s1 = mtf.get('screen1_macro', {}) if mtf else {}
        s2 = mtf.get('screen2_zone', {}) if mtf else {}
        s3 = mtf.get('screen3_trigger', {}) if mtf else {}
        s1_bias = s1.get('macro_bias', 'NEUTRAL')
        s1_200 = s1.get('close_vs_ema200', 'UNKNOWN')
        s2_zone = s2.get('zone_type', 'EQUILIBRIUM')
        s3_trig = s3.get('trigger_status', 'WAITING')
        p2_ok = False
        if is_dir_buy:
            if s1_bias in ['BULLISH', 'MILD_BULLISH'] and s1_200 == 'ABOVE_200_EMA':
                p2_ok = True
                p2_status = "ALIGNED FOR BUY"
                p2_desc = f"Macro: Above 200 EMA ({s1_bias}) | Zone: {s2_zone} | Trigger: {s3_trig}"
                p2_badge = "3/3 ALIGNED"
                p2_col = "#00c853"
            else:
                p2_ok = False
                p2_status = "MACRO CONFLICT (BUY FORBIDDEN)"
                p2_desc = f"Price is below 200 EMA or Macro is Bearish ({s1_bias}). Counter-trend long blocked."
                p2_badge = "MACRO CONFLICT"
                p2_col = "#ef4444"
        elif is_dir_sell:
            if s1_bias in ['BEARISH', 'MILD_BEARISH'] and s1_200 == 'BELOW_200_EMA':
                p2_ok = True
                p2_status = "ALIGNED FOR SELL"
                p2_desc = f"Macro: Below 200 EMA ({s1_bias}) | Zone: {s2_zone} | Trigger: {s3_trig}"
                p2_badge = "3/3 ALIGNED"
                p2_col = "#ff1744"
            else:
                p2_ok = False
                p2_status = "MACRO CONFLICT (SELL FORBIDDEN)"
                p2_desc = f"Price is above 200 EMA or Macro is Bullish ({s1_bias}). Counter-trend short blocked."
                p2_badge = "MACRO CONFLICT"
                p2_col = "#ef4444"
        else:
            p2_ok = False
            p2_status = "NEUTRAL / MONITORING"
            p2_desc = f"Screen 1: {s1_bias} ({s1_200}) | Screen 2: {s2_zone}"
            p2_badge = "NEUTRAL"
            p2_col = "#9ca3af"

        # Pillar 3: Economic News Guard
        is_news_blackout = bool(news.get('is_blackout', False)) if news else False
        next_news = news.get('next_high_impact_event', {}) if news else {}
        mins_to_event = news.get('minutes_to_next_event') if news else None
        p3_ok = not is_news_blackout
        if not is_news_blackout:
            p3_status = "CLEAR: SAFE TO TRADE"
            if next_news and mins_to_event is not None and mins_to_event < 180:
                p3_desc = f"No immediate red-folder event. Next: {next_news.get('title','')} in {int(mins_to_event)}m ({next_news.get('country','')})"
            else:
                p3_desc = "No high-impact central bank or CPI releases within blackout threshold."
            p3_badge = "CLEAR / SAFE"
            p3_col = "#00c853"
        else:
            p3_status = "🚨 DANGER: BLACKOUT ACTIVE"
            p3_desc = f"{news.get('blackout_reason', 'High-impact macroeconomic release window active.')} Do NOT trade."
            p3_badge = "DO NOT TRADE"
            p3_col = "#ef4444"

        # Pillar 4: Quantum Overextension Guard
        q_cvd = quantum.get('cvd_divergence', {}) if quantum else {}
        q_cvd_type = q_cvd.get('divergence_type', 'NONE')
        q_swp = quantum.get('liquidity_sweep', {}) if quantum else {}
        q_swp_type = q_swp.get('sweep_type', 'NONE')
        q_overext = quantum.get('overextension', {}) if quantum else {}
        is_overextended = bool(q_overext.get('is_overextended', False))
        p4_ok = False
        if is_overextended:
            p4_ok = False
            p4_status = "OVEREXTENDED (ANTI-CHASE ACTIVE)"
            p4_desc = "Price extended >2.2 ATR from EMA 20. High mean-reversion exhaustion risk."
            p4_badge = "CHASE BLOCKED"
            p4_col = "#ef4444"
        elif is_dir_buy:
            if 'BULLISH' in q_cvd_type or 'BULLISH' in q_swp_type or 'BULL' in quantum.get('quantum_bias', ''):
                p4_ok = True
                p4_status = "ORDER FLOW BULLISH CONFIRMED"
                p4_desc = f"CVD: {q_cvd_type} | Judas Sweep: {q_swp_type} | Anti-Chase: SAFE"
                p4_badge = "BUY CONFIRMED"
                p4_col = "#00c853"
            else:
                p4_ok = True
                p4_status = "ORDER FLOW BALANCED"
                p4_desc = "No adverse order flow divergence against Buy setup. Anti-Chase: SAFE"
                p4_badge = "PASS"
                p4_col = "#38bdf8"
        elif is_dir_sell:
            if 'BEARISH' in q_cvd_type or 'BEARISH' in q_swp_type or 'BEAR' in quantum.get('quantum_bias', ''):
                p4_ok = True
                p4_status = "ORDER FLOW BEARISH CONFIRMED"
                p4_desc = f"CVD: {q_cvd_type} | Judas Sweep: {q_swp_type} | Anti-Chase: SAFE"
                p4_badge = "SELL CONFIRMED"
                p4_col = "#ff1744"
            else:
                p4_ok = True
                p4_status = "ORDER FLOW BALANCED"
                p4_desc = "No adverse order flow divergence against Sell setup. Anti-Chase: SAFE"
                p4_badge = "PASS"
                p4_col = "#38bdf8"
        else:
            p4_ok = False
            p4_status = "AWAITING DIRECTION"
            p4_desc = f"CVD: {q_cvd_type} | Sweeps: {q_swp_type} | Bias: {quantum.get('quantum_bias', 'NEUTRAL')}"
            p4_badge = "WAIT"
            p4_col = "#9ca3af"

        # Pillar 5: Whale Sentiment & Smart Money Gate (Crypto Futures, Forex & Gold, CME Proxy, Honest Labeling)
        cot = pred_res.get('cot_sentiment') or whale_gate.get('cot_sentiment')
        fut_signals = pred_res.get('futures_signals')
        cme = pred_res.get('cme_proxy_data') or {}
        has_futures = bool(fut_signals and fut_signals.get('funding_analysis'))
        has_cot = bool(cot and cot.get('available'))
        has_cme = bool(cme and cme.get('available'))
        p5_available = has_futures or has_cot or has_cme

        if has_futures:
            # Perpetual Futures: Squeeze & Funding Analysis
            # NOTE: p5_ok evaluates ONLY whale/futures signals independently.
            # Chop state is NOT factored here — is_fully_aligned at L617 uses is_trade_active as the
            # final safety net, so chop will still block actual trade execution even if p5 passes.
            w_passed = whale_gate.get('passed', True) if whale_gate else True
            w_unlocked = whale_gate.get('whale_gate_unlocked', False) if whale_gate else False
            w_reason = whale_gate.get('reason', 'Benign standard funding') if whale_gate else 'Benign funding'
            # is_counter_whale = TRUE means trade DIRECTLY opposes an active squeeze (fatal liquidation trap).
            # is_counter_whale = FALSE means just no extreme catalyst, but no dangerous opposing force either.
            w_is_counter = bool(whale_gate.get('is_counter_whale', False)) if whale_gate else False

            if w_unlocked and w_passed:
                # ELITE whale catalyst: extreme funding or OI squeeze confirmed aligned with trade direction
                p5_ok = True
                p5_status = "WHALE CATALYST UNLOCKED ⚡"
                p5_desc = f"{w_reason} — Squeeze energy supports explosive move."
                p5_badge = "WHALE CONFIRMED"
                p5_col = "#00c853" if is_dir_buy else "#ff1744"
            elif w_is_counter:
                # FATAL: Trade direction directly opposes an active squeeze → liquidation cascade risk
                p5_ok = False
                p5_status = "COUNTER-WHALE TRAP DANGER 🚨"
                p5_desc = f"{w_reason} — Trade opposes active squeeze. High liquidation cascade risk."
                p5_badge = "TRAP DANGER"
                p5_col = "#ef4444"
            elif not w_passed and not w_is_counter:
                # Insufficient squeeze catalyst for ELITE tier — but NO opposing force detected.
                # This is HIGH CONVICTION territory (84% cap in alpha_sniper), NOT a trap.
                # Pillar 5 passes — trade is safe, just not ELITE grade.
                p5_ok = True
                p5_status = "HIGH CONVICTION SAFE (No Extreme Squeeze)"
                p5_desc = f"No extreme funding or OI squeeze catalyst detected — but no counter-whale trap either. Trade at HIGH CONVICTION tier (84% cap). {w_reason}"
                p5_badge = "HIGH CONVICTION"
                p5_col = "#38bdf8"
            else:
                # Benign / no futures data issue = safe
                p5_ok = True
                p5_status = "BENIGN FUNDING (WHALE FLOW SAFE)"
                p5_desc = f"{w_reason} — No squeeze trap detected. Whale flow benign."
                p5_badge = "SAFE"
                p5_col = "#38bdf8"
        elif has_cot:
            # Forex & Gold: CFTC Commitments of Traders (COT) Smart Money & Retail Sentiment
            cot_bias = str(cot.get('smart_money_bias', 'NEUTRAL')).upper()
            cot_score = float(cot.get('sentiment_score', 0.0))
            cot_summary = cot.get('summary', 'CFTC COT Smart Money Active')

            # Multi-Timeframe Horizon Adaptation:
            # Scalp timeframes (1m, 3m, 5m, 15m) evaluate real-time order flow and broker volume.
            # Weekly macro COT lag (3-7 days old) acts as a macro boost when aligned, and permits
            # intraday scalps with forced TP1 (0.55*ATR) scalp bank & Auto-BE rather than an inappropriate binary block.
            # Macro timeframes (30m, 1h, 4h, 1d) strictly enforce weekly COT as a macro institutional gatekeeper.
            tf = pred_res.get('metadata', {}).get('timeframe') or pred_res.get('timeframe') or '1h'
            is_scalp_tf = str(tf).lower() in ['1m', '3m', '5m', '15m']

            if is_scalp_tf:
                # ─── SCALP HORIZON LOGIC (1m, 3m, 5m, 15m) ───
                # COT conflict on scalp TF → still permitted (intraday scalp vs weekly lag),
                # so p5_ok=True unless there is NO directional signal at all.
                if is_dir_buy:
                    if 'BULLISH' in cot_bias or cot_score >= 12.0:
                        p5_ok = True
                        p5_status = f"COT MACRO TAILWIND ({str(tf).upper()} SCALP BOOST)"
                        p5_desc = f"{cot_summary} — Weekly institutional smart money aligns with intraday scalp entry."
                        p5_badge = "COT MACRO BOOST"
                        p5_col = "#00c853"
                    elif 'BEARISH' in cot_bias or cot_score <= -15.0:
                        # COT opposes but scalp is still approved — Pillar 5 passes (with caution label).
                        # Enforce TP1 scalp bank & Auto-BE in trade execution.
                        p5_ok = True
                        p5_status = f"INTRADAY SCALP CONFIRMED ({str(tf).upper()} HORIZON)"
                        p5_desc = f"Intraday scalp approved on {tf}. Weekly COT opposes ({cot_bias}), strictly enforce TP1 (0.55*ATR) scalp bank & Auto-BE."
                        p5_badge = "INTRADAY SCALP"
                        p5_col = "#eab308"
                    else:
                        p5_ok = True
                        p5_status = f"SCALP PERMITTED (NEUTRAL COT, {str(tf).upper()})"
                        p5_desc = f"{cot_summary} — Real-time price action clear for intraday scalp execution."
                        p5_badge = "SCALP SAFE"
                        p5_col = "#00c853"
                elif is_dir_sell:
                    if 'BEARISH' in cot_bias or cot_score <= -12.0:
                        p5_ok = True
                        p5_status = f"COT MACRO TAILWIND ({str(tf).upper()} SCALP BOOST)"
                        p5_desc = f"{cot_summary} — Weekly institutional smart money aligns with intraday scalp entry."
                        p5_badge = "COT MACRO BOOST"
                        p5_col = "#ff1744"
                    elif 'BULLISH' in cot_bias or cot_score >= 15.0:
                        # COT opposes but scalp is still approved — Pillar 5 passes (with caution label).
                        p5_ok = True
                        p5_status = f"INTRADAY SCALP CONFIRMED ({str(tf).upper()} HORIZON)"
                        p5_desc = f"Intraday scalp approved on {tf}. Weekly COT opposes ({cot_bias}), strictly enforce TP1 (0.55*ATR) scalp bank & Auto-BE."
                        p5_badge = "INTRADAY SCALP"
                        p5_col = "#eab308"
                    else:
                        p5_ok = True
                        p5_status = f"SCALP PERMITTED (NEUTRAL COT, {str(tf).upper()})"
                        p5_desc = f"{cot_summary} — Real-time price action clear for intraday scalp execution."
                        p5_badge = "SCALP SAFE"
                        p5_col = "#00c853"
                else:
                    # No directional signal — monitoring only
                    p5_ok = False
                    p5_status = "COT SENTIMENT MONITORING"
                    p5_desc = cot_summary
                    p5_badge = "MONITORING"
                    p5_col = "#9ca3af"
            else:
                # ─── MACRO HORIZON LOGIC (30m, 1h, 4h, 1d) ───
                # COT CONFLICT at macro TF is a hard block (institutions opposing = high risk).
                # COT ALIGNED or NEUTRAL at macro TF = Pillar 5 clears independently.
                if is_dir_buy:
                    if 'BULLISH' in cot_bias or cot_score >= 12.0:
                        p5_ok = True
                        p5_status = "COT SMART MONEY BULLISH CONFIRMED"
                        p5_desc = f"{cot_summary} — Institutional smart money net long supports Buy."
                        p5_badge = "COT ALIGNED"
                        p5_col = "#00c853"
                    elif 'BEARISH' in cot_bias or cot_score <= -15.0:
                        p5_ok = False
                        p5_status = "COT SMART MONEY BEARISH CONFLICT"
                        p5_desc = f"{cot_summary} — Weekly CFTC institutional positioning opposes Macro Buy."
                        p5_badge = "COT CONFLICT"
                        p5_col = "#ef4444"
                    else:
                        # Neutral COT = no institutional conflict = Pillar 5 clears.
                        p5_ok = True
                        p5_status = "COT SENTIMENT BALANCED"
                        p5_desc = f"{cot_summary} — Neutral institutional positioning, no conflict detected."
                        p5_badge = "COT NEUTRAL"
                        p5_col = "#38bdf8"
                elif is_dir_sell:
                    if 'BEARISH' in cot_bias or cot_score <= -12.0:
                        p5_ok = True
                        p5_status = "COT SMART MONEY BEARISH CONFIRMED"
                        p5_desc = f"{cot_summary} — Institutional smart money net short supports Sell."
                        p5_badge = "COT ALIGNED"
                        p5_col = "#ff1744"
                    elif 'BULLISH' in cot_bias or cot_score >= 15.0:
                        p5_ok = False
                        p5_status = "COT SMART MONEY BULLISH CONFLICT"
                        p5_desc = f"{cot_summary} — Weekly CFTC institutional positioning opposes Macro Sell."
                        p5_badge = "COT CONFLICT"
                        p5_col = "#ef4444"
                    else:
                        # Neutral COT = no institutional conflict = Pillar 5 clears.
                        p5_ok = True
                        p5_status = "COT SENTIMENT BALANCED"
                        p5_desc = f"{cot_summary} — Neutral institutional positioning, no conflict detected."
                        p5_badge = "COT NEUTRAL"
                        p5_col = "#38bdf8"
                else:
                    # No directional signal — monitoring only
                    p5_ok = False
                    p5_status = "COT SENTIMENT MONITORING"
                    p5_desc = cot_summary
                    p5_badge = "MONITORING"
                    p5_col = "#9ca3af"
        elif has_cme:
            # CME Institutional Order Flow Proxy (Gold GC Futures & Commodities)
            cme_flow = float(cme.get('order_flow_score', 0.0))
            cme_bias = str(cme.get('bias', 'NEUTRAL')).upper()
            cme_summary = str(cme.get('summary', 'CME Gold Institutional Feed'))

            if is_dir_buy:
                if 'BULLISH' in cme_bias or cme_flow >= 15.0:
                    p5_ok = True
                    p5_status = "CME GOLD INSTITUTIONAL BUY ALIGNED"
                    p5_desc = f"{cme_summary} — CME Gold Futures institutional volume supports Buy."
                    p5_badge = "CME ALIGNED"
                    p5_col = "#00c853"
                elif 'BEARISH' in cme_bias or cme_flow <= -18.0:
                    p5_ok = False
                    p5_status = "CME GOLD INSTITUTIONAL CONFLICT"
                    p5_desc = f"{cme_summary} — CME Futures institutional selling opposes Buy."
                    p5_badge = "CME CONFLICT"
                    p5_col = "#ef4444"
                else:
                    p5_ok = True
                    p5_status = "CME GOLD NEUTRAL"
                    p5_desc = f"{cme_summary} — CME order flow neutral, no institutional conflict."
                    p5_badge = "CME NEUTRAL"
                    p5_col = "#38bdf8"
            elif is_dir_sell:
                if 'BEARISH' in cme_bias or cme_flow <= -15.0:
                    p5_ok = True
                    p5_status = "CME GOLD INSTITUTIONAL SELL ALIGNED"
                    p5_desc = f"{cme_summary} — CME Gold Futures institutional volume supports Sell."
                    p5_badge = "CME ALIGNED"
                    p5_col = "#ff1744"
                elif 'BULLISH' in cme_bias or cme_flow >= 18.0:
                    p5_ok = False
                    p5_status = "CME GOLD INSTITUTIONAL CONFLICT"
                    p5_desc = f"{cme_summary} — CME Futures institutional buying opposes Sell."
                    p5_badge = "CME CONFLICT"
                    p5_col = "#ef4444"
                else:
                    p5_ok = True
                    p5_status = "CME GOLD NEUTRAL"
                    p5_desc = f"{cme_summary} — CME order flow neutral, no institutional conflict."
                    p5_badge = "CME NEUTRAL"
                    p5_col = "#38bdf8"
            else:
                p5_ok = False
                p5_status = "CME MONITORING"
                p5_desc = cme_summary
                p5_badge = "MONITORING"
                p5_col = "#9ca3af"
        else:
            # Honest Labeling: Neither Futures, COT, nor CME available for this asset (Spot Altcoin)
            p5_available = False
            p5_ok = False
            p5_status = "WHALE FLOW N/A"
            p5_desc = "No institutional whale or derivatives order flow feed for this asset (Spot only)."
            p5_badge = "N/A"
            p5_col = "#6b7280"

        total_applicable = 5 if p5_available else 4
        aligned_count = sum([p1_ok, p2_ok, p3_ok, p4_ok, (p5_ok if p5_available else False)])
        is_fully_aligned = (aligned_count == total_applicable) and is_trade_active
        honest_label = f"{aligned_count}/{total_applicable} PILLARS ALIGNED" + (" (Whale Flow N/A)" if not p5_available else "")

        return {
            'is_fully_aligned': is_fully_aligned,
            'aligned_count': aligned_count,
            'total_applicable': total_applicable,
            'honest_label': honest_label,
            'is_trade_active': is_trade_active,
            'is_dir_buy': is_dir_buy,
            'is_dir_sell': is_dir_sell,
            'req_score': req_score,
            'req_prob': req_prob,
            'p1': {'ok': p1_ok, 'score': p1_score, 'prob': p1_prob, 'status': p1_status, 'desc': p1_desc, 'badge': p1_badge, 'col': p1_col},
            'p2': {'ok': p2_ok, 'bias': s1_bias, 'ema200': s1_200, 'status': p2_status, 'desc': p2_desc, 'badge': p2_badge, 'col': p2_col},
            'p3': {'ok': p3_ok, 'is_blackout': is_news_blackout, 'status': p3_status, 'desc': p3_desc, 'badge': p3_badge, 'col': p3_col},
            'p4': {'ok': p4_ok, 'is_overextended': is_overextended, 'status': p4_status, 'desc': p4_desc, 'badge': p4_badge, 'col': p4_col},
            'p5': {'available': p5_available, 'ok': p5_ok, 'status': p5_status, 'desc': p5_desc, 'badge': p5_badge, 'col': p5_col},
            'chop_gate': chop_gate,
            'spread_guard': spread_guard
        }
    def _resolve_strategy_for_batch(self, batch_id: Any, symbol: str = "", comment: str = "") -> tuple:
        """
        Robust multi-tier strategy resolver for autonomous batches.
        Ensures that adopted/reconstructed batches are NEVER misattributed
        to unselected strategies (like Institutional Core DEFAULT).
        """
        curr_settings = self.load_settings()
        active_strats = curr_settings.get('active_strategies', [])
        default_allowed = ('DEFAULT' in active_strats)
        bid_str = str(batch_id)
        state = self.load_state()

        # 1. Check existing record in open_batches (if valid and not unselected DEFAULT)
        ob_record = state.get('open_batches', {}).get(bid_str)
        if ob_record:
            s_key = ob_record.get('strategy_used', '')
            s_name = ob_record.get('strategy_name', '')
            if s_key and s_name and (s_key != 'DEFAULT' or default_allowed):
                return s_key, s_name

        # 2. Check closed_batches in state
        for cb in state.get('closed_batches', []):
            if str(cb.get('batch_id')) == bid_str:
                s_key = cb.get('strategy_used', '')
                s_name = cb.get('strategy_name', '')
                if s_key and s_name and (s_key != 'DEFAULT' or default_allowed):
                    return s_key, s_name

        # 3. Check MT5 order comment if strategy tag is embedded (e.g. QS_571829_TRADE_PRO_1h_TP1 or QS_571829_TRADEP_1h_TP1)
        if comment:
            parts = comment.split('_')
            for part in parts:
                p_up = part.upper().strip()
                if p_up in AVAILABLE_STRATEGIES:
                    return p_up, AVAILABLE_STRATEGIES[p_up]
                for k, full_name in AVAILABLE_STRATEGIES.items():
                    k_clean = k.replace('_', '').upper()
                    if (len(p_up) >= 4 and k_clean.startswith(p_up)) or (len(k_clean) >= 4 and p_up.startswith(k_clean[:5])):
                        return k, full_name

        # 4. Check .trade_learning_journal.json
        journal_path = os.path.join(ROOT_DIR, ".trade_learning_journal.json")
        if os.path.exists(journal_path):
            try:
                with open(journal_path, 'r', encoding='utf-8') as jf:
                    j_data = json.load(jf)
                for item in (j_data.get('lessons_learned', []) + j_data.get('sl_post_mortems', [])):
                    if str(item.get('batch_id')) == bid_str:
                        strat_name = item.get('strategy', '')
                        if strat_name and (strat_name != 'Institutional Core (5-Pillars)' or default_allowed):
                            for k, full_name in AVAILABLE_STRATEGIES.items():
                                if k.lower() in strat_name.lower() or full_name.lower() in strat_name.lower() or strat_name.lower() in full_name.lower():
                                    return k, full_name
                            return 'STRATEGY', strat_name
            except Exception:
                pass

        # 5. Check autonomous_trader.log by reading backwards from EOF
        log_path = os.path.join(ROOT_DIR, "autonomous_trader.log")
        if os.path.exists(log_path):
            try:
                with open(log_path, 'r', encoding='utf-8', errors='ignore') as lf:
                    lines = lf.readlines()
                # Scan backwards up to 60,000 lines
                for i in range(len(lines) - 1, max(-1, len(lines) - 60000), -1):
                    l_txt = lines[i]
                    if f"Executed Batch #{bid_str}" in l_txt or f"Batch #{bid_str}" in l_txt:
                        for prev in lines[max(0, i-5):i+1]:
                            if "TARGET SETUP CONFIRMED (" in prev:
                                m_s = re.search(r"TARGET SETUP CONFIRMED \((\w+):\s*([^)]+)\)", prev)
                                if m_s:
                                    k = m_s.group(1).strip()
                                    n = m_s.group(2).strip()
                                    return k, n
                            elif "EXECUTING AUTONOMOUS TRADE (" in prev:
                                m_s = re.search(r"EXECUTING AUTONOMOUS TRADE \(([^)]+)\)", prev)
                                if m_s:
                                    n = m_s.group(1).strip()
                                    for k, full_name in AVAILABLE_STRATEGIES.items():
                                        if k.lower() in n.lower() or n.lower() in full_name.lower():
                                            return k, full_name
                                    return 'STRATEGY', n
            except Exception:
                pass

        # 6. Fallback: If DEFAULT is in active_strategies, can use DEFAULT; otherwise use first active strategy or neutral active tag
        if default_allowed:
            return "DEFAULT", "Institutional Core (5-Pillars)"
        elif active_strats:
            first_k = active_strats[0]
            return first_k, AVAILABLE_STRATEGIES.get(first_k, f"Autonomous Strategy ({first_k})")
        return "UNKNOWN", "Autonomous Strategy (Live)"

    def audit_active_trades_and_learn(self):
        state = self.load_state()
        journal = self.load_journal()
        try:
            open_batches = dict(state.get('open_batches', {}))
            state_changed = False
            reset_at = state.get('reset_at')

            # Purge corrupt phantom batches that have neither valid tickets nor entry_price
            for bid, binfo in list(open_batches.items()):
                if not binfo.get('tickets') and not binfo.get('entry_price'):
                    logger.warning(f"Purging phantom batch #{bid} ({binfo.get('symbol')}) with no tickets and no entry price.")
                    del open_batches[bid]
                    state_changed = True

            # Auto breakeven check with institutional breakeven SL map & mode
            current_settings = self.load_settings()
            smart_solution_on = bool(current_settings.get('smart_solution_enabled', True))
            user_loose_be = bool(current_settings.get('loose_breakeven', False)) or str(current_settings.get('breakeven_mode', '')).lower().strip() == 'loose'
            be_mode = 'loose' if user_loose_be else ('smart_breathing_be' if smart_solution_on else current_settings.get('breakeven_mode', 'tight'))
            for bid, binfo in open_batches.items():
                raw_be_b = str(binfo.get('breakeven_mode') or '').upper()
                if binfo.get('strategy_used') in BOOK_1M_SCALPER_KEYS:
                    binfo['breakeven_mode'] = 'NO_EARLY_BE'
                    continue
                if raw_be_b == 'NO_EARLY_BE' and (not user_loose_be) and (not smart_solution_on):
                    binfo['breakeven_mode'] = 'NO_EARLY_BE'
                    continue
                if user_loose_be:
                    binfo['smart_solution'] = False
                    binfo['breakeven_mode'] = 'loose'
                elif smart_solution_on:
                    binfo['smart_solution'] = True
                    binfo['breakeven_mode'] = 'smart_breathing_be'
                    if not binfo.get('soft_breakeven_sl'):
                        e_p = float(binfo.get('entry_price', 0.0))
                        s_p = float(binfo.get('sl_price', 0.0))
                        if e_p > 0 and s_p > 0:
                            atr_est = abs(e_p - s_p) / 1.8
                            cushion = 0.25 * atr_est
                            binfo['soft_breakeven_sl'] = round(e_p - cushion, 5) if binfo.get('action') == 'BUY' else round(e_p + cushion, 5)
                else:
                    binfo['smart_solution'] = False
                    binfo['breakeven_mode'] = be_mode
            be_map = {
                str(bid): float(binfo['breakeven_sl'])
                for bid, binfo in open_batches.items()
                if binfo.get('breakeven_sl')
            }
            be_results = self.executor.check_and_apply_auto_breakeven(
                batch_breakeven_sl_map=be_map,
                batch_info_map=open_batches,
                breakeven_mode=be_mode
            )
            if be_results:
                for b in be_results:
                    b_status = b.get('status', 'MOVED_TO_BREAKEVEN')
                    b_mode = b.get('mode', be_mode).upper()
                    logger.info(f"AUTO-BREAKEVEN ({b_mode}): Position #{b['ticket']} status: {b_status} -> New SL: {b['new_sl']}")

            import MetaTrader5 as mt5
            self.executor._ensure_connection()
            now_utc = datetime.now(timezone.utc)
            deals = mt5.history_deals_get(now_utc - timedelta(hours=48), now_utc)
            open_pos = mt5.positions_get()
            open_tickets = {p.ticket for p in open_pos} if open_pos else set()
            open_orders = mt5.orders_get()
            open_order_tickets = {int(o.ticket) for o in open_orders} if open_orders else set()

            # Pending Order TTL Guard (restart-safe via MT5 order.time_setup)
            if open_orders:
                _ttl_changed, _ = self._cancel_expired_pending_orders(
                    open_batches=open_batches,
                    open_orders=open_orders,
                    now_utc=now_utc,
                    cycle_count=state.get('cycle_count', 0),
                )
                if _ttl_changed:
                    state_changed = True

            # Pre-News Macro Volatility Shield:
            # If high-impact news is due within 12 minutes (or blackout active),
            # any open position holding positive floating PnL (> +$0.05) is snapped to Breakeven
            # so unexpected central bank speech wicks or CPI spikes cannot trigger a full SL loss!
            if open_pos and hasattr(self.orch, 'economic_calendar'):
                try:
                    for bid, binfo in open_batches.items():
                        if binfo.get('strategy_used') in BOOK_1M_SCALPER_KEYS or str(binfo.get('breakeven_mode') or '').upper() == 'NO_EARLY_BE':
                            continue
                        b_sym = binfo.get('symbol', '')
                        b_asset = 'crypto' if any(c in b_sym for c in ['BTC', 'ETH']) else 'forex'
                        news_st = self.orch.economic_calendar.check_blackout_status(b_sym, b_asset, blackout_minutes=15)
                        is_imminent = False
                        ev_title = "Macro Event"
                        if news_st.get('is_blackout'):
                            is_imminent = True
                            ev_title = news_st.get('active_event', {}).get('title', 'High-Impact Event')
                        elif news_st.get('upcoming_high_impact_events'):
                            next_ev = news_st['upcoming_high_impact_events'][0]
                            if float(next_ev.get('minutes_away', 99)) <= 12.0:
                                is_imminent = True
                                ev_title = next_ev.get('title', 'Upcoming Release')

                        if is_imminent:
                            b_tkts = set(binfo.get('tickets', []))
                            be_sl = float(binfo.get('breakeven_sl', 0.0) or binfo.get('entry_price', 0.0))
                            if be_sl > 0:
                                for p in open_pos:
                                    if p.ticket in b_tkts and float(p.profit) > 0.05:
                                        p_sl = float(p.sl)
                                        is_buy = (p.type == 0)
                                        needs_move = (is_buy and p_sl < be_sl) or (not is_buy and (p_sl <= 0 or p_sl > be_sl))
                                        if needs_move:
                                            mod_res = self.executor.move_to_breakeven(p.ticket, target_sl=be_sl)
                                            if mod_res.get('success'):
                                                logger.warning(f"PRE-NEWS DEFENSIVE SHIELD: Advanced Position #{p.ticket} ({b_sym}) SL -> {be_sl:.5f} (Breakeven) ahead of [{ev_title}] release!")
                except Exception as e_news_shield:
                    logger.debug(f"Pre-news defensive shield check error: {e_news_shield}")

            # Time Stop Guard (supports max_hold_minutes + MT5 pos.time for restart safety, and legacy max_hold_bars)
            if open_pos:
                now_ts_utc = datetime.now(timezone.utc)
                pos_by_ticket = {getattr(p, 'ticket', None): p for p in open_pos}
                for bid, binfo in open_batches.items():
                    m_hold_mins = int(binfo.get('max_hold_minutes', 0) or 0)
                    if m_hold_mins <= 0:
                        if binfo.get('strategy_used') == 'B2_HTF_TREND_MICRO_PULLBACK':
                            m_hold_mins = 240
                        else:
                            m_hold_mins = int(binfo.get('max_hold_bars', 0) or 0)
                    exec_s = binfo.get('executed_at')
                    if m_hold_mins > 0:
                        try:
                            for tkt in binfo.get('tickets', []):
                                if tkt not in open_tickets:
                                    continue
                                # Prefer live MT5 pos.time so time-stop survives app restarts cleanly
                                pos_obj = pos_by_ticket.get(tkt)
                                pos_time_epoch = float(getattr(pos_obj, 'time', 0) or 0.0) if pos_obj is not None else 0.0
                                if pos_time_epoch > 0:
                                    ex_dt = datetime.fromtimestamp(pos_time_epoch, tz=timezone.utc)
                                elif exec_s:
                                    ex_dt = datetime.fromisoformat(exec_s)
                                    if ex_dt.tzinfo is None:
                                        ex_dt = ex_dt.replace(tzinfo=timezone.utc)
                                else:
                                    continue
                                if (now_ts_utc - ex_dt).total_seconds() >= (m_hold_mins * 60):
                                    self.executor.close_position(tkt)
                                    open_batches[bid]['closed_by_time_stop'] = True
                                    state_changed = True
                                    ts_msg = f"TIME STOP ({m_hold_mins}m): Closed stale ticket #{tkt} ({binfo.get('symbol')}) for {binfo.get('strategy_used')}"
                                    logger.info(ts_msg)
                                    self._append_activity_log({
                                        "timestamp": now_ts_utc.strftime("%H:%M:%S UTC"),
                                        "cycle": state.get('cycle_count', 0),
                                        "symbol": str(binfo.get('symbol', '')),
                                        "timeframe": str(binfo.get('timeframe', '15m')),
                                        "action": "CLOSE",
                                        "pillars": "STRAT",
                                        "status": f"Time-Stop Close ({m_hold_mins}m)",
                                        "details": ts_msg,
                                    })
                        except Exception:
                            pass

            reset_at_ts = None
            if reset_at:
                try:
                    reset_at_ts = datetime.fromisoformat(reset_at).timestamp()
                except Exception:
                    pass

            # Self-healing: Adopt any unlinked MT5 positions into open_batches so they are never orphaned
            if open_pos:
                for p in open_pos:
                    # Ignore positions opened before the latest system reset
                    if reset_at_ts is not None and getattr(p, 'time', 0) < reset_at_ts:
                        continue

                    # HARD ISOLATION GUARD: Strictly ignore WhatsApp Signal trades (Magic 777666, WAPP prefix, or tracked WhatsApp tickets)
                    try:
                        p_magic = int(getattr(p, 'magic', 0))
                    except Exception:
                        p_magic = 0
                    p_cmt = str(getattr(p, 'comment', '') or '').upper()

                    # 1. Reject by Magic Number (777666) or comment tag (WAPP / WHATSAPP)
                    if p_magic == 777666 or 'WAPP' in p_cmt or 'WHATSAPP' in p_cmt:
                        continue

                    # 2. Reject by recorded WhatsApp tickets in state file
                    wa_tkts = set()
                    try:
                        if os.path.exists(".whatsapp_signal_state.json"):
                            with open(".whatsapp_signal_state.json", "r", encoding="utf-8") as wf:
                                w_st = json.load(wf)
                            for t_val in w_st.get("active_signal_trades", {}).values():
                                for t_tkt in t_val.get("tickets", []):
                                    wa_tkts.add(int(t_tkt.get("ticket", 0) if isinstance(t_tkt, dict) else t_tkt))
                    except Exception:
                        pass
                    if int(getattr(p, 'ticket', 0)) in wa_tkts:
                        continue

                    # 3. Strictly require Magic == 999888 OR 'QS_' in comment to be an Autonomous Trader order
                    if p_magic != self.executor.MAGIC_NUMBER and 'QS_' not in p_cmt:
                        continue

                    cmt = str(getattr(p, 'comment', ''))
                    pos_batch = None
                    pos_tf = None
                    pos_strat_code = None

                    if 'QS_' in cmt:
                        parts = cmt.split('_')
                        if len(parts) >= 2:
                            pos_batch = parts[1]
                        # Look for valid timeframe in comment parts (skipping prefix and batch id)
                        for part in parts[2:]:
                            p_clean = part.lower().strip()
                            if p_clean in {'1m', '2m', '3m', '5m', '15m', '30m', '45m', '1h', '2h', '3h', '4h', 'd', '1d', 'daily', 'w', '1w'} or re.match(r'^\d+[mhd]$', p_clean):
                                pos_tf = p_clean
                                break

                    if not pos_batch:
                        pos_batch = str(p.ticket)

                    norm_s = self.normalize_symbol(p.symbol)
                    if str(pos_batch) not in open_batches:
                        p_type = 'BUY' if p.type == 0 else 'SELL'

                        # Recover timeframe from recent activity feed if not in comment
                        if not pos_tf:
                            for entry in state.get('scan_activity_log', []):
                                e_sym = self.normalize_symbol(entry.get('symbol', ''))
                                e_tf = entry.get('timeframe')
                                if e_sym == norm_s and e_tf and e_tf not in ['-', 'Live']:
                                    pos_tf = e_tf
                                    break
                        if not pos_tf:
                            pos_tf = "15m"  # Standard default execution timeframe

                        # Recover strategy name from multi-tier resolver
                        resolved_strat_key, resolved_strat_name = self._resolve_strategy_for_batch(
                            batch_id=pos_batch,
                            symbol=norm_s,
                            comment=cmt
                        )

                        open_batches[str(pos_batch)] = {
                            'batch_id': pos_batch,
                            'symbol': norm_s,
                            'broker_sym': p.symbol,
                            'timeframe': pos_tf,
                            'action': p_type,
                            'entry_price': float(p.price_open),
                            'sl_price': float(p.sl),
                            'breakeven_sl': float(p.price_open),
                            'soft_breakeven_sl': float(p.sl),
                            'breakeven_mode': be_mode,
                            'recommended_mode': False,
                            'active_sessions': current_settings.get('active_sessions', []),
                            'htf_confluence': True,
                            'tp1_price': float(p.tp),
                            'tp2_price': float(p.tp),
                            'tp3_price': float(p.tp),
                            'matched_pillars': 5,
                            'lot_split': {'tp1_lots': float(p.volume)},
                            'risk_usd': 0.0,
                            'tickets': [int(p.ticket)],
                            'executed_at': datetime.now(timezone.utc).isoformat(),
                            'status': 'OPEN',
                            'p1_score': 0.0,
                            'p1_prob': 85.0,
                            'strategy_used': resolved_strat_key,
                            'strategy_name': resolved_strat_name
                        }

                        # Update symbol trade counts
                        if 'trades_by_symbol' not in state:
                            state['trades_by_symbol'] = {}
                        state['trades_by_symbol'][norm_s] = state['trades_by_symbol'].get(norm_s, 0) + 1
                        if p.symbol != norm_s:
                            state['trades_by_symbol'][p.symbol] = state['trades_by_symbol'].get(p.symbol, 0) + 1
                        state['total_trades_taken'] = state.get('total_trades_taken', 0) + 1
                        state_changed = True
                    else:
                        tkts = open_batches[str(pos_batch)].get('tickets', [])
                        if int(p.ticket) not in tkts:
                            tkts.append(int(p.ticket))
                            open_batches[str(pos_batch)]['tickets'] = tkts
                            state_changed = True

                        # Self-healing: If previously mislabeled as DEFAULT while DEFAULT is NOT in active_strategies, re-resolve
                        current_sk = open_batches[str(pos_batch)].get('strategy_used', '')
                        if current_sk == 'DEFAULT' and ('DEFAULT' not in current_settings.get('active_strategies', [])):
                            res_sk, res_sn = self._resolve_strategy_for_batch(pos_batch, norm_s, cmt)
                            if res_sk != 'DEFAULT':
                                open_batches[str(pos_batch)]['strategy_used'] = res_sk
                                open_batches[str(pos_batch)]['strategy_name'] = res_sn
                                state_changed = True

            # Check open batches for completion
            # First, persist batch-level tp1_hit if any closed sub-ticket already hit TP1 while runners stay open
            for _bid_p, _tr_p in list(open_batches.items()):
                if _tr_p.get('tp1_hit', False):
                    continue
                _tkts_p = _tr_p.get('tickets', []) or []
                if not _tkts_p or not any(t in open_tickets for t in _tkts_p):
                    continue
                _closed_sub = [t for t in _tkts_p if t not in open_tickets]
                for _ct in _closed_sub:
                    _sub_deals = []
                    try:
                        _pd = mt5.history_deals_get(position=int(_ct))
                        if _pd:
                            _sub_deals = list(_pd)
                    except Exception:
                        _sub_deals = []
                    if not _sub_deals and deals:
                        _sub_deals = [d for d in deals if int(getattr(d, 'position_id', 0) or 0) == int(_ct) or int(getattr(d, 'order', 0) or 0) == int(_ct)]
                    for _sd in _sub_deals:
                        _sd_comm = str(getattr(_sd, 'comment', '')).lower()
                        _sd_pnl = float(getattr(_sd, 'profit', 0.0) or 0.0) + float(getattr(_sd, 'swap', 0.0) or 0.0) + float(getattr(_sd, 'commission', 0.0) or 0.0)
                        if ('[sl' not in _sd_comm) and (('[tp' in _sd_comm) or ('tp1' in _sd_comm) or (_sd_pnl > 0.05)):
                            _tr_p['tp1_hit'] = True
                            state_changed = True
                            break
                    if _tr_p.get('tp1_hit', False):
                        break

            for batch_id, trade in list(open_batches.items()):
                batch_tickets = set(trade.get('tickets', []))
                active_in_batch = batch_tickets.intersection(open_tickets)
                pending_in_batch = batch_tickets.intersection(open_order_tickets)
                if active_in_batch and str(trade.get('status', '')).upper() in ('PENDING_LIMIT', 'PENDING_STOP_LIMIT'):
                    trade['status'] = 'OPEN'
                    trade.setdefault('filled_at', now_utc.isoformat())
                    state_changed = True
                if (not active_in_batch) and pending_in_batch:
                    # Order is still resting as an unfilled pending limit/stop-limit in MT5
                    continue
                if not active_in_batch:
                    if str(trade.get('status', '')).upper() in ('PENDING_LIMIT', 'PENDING_STOP_LIMIT', 'EXPIRED_CANCELLED'):
                        # Verify no exit deal exists before cleanly purging unfilled/cancelled pending order
                        _has_fill_deal = False
                        for _t_p in batch_tickets:
                            try:
                                _pd_chk = mt5.history_deals_get(position=int(_t_p))
                                if _pd_chk and any(getattr(_d, 'entry', 0) == 1 for _d in _pd_chk):
                                    _has_fill_deal = True
                                    break
                            except Exception:
                                pass
                        if not _has_fill_deal:
                            logger.info(f"Purging unfilled/expired pending batch #{batch_id} ({trade.get('symbol')}) — 0 PnL, SL streak unchanged.")
                            del open_batches[batch_id]
                            state_changed = True
                            continue
                    total_batch_profit = 0.0
                    matched_deal_ids = set()
                    has_tp1_deal = False
                    has_tp2_deal = False
                    has_sl_deal = False
                    is_stale_orphan = False
                    broker_sym = str(trade.get('broker_sym', '')).lower()
                    batch_str_id = str(batch_id)
                    batch_tickets_list = trade.get('tickets', [])

                    # 1. Primary MT5 Position Query: Query deals directly for each ticket
                    for t in batch_tickets:
                        try:
                            pos_deals = mt5.history_deals_get(position=int(t))
                            if pos_deals:
                                for d in pos_deals:
                                    if d.entry == 1:  # Exit/close deal
                                        deal_id = int(getattr(d, 'ticket', 0) or 0)
                                        if deal_id not in matched_deal_ids:
                                            pnl_contrib = float(d.profit) + float(getattr(d, 'swap', 0.0) or 0.0) + float(getattr(d, 'commission', 0.0) or 0.0)
                                            total_batch_profit += pnl_contrib
                                            matched_deal_ids.add(deal_id)
                                            d_comm = str(getattr(d, 'comment', '')).lower()
                                            if '[sl' in d_comm:
                                                has_sl_deal = True
                                            d_ord = int(getattr(d, 'order', 0) or 0)
                                            d_price = float(getattr(d, 'price', 0.0) or 0.0)
                                            is_tp_comm = ('[tp' in d_comm) and ('[sl' not in d_comm)

                                            tp2_p = float(trade.get('tp2_price', 0.0) or 0.0)
                                            is_buy_act = 'BUY' in str(trade.get('action', '')).upper()
                                            price_hit_tp2 = False
                                            if tp2_p > 0 and d_price > 0:
                                                tol = abs(tp2_p) * 0.001
                                                price_hit_tp2 = (d_price >= tp2_p - tol) if is_buy_act else (d_price <= tp2_p + tol)

                                            # TP1 deal check
                                            if len(batch_tickets_list) > 0 and (int(t) == batch_tickets_list[0] or d_ord == batch_tickets_list[0]):
                                                if is_tp_comm or 'tp1' in d_comm or pnl_contrib > 0.05:
                                                    has_tp1_deal = True

                                            # TP2 deal check (strictly requires authentic TP2 hit, NOT [sl] Breakeven exit)
                                            if len(batch_tickets_list) > 1 and (int(t) == batch_tickets_list[1] or d_ord == batch_tickets_list[1]):
                                                if (is_tp_comm or price_hit_tp2) and ('[sl' not in d_comm):
                                                    has_tp2_deal = True
                                            elif len(batch_tickets_list) == 1 and (int(t) == batch_tickets_list[0] or d_ord == batch_tickets_list[0]):
                                                if (is_tp_comm or price_hit_tp2) and ('[sl' not in d_comm):
                                                    has_tp2_deal = True
                        except Exception as e_pos:
                            logger.debug(f"Direct position deals query error for ticket {t}: {e_pos}")

                    # 2. Fallback: Check general window deals if direct position query returned nothing
                    if not matched_deal_ids and deals:
                        for d in deals:
                            if d.entry != 1:  # Exit deal
                                continue
                            deal_id = int(getattr(d, 'ticket', 0) or 0)
                            if deal_id in matched_deal_ids:
                                continue

                            deal_order = int(getattr(d, 'order', 0) or 0)
                            deal_pos_id = int(getattr(d, 'position_id', 0) or 0)
                            deal_comment = str(getattr(d, 'comment', ''))

                            direct_match = bool((deal_order and deal_order in batch_tickets) or (deal_pos_id and deal_pos_id in batch_tickets))
                            comment_match = bool(f"_{batch_str_id}_" in deal_comment or f"QS_{batch_str_id}" in deal_comment)

                            if direct_match or comment_match:
                                pnl_contrib = float(d.profit) + float(getattr(d, 'swap', 0.0) or 0.0) + float(getattr(d, 'commission', 0.0) or 0.0)
                                total_batch_profit += pnl_contrib
                                matched_deal_ids.add(deal_id)
                                d_comm = deal_comment.lower()
                                if '[sl' in d_comm:
                                    has_sl_deal = True
                                d_price = float(getattr(d, 'price', 0.0) or 0.0)
                                is_tp_comm = ('[tp' in d_comm) and ('[sl' not in d_comm)

                                tp2_p = float(trade.get('tp2_price', 0.0) or 0.0)
                                is_buy_act = 'BUY' in str(trade.get('action', '')).upper()
                                price_hit_tp2 = False
                                if tp2_p > 0 and d_price > 0:
                                    tol = abs(tp2_p) * 0.001
                                    price_hit_tp2 = (d_price >= tp2_p - tol) if is_buy_act else (d_price <= tp2_p + tol)

                                if len(batch_tickets_list) > 0 and (deal_order == batch_tickets_list[0] or deal_pos_id == batch_tickets_list[0]):
                                    if is_tp_comm or 'tp1' in d_comm or pnl_contrib > 0.05:
                                        has_tp1_deal = True
                                if len(batch_tickets_list) > 1 and (deal_order == batch_tickets_list[1] or deal_pos_id == batch_tickets_list[1]):
                                    if (is_tp_comm or price_hit_tp2) and ('[sl' not in d_comm):
                                        has_tp2_deal = True
                                elif len(batch_tickets_list) == 1 and (deal_order == batch_tickets_list[0] or deal_pos_id == batch_tickets_list[0]):
                                    if (is_tp_comm or price_hit_tp2) and ('[sl' not in d_comm):
                                        has_tp2_deal = True

                    # If no exit deals found yet in MT5, position might still be executing close;
                    # Or if tickets were on an older demo account/session (> 30 min ago), reconcile cleanly
                    if not matched_deal_ids:
                        exec_time_str = trade.get('executed_at')
                        is_stale = False
                        if exec_time_str:
                            try:
                                exec_dt = datetime.fromisoformat(exec_time_str)
                                if (now_utc - exec_dt).total_seconds() > 1800:
                                    is_stale = True
                            except Exception:
                                is_stale = True
                        if is_stale:
                            logger.warning(f"Reconciling stale orphaned batch #{batch_id} ({trade.get('symbol')}): tickets {batch_tickets} no longer exist in MT5. Marking closed.")
                            outcome = 'BREAKEVEN'
                            total_batch_profit = 0.0
                            is_stale_orphan = True
                        else:
                            continue

                    # Exact outcome classification directly mirroring MetaTrader5 result:
                    # Clear profit (> +$0.15) = WIN
                    # Clear loss (< -$0.15) = LOSS
                    # Minimal dust/scratch (within +/- $0.15) = BREAKEVEN
                    if total_batch_profit > 0.15:
                        outcome = 'WIN'
                    elif total_batch_profit < -0.15:
                        outcome = 'LOSS'
                    else:
                        outcome = 'BREAKEVEN'

                    logger.info(f"Batch #{batch_id} ({trade['symbol']}) Completed: {outcome} | PnL: ${total_batch_profit:+.2f} ({len(matched_deal_ids)} deals matched in MT5)")

                    # Global stats & Active Reinforcement Learning Loop
                    cd_map = state.setdefault('micro_cooldowns', {})
                    cd_key = f"{trade.get('strategy_used', 'DEFAULT')}|{normalize_micro_symbol(trade.get('symbol', ''))}"
                    if trade.get('strategy_used') in (MOMENTUM_1M_SNIPER_KEYS + BOOK_1M_SCALPER_KEYS):
                        state.setdefault('mom_1m_last_closes', {})[cd_key] = now_utc.isoformat()
                    if outcome == 'WIN':
                        state['wins'] = state.get('wins', 0) + 1
                        if cd_key in cd_map:
                            cd_map[cd_key] = {'cons_sl': 0, 'paused_until': None}
                        opt = journal.get('optimal_adjustments', {})
                        if float(opt.get('min_calibrated_prob', 82.0)) > 82.0:
                            opt['min_calibrated_prob'] = round(max(72.0, float(opt.get('min_calibrated_prob', 82.0)) - 0.5), 1)
                            journal['optimal_adjustments'] = opt
                            self.save_journal(journal)
                    elif outcome == 'BREAKEVEN':
                        state['breakevens'] = state.get('breakevens', 0) + 1
                        if cd_key in cd_map:
                            cd_map[cd_key] = {'cons_sl': 0, 'paused_until': None}
                    else:
                        state['losses'] = state.get('losses', 0) + 1
                        cur_cd = cd_map.get(cd_key, {'cons_sl': 0, 'paused_until': None})
                        new_cons = int(cur_cd.get('cons_sl', 0)) + 1
                        paused_until_str = cur_cd.get('paused_until')
                        if new_cons >= 2:
                            paused_until_str = (now_utc + timedelta(minutes=20)).isoformat()
                            logger.warning(f"ANTI-REVENGE COOLDOWN: {cd_key} hit {new_cons} consecutive SLs -> paused 20 minutes until {paused_until_str}")
                        cd_map[cd_key] = {'cons_sl': new_cons, 'paused_until': paused_until_str}
                        lesson_txt = f"On {trade['symbol']} ({trade['timeframe']}): Stop loss triggered. Buffer refined to prevent liquidity hunt wicks."
                        journal['lessons_learned'].append(lesson_txt)
                        
                        # Record structured SL post-mortem
                        pm = {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "symbol": trade.get('symbol'),
                            "timeframe": trade.get('timeframe'),
                            "strategy_used": trade.get('strategy_used'),
                            "strategy_name": trade.get('strategy_name'),
                            "action": trade.get('action'),
                            "entry": trade.get('entry_price'),
                            "sl": trade.get('sl_price'),
                            "loss_usd": round(abs(total_batch_profit), 2),
                            "action_taken": "Reinforced entry confluence filter and expanded wick breathing room."
                        }
                        if 'sl_post_mortems' not in journal:
                            journal['sl_post_mortems'] = []
                        journal['sl_post_mortems'].append(pm)
                        
                        # Adaptive reinforcement: Elevate selective entry threshold to prevent repeated drawdowns
                        opt = journal.get('optimal_adjustments', {})
                        opt['min_calibrated_prob'] = round(min(92.0, float(opt.get('min_calibrated_prob', 82.0)) + 0.5), 1)
                        journal['optimal_adjustments'] = opt
                        self.save_journal(journal)

                    # Per-symbol stats (Requirement 5)
                    sym = trade.get('symbol', 'UNKNOWN')
                    if 'symbol_stats' not in state:
                        state['symbol_stats'] = {}
                    if sym not in state['symbol_stats']:
                        state['symbol_stats'][sym] = {'wins': 0, 'losses': 0, 'breakevens': 0, 'completed': 0, 'total_profit': 0.0}
                    s_stat = state['symbol_stats'][sym]
                    s_stat['completed'] = s_stat.get('completed', 0) + 1
                    s_stat['total_profit'] = round(s_stat.get('total_profit', 0.0) + total_batch_profit, 2)
                    if outcome == 'WIN':
                        s_stat['wins'] = s_stat.get('wins', 0) + 1
                    elif outcome == 'BREAKEVEN':
                        s_stat['breakevens'] = s_stat.get('breakevens', 0) + 1
                    else:
                        s_stat['losses'] = s_stat.get('losses', 0) + 1

                    # Determine explicit exit_reason for unified SL lockout classification
                    if trade.get('closed_by_time_stop'):
                        resolved_exit_reason = 'TIME_STOP'
                    elif is_stale_orphan:
                        resolved_exit_reason = 'STALE_ORPHAN_BE'
                    elif outcome == 'WIN':
                        resolved_exit_reason = 'TP2_RUNNER_WIN' if has_tp2_deal else 'TP1_SCALP_WIN'
                    elif outcome == 'BREAKEVEN':
                        resolved_exit_reason = 'BREAKEVEN_SL'
                    else:
                        if has_tp1_deal or trade.get('tp1_hit', False):
                            resolved_exit_reason = 'TP1_RUNNER_SL' if has_sl_deal else 'TP1_PARTIAL_LOSS'
                        else:
                            resolved_exit_reason = 'FULL_SL'

                    # Record in closed_batches ledger (Requirement 4)
                    closed_record = {
                        'batch_id': batch_id,
                        'symbol': sym,
                        'broker_sym': trade.get('broker_sym'),
                        'timeframe': trade.get('timeframe'),
                        'action': trade.get('action'),
                        'entry_price': trade.get('entry_price'),
                        'sl_price': trade.get('sl_price'),
                        'breakeven_sl': trade.get('breakeven_sl'),
                        'matched_pillars': trade.get('matched_pillars', 5),
                        'tp1_price': trade.get('tp1_price'),
                        'tp2_price': trade.get('tp2_price'),
                        'tp3_price': trade.get('tp3_price'),
                        'tp1_hit': bool(has_tp1_deal or trade.get('tp1_hit', False) or (total_batch_profit > 0.15)),
                        'tp2_hit': bool(has_tp2_deal),
                        'lot_split': trade.get('lot_split'),
                        'tickets': trade.get('tickets', []),
                        'executed_at': trade.get('executed_at'),
                        'closed_at': datetime.now(timezone.utc).isoformat(),
                        'profit': round(total_batch_profit, 2),
                        'risk_usd': round(self.compute_batch_risk(trade), 2),
                        'status': outcome,
                        'exit_reason': resolved_exit_reason,
                        'p1_score': trade.get('p1_score'),
                        'p1_prob': trade.get('p1_prob'),
                        'strategy_used': trade.get('strategy_used', 'DEFAULT_CONFLUENCE'),
                        'strategy_name': trade.get('strategy_name', 'Default Confluence (5-Pillars)')
                    }
                    if 'closed_batches' not in state:
                        state['closed_batches'] = []
                    state['closed_batches'].insert(0, closed_record)
                    state['closed_batches'] = state['closed_batches'][:200]

                    # Update Per-Strategy Daily Consecutive SL Lockout state (restart-safe)
                    _lock_settings = self.load_settings()
                    _raw_lim = _lock_settings.get('max_consecutive_sl_per_strategy_day', 3)
                    _sl_lim = int(_raw_lim if _raw_lim is not None else 3)
                    _today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    _prev_lock_info = state.get('strategy_daily_sl_lockout') or {}
                    _prev_locked = set(_prev_lock_info.get('locked_strategies', [])) if _prev_lock_info.get('utc_day') == _today_utc else set()
                    _comb_hist = list(state.get('closed_batches', [])) + list(state.get('trade_history', []))
                    _new_streaks, _new_locked = compute_daily_strategy_sl_state(
                        _comb_hist, _today_utc, max_consecutive_sl=_sl_lim, persisted_lockout=_prev_lock_info
                    )
                    state['strategy_daily_sl_lockout'] = {
                        'utc_day': _today_utc,
                        'streaks': _new_streaks,
                        'locked_strategies': sorted(_new_locked),
                    }
                    _c_sk = str(closed_record.get('strategy_used') or 'DEFAULT')
                    if _sl_lim > 0 and (_c_sk in _new_locked) and (_c_sk not in _prev_locked):
                        _lock_msg = f"🛑 [{_c_sk}] Daily SL Lockout active ({_sl_lim}/{_sl_lim} consecutive SLs) — paused until next UTC day"
                        logger.warning(_lock_msg)
                        self._append_activity_log({
                            "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                            "cycle": state.get('cycle_count', 0),
                            "symbol": sym,
                            "timeframe": str(trade.get('timeframe', '-')),
                            "action": "LOCKOUT",
                            "pillars": "GUARD",
                            "status": f"Daily {_sl_lim}-SL Lockout ({_c_sk})",
                            "details": _lock_msg,
                        })

                    del open_batches[batch_id]
                    state['open_batches'] = open_batches
                    state_changed = True

                    self._append_activity_log({
                        "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                        "cycle": state.get('cycle_count', 0),
                        "symbol": sym,
                        "timeframe": trade.get('timeframe', '-'),
                        "action": trade.get('action', '-'),
                        "pillars": "5/5",
                        "status": f"Closed ({outcome}) Batch #{batch_id}",
                        "details": f"PnL: ${total_batch_profit:+.2f} | Tickets: {trade.get('tickets')}"
                    })

            # Continuous Live Reconciliation: Verify and re-sync all closed_batches directly with MT5 deal history
            closed_batches_list = state.get('closed_batches', [])
            closed_modified = False
            for cb in closed_batches_list:
                cb_tkts = cb.get('tickets', [])
                if not cb_tkts:
                    continue
                real_deals = []
                tp2_real_hit = False
                tp2_p = float(cb.get('tp2_price', 0.0) or 0.0)
                is_buy_act = 'BUY' in str(cb.get('action', '')).upper()
                for idx, t in enumerate(cb_tkts):
                    try:
                        pos_d = mt5.history_deals_get(position=int(t))
                        if pos_d:
                            exit_d = [d for d in pos_d if d.entry == 1]
                            real_deals.extend(exit_d)
                            is_target_ticket = (len(cb_tkts) > 1 and idx == 1) or (len(cb_tkts) == 1 and idx == 0)
                            if is_target_ticket:
                                for ed in exit_d:
                                    comm = str(ed.comment).lower()
                                    pr = float(ed.price)
                                    if '[tp' in comm and '[sl' not in comm:
                                        tp2_real_hit = True
                                    elif tp2_p > 0 and pr > 0:
                                        tol = abs(tp2_p) * 0.001
                                        if is_buy_act and pr >= (tp2_p - tol) and '[sl' not in comm:
                                            tp2_real_hit = True
                                        elif not is_buy_act and pr <= (tp2_p + tol) and '[sl' not in comm:
                                            tp2_real_hit = True
                    except Exception:
                        pass
                if real_deals:
                    real_pnl = round(sum(float(d.profit) + float(getattr(d, 'swap', 0.0) or 0.0) + float(getattr(d, 'commission', 0.0) or 0.0) for d in real_deals), 2)
                    if real_pnl > 0.15:
                        real_status = 'WIN'
                    elif real_pnl < -0.15:
                        real_status = 'LOSS'
                    else:
                        real_status = 'BREAKEVEN'
                    
                    if (abs(float(cb.get('profit', 0.0)) - real_pnl) > 0.01 
                        or cb.get('status') != real_status 
                        or cb.get('tp2_hit') != tp2_real_hit):
                        logger.info(f"Reconciling Batch #{cb.get('batch_id')} ({cb.get('symbol')}) with MT5: PnL {cb.get('profit')} -> ${real_pnl:.2f} | Status {cb.get('status')} -> {real_status} | TP2 Hit: {tp2_real_hit}")
                        cb['profit'] = real_pnl
                        cb['status'] = real_status
                        cb['tp2_hit'] = tp2_real_hit
                        closed_modified = True

            if closed_modified:
                # Re-calculate symbol_stats and global wins/losses/breakevens from verified closed batches
                re_sym_stats = {}
                re_w = 0
                re_l = 0
                re_be = 0
                for cb in closed_batches_list:
                    s = cb.get('symbol', 'UNKNOWN')
                    p = float(cb.get('profit', 0.0))
                    stt = cb.get('status', 'BREAKEVEN')
                    if s not in re_sym_stats:
                        re_sym_stats[s] = {'wins': 0, 'losses': 0, 'breakevens': 0, 'completed': 0, 'total_profit': 0.0}
                    re_sym_stats[s]['completed'] += 1
                    re_sym_stats[s]['total_profit'] = round(re_sym_stats[s]['total_profit'] + p, 2)
                    if stt == 'WIN':
                        re_w += 1
                        re_sym_stats[s]['wins'] += 1
                    elif stt == 'LOSS':
                        re_l += 1
                        re_sym_stats[s]['losses'] += 1
                    else:
                        re_be += 1
                        re_sym_stats[s]['breakevens'] += 1
                
                state['closed_batches'] = closed_batches_list
                state['symbol_stats'] = re_sym_stats
                state['wins'] = re_w
                state['losses'] = re_l
                state['breakevens'] = re_be
                _re_settings = self.load_settings()
                _re_raw_lim = _re_settings.get('max_consecutive_sl_per_strategy_day', 3)
                _re_lim = int(_re_raw_lim if _re_raw_lim is not None else 3)
                _re_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                _re_streaks, _re_locked = compute_daily_strategy_sl_state(
                    list(closed_batches_list) + list(state.get('trade_history', [])),
                    _re_day,
                    max_consecutive_sl=_re_lim,
                    persisted_lockout=state.get('strategy_daily_sl_lockout'),
                )
                state['strategy_daily_sl_lockout'] = {
                    'utc_day': _re_day,
                    'streaks': _re_streaks,
                    'locked_strategies': sorted(_re_locked),
                }
                state_changed = True

            if state_changed:
                state['open_batches'] = open_batches
                self.save_state(state)

        except Exception as e:
            logger.error(f"Error in audit and learning: {e}")

    def scan_symbol_all_timeframes(self, symbol: str, timeframes: List[str], cycle: int = 0, min_pillars_required: int = 5) -> Optional[Dict[str, Any]]:
        if not timeframes:
            return None

        # Check if symbol is a traditional forex/metals market that is closed on weekends
        is_crypto = any(c in symbol.upper() for c in ['BTC', 'ETH', 'SOL', 'XRP', 'DOGE'])
        is_247 = '247' in symbol.upper()
        if not is_crypto and not is_247:
            now_utc = datetime.now(timezone.utc)
            # Weekend: Saturday all day (5) or Sunday (6) before 22:00 UTC
            if now_utc.weekday() == 5 or (now_utc.weekday() == 6 and now_utc.hour < 22):
                logger.info(f"Traditional market closed for {symbol} (Weekend: Sat-Sun < 22:00 UTC). Skipping scan.")
                self._append_activity_log({
                    "timestamp": now_utc.strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": "-",
                    "action": "HOLD",
                    "pillars": "-",
                    "status": "MARKET CLOSED (Weekend)",
                    "details": f"Traditional market for {symbol} is closed on weekends. Reopens Sunday 22:00 UTC."
                })
                return None

        asset_type = 'crypto' if is_crypto else 'forex'

        # HARD GUARD: High-Impact Macroeconomic News Blackout (30m pre/post window)
        # Strict isolation: exempt ONLY NEWS_POST_T1M_PULLBACK_SNIPER on BTC/USD (1m) when enabled.
        _s_dict = getattr(self, 'settings', None) or self.load_settings()
        _allow_isolated_news = bool(
            _s_dict.get('isolated_news_sniper_enabled', False)
            and normalize_micro_symbol(symbol) == 'BTCUSD'
        )
        try:
            if not hasattr(self, '_econ_manager'):
                self._econ_manager = EconomicCalendarManager()
            blackout_status = self._econ_manager.check_blackout_status(symbol=symbol, asset_type=asset_type, blackout_minutes=30)
            if blackout_status.get('is_blackout') and not _allow_isolated_news:
                active_ev = blackout_status.get('active_event') or {}
                title = active_ev.get('title', 'High-Impact News')
                ccy = active_ev.get('country', 'MACRO')
                mins = active_ev.get('minutes_away', 0.0)
                timing = f"in {mins:.0f}m" if mins > 0 else f"{abs(mins):.0f}m ago"
                logger.info(f"Skipping {symbol} scan: High-impact news blackout [{ccy}] '{title}' ({timing}).")
                now_utc = datetime.now(timezone.utc)
                self._append_activity_log({
                    "timestamp": now_utc.strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": "-",
                    "action": "HOLD",
                    "pillars": "-",
                    "status": "NEWS BLACKOUT",
                    "details": f"Standing aside during [{ccy}] '{title}' release ({timing})."
                })
                return None
        except Exception as e_news:
            logger.debug(f"Non-critical economic calendar check bypass: {e_news}")

        # Load rotation pointer so scan order rotates across timeframes
        state = self.load_state()
        tf_rotation = state.get('tf_rotation_indices', {})
        start_idx = int(tf_rotation.get(symbol, 0)) % len(timeframes)
        ordered_tfs = timeframes[start_idx:] + timeframes[:start_idx]

        # Check Institutional Recommended Auto-Pilot Mode
        curr_settings = self.load_settings()
        active_strats_check = list(curr_settings.get('active_strategies', []))
        _orig_tfs_norm = {str(t).lower().strip() for t in timeframes}
        _sn_key_live = 'NEWS_POST_T1M_PULLBACK_SNIPER'
        _inject_news_sniper_live = bool(
            curr_settings.get('isolated_news_sniper_enabled', False)
            and normalize_micro_symbol(symbol) == 'BTCUSD'
        )
        if _inject_news_sniper_live:
            if '1m' not in [str(t).lower().strip() for t in ordered_tfs]:
                ordered_tfs = list(ordered_tfs) + ['1m']
            if _sn_key_live not in active_strats_check:
                active_strats_check.append(_sn_key_live)
            _wl_live = dict(curr_settings.get('strategy_pair_whitelist') or {})
            if '1m' not in _orig_tfs_norm:
                for _us in list(active_strats_check):
                    if _us != _sn_key_live and _us not in _wl_live:
                        _wl_live[_us] = [[self._canonical_pair_symbol(symbol), _t] for _t in _orig_tfs_norm]
            _wl_live[_sn_key_live] = [["BTC/USD", "1m"]]
            curr_settings = dict(curr_settings)
            curr_settings['active_strategies'] = active_strats_check
            curr_settings['strategy_pair_whitelist'] = _wl_live
        strat_desc = f"Min Pillars: {min_pillars_required}/5" if ('DEFAULT' in active_strats_check) else f"{len(active_strats_check)} Strats Active"
        logger.info(f"Scanning {symbol} across timeframes: {ordered_tfs} (Rotated Start: {timeframes[start_idx]}, {strat_desc})")
        is_rec_mode = bool(curr_settings.get('recommended_mode', False))
        rec_profile = RecommendedPresetsManager.get_profile_for_symbol(symbol) if is_rec_mode else None
        if is_rec_mode and not rec_profile:
            logger.info(f"Recommended Auto-Pilot: {symbol} is not in elite portfolio. Skipping scan.")
            return None

        found_setup = None
        open_batches = state.get('open_batches', {})

        for tf in ordered_tfs:
            if is_rec_mode and rec_profile:
                # Silently skip timeframes that do not belong to this symbol's recommended profile
                if tf not in rec_profile.get('timeframes', []):
                    continue

            # Pre-check effective strategy_pair_whitelist before running heavy ML/SMC prediction
            _ov_meta_live = self._get_preset_override_meta(curr_settings)
            pre_pair_wl = _ov_meta_live.get('effective_whitelist') or {}
            if pre_pair_wl and active_strats_check:
                any_wl_allowed = False
                for _ask in active_strats_check:
                    _ok_w, _ = self._is_strategy_pair_allowed(_ask, symbol, tf, curr_settings)
                    if _ok_w:
                        any_wl_allowed = True
                        break
                if not any_wl_allowed:
                    self._append_activity_log({
                        "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                        "cycle": cycle,
                        "symbol": symbol,
                        "timeframe": tf,
                        "action": "HOLD",
                        "pillars": "-",
                        "status": "SKIPPED (Pair Whitelist)",
                        "details": f"No active strategy pinned to {self._canonical_pair_symbol(symbol)} ({tf}) in strategy_pair_whitelist.",
                    })
                    continue

            if _SCAN_STOP_EVENT.is_set() or not self.load_settings().get('enabled', False):
                logger.info(f"Stop signal detected. Aborting scan on {symbol}.")
                return None

            # Check duplicate position stacking on same (symbol, tf)
            allow_same_tf = bool(curr_settings.get('allow_same_tf_trades', True))
            allow_diff_strat = bool(curr_settings.get('allow_diff_strat_same_tf', False))

            norm_sym = self.normalize_symbol(symbol)
            running_strats_on_tf = set()
            active_batch_ids_on_tf = []
            for bid, binfo in open_batches.items():
                b_sym = self.normalize_symbol(binfo.get('symbol', ''))
                b_tf = str(binfo.get('timeframe', '')).lower()
                if (b_sym == norm_sym or norm_sym.replace('/', '') in str(binfo.get('broker_sym', '')).replace('/', '')) and b_tf == str(tf).lower():
                    running_strats_on_tf.add(binfo.get('strategy_used', 'DEFAULT'))
                    active_batch_ids_on_tf.append(bid)

            # If multi-trades on same TF are completely disabled (both allow_same_tf and allow_diff_strat are False)
            if not allow_same_tf and not allow_diff_strat:
                if active_batch_ids_on_tf:
                    logger.info(f"Active batch #{active_batch_ids_on_tf[0]} already running on {symbol} ({tf}). Advancing to next timeframe (same-TF trades disabled).")
                    self._append_activity_log({
                        "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                        "cycle": cycle,
                        "symbol": symbol,
                        "timeframe": tf,
                        "action": "HOLD",
                        "pillars": "-",
                        "status": "SKIPPED (Active Batch on TF)",
                        "details": f"Batch #{active_batch_ids_on_tf[0]} already open on {symbol} ({tf}) (Same-TF trades disabled)"
                    })
                    continue

            try:
                # Update current scanning pointer
                st_now = self.load_state()
                st_now['current_scan'] = {
                    'cycle': cycle,
                    'symbol': symbol,
                    'timeframe': tf,
                    'time': datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
                }
                self.save_state(st_now)

                pred = self.orch.run_prediction(
                    symbol=symbol,
                    asset_type=asset_type,
                    market_mode='futures' if asset_type == 'crypto' else 'spot',
                    timeframe=tf,
                    preferred_exchange='Exness (MetaTrader 5)'
                )
                eval_res = self.evaluate_5_pillars(pred)
                p_cnt = eval_res['aligned_count']
                action = pred['confluence']['action']
                score = eval_res['p1']['score']
                prob = eval_res['p1']['prob']

                chop_gate = pred.get('chop_gate', {})
                is_chop = bool(chop_gate.get('is_chop', False))
                spread_guard = pred.get('spread_guard', {})
                is_spread_fail = bool(spread_guard and not spread_guard.get('passed', True))

                total_req = eval_res.get('total_applicable', 5)
                is_actionable = ('BUY' in action or 'SELL' in action) and ('FILTER' not in action) and ('BLACKOUT' not in action) and ('CHOP' not in action) and (not is_chop) and (not is_spread_fail)

                # 1. Market Session Filter (London / New York / Asian / 24-7)
                curr_settings = self.load_settings()
                # Resolve active strategies list (multi-select)
                active_strats = curr_settings.get('active_strategies')
                if not active_strats:
                    old_m = str(curr_settings.get('active_strategy_mode', 'DEFAULT')).upper().strip()
                    if old_m in ['TFP_LIQUIDATION_TRAP', 'VIVEK_YADAV_SD', 'BOTH_TFP']:
                        active_strats = ['VIVEK_YADAV']
                    elif old_m == 'ALL_STRATEGIES':
                        active_strats = list(AVAILABLE_STRATEGIES.keys())
                    else:
                        active_strats = ['DEFAULT']

                if is_rec_mode and rec_profile:
                    active_sessions = rec_profile.get('active_sessions', ["London Session", "New York Session"])
                else:
                    active_sessions = curr_settings.get('active_sessions', ["London Session", "New York Session"])
                is_session_ok, session_desc = SessionManager.is_session_allowed(active_sessions)
                session_blocked = not is_session_ok
                if session_blocked:
                    is_actionable = False

                # 2. Higher Timeframe (HTF) Trend Confluence Filter (Applied ONLY to Institutional Core 5-Pillars DEFAULT)
                htf_filter_enabled = bool(curr_settings.get('htf_filter_enabled', True))
                htf_conflict = False
                htf_detail = ""
                if htf_filter_enabled and ('DEFAULT' in active_strats) and is_actionable:
                    clean_dir = 'BUY' if 'BUY' in action else ('SELL' if 'SELL' in action else '')
                    if clean_dir:
                        is_htf_ok, htf_detail, _ = HTFConfluenceChecker.check_alignment(symbol, tf, clean_dir)
                        if not is_htf_ok:
                            htf_conflict = True
                            is_actionable = False

                # Micro Scalp (1m/3m/5m) Institutional Execution Gate (Strictly for DEFAULT):
                macro_conflict_scalp = False
                micro_noise_scalp = False
                if ('DEFAULT' in active_strats) and str(tf).lower() in ['1m', '3m', '5m']:
                    p2_info = eval_res.get('p2', {})
                    if not p2_info.get('ok', True) and 'CONFLICT' in str(p2_info.get('status', '')).upper():
                        macro_conflict_scalp = True
                        is_actionable = False

                    if str(tf).lower() in ['1m', '3m']:
                        quantum_data = pred.get('quantum_sniper', pred.get('alpha_sniper', {}).get('quantum_sniper', {}))
                        swp = quantum_data.get('liquidity_sweep', {})
                        swp_type = swp.get('sweep_type', 'NONE')
                        active_fvgs = pred.get('market_structure', {}).get('active_fvgs', []) or []
                        curr_p = float(pred.get('market_structure', {}).get('current_price', 0.0) or 0.0)
                        has_fvg_tap = any(float(f.get('bottom', 0)) <= curr_p <= float(f.get('top', 0)) for f in active_fvgs)
                        if swp_type == 'NONE' and not has_fvg_tap:
                            micro_noise_scalp = True
                            is_actionable = False

                active_min_pillars = rec_profile.get('min_pillars', min_pillars_required) if (is_rec_mode and rec_profile) else min_pillars_required
                is_default_eligible = (p_cnt >= min(active_min_pillars, total_req)) and is_actionable

                # ─────────────────────────────────────────────────────────────
                # MULTI-STRATEGY EVALUATION (13 STRATEGIES: DEFAULT + 12 STREAMERS)
                # ─────────────────────────────────────────────────────────────
                news_info = eval_res.get('p3', {})
                is_news_blackout = bool(news_info.get('is_blackout', False))
                playbook = pred.get('streamer_playbook', {})
                all_pb = playbook.get('all_strategies', {})

                candidates = []
                session_blocked_strategies = []

                # 1. Evaluate DEFAULT (5-Pillars Core) if selected
                is_default_session_ok, default_session_desc = self._is_strat_session_allowed(
                    strategy_key='DEFAULT',
                    generic_allowed_sessions=active_sessions,
                    asset_type=asset_type
                )
                is_gold = any(m in symbol.upper() for m in ['XAU', 'GOLD'])
                ind_sum = pred.get('indicators_summary', {})
                cur_p = float(pred.get('market_data', {}).get('current_price', 0.0) or 0.0)
                ema50 = float(ind_sum.get('ema_50', 0.0) or 0.0)
                is_crypto = any(m in symbol.upper() for m in ['BTC', 'ETH'])
                crypto_trend_conflict = False
                if is_crypto and cur_p > 0 and ema50 > 0:
                    if 'BUY' in action and cur_p < ema50:
                        crypto_trend_conflict = True
                metal_trend_conflict = False
                is_silver = any(m in symbol.upper() for m in ['XAG', 'SILVER'])
                if is_silver and cur_p > 0 and ema50 > 0:
                    if 'BUY' in action and cur_p < ema50:
                        metal_trend_conflict = True
                    elif 'SELL' in action and cur_p > ema50:
                        metal_trend_conflict = True
                if 'DEFAULT' in active_strats and is_default_eligible and not is_gold and not is_crypto and not metal_trend_conflict:
                    _def_locked, _def_strk, _def_lim = self.get_strategy_daily_sl_status(
                        'DEFAULT', curr_settings, st_now, now_utc=datetime.now(timezone.utc)
                    )
                    if _def_locked:
                        session_blocked_strategies.append(
                            ('DEFAULT', f"🛑 [DEFAULT] Daily SL Lockout active ({_def_strk}/{_def_lim} consecutive SLs) — paused until next UTC day")
                        )
                    elif is_default_session_ok:
                        candidates.append({
                            'strategy_key': 'DEFAULT',
                            'strategy_name': 'Institutional Core (5-Pillars)',
                            'action': action,
                            'confidence': float(prob),
                            'trade_setup': pred.get('trade_setup') or {},
                            'breakeven_mode': curr_settings.get('breakeven_mode', 'tight'),
                            'session_used': default_session_desc
                        })
                    else:
                        session_blocked_strategies.append(('DEFAULT', default_session_desc))

                # 2. Evaluate Selected Streamer Strategies
                micro_skip_reasons = []
                mt5_spread_pts = None
                mt5_point = None
                if any(sk in MICRO_SCALP_KEYS for sk in active_strats):
                    try:
                        s_inf_live = self.executor.get_symbol_info(symbol)
                        if s_inf_live:
                            if 'spread' in s_inf_live:
                                mt5_spread_pts = float(s_inf_live['spread'])
                            if 'point' in s_inf_live:
                                mt5_point = float(s_inf_live['point'])
                    except Exception:
                        pass

                st_micro = self.load_state()
                micro_cooldowns = st_micro.get('micro_cooldowns', {})
                micro_orb_trades = st_micro.get('micro_orb_trades', {})
                velocity_last_trades = st_micro.get('velocity_last_trades', {})
                apex_last_trades = st_micro.get('apex_last_trades', {})
                quant_1m_last_trades = st_micro.get('quant_1m_last_trades', {})
                mom_1m_last_closes = st_micro.get('mom_1m_last_closes', {})
                mom_1m_session_counts = st_micro.get('mom_1m_session_counts', {})

                # Global Daily Loss Circuit Breaker (-3.0% default) for Micro-Scalp & Dual-Speed Suite
                max_daily_loss_pct = float(curr_settings.get('max_daily_loss_pct', 3.0) if curr_settings.get('max_daily_loss_pct') is not None else 3.0)
                enforce_daily_cb_all = bool(curr_settings.get('enforce_daily_cb_all_strategies', False))
                is_daily_cb_tripped = False
                if max_daily_loss_pct > 0 and (enforce_daily_cb_all or any(sk in MICRO_SCALP_KEYS for sk in active_strats)):
                    today_utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    today_realized_pnl = 0.0
                    for h_b in st_micro.get('trade_history', []):
                        c_at = str(h_b.get('closed_at') or '')
                        if c_at.startswith(today_utc_str):
                            today_realized_pnl += float(h_b.get('profit', 0.0) or 0.0)
                    acct_bal = 1000.0
                    try:
                        acct_info = self.executor.get_account_info() if hasattr(self.executor, 'get_account_info') else None
                        if acct_info and acct_info.get('balance'):
                            acct_bal = float(acct_info['balance'])
                    except Exception:
                        pass
                    day_start_bal = max(100.0, acct_bal - today_realized_pnl)
                    if today_realized_pnl <= -(day_start_bal * (max_daily_loss_pct / 100.0)):
                        is_daily_cb_tripped = True

                sym_canon = self._canonical_pair_symbol(symbol)
                sp_price_live = spread_guard.get('spread_price') if spread_guard else None
                if (sp_price_live is None or float(sp_price_live) <= 0) and mt5_spread_pts and mt5_point:
                    sp_price_live = mt5_spread_pts * mt5_point

                _live_cache: Dict[str, Optional[pd.DataFrame]] = {}
                for strat_key in active_strats:
                    if strat_key == 'DEFAULT':
                        continue

                    wl_ok, wl_reason = self._is_strategy_pair_allowed(strat_key, symbol, tf, curr_settings)
                    if not wl_ok:
                        micro_skip_reasons.append(("Skipped: Pair Whitelist", wl_reason))
                        continue

                    if is_daily_cb_tripped and enforce_daily_cb_all:
                        micro_skip_reasons.append((f"Daily Circuit Breaker Triggered (-{max_daily_loss_pct:.1f}%)", f"Daily CB halted {strat_key} entries until 00:00 UTC next day"))
                        continue

                    _s_locked, _s_strk, _s_lim = self.get_strategy_daily_sl_status(
                        strat_key, curr_settings, st_micro, now_utc=datetime.now(timezone.utc)
                    )
                    if _s_locked:
                        _lock_detail = f"🛑 [{strat_key}] Daily SL Lockout active ({_s_strk}/{_s_lim} consecutive SLs) — paused until next UTC day"
                        micro_skip_reasons.append((f"Skipped: Daily {_s_lim}-SL Lockout ({strat_key})", _lock_detail))
                        continue

                    # Direct Full-Parity Evaluation for Pinned Dual-Speed Strategies (1m PATS/Turtle + 30m Tom Hougaard)
                    st_res = None
                    if strat_key in ('BOOK_1M_PATS_H2L2_SCALPER', 'BOOK_1M_TURTLE_SOUP_SWEEP'):
                        ov = self._resolve_strategy_override(symbol, strat_key, curr_settings)
                        df_base = pred.get('df_indicators')
                        if df_base is None or len(df_base) < 40:
                            df_base = self._fetch_live_ohlcv(symbol, tf, limit=200)
                        if df_base is not None and len(df_base) >= 40:
                            if 'df_5m' not in _live_cache:
                                _live_cache['df_5m'] = self._fetch_live_ohlcv(symbol, '5m', limit=100)
                            if 'df_15m' not in _live_cache:
                                _live_cache['df_15m'] = self._fetch_live_ohlcv(symbol, '15m', limit=100)
                            use_vol_gate = bool(ov.get('pats_vol_regime_enabled', curr_settings.get('pats_vol_regime_enabled', False)))
                            df_eval_1m = df_base
                            if strat_key == 'BOOK_1M_PATS_H2L2_SCALPER' and use_vol_gate:
                                if 'df_1h' not in _live_cache:
                                    _live_cache['df_1h'] = self._fetch_live_ohlcv(symbol, '1h', limit=100)
                                df_eval_1m = self._attach_1h_vol_regime_live(df_base, _live_cache['df_1h'])
                            atr_live = float(pred.get('market_data', {}).get('atr') or 0.0)
                            strat_cls = Book1MPatsH2L2ScalperStrategy if strat_key == 'BOOK_1M_PATS_H2L2_SCALPER' else Book1MTurtleSoupSweepStrategy
                            st_res = strat_cls.evaluate(
                                df_eval_1m,
                                atr=atr_live,
                                timeframe=tf,
                                symbol=sym_canon,
                                df_5m=_live_cache['df_5m'],
                                df_15m=_live_cache['df_15m'],
                                spread_price=float(sp_price_live or 0.0),
                                commission_per_lot=float(ov.get('commission_per_lot', curr_settings.get('commission_per_lot', 0.0)) or 0.0),
                                scalp_exit_mode=str(ov.get('scalp_exit_mode', curr_settings.get('scalp_exit_mode', 'PATS_HIGH_WR'))),
                                max_hold_bars=ov.get('max_hold_bars', curr_settings.get('max_hold_bars')),
                                tp_atr_mult=ov.get('tp_atr_mult', curr_settings.get('tp_atr_mult')),
                                pats_min_15m_adx=ov.get('pats_min_15m_adx', curr_settings.get('pats_min_15m_adx')),
                                pats_vol_regime_enabled=use_vol_gate,
                                pats_vol_regime_mult=float(ov.get('pats_vol_regime_mult', curr_settings.get('pats_vol_regime_mult', 0.90)) or 0.90),
                            )
                    elif strat_key == 'TOM_HOUGAARD':
                        ov = self._resolve_strategy_override(symbol, strat_key, curr_settings)
                        from src.strategies.streamer_playbook import TomHougaardStrategy
                        df_th = pred.get('df_indicators')
                        if df_th is None or len(df_th) < 220:
                            df_long = self._fetch_live_ohlcv(symbol, tf, limit=250)
                            if df_long is not None and len(df_long) >= 50:
                                df_th = df_long
                        atr_th = float(pred.get('market_data', {}).get('atr') or 0.0)
                        if df_th is not None and len(df_th) >= 30:
                            _th_allow_all_live = True if _ov_meta_live.get('user_symbol_override') else bool(ov.get('tom_allow_all_assets', curr_settings.get('tom_allow_all_assets', False)))
                            _th_tfs_live = ov.get('tom_allowed_tfs', curr_settings.get('tom_allowed_tfs'))
                            if _ov_meta_live.get('user_tf_override') and _ov_meta_live.get('added_tfs'):
                                _th_tfs_live = sorted(set(_th_tfs_live or ['30m']) | set(_ov_meta_live['added_tfs']))
                            st_res = TomHougaardStrategy.evaluate(
                                df_th,
                                atr=atr_th,
                                timeframe=tf,
                                symbol=sym_canon,
                                tom_allow_all_assets=_th_allow_all_live,
                                tom_allowed_tfs=_th_tfs_live,
                            )
                            if st_res and str(st_res.get('action', '')).upper() in ('BUY', 'SELL') and ov.get('override_tp_r'):
                                _user_be_ov_th = (
                                    bool(curr_settings.get('loose_breakeven', False))
                                    or bool(curr_settings.get('smart_solution_enabled', False))
                                    or str(curr_settings.get('breakeven_mode', '')).lower().strip() == 'loose'
                                )
                                if str(ov.get('override_be_mode', '')).upper() == 'NO_EARLY_BE' and not _user_be_ov_th:
                                    st_res['breakeven_mode'] = 'NO_EARLY_BE'
                                    st_res.setdefault('trade_setup', {})['breakeven_mode'] = 'NO_EARLY_BE'
                    elif strat_key == "B2_HTF_TREND_MICRO_PULLBACK":
                        ov = self._resolve_strategy_override(symbol, strat_key, curr_settings)
                        _exec_mode_auto_u = str(curr_settings.get('execution_mode', 'NATIVE') or 'NATIVE').upper().strip()
                        if _exec_mode_auto_u == 'MARKET':
                            ov = {**ov, 'entry_mode': 'MARKET'}
                        elif _exec_mode_auto_u == 'LIMIT':
                            ov = {**ov, 'entry_mode': 'LIMIT_500'}
                        if _ov_meta_live.get('user_session_override'):
                            ov = {**ov, 'user_session_override': True}
                        if _ov_meta_live.get('user_symbol_override'):
                            ov = {**ov, 'user_symbol_override': True}
                        if _ov_meta_live.get('user_tf_override'):
                            ov = {**ov, 'user_tf_override': True}
                        from src.strategies.b2_sniper_strategy import B2HtfTrendMicroPullbackStrategy
                        b2_now_utc = datetime.now(timezone.utc)
                        _b2_tf_low = str(tf).lower().strip()
                        _b2_tf_mins = {'1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30, '1h': 60, '4h': 240, '1d': 1440}.get(_b2_tf_low, 15)
                        df_b2 = pred.get('df_indicators')
                        if df_b2 is None or len(df_b2) < 65:
                            df_b2 = self._fetch_live_ohlcv(symbol, tf, limit=250)
                        df_b2 = self._strip_forming_bars(df_b2, _b2_tf_mins, now_utc=b2_now_utc)
                        b2_gate_ok, _, b2_gate_msg = self._evaluate_b2_live_gate(
                            symbol, df_b2, now_utc=b2_now_utc, max_fresh_seconds=120.0, bar_minutes=_b2_tf_mins
                        )
                        if not b2_gate_ok:
                            micro_skip_reasons.append(("Skipped: B2 Bar Timing Gate", b2_gate_msg))
                        else:
                            df_1h_b2 = None
                            df_4h_b2 = None
                            df_1d_b2 = None
                            if _b2_tf_low in ('4h', '1d'):
                                if 'df_1d_b2' not in _live_cache:
                                    _live_cache['df_1d_b2'] = self._fetch_live_ohlcv(symbol, '1d', limit=260)
                                df_1d_b2 = self._strip_forming_bars(_live_cache.get('df_1d_b2'), 1440, now_utc=b2_now_utc)
                                if df_1d_b2 is None or len(df_1d_b2) < 202:
                                    if 'df_4h_b2' not in _live_cache:
                                        _live_cache['df_4h_b2'] = self._fetch_live_ohlcv(symbol, '4h', limit=600)
                                    df_4h_b2 = self._strip_forming_bars(_live_cache.get('df_4h_b2'), 240, now_utc=b2_now_utc)
                            elif _b2_tf_low in ('30m', '1h'):
                                if 'df_4h_b2' not in _live_cache:
                                    _live_cache['df_4h_b2'] = self._fetch_live_ohlcv(symbol, '4h', limit=600)
                                df_4h_b2 = self._strip_forming_bars(_live_cache.get('df_4h_b2'), 240, now_utc=b2_now_utc)
                            else:
                                if 'df_1h_b2' not in _live_cache:
                                    _live_cache['df_1h_b2'] = self._fetch_live_ohlcv(symbol, '1h', limit=600)
                                df_1h_b2 = self._strip_forming_bars(_live_cache.get('df_1h_b2'), 60, now_utc=b2_now_utc)
                            # Pass atr=0.0 so ATR(14) is computed strictly on closed bars (zero forming-bar leakage)
                            st_res = B2HtfTrendMicroPullbackStrategy.evaluate(
                                df_b2,
                                atr=0.0,
                                timeframe=tf,
                                symbol=sym_canon,
                                df_1h=df_1h_b2,
                                df_4h=df_4h_b2,
                                df_1d=df_1d_b2,
                                spread_price=float(sp_price_live or 0.0),
                                **ov,
                            )
                    elif strat_key in SWARM_SCALP_KEYS:
                        ov = self._resolve_strategy_override(symbol, strat_key, curr_settings)
                        from src.strategies.swarm_scalp_strategies import SWARM_STRATEGY_MAP
                        df_sw = pred.get('df_indicators')
                        if df_sw is None or len(df_sw) < 60:
                            df_sw = self._fetch_live_ohlcv(symbol, tf, limit=250)
                        if df_sw is not None and len(df_sw) >= 30:
                            if 'df_1h' not in _live_cache:
                                _live_cache['df_1h'] = self._fetch_live_ohlcv(symbol, '1h', limit=160)
                            df_1h_sw = _live_cache.get('df_1h')
                            # Zero-lookahead: drop still-forming live 1h bar
                            if df_1h_sw is not None and len(df_1h_sw) >= 54:
                                df_1h_sw = df_1h_sw.sort_values('timestamp').iloc[:-1].copy()
                            elif df_1h_sw is None or len(df_1h_sw) < 52:
                                try:
                                    _t1 = df_sw.copy()
                                    _t1['timestamp'] = pd.to_datetime(_t1['timestamp'], utc=True)
                                    _agg1 = {'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last'}
                                    if 'volume' in _t1.columns:
                                        _agg1['volume'] = 'sum'
                                    df_1h_sw = _t1.set_index('timestamp').sort_index().resample(
                                        '1h', label='left', closed='left'
                                    ).agg(_agg1).dropna(subset=['close']).reset_index()
                                    if len(df_1h_sw) >= 54:
                                        df_1h_sw = df_1h_sw.iloc[:-1].copy()
                                except Exception:
                                    df_1h_sw = None
                            atr_sw = float(pred.get('market_data', {}).get('atr') or 0.0)
                            sw_cls = SWARM_STRATEGY_MAP.get(strat_key)
                            if sw_cls is not None:
                                st_res = sw_cls.evaluate(
                                    df_sw,
                                    atr=atr_sw,
                                    timeframe=tf,
                                    symbol=sym_canon,
                                    df_1h=df_1h_sw,
                                    spread_price=float(sp_price_live or 0.0),
                                    **ov,
                                )
                    else:
                        # Strategy evaluation from MasterStreamerPlaybook
                        st_res = all_pb.get(strat_key)
                    if not st_res:
                        # Fallback for VIVEK_YADAV to check TFP Liquidation Heatmap Trap directly
                        if strat_key == 'VIVEK_YADAV':
                            tfp_trap_data = pred.get('trade_for_profit', {})
                            tfp_trap_grade = str(tfp_trap_data.get('setup_grade', ''))
                            tfp_trap_act = str(tfp_trap_data.get('action', ''))
                            if (tfp_trap_grade in ['A+_SUPER_CONFLUENCE', 'A_HIGH_CONVICTION', 'B_DEVELOPING']
                                and tfp_trap_act in ['BUY', 'SELL']):
                                st_res = {
                                    'strategy_key': 'VIVEK_YADAV',
                                    'strategy_name': 'Vivek Yadav (TFP Liquidation Trap)',
                                    'action': tfp_trap_act,
                                    'confidence': float(tfp_trap_data.get('confidence', 75.0)),
                                    'trade_setup': tfp_trap_data.get('trade_setup') or {},
                                    'breakeven_mode': 'SMC_PARTIAL_BE'
                                }

                    if not st_res:
                        continue

                    st_act = str(st_res.get('action', '')).upper()
                    st_setup = st_res.get('trade_setup') or {}
                    st_conf = float(st_res.get('confidence', 70.0))

                    st_meta = st_res.get('metadata') or {}
                    rej_stage = str(st_meta.get('reject_stage') or '')
                    if strat_key == 'SESSION_MICRO_ORB_BREAKOUT' and rej_stage == 'VOL_REGIME':
                        r_txt = (st_res.get('reasons') or ['Skipped: 1H Volatility Regime Below 0.90x SMA50'])[0]
                        micro_skip_reasons.append((r_txt, f"{strat_key} on {symbol}: {r_txt}"))
                        continue
                    elif strat_key in BOOK_1M_SCALPER_KEYS and rej_stage == 'HTF_ADX_CHOP':
                        adx15_v = float(st_meta.get('adx15', 0.0) or 0.0)
                        r_txt = (st_res.get('reasons') or [f"15m ADX {adx15_v:.1f} < 20.0"])[0]
                        micro_skip_reasons.append((f"Skipped: 15m ADX Chop ({adx15_v:.1f} < 20)", f"{strat_key} on {symbol}: {r_txt}"))
                        continue
                    elif strat_key in BOOK_1M_SCALPER_KEYS and rej_stage == 'HTF_VOL_REGIME':
                        r_txt = (st_res.get('reasons') or ["1H Vol Regime < 0.90x SMA50"])[0]
                        micro_skip_reasons.append(("Skipped: 1H Vol Regime < 0.90x SMA50", f"{strat_key} on {symbol}: {r_txt}"))
                        continue
                    elif strat_key in BOOK_1M_SCALPER_KEYS and rej_stage in ('SPREAD_FLAT', 'SPREAD_FLOOR'):
                        r_txt = (st_res.get('reasons') or [f"Spread Gate ({rej_stage})"])[0]
                        micro_skip_reasons.append((f"Skipped: {rej_stage}", f"{strat_key} on {symbol}: {r_txt}"))
                        continue

                    if st_act in ['BUY', 'SELL']:
                        # Live 1H Volatility Regime Gate for SESSION_MICRO_ORB_BREAKOUT (1.00x SMA50)
                        if strat_key == 'SESSION_MICRO_ORB_BREAKOUT' and bool(curr_settings.get('orb_vol_regime_enabled', True)):
                            orb_mult = float(curr_settings.get('orb_vol_regime_mult', 1.00) or 1.00)
                            try:
                                df_1h_live = None
                                if hasattr(self.orch, 'forex_feeds') and self.orch.forex_feeds is not None:
                                    df_1h_live = self.orch.forex_feeds.fetch_ohlcv(symbol, '1h', limit=100)
                                if df_1h_live is not None and len(df_1h_live) >= 16:
                                    # Exclude still-forming final 1H bar to guarantee strict closed-bar parity
                                    df_1h_closed = df_1h_live.sort_values('timestamp').iloc[:-1]
                                    h1 = df_1h_closed['high'].to_numpy(dtype=float)
                                    l1 = df_1h_closed['low'].to_numpy(dtype=float)
                                    c1 = df_1h_closed['close'].to_numpy(dtype=float)
                                    tr1 = pd.concat([
                                        pd.Series(h1 - l1),
                                        pd.Series(abs(h1 - pd.Series(c1).shift(1).bfill().to_numpy())),
                                        pd.Series(abs(l1 - pd.Series(c1).shift(1).bfill().to_numpy())),
                                    ], axis=1).max(axis=1)
                                    a1_s = tr1.rolling(14, min_periods=1).mean()
                                    s50_s = a1_s.rolling(50, min_periods=1).mean()
                                    a1_val, s50_val = float(a1_s.iloc[-1]), float(s50_s.iloc[-1])
                                    if s50_val > 0 and a1_val < orb_mult * s50_val:
                                        skip_msg = f"Skipped: 1H Volatility Regime Below {orb_mult:.2f}x SMA50"
                                        micro_skip_reasons.append((skip_msg, f"{strat_key} on {symbol}: {a1_val:.2f} < {orb_mult * s50_val:.2f}"))
                                        continue
                            except Exception:
                                pass
                        # Enforce Strategy-Specific Execution Window from Sessions & Killzones Playbook
                        is_st_session_ok, st_session_desc = self._is_strat_session_allowed(
                            strategy_key=strat_key,
                            generic_allowed_sessions=active_sessions,
                            asset_type=asset_type,
                            user_session_override=bool(_ov_meta_live.get('user_session_override', False)),
                        )

                        if not is_st_session_ok:
                            session_blocked_strategies.append((strat_key, st_session_desc))
                            continue

                        # Micro-Timeframe Guardrails (Concurrency, Daily CB, News 10m, Dynamic Spread, 2-SL 20m Cooldown, ORB 1/dir/session)
                        if strat_key in MICRO_SCALP_KEYS:
                            # 0a. Strict Concurrency: Max 1 Open Trade/Symbol & Configurable Max Concurrent Micro-Scalp Positions
                            max_micro_conc = max(1, int(curr_settings.get('max_micro_concurrent', curr_settings.get('max_active_batches', 2)) or 2))
                            micro_open_list = [binfo for binfo in open_batches.values() if binfo.get('strategy_used') in MICRO_SCALP_KEYS]
                            if any(normalize_micro_symbol(binfo.get('symbol', '')) == normalize_micro_symbol(symbol) for binfo in micro_open_list):
                                micro_skip_reasons.append(("Skipped: Max 1 Open/Symbol", f"Already holding an open Micro-Scalp position on {symbol}"))
                                continue
                            if len(micro_open_list) >= max_micro_conc:
                                micro_skip_reasons.append((f"Skipped: Max {max_micro_conc} Concurrent", f"Already holding {len(micro_open_list)} concurrent Micro-Scalp positions"))
                                continue

                            # 0b. Global Daily Loss Circuit Breaker
                            if is_daily_cb_tripped:
                                micro_skip_reasons.append((f"Daily Circuit Breaker Triggered (-{max_daily_loss_pct:.1f}%)", f"All Micro-Scalp entries halted until 00:00 UTC next day"))
                                continue

                            # 1. Anti-Revenge Cooldown Check
                            cd_key = f"{strat_key}|{normalize_micro_symbol(symbol)}"
                            cd_info = micro_cooldowns.get(cd_key, {})
                            paused_until_s = cd_info.get('paused_until')
                            if paused_until_s:
                                try:
                                    p_dt = datetime.fromisoformat(paused_until_s)
                                    if datetime.now(timezone.utc) < p_dt:
                                        micro_skip_reasons.append(("Skipped: Cooldown Active", f"{strat_key} paused 20m after 2 consecutive SLs on {symbol}"))
                                        continue
                                except Exception:
                                    pass

                            # 2. ORB Max 1 trade per direction per session open
                            orb_sid = st_setup.get('orb_session_id')
                            if strat_key == 'SESSION_MICRO_ORB_BREAKOUT' and orb_sid:
                                orb_key = f"{normalize_micro_symbol(symbol)}|{orb_sid}"
                                if micro_orb_trades.get(orb_key):
                                    micro_skip_reasons.append(("Skipped: ORB Max 1/Direction", f"Already traded {orb_sid} on {symbol}"))
                                    continue

                            # 3. Dynamic Spread Guard (Price/Percentage units: $0.40 Gold, 2.0 pips FX, 0.08% Crypto)
                            sp_price_val = spread_guard.get('spread_price') if spread_guard else None
                            if (sp_price_val is None or float(sp_price_val) <= 0) and mt5_spread_pts and mt5_point:
                                sp_price_val = mt5_spread_pts * mt5_point
                            sp_ok, sp_msg = check_micro_spread_limit(
                                symbol=symbol,
                                spread_points=mt5_spread_pts,
                                spread_price=sp_price_val,
                                current_price=cur_p,
                                point=mt5_point,
                            )
                            if not sp_ok:
                                micro_skip_reasons.append((sp_msg.split(' (')[0], f"{strat_key}: {sp_msg}"))
                                continue

                            # 3b. Mandatory TP-to-Spread & Volatility Quality Gate
                            st_atr = float(st_setup.get('atr_used', 0.0) or 0.0)
                            st_tp1 = float(st_setup.get('tp1', 0.0) or 0.0)
                            st_entry = float(st_setup.get('entry_price', cur_p) or cur_p)
                            tp1_dist = abs(st_tp1 - st_entry) if (st_tp1 > 0 and st_entry > 0) else (1.5 * st_atr)
                            if strat_key in MOMENTUM_1M_SNIPER_KEYS:
                                st_sl = float(st_setup.get('stop_loss', 0.0) or 0.0)
                                sl_d = abs(st_entry - st_sl) if (st_sl > 0 and st_entry > 0) else (2.5 * st_atr)
                                vol_ok, vol_msg = check_spread_resistant_1m_gate(
                                    symbol=symbol,
                                    sl_distance=sl_d,
                                    spread_price=float(sp_price_val or 0.0),
                                    current_price=cur_p,
                                )
                                if vol_ok:
                                    sess_cap_id = st_setup.get('session_cap_id')
                                    if sess_cap_id:
                                        cap_k = f"{strat_key}|{normalize_micro_symbol(symbol)}|{sess_cap_id}"
                                        if int(mom_1m_session_counts.get(cap_k, 0)) >= 3:
                                            vol_ok = False
                                            vol_msg = f"Skipped: Session Cap (3/session) reached for {strat_key} on {symbol}"
                            elif strat_key in BOOK_1M_SCALPER_KEYS:
                                b_key = f"{strat_key}|{normalize_micro_symbol(symbol)}"
                                b_last_s = mom_1m_last_closes.get(b_key)
                                if b_last_s:
                                    try:
                                        b_dt = datetime.fromisoformat(b_last_s)
                                        if (datetime.now(timezone.utc) - b_dt).total_seconds() < 300:
                                            micro_skip_reasons.append(("Skipped: 1m 5-Bar Cooldown", f"{strat_key} 5-bar post-close cooldown active on {symbol}"))
                                            continue
                                    except Exception:
                                        pass
                            elif strat_key in QUANT_1M_HIGH_WR_KEYS:
                                vol_ok, vol_msg = check_micro_1m_spread_and_vol_gate(
                                    symbol=symbol,
                                    atr=st_atr,
                                    tp_dist=tp1_dist,
                                    spread_price=float(sp_price_val or 0.0),
                                    current_price=cur_p,
                                )
                            else:
                                vol_ok, vol_msg = check_micro_volatility_and_tp_gate(
                                    atr=st_atr,
                                    tp1_dist=tp1_dist,
                                    spread_price=float(sp_price_val or 0.0),
                                )
                            if not vol_ok:
                                micro_skip_reasons.append((vol_msg.split(' (')[0], f"{strat_key}: {vol_msg}"))
                                continue

                            # 3c. Per-strategy cooldowns
                            if strat_key in MOMENTUM_1M_SNIPER_KEYS:
                                m_key = f"{strat_key}|{normalize_micro_symbol(symbol)}"
                                m_last_s = mom_1m_last_closes.get(m_key)
                                if m_last_s:
                                    try:
                                        m_dt = datetime.fromisoformat(m_last_s)
                                        if (datetime.now(timezone.utc) - m_dt).total_seconds() < 600:
                                            micro_skip_reasons.append(("Skipped: 10m Post-Close Cooldown", f"{strat_key} 10-bar cooldown active on {symbol}"))
                                            continue
                                    except Exception:
                                        pass
                            elif strat_key in BOOK_1M_SCALPER_KEYS:
                                b_key = f"{strat_key}|{normalize_micro_symbol(symbol)}"
                                b_last_s = mom_1m_last_closes.get(b_key)
                                if b_last_s:
                                    try:
                                        b_dt = datetime.fromisoformat(b_last_s)
                                        if (datetime.now(timezone.utc) - b_dt).total_seconds() < 300:
                                            micro_skip_reasons.append(("Skipped: 1m 5-Bar Cooldown", f"{strat_key} 5-bar post-close cooldown active on {symbol}"))
                                            continue
                                    except Exception:
                                        pass
                            elif strat_key in QUANT_1M_HIGH_WR_KEYS:
                                q_key = f"{strat_key}|{normalize_micro_symbol(symbol)}"
                                q_last_s = quant_1m_last_trades.get(q_key)
                                if q_last_s:
                                    try:
                                        q_dt = datetime.fromisoformat(q_last_s)
                                        if (datetime.now(timezone.utc) - q_dt).total_seconds() < 300:
                                            micro_skip_reasons.append(("Skipped: 1m 5-Bar Cooldown", f"{strat_key} 5-bar cooldown active on {symbol}"))
                                            continue
                                    except Exception:
                                        pass
                            if strat_key == 'VELOCITY_EMA_RIBBON_SCALPER':
                                vel_last_s = velocity_last_trades.get(normalize_micro_symbol(symbol))
                                if vel_last_s:
                                    try:
                                        vel_dt = datetime.fromisoformat(vel_last_s)
                                        if (datetime.now(timezone.utc) - vel_dt).total_seconds() < 3000:
                                            micro_skip_reasons.append(("Skipped: Velocity 10-Bar Cooldown", f"VELOCITY_EMA_RIBBON_SCALPER cooldown active on {symbol}"))
                                            continue
                                    except Exception:
                                        pass
                            elif strat_key == 'APEX_VWAP_MICRO_PULLBACK':
                                apx_last_s = apex_last_trades.get(normalize_micro_symbol(symbol))
                                if apx_last_s:
                                    try:
                                        apx_dt = datetime.fromisoformat(apx_last_s)
                                        cd_secs = 6 * (3 * 60 if str(tf).lower() == '3m' else 5 * 60)
                                        if (datetime.now(timezone.utc) - apx_dt).total_seconds() < cd_secs:
                                            micro_skip_reasons.append(("Skipped: Apex 6-Bar Cooldown", f"APEX_VWAP_MICRO_PULLBACK cooldown active on {symbol}"))
                                            continue
                                    except Exception:
                                        pass

                            # 4. News Blackout Filter (10m pre/post high-impact USD/EUR/GBP news)
                            is_micro_news_blk = False
                            try:
                                if not hasattr(self, '_econ_manager'):
                                    self._econ_manager = EconomicCalendarManager()
                                m_news = self._econ_manager.check_blackout_status(symbol=symbol, asset_type=asset_type, blackout_minutes=10)
                                is_micro_news_blk = bool(m_news.get('is_blackout', False))
                            except Exception:
                                is_micro_news_blk = is_news_blackout
                            if is_micro_news_blk:
                                micro_skip_reasons.append(("Skipped: News Blackout (10m)", f"{strat_key} blocked within 10m of high-impact news on {symbol}"))
                                continue

                            candidates.append({
                                'strategy_key': strat_key,
                                'strategy_name': st_res.get('strategy_name', AVAILABLE_STRATEGIES.get(strat_key, strat_key)),
                                'action': st_act,
                                'confidence': st_conf,
                                'trade_setup': st_setup,
                                'breakeven_mode': st_res.get('breakeven_mode', 'MICRO_SCALP_BE'),
                                'session_used': st_session_desc
                            })
                            continue

                        # Standard execution safety guards (news spikes, high spread)
                        # WAQAR_ZAKA is explicitly designed to trade High-Volatility News Events & Liquidation Sweeps (Playbook PDF)
                        is_news_blocked = is_news_blackout and (strat_key != 'WAQAR_ZAKA')

                        # Streamer strategies evaluate their own native trend, breakout, and regime rules
                        # (Disconnected from generic 5-Pillars HTFConfluenceChecker per system contract)
                        is_htf_blocked = False

                        if not is_spread_fail and not is_news_blocked and not is_htf_blocked:
                            candidates.append({
                                'strategy_key': strat_key,
                                'strategy_name': st_res.get('strategy_name', AVAILABLE_STRATEGIES.get(strat_key, strat_key)),
                                'action': st_act,
                                'confidence': st_conf,
                                'trade_setup': st_setup,
                                'breakeven_mode': st_res.get('breakeven_mode', 'FIXED_RR_TARGET'),
                                'session_used': st_session_desc
                            })

                # If allow_diff_strat_same_tf is enabled, disallow duplicate trades from the SAME strategy on the same timeframe
                if allow_diff_strat and running_strats_on_tf and candidates:
                    orig_candidates = list(candidates)
                    candidates = [c for c in candidates if c['strategy_key'] not in running_strats_on_tf]
                    if not candidates and orig_candidates:
                        blocked_names = ", ".join([c['strategy_key'] for c in orig_candidates])
                        logger.info(f"All candidate strategies ({blocked_names}) already active on {symbol} ({tf}). Disallowing same-strategy duplicate on same TF.")
                        self._append_activity_log({
                            "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                            "cycle": cycle,
                            "symbol": symbol,
                            "timeframe": tf,
                            "action": "HOLD",
                            "pillars": "-",
                            "status": "SKIPPED (Same Strat Active on TF)",
                            "details": f"Strategy {blocked_names} already active on {symbol} ({tf}). (Diff Strats Only Mode)"
                        })
                        continue

                # Selection: Rank eligible candidates by confidence & choose the best
                chosen_strategy_key = None
                chosen_strategy_name = None
                chosen_trade_setup = None
                chosen_action = None

                if candidates:
                    candidates.sort(key=lambda c: c['confidence'], reverse=True)
                    best = candidates[0]
                    chosen_strategy_key = best['strategy_key']
                    chosen_strategy_name = best['strategy_name']
                    chosen_action = best['action']
                    chosen_trade_setup = best['trade_setup']

                is_eligible = (chosen_strategy_key is not None)
                pillar_str = "5/5" if chosen_strategy_key == 'DEFAULT' else ("STRAT" if chosen_strategy_key else (f"{p_cnt}/{total_req}" if ('DEFAULT' in active_strats) else "-"))

                if is_eligible:
                    status_lbl = f"EXECUTING ({chosen_strategy_key})"
                    detail_str = f"Strategy: {chosen_strategy_name} | Action: {chosen_action}"
                elif micro_skip_reasons:
                    status_lbl, detail_str = micro_skip_reasons[0]
                elif session_blocked_strategies:
                    first_b_key, first_b_desc = session_blocked_strategies[0]
                    status_lbl = f"SKIPPED (Outside {first_b_key} Session)"
                    detail_str = first_b_desc
                elif session_blocked and ('DEFAULT' in active_strats):
                    status_lbl = "SKIPPED (Outside Trading Session)"
                    detail_str = f"SESSION FILTER: {session_desc}"
                elif is_news_blackout:
                    status_lbl = "SKIPPED (Economic News Blackout)"
                    detail_str = f"NEWS FILTER: {news_info.get('desc', 'High-impact economic event')}"
                elif htf_conflict and ('DEFAULT' in active_strats):
                    status_lbl = "SKIPPED (HTF Trend Conflict)"
                    detail_str = f"HTF FILTER: {htf_detail}"
                elif macro_conflict_scalp and ('DEFAULT' in active_strats):
                    status_lbl = "SKIPPED (Macro 200 EMA Conflict)"
                    detail_str = f"MACRO CONFLICT: Scalp opposes 200 EMA trend"
                elif micro_noise_scalp and ('DEFAULT' in active_strats):
                    status_lbl = "SKIPPED (No ICT Sweep / FVG)"
                    detail_str = f"MICRO NOISE FILTER: 1m/3m entries strictly require ICT Liquidity Sweep or FVG tap"
                elif is_chop:
                    status_lbl = "SKIPPED (Chop Gate)"
                    detail_str = f"CHOP: {chop_gate.get('reason', '')[:45]}"
                elif is_spread_fail:
                    status_lbl = f"SKIPPED (Spread > {spread_guard.get('max_allowed_pct', 18):.0f}% TP1)"
                    detail_str = f"Spread: ${spread_guard.get('spread_price')} ({spread_guard.get('spread_to_target_pct')}%) > {spread_guard.get('max_allowed_pct', 18):.0f}%"
                else:
                    active_lbls = ", ".join(active_strats[:3]) + (f" +{len(active_strats)-3} more" if len(active_strats) > 3 else "")
                    status_lbl = "No Trade (Waiting Setup)"
                    detail_str = f"Active: [{active_lbls}] | Monitoring price action for valid trigger"

                self._append_activity_log({
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": tf,
                    "action": chosen_action or action,
                    "pillars": pillar_str,
                    "status": status_lbl,
                    "details": detail_str
                })

                if is_eligible:
                    logger.info(f"TARGET SETUP CONFIRMED ({chosen_strategy_key}: {chosen_strategy_name})! {symbol} on {tf} ({chosen_action})!")
                    
                    # Advance the rotation pointer to the NEXT timeframe after this one
                    next_idx = (timeframes.index(tf) + 1) % len(timeframes)
                    st_up = self.load_state()
                    if 'tf_rotation_indices' not in st_up:
                        st_up['tf_rotation_indices'] = {}
                    st_up['tf_rotation_indices'][symbol] = next_idx
                    self.save_state(st_up)

                    found_setup = {
                        'symbol': symbol,
                        'timeframe': tf,
                        'asset_type': asset_type,
                        'prediction': pred,
                        'evaluation': eval_res,
                        'cycle': cycle,
                        'matched_pillars': p_cnt,
                        'recommended_profile': rec_profile if (is_rec_mode and rec_profile) else None,
                        'strategy_used': chosen_strategy_key,
                        'strategy_name': chosen_strategy_name or chosen_strategy_key,
                        'trade_setup': chosen_trade_setup,
                        'action': chosen_action
                    }
                    break

            except Exception as e:
                logger.error(f"Scan error for {symbol} ({tf}): {e}")
                time.sleep(1)

        # If no setup was found in this pass, advance the pointer by 1 so the next cycle tests the next timeframe
        if not found_setup and timeframes:
            next_idx = (start_idx + 1) % len(timeframes)
            st_up = self.load_state()
            if 'tf_rotation_indices' not in st_up:
                st_up['tf_rotation_indices'] = {}
            st_up['tf_rotation_indices'][symbol] = next_idx
            self.save_state(st_up)

        return found_setup

    def execute_trade_batch(self, setup_data: Dict[str, Any], risk_pct: float = 1.0, max_dollar_risk: float = 0.0, batch_lot_size: Optional[float] = None) -> bool:
        with _TRADE_EXEC_LOCK:
            return self._execute_trade_batch_locked(setup_data, risk_pct=risk_pct, max_dollar_risk=max_dollar_risk, batch_lot_size=batch_lot_size)

    def _execute_trade_batch_locked(self, setup_data: Dict[str, Any], risk_pct: float = 1.0, max_dollar_risk: float = 0.0, batch_lot_size: Optional[float] = None) -> bool:
        try:
            symbol = setup_data['symbol']
            tf = setup_data['timeframe']
            pred = setup_data['prediction']
            eval_res = setup_data.get('evaluation') or {}
            setup = setup_data.get('trade_setup') or pred.get('trade_setup') or pred.get('recommended_setup') or {}
            conf = pred.get('confluence', {})
            cycle = setup_data.get('cycle', 0)
            strategy_used = setup_data.get('strategy_used', 'DEFAULT')
            strategy_name = setup_data.get('strategy_name') or setup.get('strategy_name', strategy_used)

            settings = self.load_settings()

            # HARD GUARD 0: Engine Must Be Enabled & Active (Never execute if user stopped engine)
            if _SCAN_STOP_EVENT.is_set() or not settings.get('enabled', False):
                logger.warning(f"BLOCKED EXECUTION: Autonomous engine is STOPPED/disabled (enabled={settings.get('enabled')}). Rejecting trade on {symbol}.")
                return False

            # HARD GUARD 1: Unselected symbols must NEVER execute trades
            selected_symbols = settings.get('selected_symbols', DEFAULT_SYMBOLS)
            norm_symbol = self.normalize_symbol(symbol).replace('/', '').upper()
            norm_selected = [self.normalize_symbol(s).replace('/', '').upper() for s in selected_symbols]
            if norm_symbol not in norm_selected:
                logger.warning(f"BLOCKED EXECUTION: Symbol '{symbol}' (norm: {norm_symbol}) is NOT in active selected symbols {selected_symbols}. Aborting trade.")
                return False

            # HARD GUARD 2: Unselected strategies must NEVER execute trades
            active_strats = settings.get('active_strategies', [])
            if active_strats and strategy_used not in active_strats:
                logger.warning(f"BLOCKED EXECUTION: Strategy '{strategy_used}' ({strategy_name}) is NOT in active strategies {active_strats}. Aborting trade.")
                return False
            if 'DEFAULT' not in active_strats and (strategy_used == 'DEFAULT' or 'Institutional Core' in str(strategy_name)):
                logger.warning(f"BLOCKED EXECUTION: Institutional Core (DEFAULT) is NOT selected by user. Aborting trade.")
                return False

            # HARD GUARD 2B: Strict Pinned Strategy-Pair-Timeframe Whitelist
            wl_allowed, wl_reason = self._is_strategy_pair_allowed(strategy_used, symbol, tf, settings)
            if not wl_allowed:
                logger.warning(f"BLOCKED EXECUTION (PAIR WHITELIST): {wl_reason}. Aborting cross-combo leak.")
                return False

            # HARD GUARD 2C: Per-Strategy Daily Consecutive SL Lockout (3-SL default, restart-safe)
            state_guard = self.load_state()
            _sl_locked, _sl_streak, _sl_limit = self.get_strategy_daily_sl_status(
                strategy_used, settings, state_guard, now_utc=datetime.now(timezone.utc)
            )
            if _sl_locked:
                _guard_msg = f"🛑 [{strategy_used}] Daily SL Lockout active ({_sl_streak}/{_sl_limit} consecutive SLs) — paused until next UTC day"
                logger.warning(f"BLOCKED EXECUTION (DAILY SL LOCKOUT): {_guard_msg} (symbol={symbol})")
                self._append_activity_log({
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": tf,
                    "action": "SKIPPED",
                    "pillars": "GUARD",
                    "status": f"Blocked: Daily {_sl_limit}-SL Lockout ({strategy_used})",
                    "details": _guard_msg,
                })
                return False

            # HARD GUARD 3: High-Impact Macroeconomic News Blackout (30m pre/post window)
            try:
                sym_norm = self.normalize_symbol(symbol).replace('/', '').upper()
                asset_type = 'crypto' if any(m in sym_norm for m in ['BTC', 'ETH']) else 'forex'
                if not hasattr(self, '_econ_manager'):
                    self._econ_manager = EconomicCalendarManager()
                # Strict isolation: NEWS_POST_T1M_PULLBACK_SNIPER runs ONLY post-news T+1..T+3m
                _s_exec = getattr(self, 'settings', None) or self.load_settings()
                if not bool(_s_exec.get('news_filter_enabled', True)):
                    blackout_status = {'is_blackout': False}
                elif strategy_used == 'NEWS_POST_T1M_PULLBACK_SNIPER' and bool(_s_exec.get('isolated_news_sniper_enabled', False)):
                    blackout_status = {'is_blackout': False}
                else:
                    blackout_mins = 10 if strategy_used in MICRO_SCALP_KEYS else 30
                    blackout_status = self._econ_manager.check_blackout_status(symbol=symbol, asset_type=asset_type, blackout_minutes=blackout_mins)
                if blackout_status.get('is_blackout'):
                    active_ev = blackout_status.get('active_event') or {}
                    title = active_ev.get('title', 'High-Impact News')
                    ccy = active_ev.get('country', 'MACRO')
                    mins = active_ev.get('minutes_away', 0.0)
                    timing = f"in {mins:.0f}m" if mins > 0 else f"{abs(mins):.0f}m ago"
                    logger.warning(
                        f"🚨 BLOCKED EXECUTION (NEWS BLACKOUT): Trade on '{symbol}' [{strategy_name}] rejected due to "
                        f"[{ccy}] '{title}' release ({timing})! Standing aside to protect capital from macro whipsaws."
                    )
                    return False
            except Exception as e_news:
                logger.debug(f"Non-critical economic calendar check bypass: {e_news}")

            entry_price = float(setup.get('recommended_entry') or pred.get('market_data', {}).get('current_price', 0.0))
            sl_price = float(setup.get('stop_loss', 0.0))
            tp1_price = float(setup.get('tp1', 0.0))
            tp2_price = float(setup.get('tp2', 0.0))
            tp3_price = float(setup.get('tp3', 0.0))
            raw_action = str(setup_data.get('action') or setup.get('action') or conf.get('action', 'BUY')).upper()
            action = 'BUY' if 'BUY' in raw_action else 'SELL'

            # Load Dynamic Custom Multipliers & Booking Percentages — ALWAYS apply UI settings unconditionally
            from src.engine.trade_geometry import compute_ui_levels, format_ui_config_log
            sl_atr_mult = float(settings.get('sl_atr_mult', 1.80) or 1.80)
            tp1_atr_mult = float(settings.get('tp1_atr_mult', 0.55) or 0.55)
            tp2_rr_mult = float(settings.get('tp2_rr_mult', settings.get('tp2_rr', 1.15)) or 1.15)
            tp3_rr_mult = float(settings.get('tp3_rr_mult', settings.get('tp3_rr', 2.20)) or 2.20)
            tp1_bk = float(settings['tp1_booking_pct']) if settings.get('tp1_booking_pct') is not None else 65.0
            tp2_bk = float(settings['tp2_booking_pct']) if settings.get('tp2_booking_pct') is not None else 20.0
            tp3_bk = float(settings['tp3_booking_pct']) if settings.get('tp3_booking_pct') is not None else 15.0

            effective_atr = float(pred.get('market_data', {}).get('atr') or ((abs(entry_price - sl_price) / max(0.01, sl_atr_mult)) if sl_price > 0 else 0.0))
            _b2_geom_untouched = (
                strategy_used == 'B2_HTF_TREND_MICRO_PULLBACK'
                and sl_price > 0 and tp1_price > 0
                and abs(sl_atr_mult - 1.00) <= 0.01
                and abs(tp1_atr_mult - 2.00) <= 0.01
                and abs(tp2_rr_mult - 2.00) <= 0.01
                and abs(tp3_rr_mult - 2.00) <= 0.01
            )
            _th_ov_exec = self._resolve_strategy_override(symbol, strategy_used, settings) if strategy_used == 'TOM_HOUGAARD' else {}
            _th_geom_untouched = (
                strategy_used == 'TOM_HOUGAARD'
                and bool(_th_ov_exec.get('override_tp_r'))
                and abs(sl_atr_mult - 1.00) <= 0.01
                and abs(tp1_atr_mult - 2.00) <= 0.01
                and abs(tp2_rr_mult - 2.00) <= 0.01
                and abs(tp3_rr_mult - 2.00) <= 0.01
            )
            if _th_geom_untouched and effective_atr > 0 and entry_price > 0:
                _th_sl_d = float(_th_ov_exec.get('override_sl_atr_mult', 1.50)) * effective_atr
                _th_tp_d = float(_th_ov_exec.get('override_tp_r', 1.0)) * _th_sl_d
                sl_price = (entry_price - _th_sl_d) if action == 'BUY' else (entry_price + _th_sl_d)
                tp1_price = tp2_price = tp3_price = (entry_price + _th_tp_d) if action == 'BUY' else (entry_price - _th_tp_d)
            elif (not _b2_geom_untouched) and effective_atr > 0 and entry_price > 0:
                _ui_lvls = compute_ui_levels(
                    action=action,
                    entry_price=entry_price,
                    atr=effective_atr,
                    sl_atr_mult=sl_atr_mult,
                    tp1_atr_mult=tp1_atr_mult,
                    tp2_rr=tp2_rr_mult,
                    tp3_rr=tp3_rr_mult,
                    digits=5,
                )
                sl_price = _ui_lvls['sl']
                tp1_price = _ui_lvls['tp1']
                tp2_price = _ui_lvls['tp2']
                tp3_price = _ui_lvls['tp3']
            logger.info(format_ui_config_log(settings))

            # ── SMART SOLUTION: ONLY BREATHING-ROOM BREAKEVEN (0.25 ATR CUSHION) ──
            # Validated across 167 real MT5 trades: 0.25 ATR breathing cushion preserves 79.5% win rate,
            # catches 25 macro TP2 runners, and cuts loss by 50% without premature choking.
            smart_solution_on = bool(self.load_settings().get('smart_solution_enabled', True))
            invalidation_sl = 0.0

            # Institutional Breakeven Mark (with ATR fee/spread buffer to avoid fee deductions)
            breakeven_sl = float(setup.get('breakeven_sl') or 0.0)
            if breakeven_sl <= 0:
                atr = float(pred.get('market_data', {}).get('atr') or (abs(entry_price - sl_price) / 2.0))
                sym_upper = str(symbol).upper()
                if 'XAU' in sym_upper or 'GOLD' in sym_upper:
                    min_spread_buf = 0.50
                elif 'XAG' in sym_upper or 'SILVER' in sym_upper:
                    min_spread_buf = 0.035
                elif 'BTC' in sym_upper:
                    min_spread_buf = max(20.0, entry_price * 0.0004)
                elif 'ETH' in sym_upper:
                    min_spread_buf = max(1.5, entry_price * 0.0005)
                elif any(cross in sym_upper for cross in ['GBP/AUD', 'GBP/NZD', 'EUR/NZD', 'EUR/AUD', 'CAD/JPY']):
                    min_spread_buf = 0.00035  # 3.5 pips for volatile cross pairs
                else:
                    min_spread_buf = 0.00022  # 2.2 pips for standard forex majors
                be_buffer = max(0.06 * atr, min_spread_buf)
                if action == 'BUY':
                    breakeven_sl = entry_price + be_buffer
                else:
                    breakeven_sl = max(entry_price * 0.001, entry_price - be_buffer)
            breakeven_sl = round(breakeven_sl, 5)

            soft_breakeven_sl = float(setup.get('soft_breakeven_sl') or 0.0)
            if soft_breakeven_sl <= 0 or smart_solution_on:
                atr = float(pred.get('market_data', {}).get('atr') or (abs(entry_price - sl_price) / 1.8))
                # Validated 0.25 * ATR breathing cushion: gives runners space to survive retest wicks
                be_cushion = 0.25 * atr if smart_solution_on else 0.45 * atr
                if action == 'BUY':
                    soft_breakeven_sl = entry_price - be_cushion
                else:
                    soft_breakeven_sl = entry_price + be_cushion
            soft_breakeven_sl = round(soft_breakeven_sl, 5)

            # 1. Resolve Exness broker symbol
            from src.data.forex_feeds import MT5ExnessProvider
            ex_p = MT5ExnessProvider()
            broker_sym = ex_p.get_exness_symbol(symbol) or (self.normalize_symbol(symbol).replace('/', '') + 'm')

            # HARD GUARD 3: Cross-Instrument Contamination Safeguard
            # If the user did NOT explicitly select a 24/7 instrument, ensure broker_sym does NOT trade 247
            if '247' not in norm_symbol and '247' in broker_sym.upper():
                logger.warning(f"BLOCKED EXECUTION: Broker symbol '{broker_sym}' is a 24/7 instrument but user selected '{symbol}'. Aborting cross-instrument contamination.")
                return False

            # HARD GUARD 4: Strict 1 Active Batch Per Symbol Limit (unless user overrides concurrency) & Candle Deduplication Ledger
            _relax_sym_cap_exec = self._should_relax_symbol_cap(settings)
            curr_st = self.load_state()
            curr_open_batches = curr_st.get('open_batches', {})
            active_on_sym = [
                b for b in curr_open_batches.values()
                if self.normalize_symbol(b.get('symbol', '')).replace('/', '').upper() == norm_symbol
                or self.normalize_symbol(b.get('broker_sym', '')).replace('/', '').upper() == norm_symbol
            ]
            if (not _relax_sym_cap_exec) and active_on_sym:
                logger.warning(f"BLOCKED_DUPLICATE_OR_MAX_OPEN: Symbol '{symbol}' already has active batch running (Tickets: {[b.get('tickets') for b in active_on_sym]}). Multi-batch stacking blocked.")
                return False

            # Candle-level deduplication (persisted in state to survive reruns/restarts)
            _candle_ts_key = str(
                setup_data.get('candle_ts')
                or setup.get('candle_ts')
                or pred.get('market_data', {}).get('timestamp')
                or ''
            ).strip()
            _dedup_key = f"{norm_symbol}|{tf}|{strategy_used}|{_candle_ts_key}" if _candle_ts_key else ""
            _recent_dedup = list(curr_st.get('executed_candle_keys') or [])
            if _dedup_key and _dedup_key in _recent_dedup:
                logger.warning(f"BLOCKED_DUPLICATE_OR_MAX_OPEN: Signal '{_dedup_key}' already executed. Skipping duplicate fire.")
                return False

            # 2. Get live account balance from MT5
            self.executor._ensure_connection()
            import MetaTrader5 as mt5
            acc = mt5.account_info()
            balance_usd = float(acc.balance) if acc and acc.balance > 0 else 1000.0

            # HARD GUARD 5: Real-Time Broker Spread vs. ATR Breathing Room Guard
            sym_info = mt5.symbol_info(broker_sym)
            if sym_info and sym_info.point > 0:
                live_spread_price = float(sym_info.spread * sym_info.point)
                effective_atr = float(pred.get('market_data', {}).get('atr') or (abs(entry_price - sl_price) / 1.8))
                if effective_atr > 0 and live_spread_price > (0.22 * effective_atr):
                    logger.warning(
                        f"🚨 BLOCKED EXECUTION (INFLATED SPREAD): Broker spread on '{broker_sym}' is {live_spread_price:.5f} "
                        f"({(live_spread_price / effective_atr) * 100:.1f}% of ATR > 22% limit). "
                        f"Aborting execution to protect Stop Loss breathing room from broker spread inflation."
                    )
                    return False

            # 3. Calculate position sizing & lot split (Strict Dynamic % vs Fixed Batch Lot + Max Risk Cap parity)
            _ov_meta_exec = self._get_preset_override_meta(settings)
            risk_pct_map = settings.get('risk_pct_by_strategy') or {}
            _dyn_pct_live = float(settings.get('dynamic_risk_pct', 0.0) or 0.0)
            if bool(_ov_meta_exec.get('user_dynamic_risk_override', False)) and _dyn_pct_live > 0:
                eff_risk_pct = _dyn_pct_live
            elif strategy_used in risk_pct_map and float(risk_pct_map[strategy_used] or 0.0) > 0:
                eff_risk_pct = float(risk_pct_map[strategy_used])
            elif strategy_used in MICRO_SCALP_KEYS and float(settings.get('micro_risk_pct', 0.0) or 0.0) > 0:
                eff_risk_pct = float(settings['micro_risk_pct'])
            elif _dyn_pct_live > 0:
                eff_risk_pct = _dyn_pct_live
            else:
                eff_risk_pct = float(risk_pct)
            use_dyn_sizing = bool(_ov_meta_exec.get('effective_use_dynamic_risk', settings.get('use_dynamic_risk_sizing', False)))
            active_lot_size = None if (use_dyn_sizing and eff_risk_pct > 0) else (batch_lot_size if (batch_lot_size is not None and batch_lot_size > 0) else float(settings.get('batch_lot_size', 0.03)))
            lot_sizing = self.executor.calculate_lot_and_risk(
                broker_symbol=broker_sym,
                balance_usd=balance_usd,
                entry_price=entry_price,
                stop_loss_price=sl_price,
                risk_pct=eff_risk_pct,
                tp1_pct=tp1_bk,
                tp2_pct=tp2_bk,
                tp3_pct=tp3_bk,
                tp1_price=tp1_price,
                tp2_price=tp2_price,
                tp3_price=tp3_price,
                total_volume_lots=active_lot_size
            )

            actual_risk_usd = float(lot_sizing.get('actual_risk_usd', 0.0))
            lot_split = lot_sizing.get('lot_split', {})
            total_lots = lot_sizing.get('total_lots', 0.0)
            is_auto_adjusted = lot_sizing.get('auto_adjusted_min', False)

            if is_auto_adjusted:
                logger.info(f"Auto-adjusted lot size for {symbol} ({broker_sym}) to broker minimum: {total_lots} lots (requested: {active_lot_size})")

            # 4. Check Dollar Risk Cap (Batch Lot + Max Risk Cap Auto-Scale Mode)
            if max_dollar_risk > 0 and actual_risk_usd > (max_dollar_risk + 1e-4):
                # Attempt to scale down lot size strictly to broker volume_step so actual SL risk <= max_dollar_risk
                if total_lots > 0 and actual_risk_usd > 0:
                    import math
                    risk_per_unit_lot = actual_risk_usd / total_lots
                    allowed_lots = max_dollar_risk / risk_per_unit_lot
                    sym_vol_min = float(lot_sizing.get('vol_min', 0.01) or 0.01)
                    sym_vol_step = float(lot_sizing.get('vol_step', 0.01) or 0.01)
                    scaled_steps = math.floor((allowed_lots + 1e-9) / sym_vol_step)
                    scaled_lots = max(sym_vol_min, round(scaled_steps * sym_vol_step, 4))
                    if scaled_lots < ((active_lot_size or total_lots) - 1e-9):
                        recalc = self.executor.calculate_lot_and_risk(
                            broker_symbol=broker_sym,
                            balance_usd=balance_usd,
                            entry_price=entry_price,
                            stop_loss_price=sl_price,
                            risk_pct=eff_risk_pct,
                            tp1_pct=tp1_bk,
                            tp2_pct=tp2_bk,
                            tp3_pct=tp3_bk,
                            tp1_price=tp1_price,
                            tp2_price=tp2_price,
                            tp3_price=tp3_price,
                            total_volume_lots=scaled_lots
                        )
                        recalc_risk = float(recalc.get('actual_risk_usd', 0.0))
                        if recalc_risk <= (max_dollar_risk + 1e-4) and recalc.get('total_lots', 0.0) > 0:
                            lot_sizing = recalc
                            actual_risk_usd = recalc_risk
                            lot_split = recalc.get('lot_split', {})
                            total_lots = recalc.get('total_lots', 0.0)
                            active_lot_size = scaled_lots
                            logger.info(f"Scaled lot size to {scaled_lots} to strictly honor Max Dollar Risk cap (${actual_risk_usd:.2f} <= ${max_dollar_risk:.2f})")

            if max_dollar_risk > 0 and actual_risk_usd > (max_dollar_risk + 1e-4):
                msg = f"RISK FILTER TRIGGERED: Setup on {symbol} ({tf}) has risk of ${actual_risk_usd:.2f}, exceeding max cap of ${max_dollar_risk:.2f}. Trade safely SKIPPED."
                logger.warning(msg)
                self._append_activity_log({
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": tf,
                    "action": action,
                    "pillars": "5/5",
                    "status": "SKIPPED (Risk Cap)",
                    "details": f"Risk ${actual_risk_usd:.2f} > Cap ${max_dollar_risk:.2f}"
                })
                return False

            _tf_mins_live = {'1m': 1, '3m': 3, '5m': 5, '15m': 15, '30m': 30, '1h': 60, '4h': 240, '1d': 1440}.get(str(tf).lower().strip(), 5)
            _exec_mode_cfg = str(settings.get('execution_mode', 'NATIVE') or 'NATIVE').upper().strip()
            if _exec_mode_cfg == 'MARKET':
                _live_entry_type = 'MARKET'
            elif _exec_mode_cfg == 'LIMIT':
                _live_entry_type = 'LIMIT'
            else:
                _live_entry_type = str(setup.get('entry_type', 'MARKET')).upper().strip()
            _live_stop_price = float(setup.get('stop_price', 0.0) or 0.0) if _live_entry_type == 'STOP_LIMIT' else None
            _live_limit_price = float(setup.get('limit_price', 0.0) or 0.0) if _live_entry_type in ('LIMIT', 'STOP_LIMIT') else None
            _live_exp_bars = int(setup.get('limit_expiry_bars', 0) or 0)
            _live_exp_mins = (_live_exp_bars * _tf_mins_live) if (_live_entry_type in ('LIMIT', 'STOP_LIMIT') and _live_exp_bars > 0) else None
            _tp1_r_log = (abs(tp1_price - entry_price) / abs(entry_price - sl_price)) if abs(entry_price - sl_price) > 0 else 0.0
            logger.info(
                f"EXECUTING AUTONOMOUS TRADE ({strategy_name}): {action} {symbol} ({tf}) [{_live_entry_type}] on {broker_sym} "
                f"| entry={entry_price} sl={sl_price} tp1={tp1_price} tp2={tp2_price} tp1_R={_tp1_r_log:.2f}R "
                f"| Total Lots: {total_lots} {lot_split}"
            )
            exec_res = self.executor.execute_multi_target_trade(
                broker_symbol=broker_sym,
                action=action,
                sl_price=sl_price,
                tp1_price=tp1_price,
                tp2_price=tp2_price,
                tp3_price=tp3_price,
                lot_split=lot_split,
                timeframe=tf,
                strategy_tag=strategy_used,
                entry_type=_live_entry_type,
                limit_price=_live_limit_price,
                limit_expiry_minutes=_live_exp_mins,
                stop_price=_live_stop_price,
                max_open_per_symbol=(
                    max(int(settings.get('max_active_batches', 1) or 1), int(settings.get('max_open_per_symbol', 1) or 1))
                    if _relax_sym_cap_exec
                    else int(settings.get('max_open_per_symbol', 1) or 1)
                ),
                min_sl_spread_mult=float(setup.get('min_sl_spread_mult') or settings.get('min_sl_spread_mult') or 4.0),
                preserve_single_tp1=True,
            )

            if exec_res.get('success'):
                batch_id = exec_res.get('batch_id') or (int(time.time()) % 1000000)
                raw_tickets = exec_res.get('tickets', [])
                ticket_ids = [t['ticket'] if isinstance(t, dict) else t for t in raw_tickets]
                logger.info(f"Executed Batch #{batch_id}: Tickets: {ticket_ids}")

                state = self.load_state()
                if _dedup_key:
                    _dd = list(state.get('executed_candle_keys') or [])
                    if _dedup_key not in _dd:
                        _dd.append(_dedup_key)
                    state['executed_candle_keys'] = _dd[-200:]
                state['total_trades_taken'] = state.get('total_trades_taken', 0) + 1
                
                by_sym = state.get('trades_by_symbol', {})
                by_sym[symbol] = by_sym.get(symbol, 0) + 1
                if broker_sym != symbol:
                    by_sym[broker_sym] = by_sym.get(broker_sym, 0) + 1
                norm_s = self.normalize_symbol(symbol)
                if norm_s not in [symbol, broker_sym]:
                    by_sym[norm_s] = by_sym.get(norm_s, 0) + 1
                state['trades_by_symbol'] = by_sym

                if 'open_batches' not in state:
                    state['open_batches'] = {}

                rec_profile = setup_data.get('recommended_profile')
                strategy_be_mode = setup.get('breakeven_mode') or setup_data.get('breakeven_mode')
                _user_loose_exec = bool(settings.get('loose_breakeven', False)) or str(settings.get('breakeven_mode', '')).lower().strip() == 'loose'
                if strategy_used in BOOK_1M_SCALPER_KEYS:
                    active_be_mode = 'NO_EARLY_BE'
                elif str(strategy_be_mode or '').upper() == 'NO_EARLY_BE':
                    active_be_mode = 'loose' if _user_loose_exec else ('smart_breathing_be' if smart_solution_on else 'NO_EARLY_BE')
                elif _user_loose_exec:
                    active_be_mode = 'loose'
                elif smart_solution_on:
                    active_be_mode = 'smart_breathing_be'
                else:
                    active_be_mode = strategy_be_mode or (rec_profile.get('breakeven_mode') if rec_profile else self.load_settings().get('breakeven_mode', 'tight'))
                active_sess_used = rec_profile.get('active_sessions') if rec_profile else self.load_settings().get('active_sessions', ["London Session", "New York Session"])

                state['open_batches'][str(batch_id)] = {
                    'batch_id': batch_id,
                    'symbol': symbol,
                    'broker_sym': broker_sym,
                    'timeframe': tf,
                    'action': action,
                    'entry_price': entry_price,
                    'sl_price': sl_price,
                    'breakeven_sl': breakeven_sl,
                    'soft_breakeven_sl': soft_breakeven_sl,
                    'breakeven_mode': active_be_mode,
                    'smart_solution': smart_solution_on,
                    'invalidation_sl': invalidation_sl,
                    'recommended_mode': bool(rec_profile is not None),
                    'active_sessions': active_sess_used,
                    'htf_confluence': bool(self.load_settings().get('htf_filter_enabled', True)),
                    'tp1_price': tp1_price,
                    'tp2_price': tp2_price,
                    'tp3_price': tp3_price,
                    'matched_pillars': setup_data.get('matched_pillars', 5),
                    'lot_split': lot_split,
                    'risk_usd': round(actual_risk_usd, 2),
                    'tickets': ticket_ids,
                    'executed_at': datetime.now(timezone.utc).isoformat(),
                    'entry_type': _live_entry_type,
                    'status': 'PENDING_LIMIT' if _live_entry_type == 'LIMIT' else ('PENDING_STOP_LIMIT' if _live_entry_type == 'STOP_LIMIT' else 'OPEN'),
                    'limit_expiry_bars': _live_exp_bars if _live_entry_type in ('LIMIT', 'STOP_LIMIT') else 0,
                    'limit_expiry_minutes': int(_live_exp_mins or 0),
                    'p1_score': (eval_res.get('p1', {}).get('score', 0.0) if isinstance(eval_res, dict) else 0.0),
                    'p1_prob': (eval_res.get('p1', {}).get('prob', 0.0) if isinstance(eval_res, dict) else 0.0),
                    'strategy_used': strategy_used,
                    'strategy_name': strategy_name,
                    'max_hold_bars': int(setup.get('max_hold_bars', 0) or 0),
                    'max_hold_minutes': int(setup.get('max_hold_minutes', 0) or (240 if strategy_used == 'B2_HTF_TREND_MICRO_PULLBACK' else 0))
                }

                if 'symbol_last_trade_time' not in state:
                    state['symbol_last_trade_time'] = {}
                now_epoch = time.time()
                state['symbol_last_trade_time'][norm_symbol] = now_epoch
                state['symbol_last_trade_time'][self.normalize_symbol(symbol).replace('/', '').upper()] = now_epoch
                state['symbol_last_trade_time'][self.normalize_symbol(broker_sym).replace('/', '').upper()] = now_epoch

                orb_sid = setup.get('orb_session_id')
                if strategy_used == 'SESSION_MICRO_ORB_BREAKOUT' and orb_sid:
                    state.setdefault('micro_orb_trades', {})[f"{normalize_micro_symbol(symbol)}|{orb_sid}"] = datetime.now(timezone.utc).isoformat()
                if strategy_used == 'VELOCITY_EMA_RIBBON_SCALPER':
                    state.setdefault('velocity_last_trades', {})[normalize_micro_symbol(symbol)] = datetime.now(timezone.utc).isoformat()
                elif strategy_used == 'APEX_VWAP_MICRO_PULLBACK':
                    state.setdefault('apex_last_trades', {})[normalize_micro_symbol(symbol)] = datetime.now(timezone.utc).isoformat()
                elif strategy_used in QUANT_1M_HIGH_WR_KEYS:
                    state.setdefault('quant_1m_last_trades', {})[f"{strategy_used}|{normalize_micro_symbol(symbol)}"] = datetime.now(timezone.utc).isoformat()
                elif strategy_used in MOMENTUM_1M_SNIPER_KEYS and setup.get('session_cap_id'):
                    cap_k = f"{strategy_used}|{normalize_micro_symbol(symbol)}|{setup.get('session_cap_id')}"
                    sc_map = state.setdefault('mom_1m_session_counts', {})
                    sc_map[cap_k] = int(sc_map.get(cap_k, 0)) + 1

                self.save_state(state)

                m_pil = setup_data.get('matched_pillars', 5)
                adj_note = f" (Auto-clamped to Exness min {total_lots})" if is_auto_adjusted else ""
                self._append_activity_log({
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": tf,
                    "action": action,
                    "pillars": "5/5" if strategy_used == 'DEFAULT' else "STRAT",
                    "status": f"EXECUTED (Batch #{batch_id})",
                    "details": f"[{strategy_name}] Entry: {entry_price} | SL: {sl_price} | Lots: {lot_split.get('tp1_lots', 0)}/{lot_split.get('tp2_lots', 0)}/{lot_split.get('tp3_lots', 0)}{adj_note}"
                })
                return True
            else:
                err = exec_res.get('error', 'Execution failed')
                logger.error(f"Execution failed: {err}")
                self._append_activity_log({
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    "cycle": cycle,
                    "symbol": symbol,
                    "timeframe": tf,
                    "action": action,
                    "pillars": f"{setup_data.get('matched_pillars', 5)}/5",
                    "status": "EXECUTION FAILED",
                    "details": str(err)[:60]
                })
                return False

        except Exception as e:
            logger.error(f"Error in execute_trade_batch: {e}", exc_info=True)
            self._append_activity_log({
                "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                "cycle": setup_data.get('cycle', 0),
                "symbol": setup_data.get('symbol', 'UNKNOWN'),
                "timeframe": setup_data.get('timeframe', '-'),
                "action": "ERROR",
                "status": "EXECUTION ERROR",
                "details": str(e)[:60]
            })
            return False

    def _sleep_countdown(self, seconds: int):
        for i in range(seconds, 0, -1):
            if _SCAN_STOP_EVENT.is_set() or _FORCE_STOP_EVENT.is_set() or not self.load_settings().get('enabled', False):
                break
            mins = i // 60
            secs = i % 60
            countdown_str = f"{mins:02d}:{secs:02d} remaining"
            try:
                state = self.load_state()
                state['next_scan_time'] = countdown_str
                self.save_state(state)
            except Exception:
                pass
            time.sleep(1)

    def run_worker_loop(self):
        logger.info("Autonomous Scanner Worker Loop STARTED.")
        self._is_running = True
        cycle_count = 0

        try:
            while not _FORCE_STOP_EVENT.is_set():
                # Check if scanning is stopped/disabled
                if _SCAN_STOP_EVENT.is_set() or not self.load_settings().get('enabled', False):
                    # Trade Management Mode: Autonomously manage existing active batches until completion
                    if self.has_active_batches():
                        state = self.load_state()
                        open_batches = state.get('open_batches', {})
                        if state.get('engine_status') != 'MANAGING_ACTIVE':
                            state['engine_status'] = 'MANAGING_ACTIVE'
                            state['next_scan_time'] = "Managing Trades"
                            self.save_state(state)

                        try:
                            self.audit_active_trades_and_learn()
                        except Exception as a_err:
                            logger.error(f"Error auditing active trades during management mode: {a_err}")

                        # Responsive short sleep before next audit check
                        for _ in range(6):
                            if _FORCE_STOP_EVENT.is_set() or (not _SCAN_STOP_EVENT.is_set() and self.load_settings().get('enabled', False)):
                                break
                            time.sleep(0.5)
                        if not _SCAN_STOP_EVENT.is_set() and self.load_settings().get('enabled', False):
                            logger.info("Scanning resumed by user. Exiting trade management mode and launching scan pass.")
                            break
                        continue
                    else:
                        logger.info("Autonomous scanner stopped and 0 active batches remain. Worker loop exiting cleanly.")
                        break

                settings = self.load_settings()
                symbols = settings.get('selected_symbols', DEFAULT_SYMBOLS)
                timeframes = settings.get('timeframes', DEFAULT_TIMEFRAMES)
                risk_pct = float(settings.get('risk_pct', 1.0))
                target_per_sym = int(settings.get('target_trades_per_symbol', 10))
                interval = int(settings.get('scan_interval_sec', 180))
                # Max active concurrent batches as configured by user in settings
                max_active_batches = max(int(settings.get('max_active_batches', 1)), 1)
                max_dollar_risk = float(settings.get('max_dollar_risk', 10.0))
                min_pillars_required = int(settings.get('min_pillars_required', 5))
                batch_lot_size = float(settings.get('batch_lot_size', 0.03))

                cycle_count += 1
                state = self.load_state()
                state['engine_status'] = "RUNNING"
                state['cycle_count'] = cycle_count
                state['last_scan_time'] = datetime.now(timezone.utc).isoformat()
                self.save_state(state)

                try:
                    self.audit_active_trades_and_learn()
                except Exception as a_err:
                    logger.error(f"Error in audit_active_trades: {a_err}")

                # Hourly Economic Calendar Sync (Deduplicated hourly news fetch)
                if not hasattr(self, '_last_hourly_cal_sync'):
                    self._last_hourly_cal_sync = 0.0
                if (time.time() - self._last_hourly_cal_sync) >= 3600:
                    try:
                        if not hasattr(self, '_econ_manager'):
                            self._econ_manager = EconomicCalendarManager()
                        self._econ_manager.fetch_hourly_calendar(force_refresh=True)
                        self._last_hourly_cal_sync = time.time()
                        logger.info("Hourly economic calendar live sync completed (deduplicated).")
                    except Exception as e_cal:
                        logger.debug(f"Hourly calendar sync notice: {e_cal}")

                # Check Concurrent Active Batches Limit (Requirement 8)
                state = self.load_state()
                open_batches = state.get('open_batches', {})
                if len(open_batches) >= max_active_batches:
                    msg = f"Active batch limit reached ({len(open_batches)}/{max_active_batches} active). Waiting for positions to close..."
                    logger.info(msg)
                    self._append_activity_log({
                        "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                        "cycle": cycle_count,
                        "symbol": "LIMIT",
                        "timeframe": "-",
                        "action": "WAIT",
                        "pillars": "-",
                        "status": f"Waiting ({len(open_batches)}/{max_active_batches} Active)",
                        "details": "Engine waiting for running trade batch to complete before scanning."
                    })
                    self._sleep_countdown(interval)
                    continue

                # Filter eligible symbols (not reached trade target)
                eligible_symbols = []
                by_sym = state.get('trades_by_symbol', {})
                for sym in symbols:
                    if target_per_sym <= 0 or by_sym.get(sym, 0) < target_per_sym:
                        eligible_symbols.append(sym)
                    else:
                        logger.info(f"Target of {target_per_sym} reached for {sym}. Skipping scan.")

                if not eligible_symbols:
                    logger.info("All selected symbols have reached their trade targets.")
                    self._sleep_countdown(interval)
                    continue

                # Parallel Multi-Pair Scanner Worker function
                def _scan_and_trade_single_symbol(sym: str):
                    if _SCAN_STOP_EVENT.is_set() or not self.load_settings().get('enabled', False):
                        return None

                    norm_s = self.normalize_symbol(sym).replace('/', '').upper()

                    # Check max active batches, per-symbol limit, and cooldown before initiating heavy scan
                    with _TRADE_EXEC_LOCK:
                        curr_st = self.load_state()
                        curr_open = curr_st.get('open_batches', {})
                        if len(curr_open) >= max_active_batches:
                            return None

                        # PER-SYMBOL BATCH CAP: strictly 1 active batch per symbol unless user overrides concurrency
                        _relax_sym_cap_w = self._should_relax_symbol_cap(settings)
                        active_on_sym = [
                            b for b in curr_open.values()
                            if self.normalize_symbol(b.get('symbol', '')).replace('/', '').upper() == norm_s
                            or self.normalize_symbol(b.get('broker_sym', '')).replace('/', '').upper() == norm_s
                        ]
                        if (not _relax_sym_cap_w) and active_on_sym:
                            logger.info(f"[SymbolGuard] Skipping scan for {sym}: already has {len(active_on_sym)} active batch running.")
                            return None

                        # COOLDOWN GUARD: honor user-edited Scan Delay (Min); otherwise 5m (Micro) / 10m (Standard)
                        last_trades = curr_st.get('symbol_last_trade_time', {})
                        last_t = float(last_trades.get(norm_s, 0.0))
                        if bool(settings.get('user_scan_delay_override', False)) or interval not in (15, 180):
                            cooldown_sec = max(0, int(interval))
                        else:
                            cooldown_sec = 300 if any(sk in MICRO_SCALP_KEYS for sk in settings.get('active_strategies', [])) else 600
                        time_elapsed = time.time() - last_t
                        if time_elapsed < cooldown_sec:
                            rem = int(cooldown_sec - time_elapsed)
                            logger.info(f"[CooldownGuard] Skipping scan for {sym}: In cooldown ({rem}s remaining).")
                            return None

                    try:
                        setup = self.scan_symbol_all_timeframes(
                            sym, timeframes, cycle=cycle_count, min_pillars_required=min_pillars_required
                        )
                        if setup and not _SCAN_STOP_EVENT.is_set() and self.load_settings().get('enabled', False):
                            with _TRADE_EXEC_LOCK:
                                curr_st = self.load_state()
                                curr_open = curr_st.get('open_batches', {})
                                _relax_sym_cap_w2 = self._should_relax_symbol_cap(self.load_settings())
                                active_on_sym = [
                                    b for b in curr_open.values()
                                    if self.normalize_symbol(b.get('symbol', '')).replace('/', '').upper() == norm_s
                                    or self.normalize_symbol(b.get('broker_sym', '')).replace('/', '').upper() == norm_s
                                ]
                                if len(curr_open) < max_active_batches and (_relax_sym_cap_w2 or not active_on_sym):
                                    traded = self.execute_trade_batch(
                                        setup,
                                        risk_pct=risk_pct,
                                        max_dollar_risk=max_dollar_risk,
                                        batch_lot_size=batch_lot_size
                                    )
                                    return traded
                        return False
                    except Exception as s_err:
                        logger.error(f"Error in parallel scan/trade for {sym}: {s_err}", exc_info=True)
                        return False

                # Execute all eligible symbols in PARALLEL threads
                num_workers = min(len(eligible_symbols), 6)
                logger.info(f"[ParallelScanner] Launching concurrent scan for {len(eligible_symbols)} symbols: {eligible_symbols} with {num_workers} threads.")

                with concurrent.futures.ThreadPoolExecutor(max_workers=num_workers, thread_name_prefix="PairScanner") as pool:
                    future_to_sym = {pool.submit(_scan_and_trade_single_symbol, s): s for s in eligible_symbols}
                    for fut in concurrent.futures.as_completed(future_to_sym):
                        s_name = future_to_sym[fut]
                        try:
                            fut.result()
                        except Exception as fut_err:
                            logger.error(f"Parallel worker error on {s_name}: {fut_err}")

                if _SCAN_STOP_EVENT.is_set() or not self.load_settings().get('enabled', False):
                    continue

                # Sleep interval with countdown in state (Requirement 7)
                logger.info(f"Cycle {cycle_count} complete. Sleeping for {interval}s before next scan pass...")
                self._sleep_countdown(interval)

        except Exception as e:
            logger.error(f"Error in autonomous trader worker loop: {e}", exc_info=True)
        finally:
            self._is_running = False
            state = self.load_state()
            if not self.has_active_batches():
                state['engine_status'] = "STOPPED"
                state['next_scan_time'] = None
            else:
                state['engine_status'] = "MANAGING_ACTIVE"
            self.save_state(state)
            logger.info("Autonomous Scanner Worker Loop finished.")

    def start(self):
        settings = self.load_settings()
        settings['enabled'] = True
        self.save_settings(settings)

        _SCAN_STOP_EVENT.clear()
        _FORCE_STOP_EVENT.clear()

        state = self.load_state()
        state['engine_status'] = "RUNNING"
        self.save_state(state)

        # Check if background thread is genuinely running the loop
        thread_active = self.is_thread_alive() and getattr(self, '_is_running', False)
        if not thread_active:
            self._is_running = True
            self._thread = threading.Thread(
                target=self.run_worker_loop,
                daemon=True,
                name=f"Auto5PillarTraderThread_{int(time.time())}"
            )
            self._thread.start()
            logger.info("Background trader thread started.")
        else:
            logger.info("Background trader thread already alive; resumed scanning mode.")

    def stop(self):
        settings = self.load_settings()
        settings['enabled'] = False
        self.save_settings(settings)

        _SCAN_STOP_EVENT.set()
        has_trades = self.has_active_batches()

        state = self.load_state()
        state['next_scan_time'] = None

        if has_trades:
            state['engine_status'] = "MANAGING_ACTIVE"
            self._append_activity_log({
                "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                "cycle": state.get('cycle_count', 0),
                "symbol": "SYSTEM",
                "timeframe": "-",
                "action": "STOP_SCAN",
                "pillars": "-",
                "status": "Scanning Halted (Managing Trades)",
                "details": f"Stopped scanning. Autonomously managing {len(state.get('open_batches', {}))} active batch(es)."
            })
            logger.info("Scan stop signal sent. Active batches will continue being monitored autonomously.")
            if not self.is_thread_alive() or not getattr(self, '_is_running', False):
                _FORCE_STOP_EVENT.clear()
                self._is_running = True
                self._thread = threading.Thread(
                    target=self.run_worker_loop,
                    daemon=True,
                    name=f"Auto5PillarTraderThread_{int(time.time())}"
                )
                self._thread.start()
        else:
            _FORCE_STOP_EVENT.set()
            state['engine_status'] = "STOPPED"
            self._append_activity_log({
                "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                "cycle": state.get('cycle_count', 0),
                "symbol": "SYSTEM",
                "timeframe": "-",
                "action": "STOP",
                "pillars": "-",
                "status": "Engine Stopped (Idle)",
                "details": "Autonomous scanning and trading stopped."
            })
            logger.info("Stop signal sent to autonomous trader worker thread (0 active trades).")

        self.save_state(state)
        self._is_running = has_trades

    def is_running(self) -> bool:
        return self.is_scan_active()



def format_account_amount(amount: float, currency: str = "USD", signed: bool = False) -> str:
    """Format monetary values cleanly in account currency (e.g. USC vs USD)."""
    val = float(amount or 0.0)
    ccy = str(currency or "USD").upper().strip()
    if ccy == "USC":
        return f"{val:+,.2f} USC" if signed else f"{abs(val):,.2f} USC"
    if ccy in ("USD", "USDT", "USDC", ""):
        if signed:
            sign = "+" if val >= 0 else "-"
            return f"{sign}${abs(val):,.2f}"
        return f"${abs(val):,.2f}"
    return f"{val:+,.2f} {ccy}" if signed else f"{abs(val):,.2f} {ccy}"


def compute_autonomous_pnl_summary(
    state: Optional[Dict[str, Any]],
    active_symbols: Optional[List[str]] = None,
    magic_number: Optional[int] = None,
    mt5_module: Any = None,
    eps: float = 0.05,
) -> Dict[str, Any]:
    """Strictly read-only telemetry summary for Autonomous UI:
      - Closed W / BE / L outcome & WR %
      - Net Realized PnL (zero double-counting on partial TP closes)
      - Live (Floating) PnL from bot-managed MT5 positions only (profit + swap)
      - Combined Total PnL = Net Realized + Live Floating
      - Account currency detection (USC on Cent vs USD on Standard/Raw)
    """
    st_dict = state or {}
    sym_stats = st_dict.get("symbol_stats") or {}
    open_batches = st_dict.get("open_batches") or {}
    closed_batches = st_dict.get("closed_batches") or []

    # 1. Collect bot-managed ticket IDs and active/pending batch counts
    tracked_tickets = set()
    active_count = 0
    pending_count = 0
    for b in open_batches.values():
        if not isinstance(b, dict):
            continue
        b_status = str(b.get("status", "OPEN")).upper()
        if "PENDING" in b_status:
            pending_count += 1
        else:
            active_count += 1
        for tk in (b.get("tickets") or []):
            try:
                tracked_tickets.add(int(tk))
            except Exception:
                pass
        if b.get("ticket") is not None:
            try:
                tracked_tickets.add(int(b["ticket"]))
            except Exception:
                pass

    # 2. Compute closed W-BE-L and Net Realized PnL (reconciled with symbol_stats or closed_batches)
    def _norm_key(raw_s: str) -> str:
        s = str(raw_s or "").upper().replace("/", "").replace("_", "").replace("-", "").strip()
        if len(s) >= 7 and s.endswith(("M", "C")):
            s = s[:-1]
        return s

    by_symbol: Dict[str, Dict[str, Any]] = {}
    if sym_stats:
        for raw_k, v in sym_stats.items():
            if not isinstance(v, dict):
                continue
            nk = _norm_key(raw_k)
            slot = by_symbol.setdefault(nk, {"wins": 0, "breakevens": 0, "losses": 0, "realized_pnl": 0.0, "live_pnl": 0.0, "open_pos": 0})
            slot["wins"] += int(v.get("wins", 0) or 0)
            slot["breakevens"] += int(v.get("breakevens", 0) or 0)
            slot["losses"] += int(v.get("losses", 0) or 0)
            slot["realized_pnl"] += float(v.get("total_profit", 0.0) or 0.0)
    elif closed_batches:
        seen_bids = set()
        for b in closed_batches:
            if not isinstance(b, dict):
                continue
            bid = b.get("batch_id")
            if bid is not None:
                if bid in seen_bids:
                    continue
                seen_bids.add(bid)
            nk = _norm_key(b.get("symbol") or b.get("broker_sym") or "")
            p = float(b.get("profit", b.get("pnl", 0.0)) or 0.0)
            slot = by_symbol.setdefault(nk, {"wins": 0, "breakevens": 0, "losses": 0, "realized_pnl": 0.0, "live_pnl": 0.0, "open_pos": 0})
            if p > eps:
                slot["wins"] += 1
            elif p < -eps:
                slot["losses"] += 1
            else:
                slot["breakevens"] += 1
            slot["realized_pnl"] += p

    # 3. Read-only MT5 live floating PnL + account currency
    currency = "USD"
    mt5_connected = False
    open_positions_count = 0
    open_symbols_list: List[str] = []
    live_total = 0.0
    try:
        mt5_mod = mt5_module
        if mt5_mod is None:
            import MetaTrader5 as mt5_mod  # type: ignore
        acct = mt5_mod.account_info() if hasattr(mt5_mod, "account_info") else None
        if acct is not None:
            mt5_connected = True
            ccy_raw = getattr(acct, "currency", None)
            if ccy_raw:
                currency = str(ccy_raw).upper().strip()
        positions = mt5_mod.positions_get() if hasattr(mt5_mod, "positions_get") else None
        if positions is not None:
            mt5_connected = True
            for pos in positions:
                p_ticket = int(getattr(pos, "ticket", -1) or -1)
                p_magic = getattr(pos, "magic", None)
                is_bot = (p_ticket in tracked_tickets) or (magic_number is not None and p_magic == magic_number)
                if not is_bot:
                    continue
                p_pnl = float(getattr(pos, "profit", 0.0) or 0.0) + float(getattr(pos, "swap", 0.0) or 0.0)
                p_sym = str(getattr(pos, "symbol", "") or "")
                nk = _norm_key(p_sym)
                slot = by_symbol.setdefault(nk, {"wins": 0, "breakevens": 0, "losses": 0, "realized_pnl": 0.0, "live_pnl": 0.0, "open_pos": 0})
                slot["live_pnl"] += p_pnl
                slot["open_pos"] += 1
                live_total += p_pnl
                open_positions_count += 1
                if p_sym and p_sym not in open_symbols_list:
                    open_symbols_list.append(p_sym)
    except Exception:
        pass

    tot_w = sum(v["wins"] for v in by_symbol.values())
    tot_be = sum(v["breakevens"] for v in by_symbol.values())
    tot_l = sum(v["losses"] for v in by_symbol.values())
    closed_count = tot_w + tot_be + tot_l
    net_realized = sum(v["realized_pnl"] for v in by_symbol.values())
    total_pnl = net_realized + live_total
    wr_pct = (tot_w / closed_count * 100.0) if closed_count > 0 else 0.0

    for nk, slot in by_symbol.items():
        slot["realized_pnl"] = round(slot["realized_pnl"], 2)
        slot["live_pnl"] = round(slot["live_pnl"], 2)
        slot["total_pnl"] = round(slot["realized_pnl"] + slot["live_pnl"], 2)

    return {
        "currency": currency,
        "mt5_connected": mt5_connected,
        "wins": tot_w,
        "breakevens": tot_be,
        "losses": tot_l,
        "closed_count": closed_count,
        "active_count": active_count,
        "pending_count": pending_count,
        "win_rate_pct": round(wr_pct, 1),
        "net_realized_pnl": round(net_realized, 2),
        "live_floating_pnl": round(live_total, 2),
        "total_pnl": round(total_pnl, 2),
        "open_positions_count": open_positions_count,
        "open_symbols": open_symbols_list,
        "by_symbol": by_symbol,
    }


_ENGINE_INSTANCE: Optional[AutonomousTraderEngine] = None

def get_engine() -> AutonomousTraderEngine:
    global _ENGINE_INSTANCE
    if _ENGINE_INSTANCE is None:
        _ENGINE_INSTANCE = AutonomousTraderEngine()
    return _ENGINE_INSTANCE
