# -*- coding: utf-8 -*-
"""Unit tests for drawdown_simulator (stdlib unittest).

Run:  python -m unittest discover -v
"""
import io
import json
import unittest
from contextlib import redirect_stdout
from decimal import Decimal

import drawdown_simulator as ds
from drawdown_simulator import (
    EOD, INTRADAY, STATIC, AccountRules, Trade, compare_models, max_safe_risk,
    parse_sequence, preset_rules, simulate, to_decimal,
)

D = Decimal


def rules(dtype, dd="2000", dll=None, lock=None, start="50000"):
    return AccountRules(start, dd, dtype, dll, lock)


class TestStaticDrawdown(unittest.TestCase):
    def test_floor_never_moves(self):
        res = simulate(rules(STATIC), [Trade(1000, 1), Trade(1000, 2), Trade(1000, 3)])
        self.assertTrue(all(f == D("48000") for f in res.floor_progression))
        self.assertEqual(res.final_floor, D("48000"))

    def test_large_giveback_after_gains_survives(self):
        res = simulate(rules(STATIC), [Trade(1000, 1), Trade(1000, 2), Trade(-3500, 3)])
        self.assertFalse(res.breached)
        self.assertEqual(res.final_balance, D("48500"))
        self.assertEqual(res.remaining_drawdown_buffer, D("500"))

    def test_touching_floor_is_breach(self):
        res = simulate(rules(STATIC), [Trade(-2000)])
        self.assertTrue(res.breached)
        self.assertEqual(res.breach_step, 1)
        self.assertEqual(res.breach_reason, ds.REASON_MAX_DRAWDOWN)

    def test_one_cent_above_floor_survives(self):
        res = simulate(rules(STATIC), [Trade("-1999.99")])
        self.assertFalse(res.breached)
        self.assertEqual(res.remaining_drawdown_buffer, D("0.01"))

    def test_static_ignores_trail_lock(self):
        r = rules(STATIC, lock="50000")
        res = simulate(r, [Trade(5000, 1), Trade(1, 2)])
        self.assertEqual(res.final_floor, D("48000"))


class TestEodTrailing(unittest.TestCase):
    def test_floor_does_not_trail_within_session(self):
        res = simulate(rules(EOD), [Trade(1000), Trade(1000), Trade(-3500)])
        self.assertFalse(res.breached)
        self.assertEqual([s.floor for s in res.steps], [D("48000")] * 3)

    def test_floor_ratchets_on_session_close(self):
        res = simulate(rules(EOD), [Trade(1000, 1), Trade(1000, 2), Trade(-2500, 3)])
        self.assertTrue(res.breached)
        self.assertEqual(res.breach_step, 3)
        self.assertEqual(res.breach_day, 3)
        self.assertEqual(res.floor_progression, [D("48000"), D("48000"), D("49000"), D("50000")])

    def test_final_session_close_updates_floor(self):
        res = simulate(rules(EOD), [Trade(1500, 1)])
        self.assertEqual(res.final_floor, D("49500"))
        self.assertEqual(res.peak_equity, D("51500"))
        self.assertEqual(res.remaining_drawdown_buffer, D("2000"))

    def test_losing_session_does_not_lower_floor(self):
        res = simulate(rules(EOD), [Trade(1000, 1), Trade(-500, 2), Trade(-100, 3)])
        self.assertEqual(res.final_floor, D("49000"))

    def test_trail_lock_caps_floor(self):
        locked = simulate(rules(EOD, lock="50000"), [Trade(5000, 1), Trade(-2500, 2)])
        unlocked = simulate(rules(EOD), [Trade(5000, 1), Trade(-2500, 2)])
        self.assertFalse(locked.breached)
        self.assertEqual(locked.final_floor, D("50000"))
        self.assertTrue(unlocked.breached)

    def test_eod_ignores_unrealized_highs(self):
        res = simulate(rules(EOD), [Trade(500, 1, mfe=1900), Trade(-1000, 1)])
        self.assertFalse(res.breached)
        self.assertEqual(res.steps[0].peak, D("50000"))

    def test_day_gaps_are_allowed(self):
        res = simulate(rules(EOD), [Trade(1000, 1), Trade(200, 5)])
        self.assertEqual(res.steps[1].floor, D("49000"))


