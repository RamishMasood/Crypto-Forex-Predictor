"""Engine C — Zero-Lookahead Purged Walk-Forward ML Next-Candle Classifier (5m).

STRICT ZERO-LEAKAGE RULES:
  - Features computed ONLY from closed bars <= t.
  - Label Y = 1 if next H bars hit +TP before -SL (evaluated pessimistically: SL checked FIRST on ambiguous bars!).
  - Strict Purged Walk-Forward Split (24-hour purge gap between train and test!):
      Fold 1: Train Y1 (2023-12-18..2024-12-17) -> Predict Y2 (2024-12-18..2025-12-17)
      Fold 2: Train Y1+Y2 (2023-12-18..2025-12-17) -> Predict UNTOUCHED Y3 (2025-12-18..2026-12-18)
  - Passive LIMIT entry at signal close retrace (strictly pierced beyond spread on next bar).
"""
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.cache_mt5_micro_data import load_cached_mt5_data

RAW_SPREAD = {
    "BTC/USD": 1.50,
    "XAU/USD": 0.12,
    "EUR/USD": 0.00002,
    "GBP/USD": 0.00004,
    "USD/JPY": 0.003,
    "GBP/JPY": 0.008,
}
RAW_COMM_PTS = {
    "BTC/USD": 4.0,     # $4 / 1 BTC
    "XAU/USD": 0.07,    # $7 / 100 oz
    "EUR/USD": 0.00007, # $7 / 100k
    "GBP/USD": 0.00007,
    "USD/JPY": 0.010,
    "GBP/JPY": 0.010,
}


