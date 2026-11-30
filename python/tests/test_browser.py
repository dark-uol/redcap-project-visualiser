"""Browser (page JavaScript) evaluator: rounding with many places, deep nesting, boolean literals, JavaScript's log."""

import sys
import threading
import unittest

from redcap_display.browser import (BrowserField, BrowserPage, Unknown, _calcdate, _contains_unary_plus, _fdlibm_log, _local_weekday, _utc_milliseconds, evaluate, parse_js_logic,
                                    shown, stored, to_text)
from redcap_display.logic import _deep_recursion


def make_page(smart=None, instance=1):
    fields = {"n": BrowserField("f", "text", "number", ()), "a": BrowserField("f", "text", "integer", ()), "rv": BrowserField("f", "text", "", ())}
    inputs = {"form": {"n": "3.5", "a": "5", "rv": "y", "rv____I1": "x"}}
    return BrowserPage(event="e", form="f", instance=instance, inputs=inputs, fields=fields, repeating_forms=set(), repeating_events=set(),
                       events_of_form={"f": {"e"}}, missing_codes=set(), mode="calculation", smart=smart, today="2024-01-01", now="2024-01-01 12:00:00",
                       saved_instances={})


class UtcDays(unittest.TestCase):
    def test_negative_years_as_v8_counts_them(self):
        # Node: Date.UTC(y, 2, 1) / 86400000. Years divisible by 400 before year 0 were a day out when the C formula's truncating division was
        # copied as Python's floor division
        for year, days in ((-400, -865565), (-800, -1011662), (-1, -719834), (1600, -135080)):
            self.assertEqual(_utc_milliseconds(float(year), 2.0, 1.0, 0) / 86400000, days, year)


class RoundingPlaces(unittest.TestCase):
    def test_many_places_do_not_crash(self):
        page = make_page()
        for logic, expected in (("round([n],30)", "3.5"), ("roundup([n],30)", "3.5"), ("rounddown([n],30)", "3.5"), ("round(123456789,20)", "123456788.99999999")):
            self.assertEqual(stored(evaluate(logic, page)), expected, logic)


class DeepNesting(unittest.TestCase):
    def test_if_nested_a_hundred_deep(self):
        logic = "1"
        for number in range(1, 101):
            logic = "if([a]=%d,%d,%s)" % (number, number, logic)
        self.assertEqual(stored(evaluate(logic, make_page())), "5")

    def test_absurd_nesting_is_unknown_not_a_crash(self):
        logic = "(" * 50000 + "1" + ")" * 50000
        self.assertEqual(evaluate(logic, make_page()).status, "unknown")

    def test_a_long_chain_of_terms_is_checked_for_unary_plus_without_recursion(self):
        # about 1,500 terms is deeper than the default recursion limit; the calculation check runs before the evaluator's guard
        chain = "1" + "+1" * 1500
        self.assertFalse(_contains_unary_plus(parse_js_logic(chain)))
        self.assertTrue(_contains_unary_plus(parse_js_logic(chain + "+ +1")))
        outcome = evaluate(chain, make_page())  # a calculation page, where the check runs
        self.assertEqual((outcome.status, stored(outcome)), ("ok", "1501"))


class UnaryPlusCheck(unittest.TestCase):
    def test_a_sign_is_found_wherever_it_sits(self):
        for logic, expected in (("+1", True), ("1 - +2", True), ("round(+[n],0)", True), ("[n]*1", False), ("1 - 2", False), ("min(1, 2, 3)", False)):
            with self.subTest(logic=logic):
                self.assertEqual(_contains_unary_plus(parse_js_logic(logic)), expected)


