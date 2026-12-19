"""Isolated High-Impact News Release Sniper Audit (2024-2026, BRUTAL News Friction).

Audits all High-Impact historical events in `economic_calendar.py` on cached `1m` / `5m`
MT5 data (`XAU/USD`, `EUR/USD`, `GBP/USD`, `USD/JPY`, `BTC/USD`) with:
  - 4.0x normal spread during release window
  - Extra slippage: $0.50 Gold / $10 BTC / 3.0 pips FX on market/stop fills
  - Compares two isolated sub-modes side-by-side:
      1. NEWS_PRE_T1M_STRADDLE (bracket outside pre-news 15m coil, whipsaw audited!)
      2. NEWS_POST_T1M_PULLBACK_SNIPER (wait T+1..3m displacement >= 2.0x ATR, 45% retrace LIMIT)
"""
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data
from src.data.economic_calendar import EconomicCalendarManager

NORM_SPREAD = {"XAU/USD": 0.12, "EUR/USD": 0.00004, "GBP/USD": 0.00006, "USD/JPY": 0.005, "BTC/USD": 1.50}
NEWS_SLIP = {"XAU/USD": 0.50, "EUR/USD": 0.00030, "GBP/USD": 0.00030, "USD/JPY": 0.030, "BTC/USD": 10.0}


def summarize(pnls, init_bal=10000.0):
    if not pnls:
        return {"t": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0}
    wins = sum(1 for p in pnls if p > 0)
    gp = sum(p for p in pnls if p > 0)
    gl = sum(abs(p) for p in pnls if p < 0)
    eq, pk, max_dd = init_bal, init_bal, 0.0
    for p in pnls:
        eq += p
        if eq > pk:
            pk = eq
        dd = ((pk - eq) / pk * 100.0) if pk > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    return {"t": len(pnls), "wr": round(wins / len(pnls) * 100.0, 1), "pf": round(gp / gl, 2) if gl > 0 else 0.0, "net": round(sum(pnls), 2), "dd": round(max_dd, 2)}


