"""Server-side logic functions and operators: values REDCap itself gives (see redcap_vectors.json) where an obvious port would raise or guess,
and the places where the evaluator must decline instead of deciding."""

import math
import unittest

from redcap_display.logic import (
    InvalidClock,
    LogicFieldRef,
    evaluate_calculation,
    evaluate_condition,
    evaluate_logic,
    evaluate_value,
    parse_logic,
)


class Lookup:
    """A lookup over a dict (a name missing from it is unknown); ``today``, ``now`` and ``date_order`` are given only when asked for."""

    def __init__(self, values=None, today=None, now=None, orders=None):
        self.values = values or {}
        self._today = today
        self._now = now
        self._orders = orders
        if now is not None or today is not None:
            self.today = lambda: self._today
        if now is not None:
            self.now = lambda: self._now
        if orders is not None:
            self.date_order = lambda ref: self._orders.get(ref.name, "")

    def field(self, ref: LogicFieldRef):
        return self.values.get(ref.name)

    def smart(self, name):
        return None


def calculate(text, values=None, **clock):
    return evaluate_calculation(text, Lookup(values, **clock))[0]


def condition(text, values=None, **clock):
    return evaluate_condition(text, Lookup(values, **clock)).result


def value_of(text, values=None, **clock):
    return evaluate_logic(parse_logic(text), Lookup(values, **clock)).value


class ExceptionalResults(unittest.TestCase):
    """what raised in Python is what PHP gives (NaN, INF) or what REDCap reads as false."""

    def test_log_with_an_unusable_base(self):
        for text in ("log(5,1)", "log(0)", "log(-1)", "log([blank])"):
            self.assertTrue(math.isnan(value_of(text, {"blank": ""})), text)
            self.assertEqual(calculate(text, {"blank": ""}), "", text)
            self.assertTrue(condition(text, {"blank": ""}), text)
        self.assertIs(value_of("log([a],0)", {"a": "5"}), False)   # base 0: a ValueError in PHP
        self.assertFalse(condition("log([a],0) > 0", {"a": "5"}))

    def test_exponential_overflows_to_infinity(self):
        self.assertEqual(calculate("exponential(1000)"), "INF")
        self.assertEqual(calculate("exponential(710)"), "INF")
        self.assertEqual(value_of("exponential(-1000)"), 0)
        self.assertTrue(condition("exponential(1000) > 1"))

    def test_rounding_to_many_places_is_the_value(self):
        self.assertEqual(calculate("round([n],30)", {"n": "3.5"}), "3.5")
        self.assertEqual(calculate("round(123456789,20)"), "123456789")
        self.assertEqual(calculate("round([n],-400)", {"n": "3.5"}), "0")
        self.assertEqual(calculate("roundup([n],30)", {"n": "3.5"}), "3.5")
        self.assertEqual(calculate("rounddown([n],30)", {"n": "3.5"}), "3.5")
        for name in ("roundup", "rounddown"):
            self.assertEqual(calculate("%s([n],-400)" % name, {"n": "3.5"}), "")   # NaN

    def test_power_overflow_and_domain(self):
        for text in ("([a])^(1000)", "(10)^(400)", "pow(10,400)", "(0)^(-1)"):
            self.assertEqual(calculate(text, {"a": "5"}), "INF", text)
        self.assertEqual(calculate("(-8)^(0.5)"), "")
        self.assertTrue(math.isnan(value_of("([blank])^(-1)", {"blank": ""})))
        self.assertTrue(math.isnan(value_of("mod([a],0)", {"a": "5"})))

    def test_pow_with_one_argument_and_sqrt_of_a_blank_are_false(self):
        self.assertIs(value_of("pow([a])", {"a": "5"}), False)
        self.assertIs(value_of("sqrt([blank])", {"blank": ""}), False)

    def test_times_with_a_suffix_read_as_php_reads_them(self):
        self.assertEqual(value_of("datediff('8:30am','9:30am','h')"), 1)
        self.assertEqual(value_of("datediff('8:30am','10:00','m')"), 90)
        self.assertEqual(value_of("datediff('08:30','8:30am','h')"), 0)
        self.assertTrue(math.isnan(value_of("datediff([s],'8:30am','h')", {"s": "abc"})))
        self.assertTrue(condition("'8:30am' < '9:00'"))

    def test_calcdate_beyond_the_calendar_of_datetime(self):
        values = {"dymd": "2024-02-10"}
        cases = [
            ("[dymd], 100000, 'y'", "102024-02-10"),
            ("[dymd], -100000, 'y'", "-97976-02-10"),
            ("[dymd], 3000000, 'd'", "10237-10-31"),
            ("[dymd], -1000000, 'd'", "-0714-03-15"),
            ("[dymd], 8000, 'y'", "10024-02-10"),
            ("[dymd], 1000000, 'M'", "85365-12-31"),
        ]
        for arguments, expected in cases:
            self.assertEqual(value_of("calcdate(%s, 'date')" % arguments, values), expected, arguments)
        self.assertEqual(value_of("calcdate('2024-02-29', 1, 'y')"), "2025-02-28")
        self.assertEqual(value_of("calcdate('2024-02-10 23:30', 1, 'h', 'datetime')"), "2024-02-11 00:30")

    def test_a_shift_too_large_to_reproduce_is_declined(self):
        outcome = evaluate_logic(parse_logic("calcdate([dymd], 1000000000, 'd', 'date')"), Lookup({"dymd": "2024-02-10"}))
        self.assertIsNone(outcome.value)
        self.assertEqual(outcome.unsupported, ["calcdate"])

    def test_nothing_that_raises_escapes_an_expression(self):
        class Raising(Lookup):
            def field(self, ref):
                raise ZeroDivisionError("a surprise")

        outcome = evaluate_logic(parse_logic("[a] > 1"), Raising())
        self.assertIsNone(outcome.value)   # unknown, and the other expressions go on
        self.assertEqual(outcome.unsupported, ["evaluation"])

    def test_a_bad_injected_clock_is_still_an_error(self):
        with self.assertRaises(InvalidClock):
            value_of("datediff('today','2024-01-01','d')", today="not-a-date")