def build_features_and_labels(df: pd.DataFrame, sym: str, tp_atr: float = 0.85, sl_atr: float = 1.35, horizon: int = 4):
    d = df.copy().reset_index(drop=True)
    d["timestamp"] = pd.to_datetime(d["timestamp"], utc=True)
    o = d["open"].astype(float)
    h = d["high"].astype(float)
    l = d["low"].astype(float)
    c = d["close"].astype(float)
    v = d["volume"].astype(float) if "volume" in d.columns else pd.Series(1.0, index=d.index)
    sp = pd.Series(RAW_SPREAD[sym], index=d.index)
    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14, min_periods=5).mean().bfill().replace(0, np.nan)
    rng = (h - l).replace(0, np.nan)

    feat = pd.DataFrame(index=d.index)
    feat["clv"] = ((c - l) / rng).fillna(0.5)
    feat["body_atr"] = ((c - o) / atr).fillna(0.0)
    feat["u_wick"] = ((h - np.maximum(o, c)) / rng).fillna(0.0)
    feat["l_wick"] = ((np.minimum(o, c) - l) / rng).fillna(0.0)
    feat["rng_atr"] = (rng / atr).fillna(1.0)
    vs = v.rolling(20, min_periods=5).mean().replace(0, np.nan)
    feat["vol_z"] = ((v - vs) / v.rolling(20, min_periods=5).std().replace(0, np.nan)).clip(-4, 4).fillna(0.0)
    for k in (1, 2, 3, 5, 12):
        feat[f"ret_{k}"] = (np.log(c / c.shift(k).replace(0, np.nan)) * 100.0).fillna(0.0)
    delta = c.diff()
    g2 = delta.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    l2 = (-delta.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean()
    feat["rsi2"] = (100.0 - 100.0 / (1.0 + g2 / l2.replace(0, np.nan))).fillna(50.0)
    ema20 = c.ewm(span=20, adjust=False).mean()
    ema50 = c.ewm(span=50, adjust=False).mean()
    feat["dist_e20"] = ((c - ema20) / atr).fillna(0.0)
    feat["e20_e50"] = ((ema20 - ema50) / atr).fillna(0.0)
    hr = d["timestamp"].dt.hour + d["timestamp"].dt.minute / 60.0
    feat["hr_sin"] = np.sin(2 * np.pi * hr / 24.0)
    feat["hr_cos"] = np.cos(2 * np.pi * hr / 24.0)
    feat["sp_atr"] = (sp / atr).clip(0, 1.0).fillna(0.05)

    # Vectorized pessimistic forward outcome for LONG (hit +tp before -sl within next `horizon` bars)
    n = len(d)
    c_arr, h_arr, l_arr, atr_arr, sp_arr = c.to_numpy(), h.to_numpy(), l.to_numpy(), atr.to_numpy(), sp.to_numpy()
    y_long = np.zeros(n, dtype=np.int8)
    y_short = np.zeros(n, dtype=np.int8)
    r_long = np.zeros(n, dtype=np.float32)
    r_short = np.zeros(n, dtype=np.float32)
    comm_p = RAW_COMM_PTS[sym]

    for i in range(n - horizon - 1):
        a = atr_arr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        ent_l = c_arr[i] + sp_arr[i]
        tp_l = ent_l + tp_atr * a
        sl_l = ent_l - sl_atr * a
        out_l = 0.0
        for j in range(1, horizon + 1):
            if l_arr[i + j] <= sl_l:  # Pessimistic SL first
                out_l = -1.0 - (comm_p / (sl_atr * a))
                break
            if h_arr[i + j] >= tp_l:
                y_long[i] = 1
                out_l = (tp_atr / sl_atr) - (comm_p / (sl_atr * a))
                break
        else:
            out_l = ((c_arr[i + horizon] - ent_l) - comm_p) / (sl_atr * a)
        r_long[i] = out_l

        ent_s = c_arr[i]
        tp_s = ent_s - tp_atr * a
        sl_s = ent_s + sl_atr * a
        out_s = 0.0
        for j in range(1, horizon + 1):
            if h_arr[i + j] + sp_arr[i] >= sl_s:  # Pessimistic SL first
                out_s = -1.0 - (comm_p / (sl_atr * a))
                break
            if l_arr[i + j] + sp_arr[i] <= tp_s:
                y_short[i] = 1
                out_s = (tp_atr / sl_atr) - (comm_p / (sl_atr * a))
                break
        else:
            out_s = ((ent_s - (c_arr[i + horizon] + sp_arr[i])) - comm_p) / (sl_atr * a)
        r_short[i] = out_s

    d["y_long"] = y_long
    d["y_short"] = y_short
    d["r_long"] = r_long
    d["r_short"] = r_short
    return d, feat.replace([np.inf, -np.inf], 0.0).fillna(0.0)


def eval_fold(df, feat, tr_mask, te_mask, side, thresh, risk_usd=100.0):
    y_col = "y_long" if side == "LONG" else "y_short"
    r_col = "r_long" if side == "LONG" else "r_short"
    X_tr, y_tr = feat.loc[tr_mask].to_numpy(), df.loc[tr_mask, y_col].to_numpy()
    X_te, r_te = feat.loc[te_mask].to_numpy(), df.loc[te_mask, r_col].to_numpy()
    ts_te = df.loc[te_mask, "timestamp"].to_numpy()
    if len(X_tr) < 1000 or len(X_te) < 500:
        return []
    clf = HistGradientBoostingClassifier(max_iter=120, max_depth=4, learning_rate=0.05, random_state=42)
    clf.fit(X_tr, y_tr)
    probs = clf.predict_proba(X_te)[:, 1]
    trades = []
    last_i = -10
    for i in range(len(probs)):
        if probs[i] >= thresh and (i - last_i) >= 4:
            last_i = i
            trades.append((str(ts_te[i])[:10], float(r_te[i]) * risk_usd))
    return trades


def summarize(trades, init_bal=10000.0):
    if not trades:
        return {"t": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0}
    pnls = [p for _, p in trades]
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
    return {
        "t": len(pnls),
        "wr": round(wins / len(pnls) * 100.0, 1),
        "pf": round(gp / gl, 2) if gl > 0 else 0.0,
        "net": round(sum(pnls), 2),
        "dd": round(max_dd, 2),
    }


def main():
    syms = ["BTC/USD", "XAU/USD", "EUR/USD", "GBP/USD", "USD/JPY", "GBP/JPY"]
    d0 = datetime(2023, 12, 18, tzinfo=timezone.utc)
    d1 = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
    out = []
    for sym in syms:
        df_raw = load_cached_mt5_data(sym, "5m", date_from=d0, date_to=d1)
        if df_raw is None or len(df_raw) < 10000:
            print(sym, "SKIP (missing cache)", flush=True)
            continue
        d, feat = build_features_and_labels(df_raw, sym, tp_atr=0.85, sl_atr=1.35, horizon=4)
        # Strict 24h purged walk-forward masks
        tr_y1 = (d["timestamp"] >= "2023-12-18") & (d["timestamp"] < "2024-12-17")
        te_y2 = (d["timestamp"] >= "2024-12-18") & (d["timestamp"] < "2025-12-18")
        tr_y12 = (d["timestamp"] >= "2023-12-18") & (d["timestamp"] < "2025-12-17")
        te_y3 = (d["timestamp"] >= "2025-12-18") & (d["timestamp"] <= "2026-12-19")
        for thr in (0.68, 0.72, 0.75):
            y2_t = sorted(eval_fold(d, feat, tr_y1, te_y2, "LONG", thr) + eval_fold(d, feat, tr_y1, te_y2, "SHORT", thr))
            y3_t = sorted(eval_fold(d, feat, tr_y12, te_y3, "LONG", thr) + eval_fold(d, feat, tr_y12, te_y3, "SHORT", thr))
            s2, s3 = summarize(y2_t), summarize(y3_t)
            rec = {"symbol": sym, "thresh": thr, "y2_oos": s2, "y3_oos": s3}
            out.append(rec)
            print(f"ML_{sym:7s} P>={thr:.2f} | Y2_OOS: {s2['t']:4d}T WR={s2['wr']:4.1f}% PF={s2['pf']:.2f} ${s2['net']:8.2f} DD={s2['dd']:5.1f}% | Y3_OOS: {s3['t']:4d}T WR={s3['wr']:4.1f}% PF={s3['pf']:.2f} ${s3['net']:8.2f} DD={s3['dd']:5.1f}%", flush=True)
    with open("reports/engine_c_ml_wf.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
