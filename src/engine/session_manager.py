from datetime import datetime, timezone
from typing import List, Tuple, Optional, Dict, Any, Union
from zoneinfo import ZoneInfo

_TZ_LONDON = ZoneInfo("Europe/London")
_TZ_NY = ZoneInfo("America/New_York")

class SessionManager:
    """
    Manages and validates global market trading sessions in UTC:
    - London Session: 07:00 - 16:00 UTC (12:00 - 21:00 PKT)
    - New York Session: 12:00 - 21:00 UTC (17:00 - 02:00 PKT)
    - Asian Session: 00:00 - 09:00 UTC (05:00 - 14:00 PKT)
    - 24/7 (Any Session): Unrestricted trading round the clock

    Grounded in verified institutional playbooks:
    - Master Trading Sessions & Killzones Playbook
    - Master Strategy Playbook of Top Global Traders & Live Streamers
    """

    SESSION_WINDOWS = {
        "London Session": (7, 16),
        "New York Session": (12, 21),
        "Asian Session": (0, 9),
    }

    # Strategy-Specific Execution Windows & Killzones from
    # "TRADING SESSIONS & KILLZONES PLAYBOOK" (Pages 1-3)
    STRATEGY_SPECIFIC_WINDOWS = {
        # 1. Michael J. Huddleston (Inner Circle Trader - ICT)
        # Windows: London Killzone (2-5 AM EST / 07:00-10:00 UTC)
        #          NY Killzone (7-10 AM EST / 12:00-15:00 UTC)
        #          ICT Silver Bullet AM (10-11 AM EST / 15:00-16:00 UTC)
        #          ICT Silver Bullet PM (2-3 PM EST / 19:00-20:00 UTC)
        # Note: Asian Range (8 PM - 12 AM EST) is used strictly as liquidity targets, never for entry.
        "ICT": [
            ((7, 0), (10, 0), "London Killzone (07:00-10:00 UTC / 2-5 AM EST)"),
            ((12, 0), (16, 0), "NY Killzone & Silver Bullet AM (12:00-16:00 UTC / 7-11 AM EST)"),
            ((19, 0), (20, 0), "ICT Silver Bullet PM (19:00-20:00 UTC / 2-3 PM EST)")
        ],

        # 2. Vivek Yadav (Trade For Profit / Advance Crypto Trader)
        # Windows: London Open (3-6 AM EST / 08:00-11:00 UTC)
        #          NY Open (8-11 AM EST / 13:00-16:00 UTC)
        #          Macro News Windows (CPI 13:00-14:00 UTC, FOMC 19:00-20:00 UTC)
        # Note: Asian Range (00:00-05:00 UTC) is strictly for heatmap liquidity accumulation, never for entry.
        "VIVEK_YADAV": [
            ((8, 0), (11, 0), "London Open Liquidity Sweep (08:00-11:00 UTC / 3-6 AM EST)"),
            ((13, 0), (16, 0), "NY Open & CPI Window (13:00-16:00 UTC / 8-11 AM EST)"),
            ((19, 0), (20, 0), "FOMC News Window (19:00-20:00 UTC / 2-3 PM EST)")
        ],

        # 3. Bernd Skorupinski (FTMO #1 Leaderboard Record Holder)
        # Execution Windows: Session-Independent ('Set and Forget') / 24-7
        # "No Intra-Day Session Restriction: Explicitly states he does not trade specific live sessions.
        # He is a swing trader seeking high-probability HTF zones... Trades fill automatically whether during
        # Asia, London, or NY sessions."
        "BERND_SKORUPINSKI": "SESSION_INDEPENDENT",

        # 4. Ross Cameron (Warrior Trading)
        # Windows: Pre-Market (7:00 AM - 9:30 AM EST / 12:00 - 14:30 UTC)
        #          NY Open First Hour (9:30 AM - 10:30 AM EST / 14:30 - 15:30 UTC)
        # Rule: Stops trading after 10:30 AM EST (15:30 UTC) to avoid mid-day chop.
        "ROSS_CAMERON": [
            ((12, 0), (15, 30), "Pre-Market & NY Open Power Hour (12:00-15:30 UTC / 7:00-10:30 AM EST)")
        ],

        # 5. Ndemazeah Godlove (GU MVR Strategy)
        # Windows: London Open & New York Overlap (2:00 AM - 5:00 PM GMT+2 / 07:00 - 16:30 UTC)
        # Active Hours: Peak GBP/EUR volume hours where 10/23 EMA crossover pullback occurs.
        "NDEMAZEAH_GODLOVE": [
            ((7, 0), (16, 30), "London & NY Overlap Peak Volume (07:00-16:30 UTC / 2 AM-5 PM GMT+2)")
        ],

        # 6. Steven Hart (The Trading Channel) & Rayner Teo
        # Windows: London Open (3:00 AM EST / 08:00 UTC) & NY Open (8:00 AM EST / 13:00 UTC)
        # Active Hours: 08:00 - 17:00 UTC
        # Core Rule: "Avoid Asian Session: Avoid trading major Forex pairs during Asia due to low volatility and wider spreads."
        "STEVEN_HART": [
            ((8, 0), (17, 0), "London & NY Peak Volume Hours (08:00-17:00 UTC / Avoid Asian)")
        ],
        "RAYNER_TEO": [
            ((8, 0), (17, 0), "London & NY Trend Hours (08:00-17:00 UTC / Avoid Asian)")
        ],

        "KRISTJAN_QULLAMAGGIE": [
            ((7, 0), (19, 0), "London & NY Active Momentum Hours (07:00-19:00 UTC / European & US Open)")
        ],

        # 8. GCR (@GiganticRebirth)
        # Execution: Macro Cycles & Exact Catalyst Event Timestamps (24/7 round the clock for crypto)
        "GCR": "SESSION_INDEPENDENT",

        # 9. Waqar Zaka
        # Execution: High-Volatility Spikes, Liquidation Sweeps, and News Cascades (24/7 crypto)
        "WAQAR_ZAKA": "SESSION_INDEPENDENT",

        # 10. Waqar Asim
        # Strict 1-Hour Institutional Windows from PDF:
        # • London Open Window: 8:00 AM – 9:00 AM London Time (07:00 - 09:00 UTC)
        # • NY Afternoon Window: 2:00 PM – 3:00 PM London Time (13:00 - 15:00 UTC)
        "WAQAR_ASIM": [
            ((7, 0), (9, 0), "London Open Inducement Window (07:00-09:00 UTC / 8:00-9:00 AM London)"),
            ((13, 0), (15, 0), "NY Afternoon Inducement Window (13:00-15:00 UTC / 2:00-3:00 PM London)")
        ],

        # 11. Eugene Ng Ah Sio
        # Execution: Fundamental Catalyst Window Releases & Protocol Upgrade Timelines (24/7 crypto)
        "EUGENE_NG_AH_SIO": "SESSION_INDEPENDENT",

        # 12. Paul (Record FTMO Leaderboard Trader)
        # Focus: London Session Open (Capitalizing on European order flow; Asian range consolidation breakout)
        "PAUL_FTMO": [
            ((7, 0), (11, 0), "London Open Asian Breakout Window (07:00-11:00 UTC / European Order Flow)")
        ],

        # 16. Richard Dennis (Turtle Trading Donchian Breakout)
        # Systematic HTF trend following executes 24/7 across any session breakout
        "RICHARD_DENNIS": "SESSION_INDEPENDENT",

        # 17. Mark Minervini (SEPA VCP Breakout)
        # Focus: London & NY institutional accumulation & breakout volume
        "MARK_MINERVINI": [
            ((7, 0), (18, 0), "London & NY Active Hours (07:00-18:00 UTC / VCP Expansion)")
        ],

        # 18. Al Brooks (Bar-by-Bar Price Action & Major Trend Reversals)
        # Focus: European & US liquid sessions for clean bar-by-bar follow-through
        "AL_BROOKS": [
            ((7, 0), (18, 0), "London & NY Active Hours (07:00-18:00 UTC / Bar-by-Bar Reversal)")
        ],

        # 19. Bob Volman (Forex 1M-5M Build-Up Breakout)
        # Focus: London & NY high-liquidity overlap (tight spreads, no chop)
        "BOB_VOLMAN": [
            ((7, 0), (16, 30), "London & NY Peak Scalp Overlap (07:00-16:30 UTC / 1M-5M Build-Up)")
        ],

        # 20. Tom Hougaard (TraderTom Trend Expansion & VWAP)
        # Focus: London open through NY session trend waves
        "TOM_HOUGAARD": [
            ((7, 0), (16, 30), "European & NY Trend Expansion (07:00-16:30 UTC / TraderTom High Stakes)")
        ],

        # 21. Larry Williams (Robbins World Cup Volatility Breakout)
        # Focus: London & NY active volume hours
        "LARRY_WILLIAMS": [
            ((7, 0), (17, 0), "London & NY Volatility Expansion (07:00-17:00 UTC / Williams Breakout)")
        ],

        # 22. Nicolas Darvas (Darvas Box Theory Breakout)
        # Focus: London & NY volume accumulation hours
        "NICOLAS_DARVAS": [
            ((7, 0), (17, 0), "London & NY Volume Breakout Hours (07:00-17:00 UTC / Darvas Box)")
        ],

        # 23. Toby Crabel (NR7 Contraction & Opening Range Breakout ORB)
        # Focus: London Open & NY Open ORB Windows
        "TOBY_CRABEL": [
            ((7, 0), (11, 0), "London Open NR7 ORB Window (07:00-11:00 UTC)"),
            ((13, 0), (17, 0), "NY Open NR7 ORB Window (13:00-17:00 UTC)")
        ],

        # 24. Linda Raschke (Holy Grail ADX & 20 EMA Pullback)
        # Focus: London & NY high-momentum trend pullback hours
        "LINDA_RASCHKE": [
            ((7, 0), (17, 30), "London & NY Holy Grail Trend Pullback (07:00-17:30 UTC / Raschke 20 EMA)")
        ],

        # 25-30. Micro-Timeframe Autonomous Scalping Suite (1m / 3m / 5m)
        "APEX_VWAP_MICRO_PULLBACK": [
            ((7, 30), (10, 30), "London Prime (07:30-10:30 UTC)"),
            ((13, 0), (16, 30), "NY Prime (13:00-16:30 UTC)")
        ],
        "GOLD_LIQUIDITY_SWEEP_FVG_SNIPER": [
            ((7, 0), (11, 30), "Gold London Open Killzone (07:00-11:30 UTC)"),
            ((12, 30), (17, 30), "Gold NY Open Killzone (12:30-17:30 UTC)")
        ],
        "CRYPTO_VOLATILITY_SQUEEZE_IGNITION": "SESSION_INDEPENDENT",
        "FOREX_MEANREVERSION_BANDSNAP": "SESSION_INDEPENDENT",
        "SESSION_MICRO_ORB_BREAKOUT": [
            ((7, 5), (8, 30), "London Open Micro ORB Window (07:05-08:30 Europe/London)"),
            ((7, 35), (9, 30), "NY Open Micro ORB Window (07:35-09:30 America/New_York)")
        ],
        "VELOCITY_EMA_RIBBON_SCALPER": [
            ((7, 30), (10, 30), "London Prime (07:30-10:30 UTC)"),
            ((13, 0), (16, 30), "NY Prime (13:00-16:30 UTC)")
        ],
        "QUANT_1M_VWAP_ZSCORE_SNAPBACK": [
            ((7, 0), (20, 0), "London & NY Active Hours (07:00-20:00 UTC)")
        ],
        "CONNORS_1M_MICRO_DIP_SNIPER": [
            ((7, 0), (20, 0), "London & NY Active Hours (07:00-20:00 UTC) | 24/7 Crypto")
        ],
        "GOLD_1M_IMPULSE_PULLBACK_SNIPER": [
            ((7, 0), (11, 0), "London Impulse (07:00-11:00 UTC)"),
            ((12, 30), (16, 30), "NY Impulse (12:30-16:30 UTC)")
        ],
        "QUANT_1M_SQUEEZE_EXPLOSION": [
            ((12, 30), (20, 0), "NY Crypto Liquidity Window (12:30-20:00 UTC)")
        ],
        "BOOK_1M_PATS_H2L2_SCALPER": "SESSION_INDEPENDENT",
        "BOOK_1M_TURTLE_SOUP_SWEEP": "SESSION_INDEPENDENT",
        "M5_VWAP_PULLBACK_M1_LIMIT": "SESSION_INDEPENDENT",
        "SWEEP_RECLAIM_LIMIT_3M5M": "SESSION_INDEPENDENT",
        "CONNORS_MULTI_BAR_RSI2_5M": "SESSION_INDEPENDENT",
        "ORB_BREAK_RETEST_LIMIT_5M": "SESSION_INDEPENDENT",
        "H1_M5_EMA_STOPLIMIT_1TO1": "SESSION_INDEPENDENT",
        "M5_BB_KC_SQUEEZE_INSIDE": "SESSION_INDEPENDENT",
        "M5_RANGE_BB_RSI2_SNAPBACK": "SESSION_INDEPENDENT",
        "ASIAN_NIGHT_REVERSION_5M": "SESSION_INDEPENDENT",
        "NEXT_CANDLE_MICRO_3M5M": "SESSION_INDEPENDENT",
        "SNIPER_LIQUIDITY_BOS_FVG": "SESSION_INDEPENDENT",
        "NEWS_POST_T1M_PULLBACK_SNIPER": "SESSION_INDEPENDENT"
    }

    @classmethod
    def get_active_market_sessions(cls, dt: Optional[datetime] = None) -> List[str]:
        """
        Returns the list of currently active market session names for the given UTC datetime.
        """
        if dt is None:
            dt = datetime.now(timezone.utc)
        elif dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)

        current_hour = dt.hour
        active = []

        for name, (start_h, end_h) in cls.SESSION_WINDOWS.items():
            if start_h <= current_hour < end_h:
                active.append(name)

        return active

    @classmethod
    def is_session_allowed(cls, allowed_sessions: List[str], dt: Optional[datetime] = None) -> Tuple[bool, str]:
        """
        Validates if current time falls within any of the user-selected allowed sessions.
        Returns: (is_allowed: bool, reason: str)
        """
        if not allowed_sessions or any("24/7" in s for s in allowed_sessions):
            return True, "24/7 Trading Mode Active"

        active = cls.get_active_market_sessions(dt)
        if not active:
            return False, "Outside all major market sessions (Off-hours chop window)"

        # Check for intersection
        matched = []
        for req in allowed_sessions:
            for act in active:
                if req.lower() in act.lower() or act.lower() in req.lower():
                    matched.append(act)

        if matched:
            return True, f"Active session: {', '.join(set(matched))}"
        
        return False, f"Current active ({', '.join(active)}) not in selected ({', '.join(allowed_sessions)})"

    @classmethod
    def is_strategy_session_allowed(
        cls,
        strategy_key: str,
        dt: Optional[datetime] = None,
        generic_allowed_sessions: Optional[List[str]] = None,
        asset_type: str = 'forex',
        user_session_override: bool = False,
    ) -> Tuple[bool, str]:
        """
        Validates whether trading is permitted for a specific strategy according to the
        'TRADING SESSIONS & KILLZONES PLAYBOOK'.
        
        - If strategy is explicitly defined in STRATEGY_SPECIFIC_WINDOWS:
          The user-selected UI session is ignored, and the strategy's native author
          execution window/killzone is strictly enforced.
        - If strategy is NOT in STRATEGY_SPECIFIC_WINDOWS (or 'DEFAULT'):
          The user-selected UI session settings (generic_allowed_sessions) are respected.
        """
        if dt is None:
            dt = datetime.now(timezone.utc)
        elif dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)

        current_min = dt.hour * 60 + dt.minute

        # Explicit user UI session edit after selecting a preset overrides strategy killzones
        if user_session_override and generic_allowed_sessions:
            return cls.is_session_allowed(generic_allowed_sessions, dt)

        # Universal Rule 2: Avoid Session Roll-Over (5 PM EST / 21:45-22:15 UTC)
        # Prevents high spread execution and broker daily server resets (Forex & Metals)
        if asset_type != 'crypto':
            if (21 * 60 + 45) <= current_min < (22 * 60 + 15):
                return False, "Session Roll-Over Spread Guard: 5 PM EST / 22:00 UTC daily rollover window"

        # Crypto markets trade 24/7 without session boundaries for designated crypto momentum strategies
        if asset_type == 'crypto' and strategy_key in [
            'EUGENE_NG_AH_SIO', 'WAQAR_ZAKA', 'GCR',
            'APEX_VWAP_MICRO_PULLBACK', 'VELOCITY_EMA_RIBBON_SCALPER',
            'CRYPTO_VOLATILITY_SQUEEZE_IGNITION', 'SESSION_MICRO_ORB_BREAKOUT',
            'CONNORS_1M_MICRO_DIP_SNIPER'
        ]:
            if strategy_key != 'SESSION_MICRO_ORB_BREAKOUT':
                return True, f"{strategy_key}: 24/7 Crypto Momentum Execution"

        if strategy_key == "SESSION_MICRO_ORB_BREAKOUT":
            dt_ldn = dt.astimezone(_TZ_LONDON)
            dt_ny = dt.astimezone(_TZ_NY)
            ldn_min = dt_ldn.hour * 60 + dt_ldn.minute
            ny_min = dt_ny.hour * 60 + dt_ny.minute
            if (7 * 60 + 5) <= ldn_min < (8 * 60 + 30):
                return True, "Inside London Open Micro ORB Window (07:05-08:30 Europe/London)"
            if (7 * 60 + 35) <= ny_min < (9 * 60 + 30):
                return True, "Inside NY Open Micro ORB Window (07:35-09:30 America/New_York)"
            return False, (
                f"SESSION_MICRO_ORB_BREAKOUT strictly trades London/NY ORB windows "
                f"(07:05-08:30 Europe/London | 07:35-09:30 America/New_York). "
                f"Current UTC {dt.strftime('%H:%M')} (LDN {dt_ldn.strftime('%H:%M')}, NY {dt_ny.strftime('%H:%M')})."
            )

        # Check if strategy has specific session rules from Playbook
        strat_cfg = cls.STRATEGY_SPECIFIC_WINDOWS.get(strategy_key)

        if strat_cfg is not None:
            # Case 1: Session-Independent (Bernd Skorupinski, GCR, Waqar Zaka, Eugene Ng)
            if strat_cfg == "SESSION_INDEPENDENT":
                return True, f"{strategy_key}: Session-Independent ('Set and Forget') / 24-7"

            # Case 2: Specific Killzones & Execution Windows
            matched_windows = []
            for (start_h, start_m), (end_h, end_m), window_name in strat_cfg:
                start_mins = start_h * 60 + start_m
                end_mins = end_h * 60 + end_m

                if start_mins <= end_mins:
                    if start_mins <= current_min < end_mins:
                        matched_windows.append(window_name)
                else:
                    # Wraps over midnight UTC
                    if current_min >= start_mins or current_min < end_mins:
                        matched_windows.append(window_name)

            if matched_windows:
                return True, f"Inside {matched_windows[0]}"

            # Generate informative description of allowed windows
            allowed_desc = " | ".join(w[2].split(' (')[0] for w in strat_cfg)
            return False, f"Outside {strategy_key} Killzone/Session (Designated: {allowed_desc})"

        # Case 3: Strategy not mentioned in Sessions Playbook (or DEFAULT)
        # Respect user's selected autonomous sessions
        return cls.is_session_allowed(generic_allowed_sessions or ["24/7 (Any Session)"], dt)