class Nesting(unittest.TestCase):
    """if() a hundred deep is REDCap's lookup-table idiom."""

    @staticmethod
    def nested(depth):
        text = "0"
        for level in range(1, depth + 1):
            text = "if([a]=%d,%d,%s)" % (level, level, text)
        return text

    def test_one_hundred_levels(self):
        text = self.nested(100)
        self.assertEqual(value_of(text, {"a": "5"}), 5)
        self.assertEqual(value_of(text, {"a": ""}), 0)
        self.assertTrue(condition(text + " > 1", {"a": "5"}))
        self.assertEqual(calculate(text, {"a": "100"}), "100")

    def test_nesting_beyond_reach_is_unknown_not_an_error(self):
        text = self.nested(3000)
        outcome = evaluate_logic(parse_logic(text), Lookup({"a": "5"}))
        self.assertIsNone(outcome.value)


class LazyOperators(unittest.TestCase):
    """REDCap's || and ?: are lazy, so a side that throws only counts if it is reached."""

    def test_or_with_an_unknown_left_and_a_throwing_right_is_unknown(self):
        lookup = Lookup({"s": "abc"})   # a is not given
        outcome = evaluate_logic(parse_logic("[a] = '1' or [s] * 2 > 10"), lookup)
        self.assertIsNone(outcome.value)
        self.assertEqual(outcome.missing, ["a"])
        self.assertTrue(evaluate_logic(parse_logic("[a] = '1' or [s] * 2 > 10"), Lookup({"s": "abc", "a": "1"})).value)
        self.assertIs(evaluate_logic(parse_logic("[a] = '1' or [s] * 2 > 10"), Lookup({"s": "abc", "a": "2"})).value, False)

    def test_and_with_an_unknown_left_and_a_throwing_right_is_false_either_way(self):
        self.assertIs(evaluate_logic(parse_logic("[a] = '1' and [s] * 2 > 10"), Lookup({"s": "abc"})).value, False)

    def test_if_with_an_unknown_condition_and_one_throwing_branch_is_unknown(self):
        outcome = evaluate_logic(parse_logic("if([a] = 1, [s] * 2, 7)"), Lookup({"s": "abc"}))
        self.assertIsNone(outcome.value)
        self.assertEqual(outcome.missing, ["a"])
        both = evaluate_logic(parse_logic("if([a] = 1, [s] * 2, [s] * 3)"), Lookup({"s": "abc"}))
        self.assertIs(both.value, False)


class LogarithmBases(unittest.TestCase):
    """PHP's log() takes log2 and log10 for those bases."""

    def test_exact_at_powers_of_the_base(self):
        self.assertEqual(value_of("log(1000,10)"), 3)
        self.assertEqual(value_of("log(1000000000000000,10)"), 15)
        self.assertEqual(value_of("log(8,2)"), 3)
        self.assertEqual(value_of("log(1024,2)"), 10)
        self.assertEqual(value_of("log(125,5)"), 3.0000000000000004)
        self.assertEqual(calculate("rounddown(log(1000,10))"), "3")
        self.assertTrue(condition("log(1000,10) >= 3"))
        self.assertFalse(condition("log(1000,10) < 3"))


