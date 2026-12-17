"""
Unit Tests for Standalone News Impact Analyzer & Post-News MT5 Validator
========================================================================
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.analytics.news_impact_analyzer import (
    analyze_event,
    analyze_todays_events,
    build_pre_news_1m_decision,
    classify_event,
    get_impacted_instruments,
    get_pair_volatility_snapshot,
    is_vote_split,
    parse_numeric_value,
    validate_completed_event,
)


class TestNewsImpactAnalyzer(unittest.TestCase):
    def test_polarity_detection_normal_inverted_and_qualitative(self):
        cpi = classify_event("Core CPI m/m", "High")
        self.assertIs(cpi["higher_is_bullish_ccy"], True)
        self.assertEqual(cpi["tier"], 1)

        gdp = classify_event("GDP q/q", "High")
        self.assertIs(gdp["higher_is_bullish_ccy"], True)
        self.assertEqual(gdp["tier"], 1)

        emp = classify_event("Employment Change", "High")
        self.assertIs(emp["higher_is_bullish_ccy"], True)
        self.assertEqual(emp["tier"], 2)

        unemp = classify_event("Unemployment Rate", "High")
        self.assertIs(unemp["higher_is_bullish_ccy"], False)

        claims = classify_event("Initial Jobless Claims", "Medium")
        self.assertIs(claims["higher_is_bullish_ccy"], False)

        summit = classify_event("EU Economic Summit", "Low")
        self.assertIsNone(summit["higher_is_bullish_ccy"])
        self.assertTrue(summit["is_qualitative"])

        boe_sum = classify_event("BOE Monetary Policy Summary", "High")
        self.assertIsNone(boe_sum["higher_is_bullish_ccy"])
        self.assertTrue(boe_sum["is_qualitative"])

    def test_numeric_parsing_variants(self):
        self.assertAlmostEqual(parse_numeric_value("0.3%"), 0.3)
        self.assertAlmostEqual(parse_numeric_value("-15.2K"), -15200.0)
        self.assertAlmostEqual(parse_numeric_value("1.4M"), 1400000.0)
        self.assertAlmostEqual(parse_numeric_value("2.5B"), 2500000000.0)
        self.assertAlmostEqual(parse_numeric_value("-0.5"), -0.5)
        self.assertIsNone(parse_numeric_value("-"))
        self.assertIsNone(parse_numeric_value(None))
        self.assertIsNone(parse_numeric_value(""))

    def test_multi_asset_impact_map_all_major_currencies(self):
        for ccy in ("USD", "GBP", "EUR", "AUD", "NZD", "JPY"):
            insts = get_impacted_instruments(ccy)
            pairs = {i["pair"] for i in insts}
            self.assertIn("XAU/USD", pairs, f"Missing XAU/USD for {ccy}")
            self.assertIn("BTC/USD", pairs, f"Missing BTC/USD for {ccy}")
            self.assertIn("USD/DXY", pairs, f"Missing USD/DXY for {ccy}")
            # At least 1 direct FX pair present
            self.assertTrue(any(i["relevance"] == "Direct" for i in insts))

    def test_expected_move_scaling_with_custom_atr_and_fallback(self):
        ev = {
            "title": "Core CPI m/m",
            "country": "USD",
            "impact": "High",
            "time_utc": "13:30 UTC",
            "time_pkt": "06:30 PM PKT",
            "datetime_utc": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
            "forecast": "0.4%",
            "previous": "0.2%",
            "status": "⏳ UPCOMING",
        }
        custom_res = analyze_event(
            ev,
            atr_fetcher=lambda pair: {"atr15": 20.0, "atr1h": 35.0, "price": 4000.0} if pair == "XAU/USD" else None,
        )
        xau = next(r for r in custom_res["asset_rows"] if r["pair"] == "XAU/USD")
        self.assertEqual(xau["atr_source"], "custom")
        self.assertAlmostEqual(xau["expected_low_abs"], 20.0 * 1.8)
        self.assertAlmostEqual(xau["expected_high_abs"], 20.0 * 3.2)
        self.assertEqual(xau["consensus_bias"], "▼ DOWN")
        self.assertEqual(custom_res["validation"]["status"], "UPCOMING")

        # Fallback when MT5 unavailable
        snap_fb = get_pair_volatility_snapshot("EUR/USD", atr_fetcher=lambda _: None)
        self.assertGreater(snap_fb["atr15"], 0.0)
        self.assertGreater(snap_fb["price"], 0.0)

    def test_post_news_validation_classifications(self):
        ev_dt = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        now_after = ev_dt + timedelta(minutes=35)
        now_before = ev_dt - timedelta(minutes=10)

        # UPCOMING
        v_up = validate_completed_event("k1", "EUR/USD", ev_dt, "UP", 0.0040, now_utc=now_before)
        self.assertEqual(v_up["status"], "UPCOMING")

        def _make_bars(moves):
            bars = []
            for m_off, o, h, l, c in moves:
                bars.append({
                    "time": int((ev_dt + timedelta(minutes=m_off)).timestamp()),
                    "open": o, "high": h, "low": l, "close": c,
                })
            return bars

        # VALIDATED (expected UP, moved +0.0045)
        bars_val = _make_bars([
            (-1, 1.0800, 1.0802, 1.0798, 1.0800),
            (1, 1.0800, 1.0830, 1.0799, 1.0825),
            (15, 1.0825, 1.0842, 1.0820, 1.0838),
            (30, 1.0838, 1.0850, 1.0835, 1.0845),
        ])
        v_ok = validate_completed_event("k2", "EUR/USD", ev_dt, "UP", 0.0040, now_utc=now_after, bars_fetcher=lambda p, d: bars_val)
        self.assertEqual(v_ok["status"], "VALIDATED")
        self.assertIn("✅", v_ok["badge"])

        # MISSED (expected UP, moved -0.0045)
        bars_miss = _make_bars([
            (-1, 1.0800, 1.0802, 1.0798, 1.0800),
            (1, 1.0800, 1.0801, 1.0770, 1.0775),
            (15, 1.0775, 1.0780, 1.0760, 1.0762),
            (30, 1.0762, 1.0765, 1.0750, 1.0755),
        ])
        v_miss = validate_completed_event("k3", "EUR/USD", ev_dt, "UP", 0.0040, now_utc=now_after, bars_fetcher=lambda p, d: bars_miss)
        self.assertEqual(v_miss["status"], "MISSED")
        self.assertIn("❌", v_miss["badge"])

        # WHIPSAW (both +0.0035 and -0.0035 spiked, net flat)
        bars_whip = _make_bars([
            (-1, 1.0800, 1.0802, 1.0798, 1.0800),
            (1, 1.0800, 1.0835, 1.0798, 1.0820),
            (10, 1.0820, 1.0822, 1.0765, 1.0775),
            (30, 1.0775, 1.0805, 1.0770, 1.0802),
        ])
        v_whip = validate_completed_event("k4", "EUR/USD", ev_dt, "UP", 0.0040, now_utc=now_after, bars_fetcher=lambda p, d: bars_whip)
        self.assertEqual(v_whip["status"], "WHIPSAW")
        self.assertIn("🔄", v_whip["badge"])

        # PARTIAL (TWO_WAY event with move)
        v_part = validate_completed_event("k5", "EUR/USD", ev_dt, "TWO_WAY", 0.0040, now_utc=now_after, bars_fetcher=lambda p, d: bars_val)
        self.assertEqual(v_part["status"], "PARTIAL")
        self.assertIn("🟡", v_part["badge"])

    def test_analyze_todays_events_handles_missing_forecasts(self):
        evs = [
            {
                "title": "Official Bank Rate",
                "country": "GBP",
                "impact": "High",
                "time_utc": "12:00 UTC",
                "time_pkt": "05:00 PM PKT",
                "datetime_utc": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                "forecast": "-",
                "previous": "-",
                "status": "⏳ UPCOMING",
            }
        ]
        res = analyze_todays_events(evs, atr_fetcher=lambda p: None)
        self.assertEqual(len(res), 1)
        self.assertIn("Two-Way", res[0]["expected_bias_summary"])
        self.assertIn("XAU", res[0]["affected_pairs_summary"])

    def test_no_five_hour_double_shift_and_plain_english_guide(self):
        ev_utc = {
            "title": "Core CPI m/m",
            "country": "USD",
            "impact": "High",
            "time_utc": "05:00 UTC",
            "time_pkt": "10:00 AM PKT",
            "datetime_utc": "2026-12-17T05:00:00+00:00",
            "forecast": "0.4%",
            "previous": "0.2%",
            "status": "⏳ UPCOMING",
        }
        out = analyze_event(
            ev_utc,
            now_utc=datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc),
            atr_fetcher=lambda p: {"atr15": 10.0, "atr1h": 18.0, "price": 4000.0} if p == "XAU/USD" else None,
        )
        self.assertEqual(out["time_pkt"], "10:00 AM PKT")
        self.assertEqual(out["time_utc"], "05:00 UTC")
        sg = out["playbook"]["simple_guide"]
        self.assertIn("09:45 AM PKT (04:45 UTC)", sg["timing_pkt"]["before_news"])
        self.assertNotIn("04:45 AM PKT", sg["timing_pkt"]["before_news"])
        self.assertIn("$", sg["move_and_levels_plain"])
        self.assertIn("Stop-Loss", sg["move_and_levels_plain"])
        self.assertNotIn("1.5x ATR", sg["move_and_levels_plain"])
        self.assertIn("BIG MOVE EXPECTED", sg["verdict_badge"])
        self.assertIn("Gold (XAU/USD)", sg["which_pairs_matter"])
        self.assertIn("SELL Gold (XAU/USD)", sg["buy_sell_plan"]["if_higher"])
        self.assertIn("BUY Gold (XAU/USD)", sg["buy_sell_plan"]["if_lower"])

        # Also verify non-UTC offset ISO string (-05:00) normalizes strictly once to UTC + PKT
        ev_est = dict(ev_utc, datetime_utc="2026-12-17T00:00:00-05:00")
        out_est = analyze_event(ev_est, now_utc=datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc), atr_fetcher=lambda p: None)
        self.assertEqual(out_est["time_utc"], "05:00 UTC")
        self.assertEqual(out_est["time_pkt"], "10:00 AM PKT")

    def test_vote_split_parsing_forces_choppy_skip(self):
        self.assertTrue(is_vote_split("5-0-4"))
        self.assertTrue(is_vote_split("9-0-0"))
        self.assertIsNone(parse_numeric_value("5-0-4"))
        self.assertIsNone(parse_numeric_value("9-0-0"))

        ev_votes = {
            "title": "MPC Official Bank Rate Votes",
            "country": "GBP",
            "impact": "High",
            "time_utc": "12:00 UTC",
            "time_pkt": "05:00 PM PKT",
            "datetime_utc": "2026-12-17T12:00:00+00:00",
            "forecast": "5-0-4",
            "previous": "9-0-0",
            "status": "⏳ UPCOMING",
        }
        out = analyze_event(
            ev_votes,
            all_events=[ev_votes],
            now_utc=datetime(2026, 12, 17, 11, 59, tzinfo=timezone.utc),
            atr_fetcher=lambda p: None,
            live_fetcher=lambda p: {
                "mt5_connected": True,
                "trend_15m": -1,
                "trend_1h": -1,
                "exhaustion_ratio": 0.6,
                "spread_ratio": 1.0,
            },
        )
        p1 = out["pre_news_1m"]
        self.assertTrue(p1["flags"]["is_vote_split"])
        self.assertEqual(p1["tier"], "SKIP")
        self.assertLessEqual(p1["confidence_pct"], 30)

    def test_simultaneous_high_impact_clash_forces_skip(self):
        base_dt = "2026-12-17T17:00:00+00:00"
        evs = [
            {
                "title": "Official Bank Rate",
                "country": "GBP",
                "impact": "High",
                "time_utc": "17:00 UTC",
                "time_pkt": "10:00 PM PKT",
                "datetime_utc": base_dt,
                "forecast": "4.50%",
                "previous": "4.75%",
            },
            {
                "title": "Monetary Policy Summary",
                "country": "GBP",
                "impact": "High",
                "time_utc": "17:00 UTC",
                "time_pkt": "10:00 PM PKT",
                "datetime_utc": base_dt,
                "forecast": "",
                "previous": "",
            },
            {
                "title": "MPC Official Bank Rate Votes",
                "country": "GBP",
                "impact": "High",
                "time_utc": "17:00 UTC",
                "time_pkt": "10:00 PM PKT",
                "datetime_utc": base_dt,
                "forecast": "5-0-4",
                "previous": "9-0-0",
            },
        ]
        res = analyze_todays_events(
            evs,
            now_utc=datetime(2026, 12, 17, 16, 59, tzinfo=timezone.utc),
            atr_fetcher=lambda p: None,
            live_fetcher=lambda p: {
                "mt5_connected": True,
                "trend_15m": -1,
                "trend_1h": -1,
                "exhaustion_ratio": 0.6,
                "spread_ratio": 1.0,
            },
        )
        p1 = res[0]["pre_news_1m"]
        self.assertTrue(p1["flags"]["simultaneous_clash"])
        self.assertGreaterEqual(p1["flags"]["clash_count"], 3)
        self.assertEqual(p1["tier"], "SKIP")
        self.assertLessEqual(p1["confidence_pct"], 30)

    def test_clean_high_impact_aligned_trend_returns_cautious_go_capped_at_75(self):
        ev = {
            "title": "Core CPI m/m",
            "country": "USD",
            "impact": "High",
            "time_utc": "13:30 UTC",
            "time_pkt": "06:30 PM PKT",
            "datetime_utc": "2026-12-17T13:30:00+00:00",
            "forecast": "0.4%",
            "previous": "0.2%",
        }
        # Hotter USD CPI => BEARISH for XAU/USD (Primary Direct Pair).
        # Both 15m and 1H bearish, coiled range (<0.8x), normal spread (<1.8x) => 25+25+10+15 = 75%
        out = analyze_event(
            ev,
            all_events=[ev],
            now_utc=datetime(2026, 12, 17, 13, 29, tzinfo=timezone.utc),
            atr_fetcher=lambda p: {"atr15": 10.0, "atr1h": 18.0, "price": 4000.0} if p == "XAU/USD" else None,
            live_fetcher=lambda p: {
                "mt5_connected": True,
                "trend_15m": -1,
                "trend_1h": -1,
                "exhaustion_ratio": 0.65,
                "spread_ratio": 1.1,
            },
        )
        p1 = out["pre_news_1m"]
        self.assertEqual(p1["tier"], "GO")
        self.assertEqual(p1["lean_side"], "SELL")
        self.assertGreaterEqual(p1["confidence_pct"], 60)
        self.assertLessEqual(p1["confidence_pct"], 75)
        self.assertEqual(p1["max_confidence_pct"], 75)
        self.assertIn("SELL", p1["t1m_pill"])

    def test_conflicting_trend_or_widened_spread_downgrades_to_wait_or_skip(self):
        ev = {
            "title": "Core CPI m/m",
            "country": "USD",
            "impact": "High",
            "time_utc": "13:30 UTC",
            "time_pkt": "06:30 PM PKT",
            "datetime_utc": "2026-12-17T13:30:00+00:00",
            "forecast": "0.4%",
            "previous": "0.2%",
        }
        # Conflicting live trend (BULLISH XAU while forecast leans SELL XAU)
        out_conflict = analyze_event(
            ev,
            all_events=[ev],
            atr_fetcher=lambda p: None,
            live_fetcher=lambda p: {
                "mt5_connected": True,
                "trend_15m": 1,
                "trend_1h": 1,
                "exhaustion_ratio": 0.70,
                "spread_ratio": 1.0,
            },
        )
        p1_c = out_conflict["pre_news_1m"]
        self.assertTrue(p1_c["flags"]["trend_conflict"])
        self.assertIn(p1_c["tier"], ("WAIT", "SKIP"))
        self.assertLessEqual(p1_c["confidence_pct"], 40)

        # Widened spread (>= 1.8x baseline)
        out_spread = analyze_event(
            ev,
            all_events=[ev],
            atr_fetcher=lambda p: None,
            live_fetcher=lambda p: {
                "mt5_connected": True,
                "trend_15m": -1,
                "trend_1h": -1,
                "exhaustion_ratio": 0.70,
                "spread_ratio": 2.4,
            },
        )
        p1_s = out_spread["pre_news_1m"]
        self.assertTrue(p1_s["flags"]["spread_widened"])
        self.assertIn(p1_s["tier"], ("WAIT", "SKIP"))
        self.assertLessEqual(p1_s["confidence_pct"], 40)

    def test_mt5_disconnected_graceful_fallback_no_crash(self):
        ev = {
            "title": "Retail Sales m/m",
            "country": "USD",
            "impact": "High",
            "time_utc": "13:30 UTC",
            "time_pkt": "06:30 PM PKT",
            "datetime_utc": "2026-12-17T13:30:00+00:00",
            "forecast": "0.6%",
            "previous": "0.2%",
        }
        out = analyze_event(
            ev,
            all_events=[ev],
            atr_fetcher=lambda p: None,
            live_fetcher=lambda p: None,
        )
        p1 = out["pre_news_1m"]
        self.assertIsInstance(p1["confidence_pct"], int)
        self.assertGreaterEqual(p1["confidence_pct"], 0)
        self.assertLessEqual(p1["confidence_pct"], 75)
        self.assertIn(p1["tier"], ("GO", "WAIT", "SKIP"))
        self.assertTrue(len(p1["score_reasons"]) >= 3)


if __name__ == "__main__":
    unittest.main()