class TestIntradayTrailing(unittest.TestCase):
    def test_unrealized_high_raises_floor(self):
        res = simulate(rules(INTRADAY), [Trade(500, 1, mfe=1500), Trade(-1000, 1)])
        self.assertEqual(res.steps[0].peak, D("51500"))
        self.assertEqual(res.steps[0].floor, D("49500"))
        self.assertTrue(res.breached)
        self.assertEqual(res.breach_step, 2)

    def test_conservative_order_mfe_before_mae(self):
        res = simulate(rules(INTRADAY), [Trade(-100, mfe=2500, mae=600)])
        self.assertTrue(res.breached)
        self.assertEqual(res.breach_reason, ds.REASON_MAX_DRAWDOWN)
        self.assertEqual(res.final_balance, D("49400"))  # flattened at the low

    def test_close_high_trails_without_mfe(self):
        res = simulate(rules(INTRADAY), [Trade(800), Trade(700)])
        self.assertEqual(res.final_floor, D("49500"))
        self.assertEqual(res.peak_equity, D("51500"))

    def test_intraday_with_lock(self):
        res = simulate(rules(INTRADAY, lock="50100"), [Trade(4000, mfe=6000)])
        self.assertEqual(res.final_floor, D("50100"))
        self.assertFalse(res.breached)

    def test_peak_keeps_mfe_even_if_close_lower(self):
        res = simulate(rules(INTRADAY), [Trade(100, mfe=900)])
        self.assertEqual(res.peak_equity, D("50900"))
        self.assertEqual(res.final_balance, D("50100"))
        self.assertEqual(res.max_drawdown_from_peak, D("800"))

    def test_floor_progression_monotonic(self):
        seq = parse_sequence("300:800:100,-200;900,-400:0:700;250")
        res = simulate(rules(INTRADAY), seq)
        prog = res.floor_progression
        self.assertTrue(all(a <= b for a, b in zip(prog, prog[1:])))
        self.assertEqual(len(prog), len(res.steps) + 1)


class TestDailyLossLimit(unittest.TestCase):
    def test_cumulative_session_loss_breaches(self):
        res = simulate(rules(EOD, dll="1000"), [Trade(-600), Trade(-400)])
        self.assertTrue(res.breached)
        self.assertEqual(res.breach_reason, ds.REASON_DAILY_LOSS)
        self.assertEqual(res.breach_step, 2)

    def test_limit_resets_each_session(self):
        res = simulate(rules(EOD, dll="1000"), [Trade(-600, 1), Trade(-400, 2)])
        self.assertFalse(res.breached)

    def test_excursion_breaches_daily_limit(self):
        res = simulate(rules(STATIC, dll="1000"), [Trade(0, mae=1000)])
        self.assertTrue(res.breached)
        self.assertEqual(res.breach_reason, ds.REASON_DAILY_LOSS)

    def test_daily_floor_anchored_to_session_start(self):
        res = simulate(rules(STATIC, dll="1000"), [Trade(2000, 1), Trade(-999, 2)])
        self.assertFalse(res.breached)
        self.assertEqual(res.steps[1].daily_floor, D("51000"))
        self.assertEqual(res.steps[1].daily_buffer, D("1"))

    def test_max_drawdown_reason_wins_when_both_hit(self):
        res = simulate(rules(STATIC, dll="2500"), [Trade(-2000)])
        self.assertEqual(res.breach_reason, ds.REASON_MAX_DRAWDOWN)

    def test_remaining_buffer_capped_by_dll(self):
        res = simulate(rules(STATIC, dll="1000"), [])
        self.assertEqual(res.remaining_drawdown_buffer, D("2000"))
        self.assertEqual(res.remaining_buffer, D("1000"))

    def test_simulation_stops_after_breach(self):
        res = simulate(rules(STATIC, dll="500"), [Trade(-500), Trade(10000), Trade(10000)])
        self.assertEqual(len(res.steps), 1)
        self.assertEqual(res.remaining_buffer, D("0"))


