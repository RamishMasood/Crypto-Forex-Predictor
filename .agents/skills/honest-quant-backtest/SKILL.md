---
name: honest-quant-backtest
description: >-
  Use when researching, mining, ML-training, or validating trading strategies
  on MT5 historical bars or ticks in Crypto-Forex-Predictor to prevent lookahead
  bias, data-snooping, rollover mirages, and disk exhaustion.
---

# Honest Quant Backtest & Validation Runbook

## Mandatory Checklist
1. **Preflight Safety**: Verify `C:` free space (`>= 1.5 GB`) and free RAM; run Python with `-B` (`C:\Python311\python.exe -B`). Never call `mt5.order_send`/`order_check`.
2. **Strict Data Split**: Separate In-Sample (`IS`), calibration/threshold (with 24h embargo for ML), and completely blind Out-of-Sample (`OOS`). Never select pairs, thresholds, or features on OOS.
3. **Zero-Lookahead Execution**:
   - `MARKET` enters at bar `i+1` Open (`+spread` BUY, Bid SELL); exits start bar `i+1`.
   - `LIMIT` fills starting `i+1` (`low+spread <= lim` BUY, `high >= lim` SELL); SL-only check on fill bar `j`.
   - `worst_case_sl_first=True`, `SL >= 6x spread` guard (also test `SL >= 12x spread` on low-volatility 2021–2023 `15m` Gold/FX regimes), report **Gross PF** (mid/0-fee), **Std PF** (`$0` comm), and **Raw PF** (`$5/lot` FX/Crypto, `$7/lot` metals + SL slippage).
4. **Anti-Overfitting & Mirage Checks**:
   - For ML: run a **shuffled-label sanity test** (`AUC ~ 0.50`) and check monotonic probability bins + Hanley-McNeil `z`/`p`.
   - For pattern/TOD mining: apply Benjamini-Hochberg FDR on IS and report blind OOS decay.
   - Flag any strategy with high `20:00-23:00 UTC` rollover share or tiny `< 0.5R` TP (always print breakeven WR).
   - Always report **`PF_r`** alongside `PF_usd`, `%` of trades floored at broker `0.01` min lot (and `%` exceeding target risk), and **real MTM DD %** (not only closed DD) before approving presets on small accounts (`<= $1,000`).
5. **Production & Real-Tick Gate**:
   - Verify survivors over `>= 2 years` on `MT5BacktestEngine` (`skip_state_save=True`, no-op `save_results`) plus `91-day` real MT5 Bid/Ask tick replay (`0` `BarWin -> TickLoss` phantom flips).
   - Trace `>= 3` winning trades bar-by-bar before recommending production integration.
   - Log any production strategy changes in `docs/STRATEGY_IMPROVEMENT_JOURNAL.md` and run `unittest` + `ast.parse`.
