---
trigger: always_on
description: Critical trading geometry, UI stability, and learning journal rules for the Crypto Forex Predictor project.
---

# Project Trading & UI Architecture Rules

## 1. User Communication
- Communicate flexibly in English or Roman Urdu based on user preference and context.

## 2. Risk & Target Geometry (src/engine/risk_manager.py)
- **Golden SL Geometry**: Base SL is kept strictly at `1.80 * ATR` (with structural swing buffer of `0.20 * ATR`, min SL floor `1.50 * ATR`) per user mandate to prevent market noise wicks from hunting stops.
- **Precision TP1 Scalp Bank**: TP1 is calibrated to `0.55 * ATR` (raised from 0.38 ATR) to bank +45% higher cash profit on initial target hits and immediately trigger Auto-Breakeven, neutralizing the loss-to-win asymmetry while maintaining high 90%+ accuracy.
- **Mandatory 1:1+ Runner Geometry**:
  - TP2 must be at least `1.15 * risk_distance` (1:1+ Risk:Reward, effectively `2.07 * ATR`).
  - TP3 must be `2.20 * risk_distance` (macro expansion runner, effectively `3.96 * ATR`).
  - Never tie TP2 or TP3 to scalp TP1 multiples (e.g. `1.65 * tp1_dist`).
- **Capital Risk Control**: Dollar risk is strictly controlled via Batch Lot Size (e.g. `0.03` lots) and Max Dollar Risk Cap (`max_dollar_risk`), never by suffocating stop loss breathing room.

## 3. Streamlit Fragment Stability (app.py)
- Inside `@st.fragment` with periodic reruns (`run_every=N`), never render variable loops of native widgets (`st.container`, `st.columns`, `st.button`) directly in the fragment root when list count can change dynamically.
- Always render dynamic list collections (open positions, batch ledger) as single atomic HTML table/card blocks (`render_html(...)`), and provide fixed-count action bars (selectbox + buttons) to prevent Protobuf `'setIn'` index delta desynchronization (`Bad message format: Bad 'setIn' index X`).

## 4. Closed-Loop Trade Learning Journal
- The trade learning journal (`.trade_learning_journal.json`) must actively feed lessons back into the `AutonomousTraderEngine` to adaptively adjust win-probability filters and buffers for symbols with recent losses.

## 5. Master Strategy Improvement Journal (`docs/STRATEGY_IMPROVEMENT_JOURNAL.md`)
- Before altering or modifying any strategy code in `src/strategies/`, always consult [`docs/STRATEGY_IMPROVEMENT_JOURNAL.md`](file:///c:/Users/FATTANI%20COMPUTRS/Desktop/Crypto-Forex-Predictor/docs/STRATEGY_IMPROVEMENT_JOURNAL.md).
- **Mandatory Update Logging**: Whenever any strategy is improved, tuned, or updated, you MUST immediately log the change in `docs/STRATEGY_IMPROVEMENT_JOURNAL.md` with the date, problem/root cause, technical fix implemented, and expected outcome.
- Never regress or remove past optimizations (timeframe noise pruning, session killzones, EMA fanning, ADX thresholds, signal bar completion) that were added to eliminate historical losses.

## 6. Zero-Lookahead Backtest & Live Execution Parity
- **No Same-Bar Limit TP Lookahead**: In OHLC backtests, a `PENDING_LIMIT` order that fills on bar `j` must NEVER trigger `TP1`/`TP2`/`TP3` on bar `j`; evaluate conservative `SL` breach only on bar `j`, and begin normal `SL`/`TP` monitoring on bar `j+1`.
- **Bid/Ask Realism**: `BUY` limit fills require `low + spread <= limit` (exits on `Bid`). `SELL` exits require Ask (`high + spread >= sl`, `low + spread <= tp`). Always audit `20:00-23:00 UTC` NY rollover exposure before trusting high-PF spread/mean-reversion/TOD results.
- **Timestamp-Based Closed Bars & Freshness (Live)**: Never use blind `iloc[:-1]` on live feeds. Drop tail bar(s) strictly while `(bar_open_utc + bar_minutes) > now_utc`, enforce once-per-closed-bar deduplication, and restrict `MARKET` entries to a fresh-close window (e.g., `0..120s` for `15m`) for `open[i+1]` parity.
- **Restart-Safe MT5 Timers**: Pending `LIMIT` TTL cancellations must read `order.time_setup`; open-position max-hold time-stops must read `pos.time` (falling back to `executed_at` only if unavailable).

## 7. UI Preset Editability Contract (app.py & preset_loader.py)
- **Preset = Pre-Fill, Never a Lock**: Selecting a preset populates controls once and preserves `preset_id`; never disable controls solely because a preset is active, and never overwrite user edits on Streamlit reruns.
- **Untouched = Parity; Edited = Effective**: Engines preserve verified defaults only when a control matches its preset default; editing `Active Trading Sessions`, `Order Execution Mode` (`NATIVE`/`MARKET`/`LIMIT`), `Loose Breakeven`, `Smart Solution`, `Economic News Guard`, `SL/TP` multipliers, or `TP1/TP2/TP3 Close %` must override hardcoded strategy defaults.
- **Fixed Lot Override & Dynamic % Transparency**: Expose `Dynamic % Risk Sizing` and `Risk % / Trade` visibly in both tabs; editing EITHER `Batch Lot Size` OR `Max Risk Cap ($ USD)` must clear ALL dynamic-sizing keys together (`use_dynamic_risk_sizing=False`, `dynamic_risk_pct=0.0`, `risk_pct_by_strategy={}`) and never let stale `dynamic_risk_pct > 0` override `use_dynamic_risk_sizing=False`. Editing `Risk % / Trade` while Dynamic is `ON` must update `dynamic_risk_pct`, `risk_pct`, `micro_risk_pct`, and `risk_pct_by_strategy` together.

## 8. Local MT5 Disk, RAM & Live-State Safety
- Never modify `.autonomous_trader_settings.json` / `.backtest_engine_*.json` or call `mt5.order_send` / `order_check` during read-only research/audits.
- Check `C:` free space and free RAM before launching MT5/backtest workers; never pull unseen `.hcc` symbols or call `copy_ticks_range` outside the cached tick window (`2026-09-22..2026-12-22`) without explicit approval. When free RAM is `< 1.0 GB`, run heavy Python processes strictly sequentially (one worker at a time) with `gc.collect()`.
- Run heavy research scripts with `C:\Python311\python.exe -B`, sequential per-symbol processing + `gc.collect()`, and compact JSON outputs (`< 200 KB`).