class TestMaxSafeRisk(unittest.TestCase):
    def test_exact_multiple_subtracts_one_tick(self):
        rb = max_safe_risk("2000", "12.50")
        self.assertEqual(rb.ticks, 159)
        self.assertEqual(rb.dollars_per_trade, D("1987.50"))

    def test_non_multiple(self):
        self.assertEqual(max_safe_risk("2001", "12.50").ticks, 160)

    def test_split_across_losses(self):
        rb = max_safe_risk("2000", "12.50", losses_to_survive=3)
        self.assertEqual(rb.ticks, 53)
        self.assertEqual(rb.dollars_per_trade, D("662.50"))
        self.assertLess(rb.dollars_per_trade * 3, D("2000"))

    def test_multiple_contracts(self):
        rb = max_safe_risk("2000", "12.50", contracts=2)
        self.assertEqual(rb.ticks, 79)
        self.assertEqual(rb.dollars_per_trade, D("1975.00"))
        self.assertEqual(rb.dollars_per_contract, D("987.50"))

    def test_costs_reduce_budget(self):
        self.assertEqual(max_safe_risk("1000", "12.50", cost_per_contract="4.50").ticks, 79)

    def test_zero_or_tiny_buffer(self):
        self.assertEqual(max_safe_risk("0", "12.50").ticks, 0)
        self.assertEqual(max_safe_risk("10", "12.50").ticks, 0)
        self.assertEqual(max_safe_risk("5", "12.50", cost_per_contract="6").ticks, 0)

    def test_micro_contract(self):
        rb = max_safe_risk("1000", ds.TICK_VALUES["MNQ"])
        self.assertEqual(rb.ticks, 1999)
        self.assertEqual(rb.dollars_per_trade, D("999.50"))

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            max_safe_risk("1000", "0")
        with self.assertRaises(ValueError):
            max_safe_risk("1000", "12.5", contracts=0)
        with self.assertRaises(ValueError):
            max_safe_risk("1000", "12.5", losses_to_survive=True)


class TestPrecision(unittest.TestCase):
    def test_decimal_has_no_float_drift(self):
        res = simulate(rules(STATIC), [Trade("0.1"), Trade("0.2")])
        self.assertEqual(res.final_balance, D("50000.3"))

    def test_float_input_converted_via_repr(self):
        self.assertEqual(to_decimal(0.1), D("0.1"))
        res = simulate(rules(STATIC), [0.1, 0.2])
        self.assertEqual(res.final_balance, D("50000.3"))

    def test_string_cleanup(self):
        self.assertEqual(to_decimal(" $1,250.75 "), D("1250.75"))

    def test_many_small_trades_exact(self):
        res = simulate(rules(INTRADAY), [Trade("0.01")] * 10000)
        self.assertEqual(res.final_balance, D("50100.00"))
        self.assertEqual(res.final_floor, D("48100.00"))


class TestValidationAndEdges(unittest.TestCase):
    def test_bad_rules(self):
        with self.assertRaises(ValueError):
            AccountRules("50000", "0")
        with self.assertRaises(ValueError):
            AccountRules("50000", "60000")
        with self.assertRaises(ValueError):
            AccountRules("50000", "2000", "weekly")
        with self.assertRaises(ValueError):
            AccountRules("50000", "2000", EOD, daily_loss_limit="-1")
        with self.assertRaises(ValueError):
            AccountRules("50000", "2000", EOD, trail_lock="47000")
        with self.assertRaises(ValueError):
            AccountRules("50000", "nan")

    def test_bad_trades(self):
        with self.assertRaises(ValueError):
            Trade(100, mae=-5)
        with self.assertRaises(ValueError):
            Trade(100, day=0)
        with self.assertRaises(TypeError):
            Trade(True)
        with self.assertRaises(ValueError):
            Trade("abc")

    def test_days_must_not_go_backwards(self):
        with self.assertRaises(ValueError):
            simulate(rules(EOD), [Trade(100, 2), Trade(100, 1)])

    def test_empty_sequence(self):
        res = simulate(rules(INTRADAY), [])
        self.assertFalse(res.breached)
        self.assertEqual(res.final_balance, D("50000"))
        self.assertEqual(res.floor_progression, [D("48000")])

    def test_type_is_case_insensitive(self):
        self.assertEqual(AccountRules("50000", "2000", " Intraday ").drawdown_type, INTRADAY)


