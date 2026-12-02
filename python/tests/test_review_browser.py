"""Regression tests for JavaScript browser compatibility edge cases."""

import math
import unittest
from unittest import mock

from redcap_display import browser
from redcap_display.browser import BrowserField, BrowserPage, JsError, Unknown, _parse_int, _to_fixed, evaluate, to_number
from redcap_display.logic import LogicFieldRef


def make_page(undecided=None):
    fields = {
        "date": BrowserField("f", "text", "date_mdy"),
        "value": BrowserField("f"),
    }
    inputs = {"form": {"date": "01-02-2020", "value": "NA"}}
    return BrowserPage(
        event="e",
        form="f",
        instance=1,
        inputs=inputs,
        fields=fields,
        repeating_forms=set(),
        repeating_events=set(),
        events_of_form={"f": {"e"}},
        missing_codes={"NA"},
        saved_instances={},
        undecided=undecided,
    )


class NumberConversionRegressionTests(unittest.TestCase):
    def test_invalid_radix_digits_are_nan(self):
        for text in ("0x-1", "0x1_0", "0b 1", "0o8"):
            with self.subTest(text=text):
                self.assertTrue(math.isnan(to_number(text)))

    def test_large_radix_values_overflow_to_infinity(self):
        for text in ("0x" + "f" * 300, "0o" + "7" * 400, "0b" + "1" * 1100):
            with self.subTest(prefix=text[:2]):
                self.assertEqual(to_number(text), math.inf)

    def test_parse_int_handles_more_than_python_integer_string_limit(self):
        self.assertEqual(_parse_int("9" * 5000), math.inf)


class PowerRegressionTests(unittest.TestCase):
    def test_zero_to_negative_power_matches_math_pow(self):
        page = make_page()
        cases = (
            ("(0)^(-1)", math.inf),
            ("(-0)^(-1)", -math.inf),
            ("(-0)^(-2)", math.inf),
            ("(-10)^(309)", -math.inf),
            ("(-10)^(310)", math.inf),
        )
        for logic, expected in cases:
            with self.subTest(logic=logic):
                outcome = evaluate(logic, page)
                self.assertEqual(outcome.status, "ok")
                self.assertEqual(outcome.value, expected)


class FormattingAndRawInputRegressionTests(unittest.TestCase):
    def test_to_fixed_preserves_sign_when_rounding_to_zero(self):
        self.assertEqual(_to_fixed(-0.0001, 2), "-0.00")

    def test_instance_digits_must_be_ascii_decimal(self):
        page = make_page()
        reference = LogicFieldRef("date", instance="١")
        with self.assertRaises(Unknown):
            page.numbered(reference)
        with self.assertRaises(Unknown):
            page.input_name(reference)

    def test_raw_input_requires_present_input_and_rejects_undecided(self):
        page = make_page()
        self.assertEqual(page.raw_input(LogicFieldRef("date")), "01-02-2020")
        self.assertEqual(evaluate("dayoftheweek([date])", page).status, "ok")
        with self.assertRaises(JsError):
            page.raw_input(LogicFieldRef("missing"))

        undecided_page = make_page({"date", "value"})
        with self.assertRaises(Unknown):
            undecided_page.raw_input(LogicFieldRef("date"))
        for logic in ("year([date])", "month([date])", "day([date])", "dayoftheweek([date])", "ismissingcode([value])"):
            with self.subTest(logic=logic):
                self.assertEqual(evaluate(logic, undecided_page).status, "unknown")


RECORDED_FUNCTION_NAMES = frozenset(
    [
        "abs", "concat", "concat_ws", "contains", "ends_with", "exponential", "find", "hasmissingcode", "isblanknotmissingcode",
        "isblankormissingcode", "isinteger", "ismissingcode", "isnumber", "left", "length", "log", "lower", "max", "mean", "median",
        "mid", "min", "mod", "not_contain", "pow", "replace_text", "right", "round", "rounddown", "roundup", "sqrt",
        "starts_with", "stdev", "sum", "trim", "upper",
    ]
)

RECORDED_DATEDIFFS = (
    ("datediff('2020-01-01','2020-03-01','d')", 60.0),
    ("datediff('2020-01-01','2020-03-01 12:00','h')", 1452.0),
    ("datediff('2020-01-01 12:00','2020-03-01','h')", 1428.0),
    ("datediff('2020-03-01 12:00:30','2020-03-01 13:00','s')", 3570.0),
    ("datediff('2020-03-01','2020-03-01 13:00:30','m')", 780.5),
    ("datediff('2020-03-01 13:00','2020-03-01 13:00:30','s')", 30.0),
    ("datediff('2020-03-01 13:00:30','2020-03-01','s')", 46830.0),
    ("datediff('2020-03-01','2020-01-01','d',true)", -60.0),
    ("datediff('2020-03-01','2020-01-01','d','ymd',true)", -60.0),
    ("datediff('2020-03-01','2020-01-01','d')", 60.0),
    ("datediff('today','2024-03-10','d')", 5.0),
    ("datediff('2024-03-10','today','d',true)", 5.0),
    ("datediff('today','2024-03-10 10:00','h')", 110.0),
    ("datediff('now','2024-03-14','h')", 34.5),
    ("datediff('2024-03-14 10:00','now','h',true)", 24.5),
    ("datediff('now','2024-03-14 10:00','m')", 1470.0),
    ("datediff('2024-03-14','now','s')", 124200.0),
    ("datediff('10:00','12:30','m')", 150.0),
    ("datediff('today','now','h')", 10.5),
    ("datediff('2024-03-15 10:00:00','today','h')", 10.0),
    ("datediff('03-15-2024','03-10-2024 10:00','h','mdy')", 110.0),
    ("datediff('today','03-10-2024 10:00','h','mdy')", 110.0),
    ("datediff('now','15-03-2024','h','dmy',true)", -10.5),
    ("datediff('','2020-01-01','d')", "NaN"),
)


class FunctionTableTests(unittest.TestCase):
    def test_function_names_are_unchanged(self):
        self.assertEqual(browser._FUNCTION_NAMES, RECORDED_FUNCTION_NAMES)


class DatediffRecordedTests(unittest.TestCase):
    def test_recorded_results(self):
        page = make_page()
        page.today = "2024-03-15"
        page.now = "2024-03-15 10:30:00"
        for logic, expected in RECORDED_DATEDIFFS:
            with self.subTest(logic=logic):
                outcome = evaluate(logic, page)
                self.assertEqual(outcome.status, "ok")
                self.assertEqual(outcome.value, expected)


class UnexpectedFailureTests(unittest.TestCase):
    def test_unexpected_attribute_error_propagates(self):
        with mock.patch.object(browser, "_evaluate", side_effect=AttributeError("boom")), self.assertRaises(AttributeError):
            evaluate("1+1", make_page())


if __name__ == "__main__":
    unittest.main()