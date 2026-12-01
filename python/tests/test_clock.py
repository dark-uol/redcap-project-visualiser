"""The injected clock: what "today" means in logic is a parameter, not the machine's date."""

import datetime
import unittest

from redcap_display import Engine, evaluate_condition
from redcap_display.logic import InvalidClock


class _Lookup:
    def __init__(self, today=None):
        self._today = today

    def field(self, ref):
        return None

    def smart(self, name):
        return None

    def today(self):
        return self._today


class _LookupWithoutToday:
    def field(self, ref):
        return None

    def smart(self, name):
        return None


def days_between(start, today):
    return evaluate_condition('datediff("%s", "today", "d") = 0' % start, _Lookup(today)).result


class InjectedClock(unittest.TestCase):
    def test_today_is_the_injected_date(self):
        self.assertIs(days_between("2021-06-15", "2021-06-15"), True)
        self.assertIs(days_between("2021-06-15", "2021-06-16"), False)

    def test_leap_day_and_century_end(self):
        self.assertIs(days_between("2024-02-29", "2024-02-29"), True)
        self.assertIs(days_between("1999-12-31", "1999-12-31"), True)
        self.assertIs(evaluate_condition('datediff("2024-02-28", "today", "d") = 1', _Lookup("2024-02-29")).result, True)

    def test_without_an_injected_date_the_system_clock_is_used(self):
        today = datetime.date.today().isoformat()
        for lookup in (_Lookup(None), _LookupWithoutToday()):
            self.assertIs(evaluate_condition('datediff("%s", "today", "d") = 0' % today, lookup).result, True)

    def test_a_bad_injected_date_is_an_error_not_a_silent_fallback(self):
        for bad in ("2021-02-30", "2021-13-01", "21-06-15", "2021/06/15", "0999-01-01", "2021-6-5", "today", ""):
            with self.assertRaises(ValueError, msg=bad):
                evaluate_condition('datediff("2020-01-01", "today", "d")', _Lookup(bad))

    def test_the_engine_takes_today_in_its_context(self):
        parsed = {
            "forms": [{"id": "f"}],
            "fields": [
                {"variable": "dob", "type": "text", "form": "f", "branching": "", "annotation": "", "validation": "", "choices": []},
                {"variable": "adult", "type": "text", "form": "f", "branching": 'datediff([dob], "today", "y") >= 18', "annotation": "", "validation": "", "choices": []},
            ],
            "formLogic": [], "missingDataCodes": [],
            "events": [],
        }
        engine = Engine(parsed)
        context = {"values": {"": {"dob": "2005-06-15"}}}
        # datediff counts a year as 365.2425 days, so the 18th birthday is reached a day or two after the calendar one
        self.assertEqual(engine.evaluate(dict(context, today="2023-06-14"))["adult"]["state"], "hidden")
        self.assertEqual(engine.evaluate(dict(context, today="2023-06-17"))["adult"]["state"], "shown")


class BrowserClockIsChecked(unittest.TestCase):
    """``evaluate_browser`` checks an injected clock as ``evaluate`` does: a malformed one raises InvalidClock, and an empty "now" is no clock."""

    @staticmethod
    def engine():
        return Engine({
            "forms": [{"id": "f"}],
            "fields": [{"variable": "dob", "type": "text", "form": "f", "branching": "", "annotation": "", "validation": "", "choices": []},
                       {"variable": "adult", "type": "text", "form": "f", "branching": 'datediff([dob], "today", "y") >= 18', "annotation": "", "validation": "", "choices": []}],
            "formLogic": [], "missingDataCodes": [],
            "events": [],
        })

    def test_a_malformed_today_raises_as_it_does_in_evaluate(self):
        context = {"values": {"": {"dob": "2005-06-15"}}}
        for bad in ("2020-13-01", "2021-02-30", "21-06-15", "today", ""):
            with self.assertRaises(InvalidClock, msg=bad):
                self.engine().evaluate_browser(dict(context, today=bad))
            with self.assertRaises(InvalidClock, msg=bad):
                self.engine().evaluate(dict(context, today=bad))   # evaluate refuses it too, once logic reads the date

    def test_a_malformed_now_raises(self):
        for bad in ("2020-01-01 25:00:00", "2020-01-01 10:61", "2020-01-01", "2020-01-01T10:00:00", "not-a-moment"):
            with self.assertRaises(InvalidClock, msg=bad):
                self.engine().evaluate_browser({"values": {}, "today": "2020-01-01", "now": bad})

    def test_an_empty_now_is_no_clock_and_a_valid_clock_passes(self):
        context = {"values": {"": {"dob": "2005-06-15"}}, "today": "2023-06-17"}
        without = self.engine().evaluate_browser(context)
        self.assertEqual(self.engine().evaluate_browser(dict(context, now=""))["pages"], without["pages"])
        self.assertEqual(self.engine().evaluate_browser(dict(context, now="2023-06-17 09:30:00"))["pages"], without["pages"])


def _field(variable, form, branching="", annotation="", validation=""):
    return {"variable": variable, "type": "text", "form": form, "branching": branching, "annotation": annotation, "validation": validation, "choices": []}


class ClockFillRead(unittest.TestCase):
    def test_another_field_reads_the_filled_value(self):
        engine = Engine({
            "forms": [{"id": "f"}],
            "fields": [
                _field("stamp", "f", annotation="@TODAY", validation="date_ymd"),
                _field("follow_up", "f", branching="[stamp] = '2024-05-06'"),
            ],
            "formLogic": [], "missingDataCodes": [],
            "events": [],
        })
        context = {"today": "2024-05-06", "derive": True, "values": {"": {}}}
        self.assertEqual(engine.evaluate_full(context)["derived"]["stamp"], "2024-05-06")
        self.assertEqual(engine.evaluate(context)["follow_up"]["state"], "shown")
        self.assertEqual(engine.evaluate(dict(context, today="2024-05-07"))["follow_up"]["state"], "hidden")


if __name__ == "__main__":
    unittest.main()