class TestExtremeInputs(unittest.TestCase):
    def test_negative_cost_rejected(self):
        for c in ("-0.01", -1, "-4.5"):
            with self.assertRaises(ValueError):
                max_safe_risk("1000", "12.50", cost_per_contract=c)

    def test_non_finite_rejected(self):
        for bad in (float("inf"), float("-inf"), float("nan"), "Infinity", "-Infinity", "NaN", D("Infinity")):
            with self.assertRaises(ValueError):
                to_decimal(bad)
            with self.assertRaises(ValueError):
                max_safe_risk(bad, "12.50")
            with self.assertRaises(ValueError):
                Trade(bad)

    def test_huge_rejected(self):
        for bad in ("1000000000001", 1e13, 10**13, "-1e13"):
            with self.assertRaises(ValueError):
                to_decimal(bad)
        with self.assertRaises(ValueError):
            AccountRules("1e13", "2000")
        with self.assertRaises(ValueError):
            max_safe_risk("1000", "12.50", cost_per_contract="1e13")
        with self.assertRaises(ValueError):
            Trade("1e13")

    def test_boundary_accepted(self):
        self.assertEqual(to_decimal("1000000000000"), D("1000000000000"))


class TestHelpersAndOutput(unittest.TestCase):
    def test_parse_sequence(self):
        seq = parse_sequence("500,-200;300:450:100\n\n-50")
        self.assertEqual([t.day for t in seq], [1, 1, 2, 3])
        self.assertEqual(seq[2].mfe, D("450"))
        self.assertEqual(seq[2].mae, D("100"))
        with self.assertRaises(ValueError):
            parse_sequence("1:2:3:4")

    def test_compare_models_ordering(self):
        seq = [Trade(500, 1, mfe=1500), Trade(-1000, 1)]
        out = compare_models("50000", "2000", seq)
        self.assertEqual(set(out), {STATIC, EOD, INTRADAY})
        self.assertTrue(out[INTRADAY].breached)
        self.assertFalse(out[EOD].breached)
        self.assertFalse(out[STATIC].breached)

    def test_presets(self):
        r = preset_rules("100k", INTRADAY)
        self.assertEqual(r.initial_floor, D("97000"))
        self.assertEqual(r.daily_loss_limit, D("2000"))
        self.assertEqual(preset_rules("150K").max_drawdown, D("4500"))
        with self.assertRaises(KeyError):
            preset_rules("75K")

    def test_to_dict_is_json_serializable(self):
        res = simulate(preset_rules("50K"), parse_sequence("400,-100;250"))
        data = json.loads(json.dumps(res.to_dict(), ensure_ascii=False))
        self.assertEqual(data["final_balance"], "50550")
        self.assertEqual(len(data["steps"]), 3)
        self.assertIn("disclaimer_he", data)

    def test_disclaimers_exact(self):
        self.assertEqual(
            ds.DISCLAIMER_EN,
            "Educational & analytical math tool only — not investment advice, "
            "investment marketing, or portfolio management.",
        )
        self.assertEqual(
            ds.DISCLAIMER_HE,
            "כלי חישוב לימודי ואנליטי בלבד — אינו מהווה ייעוץ השקעות, שיווק השקעות או ניהול תיקי השקעות.",
        )

    def test_cli_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ds.main(["--preset", "50K", "--type", "compare", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(set(payload), {STATIC, EOD, INTRADAY})
        self.assertIn("max_safe_risk", payload[EOD])

    def test_cli_text(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ds.main(["--preset", "150K", "--type", "intraday", "--sequence", "1000,-500"])
        self.assertEqual(code, 0)
        self.assertIn("INTRADAY", buf.getvalue())
        self.assertIn(ds.DISCLAIMER_EN, buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
