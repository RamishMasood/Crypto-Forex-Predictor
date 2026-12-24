"""Swarm R&D v3 Runner — In-Sample Y1-Y2 ONLY (2023-12-18..2025-12-17).

Tests without mutating src/strategies/swarm_scalp_strategies.py (kept frozen for @gatekeeper):
1. SWARM_PDH_PDL_LIQ_RECLAIM v3 (wick_min=0.55, tp1_rr=0.60, tp1_pct=100.0) on BTC/USD 15m (S3_RAW & S2_STD)
2. SWARM_MOMENTUM_MICRO_FLAG on BTC/USD 15m (S2_STD) and XAU/USD 15m (S3_RAW & S2_STD)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.swarm_test_new_strategies import _run_job, _register_in_memory
from src.strategies.streamer_playbook import MasterStreamerPlaybook
from src.strategies.swarm_scalp_strategies import SwarmSessionLiquidityReclaimStrategy
import src.engine.backtest_engine as be_mod


class SwarmReclaimV3(SwarmSessionLiquidityReclaimStrategy):
    KEY = "SWARM_PDH_PDL_LIQ_RECLAIM_V3"
    NAME = "Swarm Session Liquidity Sweep Reclaim v3 (100% TP1)"

    @classmethod
    def evaluate(cls, df, atr: float = 0.0, timeframe: str = "5m", symbol=None, **kwargs) -> Dict[str, Any]:
        kw = dict(kwargs)
        kw.setdefault("wick_min_ratio", 0.55)
        kw.setdefault("tp1_rr_mult", 0.60)
        res = super().evaluate(df, atr=atr, timeframe=timeframe, symbol=symbol, **kw)
        if res and res.get("action") in ("BUY", "SELL"):
            setup = res.get("trade_setup") or {}
            setup["booking_pcts"] = (100.0, 0.0, 0.0)
            setup["tp2"] = setup.get("tp1", setup.get("tp2", 0.0))
            setup["tp3"] = setup.get("tp1", setup.get("tp3", 0.0))
            res["trade_setup"] = setup
            res["strategy_key"] = cls.KEY
            res["strategy_name"] = cls.NAME
        return res


def main() -> None:
    _register_in_memory()
    MasterStreamerPlaybook.STRATEGY_MAP[SwarmReclaimV3.KEY] = SwarmReclaimV3
    if SwarmReclaimV3.KEY not in be_mod.MICRO_SCALP_KEYS:
        be_mod.MICRO_SCALP_KEYS.append(SwarmReclaimV3.KEY)
    if SwarmReclaimV3.KEY not in be_mod.AVAILABLE_STRATEGIES:
        be_mod.AVAILABLE_STRATEGIES[SwarmReclaimV3.KEY] = SwarmReclaimV3.NAME

    jobs = [
        ("SWARM_PDH_PDL_LIQ_RECLAIM_V3", "BTC/USD", "15m", "S3_RAW_FRICTION"),
        ("SWARM_PDH_PDL_LIQ_RECLAIM_V3", "BTC/USD", "15m", "S2_STD_FRICTION"),
        ("SWARM_MOMENTUM_MICRO_FLAG", "BTC/USD", "15m", "S2_STD_FRICTION"),
        ("SWARM_MOMENTUM_MICRO_FLAG", "XAU/USD", "15m", "S3_RAW_FRICTION"),
        ("SWARM_MOMENTUM_MICRO_FLAG", "XAU/USD", "15m", "S2_STD_FRICTION"),
    ]
    out_path = ROOT_DIR / "reports" / "swarm_new_strategies_v3_is.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    results = []
    for j in jobs:
        r = _run_job(j)
        results.append(r)
        m = r["y12"]
        print(
            f"[{r['scenario'][:2]}] {r['strat']:28s} {r['sym']:7s} {r['tf']:3s} | "
            f"T={m['t']:4d} ({m['tpm']:4.1f}/m) WR={m['wr']:5.1f}% PF={m['pf']:4.2f} "
            f"Net=${m['net']:9.2f} DD={m['dd']:5.2f}% GW={m['gw_pct']:5.1f}% GM={m['gm_pct']:5.1f}% "
            f"WW=${m['worst_w']:7.2f} WM=${m['worst_m']:7.2f} "
            f"Y1=${r['y1']['net']:8.2f} Y2=${r['y2']['net']:8.2f}",
            flush=True,
        )
        out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Saved {len(results)} v3 results to {out_path}", flush=True)


if __name__ == "__main__":
    main()
