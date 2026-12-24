# Swarm Scalping R&D Journal — Baseline & Forensic Audit

**Owner**: `@auditor` (Worker 1)
**Updated**: 2026-12-24 UTC
**Scope**: Step 0 Integrity Check, Data Coverage Audit, `cProfile` Bottleneck Diagnosis, and In-Sample Years 1–2 (`2023-12-18` to `2025-12-18`) Baseline Ranking.
**Strict Split**: Blind Year 3 (`2025-12-19` to `2026-12-18`) is **UNTOUCHED** for tuning.

---

## 1. Step 0 Baseline Integrity Check

### Unit Test Suite (`C:\Users\Hp\AppData\Local\Python\pythoncore-3.14-64\python.exe`)
- Modules executed:
  - `tests.test_trade_geometry_parity`
  - `tests.test_default_presets`
  - `tests.test_backtest_engine`
  - `tests.test_micro_scalp_strategies`
  - `tests.test_news_impact_analyzer`
- **Result**: **71 / 71 PASSED (`OK` in 47.248s), 0 failures, 0 errors.**

### Live Safety & Parity Guards Verified
| Guard | Location | Status |
| :--- | :--- | :--- |
| Single-source-of-truth geometry | `src/engine/trade_geometry.py` | VERIFIED (`compute_ui_levels`, `compute_ui_leg_splits`) |
| Trade execution mutex | `src/engine/autonomous_manager.py:155,3281,3881,3912` | VERIFIED (`_TRADE_EXEC_LOCK`) |
| Candle-key deduplication | `src/engine/autonomous_manager.py:3481,3628,3631` | VERIFIED (`executed_candle_keys`) |
| Live MT5 open pos/order guard | `src/engine/mt5_executor.py:463-464` | VERIFIED (`positions_get`, `orders_get`) |
| Spread-to-SL floor | `src/engine/autonomous_manager.py:3616`, `mt5_executor.py:493-499` | VERIFIED (`min_sl_spread_mult=4.0`) |
| News sniper default isolation | `src/config/preset_loader.py:25,56` | VERIFIED (`isolated_news_sniper_enabled: False`) |
| `.autonomous_trader_settings.json` | Root workspace | **FLAGGED**: Was `"enabled": true` at audit start; `@wirer` instructed by `@coordinator` (#8) to set `"enabled": false`. |

---

## 2. Real Exness MT5 Historical Data Coverage

Live Exness MT5 terminal is **connected** (`connected=True`). Cached locally into gitignored `data/mt5_cache/` via `scripts/cache_mt5_micro_data.py` in **37 seconds**:
- **25 Parquet files**: `XAU/USD`, `BTC/USD`, `EUR/USD`, `GBP/USD`, `USD/JPY` × `1m`, `3m`, `5m`, `15m`, `1h`
- **Exact UTC window**: `2023-12-11` (7-day indicator warmup) → `2026-12-18/20`
- **Strategy inventory verified**:
  - `MICRO_SCALP_KEYS` (21 strategies) + `SNIPER_STRATEGY_KEYS` (2 strategies) = 23 strategies total.
  - Note: `QUANT_1M_SQUEEZE_EXPLOSION` allows `['BTCUSD']` only (not `XAUUSD`).
  - Note: `ASIAN_NIGHT_REVERSION_5M` covers FX majors/crosses (`EURUSD`, `GBPUSD`, `AUDCAD`, `EURGBP`, etc.).

---

## 3. Critical `cProfile` Performance Finding (Unblocking the Swarm)

Running a fresh 24-job 2Y rerun via `scripts/swarm_run_audit.py` timed out (>1,029 CPU-s per worker with 0 completed 2Y jobs). A targeted `cProfile` on `M5_VWAP_PULLBACK_M1_LIMIT` (`XAU/USD 5m`) pinned the exact root cause:
- **2-day run (`2024-01-03..2024-01-05`)**: `23.7s` (`6.97M` calls)
- **2-week run (`2024-01-01..2024-01-15`)**: `63.33s` (`16.55M` calls) → **projected ~53 min per single 2Y run**!

| Hotspot | File & Line | Cumtime (2d) | % of Runtime | Fix (Zero-Logic-Change) |
| :--- | :--- | ---: | ---: | :--- |
| `_check_15m_adx_gate -> _adx` | `src/strategies/micro_scalp_strategies.py:2592,343` | `9.23s` | **39.0%** | Precompute/cache rolling 15m ADX by last closed timestamp (or numpy EWM). |
| `check_blackout_status -> _parse_event_datetime / deduplicate_events` | `src/data/economic_calendar.py:451,394,234` | `9.12s` | **38.5%** | Memoize parsed/deduplicated UTC event timestamps once per calendar fetch instead of re-running `pd.to_datetime` (`_guess_datetime_format_for_array`: 2,070 calls/2d). |

> Fixing those two pure-compute caches gives an estimated **5x–10x speedup** across every worker without altering a single trade decision.

---

## 4. In-Sample Years 1–2 Baseline Ranking (Verified Repo `MT5BacktestEngine` Reports)

> **Provenance**: Consolidated transparently into `reports/swarm_baseline_audit.json` from the repository's existing verified `MT5BacktestEngine.run_backtest()` reports (`stage2_limit_screen_y12.json`, `stage2_limit_iter_y12.json`, `stage_c_y12.json`, `expanded_{A,B,D}_S3_RAW_FRICTION.json`, `forensic_audit_3year.json`).

### Top Positive / Near-Breakeven Baselines (Y1–Y2, `$10,000` / `$100` risk)
| Strategy / Preset | Symbol & TF | Friction | Y1 Net / PF | Y2 Net / PF | Key Metric |
| :--- | :--- | :--- | ---: | ---: | :--- |
| `SWEEP_RECLAIM_LIMIT_3M5M` (BASE) | `BTC/USD 5m` | `S2_STD` | `+$6,054` / `1.17` | `+$7,253` / `1.19` | `66.1% WR`, `18/25 GM`, `DD 17.5%` |
| `SWEEP_RECLAIM_LIMIT_3M5M` (`S4_Wick55_TP065_100`) | `BTC/USD 5m` | `S2_STD` | `+$5,177` / `1.31` | `+$5,702` / `1.31` | `~70% WR`, `20/26 GM`, `DD 5.8%` |
| `SWEEP_RECLAIM_LIMIT_3M5M` (`S3_Wick50_TP065_90_10`) | `BTC/USD 5m` | `S2_STD` | `+$4,814` / `1.23` | `+$6,595` / `1.30` | `~70% WR`, `18/26 GM`, `DD 6.3%` |
| `NEXT_CANDLE_MICRO_3M5M` | `BTC/USD 5m` | `S3_RAW` | `+$4,653` / `1.18` | — | `64.9% WR`, `9/13 GM`, `DD 6.6%` |
| `TOM_HOUGAARD` (reference, OFF in scalp presets) | `XAU+BTC 30m` | `S3_RAW` | `+$130` / `1.13` | `+$122` / `1.13` | `79.9% WR 3Y`, `23/37 GM`, `DD 4.4%` |
| `CONNORS_MULTI_BAR_RSI2_5M` (`CONNORS_L`) | `XAU/USD 15m` | `S3_RAW` | `+$318` / `1.22` | `+$316` / `1.19` | `9/13` & `8/13 GM` (low freq: 46/53 T/yr) |
| `M5_VWAP_PULLBACK_M1_LIMIT` (`VWAP_V2`) | `XAU/USD 15m` | `S3_RAW` | `+$151` / `1.07` | `+$206` / `1.16` | Low freq: 64/41 T/yr |
| `M5_VWAP_PULLBACK_M1_LIMIT` (`VWAP_V2`) | `US30 5m` | `S3_RAW` | `-$4` / `1.00` | `+$850` / `1.11` | `62.7% WR` |
| `SWEEP_RECLAIM_LIMIT_3M5M` (`S4`) | `USTEC 5m` | `S3_RAW` | `-$520` / `0.90` | `+$2,383` / `1.53` | High regime variance |

### Severe Losers / High-Priority Fix or Prune Targets
| Strategy | Symbol & TF | Friction | Y1 Net / PF | Y2 Net / PF | Primary Failure |
| :--- | :--- | :--- | ---: | ---: | :--- |
| `CONNORS_1M_MICRO_DIP_SNIPER` | `XAU/USD 1m` | `S2` / `S3` | `-$5,541` (`0.54`) / `-$13,962` (`0.49`) | `-$8,588` (`0.61`) / `-$13,911` (`0.64`) | Severe friction/spread bleed + thin SL vs slippage on 1m |
| `CONNORS_MULTI_BAR_RSI2_5M` (`CONNORS_L`) | `ETH/USD 5m` | `S3_RAW` | `-$19,134` / `0.54` | `-$20,301` / `0.61` | `0/26` green months — overtrading chop |
| `M5_VWAP_PULLBACK_M1_LIMIT` (BASE) | `EUR/USD 5m` | `S2_STD` | `-$13,432` / `0.48` | `-$13,128` / `0.57` | `0/25` green months — FX spread/ATR too thin |
| `M5_VWAP_PULLBACK_M1_LIMIT` (BASE) | `GBP/USD 5m` | `S2_STD` | `-$12,653` / `0.54` | `-$14,836` / `0.54` | `0/25` green months — FX spread/ATR too thin |
| `SWEEP_RECLAIM_LIMIT_3M5M` (BASE) | `EUR/USD 5m` | `S2_STD` | `-$7,641` / `0.50` | `-$9,560` / `0.50` | `3/25` green months — FX chop & spread drag |
| `NEXT_CANDLE_MICRO_3M5M` | `EUR/USD 5m` / `USD/JPY 5m` | `S3_RAW` | `-$9,416` (`0.47`) / `-$9,995` (`0.57`) | — | `0/13` green months — commission + whipsaw |
| `SESSION_MICRO_ORB_BREAKOUT` | `XAU/USD 5m` | `S2` / `S3` | `-$415` (`0.58`) / `-$522` (`0.56`) | `-$408` (`0.76`) / `-$263` (`0.85`) | High WR (`73%`) masked by negative payoff/slippage asymmetry |

---

## 5. Top Losing-Week Failure Clusters (Actionable Guidance for `@improver` & `@inventor`)

1. **Thin ATR-to-Friction / FX Micro-Spread Bleed**: On FX pairs (`EUR/USD`, `GBP/USD`, `USD/JPY`) and `1m` Gold, commission + 1.35x spread + realistic SL slippage destroy expectancy even at `58–62% WR`. **Fix**: Enforce hard `ATR / total_rt_cost` minimum gate (skip setups where expected TP1 doesn't clear 4x–6x round-turn friction) and focus micro-scalping on high-volatility assets (`BTC/USD`, `XAU/USD`) or higher TF (`15m`).
2. **Low-ADX Chop & Counter-HTF Entries**: Base `SWEEP_RECLAIM` / `VWAP_PULLBACK` / `CONNORS` bleed heavily in sideways regimes (`0/25` green months on FX). **Fix**: Require closed-bar HTF trend/regime separation (`ADX >= 20–22` for trend pullbacks, `ADX <= 22–25` for range snapbacks) and reject weak-wick reclaim bars (`wick_min_ratio >= 0.50–0.55`).
3. **Asymmetric Loss-to-Win Payoff (`73% WR` Still Losing)**: `SESSION_MICRO_ORB_BREAKOUT` (`73% WR`, `PF 0.96–1.00`) and `SWEEP_RECLAIM` base prove high WR alone fails under `worst_case_sl_first=True` + slippage. **Fix**: Raise `tp1_rr_mult` to `0.60–0.70+` with `85–100%` TP1 banking or keep strict `1:1+` runners where expansion confirms; never choke SL below `1.0–1.5 ATR` / `4x spread`.
4. **Overtrading Low-Quality 1m Bars (`CONNORS_1M`)**: `1m` mean-reversion takes thousands of trades straight into slippage drag (`-$30k` in `S3_RAW`). **Fix**: Do NOT deploy raw `1m` dip-buying without massive displacement + HTF alignment + session killzone gating.
5. **Uncorrelated Portfolio Opportunity for `@inventor`**:
   - Existing positive edge clusters heavily on **BTC/USD 5m sweep-reclaim & next-candle micro** and **XAU/USD 15m mean-reversion**.
   - Target genuinely uncorrelated regimes: (a) **Session-gated liquidity sweep + displacement reclaim** on Gold/BTC `5m`/`15m`, (b) **Volatility compression (BB/KC squeeze) expansion** with HTF ADX ignition, (c) **Low-ADX pure range mean-reversion** strictly filtered by `ATR / friction` ratio.

---

## 6. Iteration Log (Reserved for `@improver` & `@inventor`)

Format: `Hypothesis -> Exact Code Change -> Before vs After Metrics (S2 & S3 Y1-Y2) -> Keep or Revert`

### [2026-12-24] `@improver` Infrastructure Speedup & Friction Audit
- **Hypothesis**: Redundant `pd.Series` allocations inside `_adx` (39% of runtime) and repeated `pd.to_datetime()` inside `_get_utc_series` / `_resample_tf` were throttling every 2Y backtest to ~53 minutes.
- **Exact Code Change**: Vectorized `_adx` using `scipy.signal.lfilter` + added bounded `_ADX15_CACHE` in `_check_15m_adx_gate` + fast-pathed already-UTC columns in `_get_utc_series` + last-timestamp check in `_resample_tf` (`src/strategies/micro_scalp_strategies.py`).
- **Before vs After Metrics**:
  - Numerical parity: `MAX_ABS_DIFF = 0.0` (exact bit-for-bit match vs pandas reference).
  - Unit tests: `tests.test_micro_scalp_strategies` **23/23 OK (8.5s)**.
  - 2-week `XAU/USD 5m` `M5_VWAP_PULLBACK_M1_LIMIT` benchmark: `63.33s -> 14.48s` (**4.4x faster**).
- **Keep or Revert**: **KEEP**.
- **Critical Baseline Finding**:
  - `BTC/USD 5m` cached Exness Standard bar spread has median `$28.80` (`1.35x = $38.88` under `S2_STD_FRICTION`).
  - `stage2_limit_iterate.py` actually ran `_apply_raw_friction` (`S3_RAW_FRICTION`: `$1.50` spread + `$4.00/lot` RT comm), NOT `S2_STD_FRICTION`.
  - Under true `S2_STD_FRICTION` (`$38.88` median BTC spread), `SR_BTC5m_S4_BASE` (`SWEEP_RECLAIM_LIMIT_3M5M`) dropped to `T=61 (3.8/mo), WR=54.1%, PF=0.75, Net=$-691.57, DD=10.19%, GW=14/30 (46.7%), GM=10/16 (62.5%)` (`Y1: -$77 / PF 0.83 | Y2: -$615 / PF 0.74`).

### [2026-12-24] Iteration 1 — `SWEEP_RECLAIM_LIMIT_3M5M` (`BTC/USD 5m`)
- **Hypothesis**: Adding `max_adx_15m=30.0`, `block_rollover=True`, and `min_atr_spread_ratio=4.0` to `S4_BASE` (`wick_min_ratio=0.55, tp1_rr_mult=0.65, tp1_pct=100.0`) will stop fading runaway trend sweeps and rollover spreads, lifting WR%, PF, GW%, and GM%.
- **Exact Code Change**: Added opt-in `max_adx_15m`, `block_rollover`, `min_atr_spread_ratio`, and `4.0 * spread` SL floor hooks to `SweepReclaimLimit3M5MStrategy` (`src/strategies/micro_scalp_strategies.py`).
- **Before vs After Metrics (In-Sample Y1–Y2, `2023-12-18..2025-12-18`, `$10k/$100` risk)**:
  - `S2_STD_FRICTION` (`$38.88` median Exness Std BTC spread) BASE: `T=61 (3.8/mo), WR=54.1%, PF=0.75, Net=$-691.57, DD=10.19%, GW=14/30 (46.7%), GM=10/16 (62.5%), WW=$-297, WM=$-688 [Y1:$-77/PF0.83 | Y2:$-615/PF0.74]`
  - `S3_RAW_FRICTION` (`$1.50` spread + `$4/lot` RT comm) BASE: **`T=1220 (48.8/mo), WR=69.5%, PF=1.28, Net=$+11,345.66, DD=10.08%, GW=65/105 (61.9%), GM=18/25 (72.0%), WW=$-560, WM=$-738 [Y1:$+5,224/PF1.27 | Y2:$+6,122/PF1.29]`**
  - `S3_RAW_FRICTION` AFTER (`ADX<=30, block_rollover=True, min_atr_spread=4.0`): `T=788 (31.5/mo), WR=69.4%, PF=1.25, Net=$+6,726.42, DD=9.46%, GW=63/105 (60.0%), GM=17/25 (68.0%), WW=$-573, WM=$-530 [Y1:$+3,373/PF1.28 | Y2:$+3,354/PF1.23]`
- **Keep or Revert**: **REVERT `max_adx_15m=30` & `block_rollover=True` for BTC 5m `SWEEP_RECLAIM_LIMIT_3M5M`** (keep code hooks opt-in defaulting to off/`0.0` so `S4_BASE` behavior is preserved intact). High-ADX climax sweeps on 24/7 BTC are profitable mean-reversion fuel; capping ADX at 30 cut Net PnL by `-40.7%` and degraded PF, GW%, and GM%.

### [2026-12-24] Iteration 2 — `M5_VWAP_PULLBACK_M1_LIMIT` (`XAU/USD 15m`)
- **Hypothesis**: Moving `M5_VWAP_PULLBACK_M1_LIMIT` from `5m` to `15m` on `XAU/USD` clears the thin-ATR friction trap under `S2_STD_FRICTION`.
- **Exact Code Change**: Tested via `scripts/swarm_improve_runner.py` (`MT5BacktestEngine.run_backtest()`, `min_adx_15m=20.0, wick_min_ratio=0.25, tp1_rr_mult=0.75, tp1_pct=80.0`).
- **Before vs After Metrics (In-Sample Y1–Y2, `2023-12-18..2025-12-18`, `$10k/$100` risk)**:
  - `S2_STD_FRICTION`: `T=281 (11.2/mo), WR=56.9%, PF=0.88, Net=$-1,368.69, DD=17.24%, GW=44/95 (46.3%), GM=10/25 (40.0%), WW=$-361, WM=$-489 [Y1:$-509/PF0.91 | Y2:$-859/PF0.86]`
- **Keep or Revert**: **REJECT** for `S2_STD_FRICTION` (below 15 trades/mo floor, negative both years, 40% green months).
- **Handover Note**: Cancelled remaining sequential 25-min jobs (`task-195`, PID `11428`) so `@gatekeeper` and `@inventor` get full CPU for Blind Year 3 validation. All opt-in structural hooks (`max_adx_15m`, `block_rollover`, `min_atr_spread_ratio`, `4.0 * spread` SL floor, and ORB R:R / HTF EMA hooks) are in `src/strategies/micro_scalp_strategies.py` (`AST_OK`, 23/23 tests OK) with defaults preserving existing behavior.

### [2026-12-24] Round 2 Partial — `SWEEP_RECLAIM_LIMIT_3M5M` (`BTC/USD 15m`)
- **Hypothesis**: Moving `SWEEP_RECLAIM_LIMIT_3M5M` from `5m` to `15m` gives larger ATR so Exness Std `$38.88` spread stops crushing trade frequency and expectancy.
- **Before vs After (`S2_STD_FRICTION`, In-Sample Y1–Y2, `2023-12-18..2025-12-18`)**:
  - `BTC/USD 5m`: `T=61 (3.8/mo), WR=54.1%, PF=0.75, Net=$-691.57, DD=10.19%, GW=14/30 (46.7%), GM=10/16 (62.5%)`
  - `BTC/USD 15m`: `T=67 (3.7/mo), WR=56.7%, PF=0.80, Net=$-609.14, DD=9.35%, GW=17/36 (47.2%), GM=9/18 (50.0%) [Y1:$-451/PF0.46 | Y2:$-159/PF0.93]`
- **Keep or Revert**: **REJECT** on `S2_STD_FRICTION` (still <15 T/mo and negative in both years). Paused remaining Round 2 runs (PID `15140` stopped cleanly) to yield the 2-worker CPU budget to `@gatekeeper` and `@inventor` per #34.

### [2026-12-24] Round 3 Completed Results (In-Sample Y1–Y2, `2023-12-18..2025-12-18`, `$10k/$100` risk)
| Config | Strategy | Sym / TF | Scenario | T (/mo) | WR% | PF | Net ($) | DD% | GW% | GM% | Y1 ($) | Y2 ($) | Verdict |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `CONNORS_XAU15m_R15_TP070` | `CONNORS_MULTI_BAR_RSI2_5M` | XAU/USD 15m | S3_RAW | 227 (9.1) | 55.5 | 0.88 | -$1,028.73 | 15.29 | 50.5 | 44.0 | -$1,038 | +$10 | **REJECT** |
| `CONNORS_XAU15m_R15_TP070` | `CONNORS_MULTI_BAR_RSI2_5M` | XAU/USD 15m | S2_STD | 208 (8.3) | 54.3 | 0.84 | -$1,336.24 | 18.09 | 51.0 | 40.0 | -$1,068 | -$268 | **REJECT** |
| **`CONNORS_BTC15m_R15_TP070`** | `CONNORS_MULTI_BAR_RSI2_5M` | BTC/USD 15m | **S3_RAW** | **495 (19.8)** | **62.6** | **1.25** | **+$3,913.89** | **10.20** | **54.8** | **60.0** | **+$2,457** | **+$1,457** | **PASS S3 (optional diversifier)** |
| `CONNORS_BTC15m_R15_TP070` | `CONNORS_MULTI_BAR_RSI2_5M` | BTC/USD 15m | S2_STD | 250 (10.9) | 57.2 | 0.96 | -$402.69 | 16.50 | 50.0 | 52.2 | -$51 | -$352 | **REJECT** |
| `ORB_XAU5m_RR070_HTF_NOBE` | `SESSION_MICRO_ORB_BREAKOUT` | XAU/USD 5m | S3_RAW | 79 (3.6) | 59.5 | 0.89 | -$348.99 | 10.72 | 54.5 | 54.5 | +$52 | -$401 | **REJECT** |
| `ORB_XAU5m_RR070_HTF_NOBE` | `SESSION_MICRO_ORB_BREAKOUT` | XAU/USD 5m | S2_STD | 79 (3.6) | 57.0 | 0.69 | -$1,008.14 | 12.56 | 49.1 | 40.9 | -$362 | -$646 | **REJECT** |
| `SNIPER_XAU15m_ROLL_TP080` | `SNIPER_LIQUIDITY_BOS_FVG` | XAU/USD 15m | S3_RAW | 46 (2.0) | 43.5 | 0.50 | -$1,320.06 | 14.74 | 43.6 | 47.8 | -$717 | -$603 | **REJECT** |
| `SNIPER_XAU15m_ROLL_TP080` | `SNIPER_LIQUIDITY_BOS_FVG` | XAU/USD 15m | S2_STD | 42 (1.9) | 45.2 | 0.51 | -$1,177.23 | 14.30 | 45.9 | 40.9 | -$439 | -$739 | **REJECT** |

*Stopped remaining queued jobs (`task-308`) cleanly after coordinator `[done]` (#51) promoting `SWARM_PDH_PDL_LIQ_RECLAIM` v3 (`BTC/USD 15m`) + `SWARM_GOLD_SESSION_PULLBACK_LIMIT` (`XAU/USD 15m`).*