def main():
    ec = EconomicCalendarManager()
    raw_events = ec.fetch_live_calendar() or []
    ev_times = []
    for e in raw_events:
        if isinstance(e, dict) and str(e.get("impact", "")).upper() in ("HIGH", "RED", "3", ""):
            ts_s = e.get("timestamp") or e.get("time") or e.get("datetime") or e.get("date")
            if ts_s:
                try:
                    t = pd.to_datetime(ts_s, utc=True)
                    if "2024-01-01" <= str(t)[:10] <= "2026-12-18":
                        ev_times.append(t)
                except Exception:
                    pass
    ev_times = sorted(set(ev_times))
    print(f"Loaded {len(ev_times)} unique High-Impact news timestamps (2024-2026)", flush=True)

    d0 = datetime(2023, 12, 18, tzinfo=timezone.utc)
    d1 = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
    out = []
    risk_usd = 100.0

    for sym in ("XAU/USD", "EUR/USD", "GBP/USD", "USD/JPY", "BTC/USD"):
        df = load_cached_mt5_data(sym, "1m", date_from=d0, date_to=d1)
        if df is None or len(df) < 1000:
            df = load_cached_mt5_data(sym, "5m", date_from=d0, date_to=d1)
            tf_used = "5m"
        else:
            tf_used = "1m"
        if df is None or len(df) < 1000:
            continue
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        ts_ns = df["timestamp"].astype("int64").to_numpy()
        o, h, l, c = df["open"].to_numpy(float), df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float)
        atr = df["atr"].to_numpy(float) if "atr" in df.columns else (h - l)
        n_sp = NORM_SPREAD[sym] * 4.0  # Brutal 4x news spread
        n_slip = NEWS_SLIP[sym]

        straddle_pnls, pullback_pnls = [], []
        for et in ev_times:
            pos = int(np.searchsorted(ts_ns, int(et.value), side="left"))
            if pos < 20 or pos + 20 >= len(df):
                continue
            pre_atr = max(float(np.median(atr[pos - 15:pos])), n_sp)
            # 1. NEWS_PRE_T1M_STRADDLE (bracket outside pre-15m coil, expiry 5 bars)
            coil_hi = float(np.max(h[pos - 15:pos])) + n_sp
            coil_lo = float(np.min(l[pos - 15:pos])) - n_sp
            sl_d = max(coil_hi - coil_lo, 1.5 * pre_atr)
            tp_d = 1.2 * sl_d
            # Check both triggers for honest whipsaw double-stop!
            for side in ("BUY", "SELL"):
                trig = False
                for j in range(0, 5):
                    if (side == "BUY" and h[pos + j] >= coil_hi) or (side == "SELL" and l[pos + j] <= coil_lo):
                        trig = True
                        ent = (coil_hi + n_slip) if side == "BUY" else (coil_lo - n_slip)
                        sl_p = ent - sl_d if side == "BUY" else ent + sl_d
                        tp_p = ent + tp_d if side == "BUY" else ent - tp_d
                        pnl = 0.0
                        for k in range(j, 15):
                            hit_sl = (l[pos + k] <= sl_p) if side == "BUY" else (h[pos + k] + n_sp >= sl_p)
                            hit_tp = (h[pos + k] >= tp_p) if side == "BUY" else (l[pos + k] + n_sp <= tp_p)
                            if hit_sl:
                                pnl = -risk_usd * (1.0 + n_slip / sl_d)
                                break
                            if hit_tp:
                                pnl = risk_usd * (tp_d / sl_d)
                                break
                        else:
                            mv = (c[pos + 15] - ent) if side == "BUY" else (ent - (c[pos + 15] + n_sp))
                            pnl = risk_usd * (mv / sl_d)
                        straddle_pnls.append(pnl)
                        break

            # 2. NEWS_POST_T1M_PULLBACK_SNIPER (wait T+1..3m displacement >= 2.0x pre_atr, 45% retrace LIMIT)
            for j in range(1, 4):
                body = c[pos + j] - o[pos + j]
                if abs(body) >= 2.0 * pre_atr:
                    side = "BUY" if body > 0 else "SELL"
                    lim_p = c[pos + j] - 0.45 * body
                    sl_p = (o[pos + j] - 0.3 * pre_atr) if side == "BUY" else (o[pos + j] + 0.3 * pre_atr)
                    risk_d = max(abs(lim_p - sl_p), pre_atr)
                    tp_p = lim_p + 1.0 * risk_d if side == "BUY" else lim_p - 1.0 * risk_d
                    filled = False
                    for k in range(j + 1, j + 6):
                        if (side == "BUY" and l[pos + k] + n_sp * 0.5 < lim_p) or (side == "SELL" and h[pos + k] > lim_p):
                            filled = True
                            for m in range(k, min(k + 15, len(df))):
                                hit_sl = (l[pos + m] <= sl_p) if side == "BUY" else (h[pos + m] + n_sp * 0.5 >= sl_p)
                                hit_tp = (h[pos + m] >= tp_p) if side == "BUY" else (l[pos + m] + n_sp * 0.5 <= tp_p)
                                if hit_sl:
                                    pullback_pnls.append(-risk_usd * (1.0 + (n_slip * 0.5) / risk_d))
                                    break
                                if hit_tp:
                                    pullback_pnls.append(risk_usd)
                                    break
                            else:
                                mv = (c[min(k + 15, len(df) - 1)] - lim_p) if side == "BUY" else (lim_p - (c[min(k + 15, len(df) - 1)] + n_sp * 0.5))
                                pullback_pnls.append(risk_usd * (mv / risk_d))
                            break
                    break

        s_str, s_pb = summarize(straddle_pnls), summarize(pullback_pnls)
        rec = {"symbol": sym, "tf": tf_used, "straddle": s_str, "post_pullback": s_pb}
        out.append(rec)
        print(f"NEWS_{sym:7s} ({tf_used}) | STRADDLE: {s_str['t']:3d}T WR={s_str['wr']:4.1f}% PF={s_str['pf']:.2f} ${s_str['net']:8.2f} DD={s_str['dd']:5.1f}% | POST_PB: {s_pb['t']:3d}T WR={s_pb['wr']:4.1f}% PF={s_pb['pf']:.2f} ${s_pb['net']:8.2f} DD={s_pb['dd']:5.1f}%", flush=True)

    with open("reports/sniper_news_audit.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
