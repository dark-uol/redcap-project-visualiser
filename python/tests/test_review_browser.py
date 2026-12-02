"""Regression tests for JavaScript browser compatibility edge cases."""

import math
import unittest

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


if __name__ == "__main__":
    unittest.main()