class ConcurrentRecursionLimit(unittest.TestCase):
    """The recursion limit is process-wide: two threads evaluating deep logic at once must both succeed, and the limit comes back as it was."""

    @unittest.skipIf(sys.platform == "emscripten", "Pyodide (WebAssembly) cannot start threads")
    def test_two_threads_evaluate_deep_logic_and_the_limit_is_restored(self):
        logic = "1"
        for number in range(1, 101):
            logic = "if([a]=%d,%d,%s)" % (number, number, logic)
        before = sys.getrecursionlimit()
        start = threading.Barrier(2)
        results, errors = [], []

        def evaluate_many():
            try:
                start.wait()
                for _ in range(30):
                    results.append(stored(evaluate(logic, make_page())))
            except Exception as error:  # noqa: BLE001 - reported by the assertion below
                errors.append(error)

        threads = [threading.Thread(target=evaluate_many, name="deep-" + str(index)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(results, ["5"] * 60)
        self.assertEqual(sys.getrecursionlimit(), before)

    def test_nested_use_from_one_thread_restores_the_limit_only_at_the_outermost_exit(self):
        before = sys.getrecursionlimit()
        with _deep_recursion():
            with _deep_recursion():
                self.assertGreaterEqual(sys.getrecursionlimit(), 4000)
            self.assertGreaterEqual(sys.getrecursionlimit(), 4000)  # the inner exit does not restore it
        self.assertEqual(sys.getrecursionlimit(), before)


class IncrementInsideStrings(unittest.TestCase):
    """``--``/``++`` are JavaScript's decrement and increment (a syntax error on a page) only outside quoted strings."""

    def test_text_containing_minus_minus_is_not_an_error(self):
        page = make_page()
        for logic, expected in (("'a--1'", "a--1"), ('"a--1"', "a--1"), ("'a++1'", "a++1"), ("'a\\'--1'", "a'--1"), ('"x--"', "x--")):
            with self.subTest(logic=logic):
                outcome = evaluate(logic, page)
                self.assertNotEqual(outcome.status, "error")
                self.assertEqual(stored(outcome, calculated_field=False), expected)

    def test_a_field_compared_with_minus_minus_text(self):
        page = make_page()
        page.inputs["form"]["rv"] = "a--1"
        self.assertEqual(stored(evaluate("if([rv] = 'a--1', 'yes', 'no')", page), calculated_field=False), "yes")

    def test_a_real_decrement_outside_a_string_is_still_an_error(self):
        page = make_page()
        for logic in ("1--1", "1++", "'x'--1", "'a' + 1 --", "5 ++ 1", "'a--1' + 2--1"):
            with self.subTest(logic=logic):
                self.assertEqual(evaluate(logic, page).status, "error")


class BooleanLiterals(unittest.TestCase):
    def test_calculation_left_blank(self):
        page = make_page()
        for logic in ("true", "false", "if([a]=1,true,false)", "if([a]=5,true,false)", "true and false", "true or false"):
            self.assertEqual(stored(evaluate(logic, page)), "", logic)

    def test_branching_still_decides(self):
        page = make_page()
        page.mode = "branching"
        self.assertTrue(shown(evaluate("true", page)))
        self.assertFalse(shown(evaluate("false", page)))
        self.assertFalse(shown(evaluate("true and false", page)))

    def test_boolean_in_arithmetic(self):
        self.assertEqual(stored(evaluate("if([a]=1,true,false) + 1", make_page())), "1")


class BooleanWordsAreCaseSensitive(unittest.TestCase):
    """Only ``true`` and ``false`` are JavaScript literals: the page throws "TRUE is not defined" for the others (redcap_browser_vectors.json e772-e776, c772-c776),
    where the server reads any case as a boolean."""

    def test_other_cases_throw(self):
        for mode in ("calculation", "branching"):
            page = make_page()
            page.mode = mode
            for logic in ("TRUE", "True", "FALSE", "TRUE = 1", "if(True, 1, 0)"):
                with self.subTest(mode=mode, logic=logic):
                    self.assertEqual(evaluate(logic, page).status, "error")

    def test_a_branch_never_taken_does_not_throw(self):
        page = make_page()
        page.mode = "branching"
        self.assertEqual(evaluate("false and TRUE", page).status, "ok")


class JavaScriptLog(unittest.TestCase):
    def test_log_nine_base_three(self):
        self.assertEqual(stored(evaluate("log(9,3)", make_page())), "2.0000000000000004")
        self.assertEqual(_fdlibm_log(3.0), 1.0986122886681096)


class CurrentInstanceOnPlainPage(unittest.TestCase):
    """``[rv][current-instance]`` on a page with no instance (smart ``current-instance`` piped as ``''``).

    ``DataEntry::getBranchingFields`` (DataEntry.php 7254, 7262-7265) removes ``][current-instance]`` before piping when the project is
    longitudinal and has repeating forms or events: the field is then read as its plain input. Otherwise the reference is piped whole and
    reads blank text (recorded on the classic project and on a longitudinal one without repeating forms in REDCap's pages)."""

    def evaluated(self, longitudinal, repeating):
        page = make_page(smart={"current-instance": "''"})
        page.mode = "branching"
        page.longitudinal = longitudinal
        if repeating:
            page.repeating_forms = {("e", "other")}
        return page

    def test_longitudinal_with_repeating_forms_reads_the_plain_input(self):
        page = self.evaluated(True, True)
        self.assertFalse(shown(evaluate("[rv][current-instance] = 'x'", page)))
        self.assertTrue(shown(evaluate("[rv][current-instance] = 'y'", page)))

    def test_classic_or_without_repeating_reads_blank(self):
        for longitudinal, repeating in ((False, True), (False, False), (True, False)):
            page = self.evaluated(longitudinal, repeating)
            self.assertTrue(shown(evaluate("[rv][current-instance] = ''", page)), (longitudinal, repeating))
            self.assertFalse(shown(evaluate("[rv][current-instance] = 'y'", page)), (longitudinal, repeating))


class UnpipedHyphenatedName(unittest.TestCase):
    """``[event-1]`` is no smart variable: REDCap writes ``document.form.event-1.value`` (LogicTester::replaceInstanceCallback), and ``1.value``
    does not compile."""

    def test_digit_after_a_hyphen_is_a_syntax_error_in_both_kinds_of_logic(self):
        page = make_page(smart={"event-1": "[event-1]"})
        for mode in ("branching", "calculation"):
            page.mode = mode
            self.assertEqual(evaluate("[event-1][a] = 5", page).status, "error", mode)

    def test_a_piped_name_is_left_alone(self):
        page = make_page(smart={"event-1": "'x'"})
        self.assertNotEqual(evaluate("[a] = 5", page).status, "error")


class PageNumberLiterals(unittest.TestCase):
    def test_javascript_literals_are_numbers(self):
        page = make_page()
        for logic, expected in (("0x10", "16"), ("1_000", "1000"), ("0b11", "3"), ("0o7", "7"), ("1e3", "1000"), ("5.", "5")):
            self.assertEqual(stored(evaluate(logic, page)), expected, logic)

    def test_legacy_octal_branches_but_calculates_nothing(self):
        page = make_page()
        for logic in ("010", "007", "00", "08", "010 + 1"):
            self.assertEqual(stored(evaluate(logic, page)), "", logic)
            self.assertEqual(stored(evaluate(logic, page), False), "undefined", logic)
        page.mode = "branching"
        self.assertTrue(shown(evaluate("010", page)))
        self.assertFalse(shown(evaluate("00", page)))
        self.assertFalse(shown(evaluate("010 = 10", page)))
        self.assertTrue(shown(evaluate("08 = 8", page)))

    def test_plus_in_a_calculation_is_a_syntax_error(self):
        page = make_page()
        for logic in ("+5", "++5", "1e+3"):
            self.assertEqual(evaluate(logic, page).status, "error", logic)
        page.mode = "branching"
        self.assertEqual(shown(evaluate("1e+3", page)), True)
        self.assertEqual(evaluate("++5", page).status, "error")

    def test_malformed_literals_are_syntax_errors(self):
        page = make_page()
        for logic in ("1e", "1 2", "5..2"):
            self.assertEqual(evaluate(logic, page).status, "error", logic)

    def test_overflow_is_infinity(self):
        page = make_page()
        page.mode = "branching"
        self.assertTrue(shown(evaluate("1e300*1e10", page)))


class PageStringsAreUtf16(unittest.TestCase):
    def test_counts_code_units(self):
        page = make_page()
        for logic, expected in (("length('\U0001F600a')", "3"), ("find('a','\U0001F600a')", "3"), ("right('\U0001F600a',1)", "a"), ("mid('\U0001F600a',3,1)", "a")):
            self.assertEqual(stored(evaluate(logic, page), False), expected, logic)
        self.assertEqual(evaluate("left('\U0001F600a',1)", page).value, "\ud83d")
        self.assertEqual(evaluate("left('\U0001F600a',2)", page).value, "\U0001F600")
        self.assertEqual(evaluate("right('\U0001F600a',2)", page).value, "\ude00a")


class PageAggregates(unittest.TestCase):
    def test_false_is_skipped_and_true_is_not(self):
        page = make_page()
        for logic, expected in (("min(1,false)", "1"), ("max(false,2)", "2"), ("mean(1,false,3)", "2"), ("median(1,false,3)", "2"), ("stdev(1,false,3,5)", "2"),
                                ("sum(1,true)", "1"), ("min(false,false)", "Infinity"), ("max(false,false)", "-Infinity"), ("mean(false,false)", "NaN"),
                                ("min(1,true)", "NaN"), ("mean(1,true)", "NaN"), ("median(1,true,3)", "NaN"), ("stdev(1,true,3)", "NaN"),
                                ("min(1,'a',2)", "1"), ("max(1,'',2)", "2")):
            self.assertEqual(to_text(evaluate(logic, page).value), expected, logic)


class DatesAsV8ReadsThem(unittest.TestCase):
    """REDCap's base.js ``calcdate`` and ``dayoftheweek`` run in Node (V8) with ``TZ=UTC`` on the same inputs: the Node results are quoted per case."""

    def calcdate(self, text, offset, unit, datatype, returned):
        return _calcdate([text, offset, unit, "ymd", datatype, returned], make_page())

    def test_a_day_past_the_end_of_the_month_rolls_over(self):
        # Node: calcdate('2020-02-30',0,'d','ymd','date','ymd') -> '2020-03-01'; '2020-04-31' -> '2020-05-01'; '2021-02-29' -> '2021-03-01'
        self.assertEqual(self.calcdate("2020-02-30", 0, "d", "date", "ymd"), "2020-03-01")
        self.assertEqual(self.calcdate("2020-04-31", 0, "d", "date", "ymd"), "2020-05-01")
        self.assertEqual(self.calcdate("2021-02-29", 0, "d", "date", "ymd"), "2021-03-01")

    def test_impossible_months_and_days_are_not_a_date(self):
        # Node: months 00 and 13 and days 00 and 32 give 'NaN-NaN-NaN', and with a time 'NaN-NaN-NaN NaN:NaN'
        self.assertEqual(self.calcdate("2020-13-01", 0, "d", "date", "ymd"), "NaN-NaN-NaN")
        self.assertEqual(self.calcdate("2020-01-32", 0, "d", "date", "mdy"), "NaN-NaN-NaN")
        self.assertEqual(self.calcdate("2020-01-00", 0, "d", "date", "ymd"), "NaN-NaN-NaN")
        self.assertEqual(self.calcdate("2020-00-10 12:30", 0, "d", "datetime", "ymd"), "NaN-NaN-NaN NaN:NaN")
        self.assertEqual(self.calcdate("2020-00-10 12:30:00", 0, "d", "datetime_seconds", "dmy"), "NaN-NaN-NaN NaN:NaN:NaN")

    def test_year_zero_is_year_zero(self):
        # Node: '0000-01-01' +0 d -> '0-01-01'; +1 d -> '0-01-02'; '0000-12-31' +1 d -> '1-01-01'; '0000-01-01 12:30' -> '0-01-01 12:30'
        self.assertEqual(self.calcdate("0000-01-01", 0, "d", "date", "ymd"), "0-01-01")
        self.assertEqual(self.calcdate("0000-01-01", 1, "d", "date", "ymd"), "0-01-02")
        self.assertEqual(self.calcdate("0000-12-31", 1, "d", "date", "ymd"), "1-01-01")
        self.assertEqual(self.calcdate("0000-01-01 12:30", 0, "d", "datetime", "ymd"), "0-01-01 12:30")

    def test_midnight_as_24_00_is_the_next_day(self):
        # Node: calcdate('2020-01-01 24:00',0,'d','ymd','datetime','ymd') -> '2020-01-02 00:00'; +1 h -> '2020-01-02 01:00'
        self.assertEqual(self.calcdate("2020-01-01 24:00", 0, "d", "datetime", "ymd"), "2020-01-02 00:00")
        self.assertEqual(self.calcdate("2020-01-01 24:00", 1, "h", "datetime", "ymd"), "2020-01-02 01:00")
        # Node: 24:00:01, 25:00, 12:60 and 23:59:60 are all Invalid Dates
        for clock in ("24:00:01", "25:00:00", "12:60:00", "23:59:60"):
            self.assertEqual(self.calcdate("2020-01-01 " + clock, 0, "d", "datetime_seconds", "ymd"), "NaN-NaN-NaN NaN:NaN:NaN", clock)

    def test_a_negative_year_has_no_mdy_or_dmy_text(self):
        # Node: calcdate('0000-01-01',-1,'d','ymd','date','ymd') -> '-1-12-31'; with 'mdy' or 'dmy' -> '' (date_ymd2mdy splits at the minus sign)
        self.assertEqual(self.calcdate("0000-01-01", -1, "d", "date", "ymd"), "-1-12-31")
        self.assertEqual(self.calcdate("0000-01-01", -1, "d", "date", "mdy"), "")
        self.assertEqual(self.calcdate("0000-01-01", -1, "d", "date", "dmy"), "")
        # the time is added to the empty text all the same: Node gives ' 12:30' and ' 00:00:00'
        self.assertEqual(self.calcdate("0000-01-01 12:30", -1, "d", "datetime", "mdy"), " 12:30")
        self.assertEqual(self.calcdate("0000-01-01", -1, "d", "datetime_seconds", "dmy"), " 00:00:00")
        # Node: '0001-01-01' -1 d, mdy -> '12-31-0' (year 0 is not negative)
        self.assertEqual(self.calcdate("0001-01-01", -1, "d", "date", "mdy"), "12-31-0")

    def test_the_end_of_time(self):
        # Node: '9999-12-31' +1 d -> '10000-01-01', mdy '01-01-10000'
        self.assertEqual(self.calcdate("9999-12-31", 1, "d", "date", "ymd"), "10000-01-01")
        self.assertEqual(self.calcdate("9999-12-31", 1, "d", "date", "mdy"), "01-01-10000")

    def test_dayoftheweek_rolls_a_day_over_and_accepts_24_00(self):
        # Node: dayoftheweek('2020-02-30') -> 7 (1 March 2020 is a Sunday); '2021-02-29' -> 1; '2020-04-31' -> 5
        self.assertEqual(_local_weekday("2020-02-30"), 7.0)
        self.assertEqual(_local_weekday("2021-02-29"), 1.0)
        self.assertEqual(_local_weekday("2020-04-31"), 5.0)
        # Node: '2020-01-01 24:00' -> 4 (Wednesday + 1) and '2020-01-01 24:00:00' -> 4; '24:01', '00:00:60', '25:00' -> 'NaN'
        self.assertEqual(_local_weekday("2020-01-01 24:00"), 4.0)
        self.assertEqual(_local_weekday("2020-01-01 24:00:00"), 4.0)
        for text in ("2020-01-01 24:01", "2020-01-01 00:00:60", "2020-01-01 25:00", "2020-13-01", "2020-00-10", "2020-01-32", "2020-01-00"):
            self.assertEqual(_local_weekday(text), "NaN", text)

    def test_dayoftheweek_reads_years_0_to_99_as_two_digit_years(self):
        # Node: dayoftheweek('0000-06-15') -> 4 (15 June 2000, Thursday); '0050-06-15' -> 4 (1950); '0099-12-31' -> 5 (31 Dec 1999);
        # '0100-01-01' -> 5 (the year 100); '0000-01-01' -> 6 (1 Jan 2000); '0049-01-01' is 2049 by the same rule
        self.assertEqual(_local_weekday("0000-06-15"), 4.0)
        self.assertEqual(_local_weekday("0050-06-15"), 4.0)
        self.assertEqual(_local_weekday("0099-12-31"), 5.0)
        self.assertEqual(_local_weekday("0100-01-01"), 5.0)
        self.assertEqual(_local_weekday("0000-01-01"), 6.0)
        self.assertEqual(_local_weekday("0049-01-01"), 5.0)  # Node: 5 (1 January 2049, a Friday)

    def test_dayoftheweek_of_years_1_to_31_is_declined(self):
        # Node gives 6 (Saturday) for "0001-01-28", not 0 (Sunday, which 28 January 2001 is): V8's legacy reading of the leading number, not modelled
        with self.assertRaises(Unknown):
            _local_weekday("0001-01-28")


if __name__ == "__main__":
    unittest.main()