class Booleans(unittest.TestCase):
    """true and false are booleans, not 1 and 0."""

    def test_the_literals(self):
        self.assertIs(value_of("true"), True)
        self.assertIs(value_of("false"), False)
        self.assertFalse(condition("false"))
        self.assertFalse(condition("if([a]=1,true,false)", {"a": "2"}))
        self.assertTrue(condition("if([a]=1,true,false)", {"a": "1"}))

    def test_loose_comparison_with_a_boolean(self):
        self.assertTrue(condition("[a] = true", {"a": "yes"}))
        self.assertTrue(condition("[s] = true", {"s": "abc"}))
        self.assertTrue(condition("[blank] = false", {"blank": ""}))
        self.assertTrue(condition("true = 'true'"))
        self.assertTrue(condition("true = 1"))
        self.assertTrue(condition("false = 0"))

    def test_arithmetic_and_text(self):
        self.assertEqual(value_of("true+1"), 2)
        self.assertEqual(value_of("concat(true,'x')"), "1x")
        self.assertEqual(value_of("concat(false,'x')"), "x")

    def test_a_calculation_that_is_a_boolean_stores_blank(self):
        for text in ("true", "false", "if([a]=5,true,false)"):
            self.assertEqual(calculate(text, {"a": "5"}), "", text)


class TimesAndDates(unittest.TestCase):
    """a blank time is NaN, and a literal date is read in the format of the field beside it."""

    def test_a_blank_time_is_nan(self):
        values = {"t1": "08:00", "t2": ""}
        for unit in ("h", "s"):
            self.assertEqual(calculate("datediff([t1],[t2],'%s')" % unit, values), "")
        self.assertFalse(condition("datediff([t1],[t2],'h') > 4", values))
        self.assertEqual(calculate("datediff([t1],'10:30','h')", values), "2.5")

    def test_datetime_against_date_and_time_literals(self):
        self.assertEqual(calculate("datediff([dt],[dymd],'h')", {"dt": "2024-02-10 14:30", "dymd": "2024-02-11"}), "9.5")
        self.assertEqual(calculate("datediff('2024-01-01 ','2024-01-05','d')"), "4")

    def test_literals_with_a_time_in_the_named_format(self):
        self.assertEqual(calculate("datediff('01-01-2024 10:00','05-01-2024 12:30','d','dmy')"), "4.1041666666667")
        self.assertEqual(calculate("datediff('01-01-2024 10:00','05-01-2024 12:30','h','dmy')"), "98.5")
        self.assertEqual(calculate("datediff('01-01-2024 10:00','01-05-2024 12:30','h','mdy')"), "98.5")
        self.assertEqual(calculate("datediff('01-01-2024 ','05-01-2024','d','dmy')"), "4")
        self.assertEqual(calculate("datediff('01-01-2024 10:00','05-01-2024 12:30','m','dmy',true)"), "5910")

    def test_a_literal_beside_a_day_first_field_is_read_day_first(self):
        orders = {"ddmy": "dmy", "dmdy": "mdy", "dymd": "ymd"}
        values = {"ddmy": "2024-02-10", "dmdy": "2024-02-10", "dymd": "2024-02-10"}
        self.assertEqual(calculate("datediff([ddmy],'10-03-2024','d')", values, orders=orders), "29")
        self.assertEqual(calculate("datediff('10-03-2024',[ddmy],'d')", values, orders=orders), "29")
        self.assertEqual(calculate("datediff([dmdy],'03-10-2024','d')", values, orders=orders), "29")
        self.assertEqual(calculate("datediff([ddmy],'10-03-2024 08:00','h')", values, orders=orders), "704")
        self.assertEqual(calculate("datediff([dymd],'2024-03-10 08:00','h')", values, orders=orders), "704")


class NowFromTheLookup(unittest.TestCase):
    """'now' is the moment the context gives; without one it is unknown, never midnight."""

    values = {"dt": "2024-01-01 14:00"}

    def test_now_is_the_injected_moment(self):
        self.assertTrue(condition("datediff([dt],'now','h') < 2", self.values, today="2024-01-01", now="2024-01-01 15:00:00"))
        self.assertFalse(condition("datediff([dt],'now','h') < 2", self.values, today="2024-01-01", now="2024-01-01 17:00:00"))
        self.assertEqual(calculate("datediff([dt],'now','m')", self.values, today="2024-01-01", now="2024-01-01 15:00"), "60")
        self.assertEqual(value_of("calcdate('now', 1, 'h', 'datetime')", today="2024-01-01", now="2024-01-01 15:00:00"), "2024-01-01 16:00")

    def test_without_a_moment_it_is_unknown(self):
        for lookup in (Lookup(self.values, today="2024-01-01"), Lookup(self.values)):
            outcome = evaluate_logic(parse_logic("datediff([dt],'now','h') < 2"), lookup)
            self.assertIsNone(outcome.value)
            self.assertEqual(outcome.unsupported, ["now"])
        self.assertIsNone(evaluate_value("datediff('2024-01-01 00:00','now','d')", Lookup(today="2024-01-01"))[0])
        self.assertIsNone(evaluate_value("calcdate('now', 1, 'd')", Lookup(today="2024-01-01"))[0])

    def test_today_still_works_without_a_moment(self):
        self.assertEqual(calculate("datediff('2024-01-01','today','d')", today="2024-01-11"), "10")


if __name__ == "__main__":
    unittest.main()
