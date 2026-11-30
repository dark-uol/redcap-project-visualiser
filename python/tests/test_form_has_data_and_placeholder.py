"""Two rules read from REDCap's source (not fitted to vectors), each checked by the vector replays as well.

* ``Records::formHasData`` (Records.php 7667) leaves out calculations with ``!(element_type = 'calc' or (element_type = 'text' and (misc like ... )))``;
  REDCap stores an empty annotation as NULL, so for a plain text field the condition is NULL and its value does not count as data.
* ``Records::getData`` adds the blank instance 1 of a repeating form only when ``$hasRepeatedInstances`` (Records.php 2500, 2573, 2947), and
  ``LogicTester`` fetches only the fields the logic names (plus the form status of those on a repeating instrument).
"""

import unittest

from redcap_display import Engine

CLASSIC = "event_1_arm_1"


def field(variable, form, type="text", annotation="", branching="", choices=None):
    item = {"variable": variable, "type": type, "form": form, "branching": branching, "annotation": annotation, "calc": "", "validation": "", "choices": []}
    if choices:
        item["choices"] = [{"code": code, "label": code} for code in choices]
    return item


def project(fields, repeating=()):
    forms = [{"id": form, "label": form, "repeating": False} for form in dict.fromkeys(item["form"] for item in fields)]
    return {"fields": fields, "forms": forms, "formLogic": [], "events": [], "repeatingInstruments": [{"form": form, "event": CLASSIC} for form in repeating],
            "missingDataCodes": [], "missingDataLabels": {}}


def context(values, instances=None):
    return {"event": CLASSIC, "values": {CLASSIC: values}, "instances": instances or {}, "complete": True, "derive": True, "record": "r1", "today": "2024-02-29"}


class FormHasDataIgnoresPlainText(unittest.TestCase):
    fields = [field("record_id", "main"), field("lv", "late"), field("cb", "late", "checkbox", choices=["1"]), field("tx", "late", annotation="@HIDDEN-PRINT"),
              field("target", "late", annotation="@DEFAULT='filled'")]

    def derived(self, values):
        return Engine(project(self.fields)).evaluate_full(context(values))["derived"].get("target")

    def test_only_unannotated_text_leaves_the_form_without_data(self):
        self.assertEqual(self.derived({"lv": "L"}), "filled")

    def test_a_checkbox_counts(self):
        self.assertIsNone(self.derived({"lv": "L", "cb": ["1"]}))

    def test_an_annotated_text_field_counts(self):
        self.assertIsNone(self.derived({"tx": "x"}))


class PlaceholderInstance(unittest.TestCase):
    fields = [field("a", "main"), field("rv", "rep"), field("rcb", "rep", "checkbox", choices=["1"]), field("qv", "rep2"), field("probe", "pr", branching="[rcb(1)][1] = ''")]

    def state(self, instances, values=None):
        engine = Engine(project(self.fields, repeating=("rep", "rep2")))
        return engine.evaluate_full(context(values or {"a": "5"}, instances))["results"]["probe"]["state"]

    def test_no_repeating_row_read_means_no_blank_instance_so_the_box_reads_blank(self):
        self.assertEqual(self.state({}), "shown")

    def test_rows_of_another_form_than_the_fetched_ones_do_not_count(self):
        self.assertEqual(self.state({CLASSIC: {"rep2": {1: {"qv": "q"}}}}), "shown")

    def test_a_saved_instance_of_the_fetched_form_brings_the_blank_instance_one_with_unchecked_boxes(self):
        self.assertEqual(self.state({CLASSIC: {"rep": {2: {"rv": "z"}}}}), "hidden")

    def test_data_outside_the_repeating_forms_changes_nothing(self):
        self.assertEqual(self.state({}, {"a": "5", "rv0": "x"}), "shown")


class PageAndServerAgreeOnWhenDefaultFills(unittest.TestCase):
    """The data entry page uses ``Records::formHasData`` for ``@DEFAULT`` too: a form holding only an unannotated text value has no data."""

    fields = [field("record_id", "main"), field("lv", "late"), field("tx", "late", annotation="@HIDDEN-PRINT"),
              field("target", "late", annotation="@DEFAULT='x'"), field("probe", "late", branching="[target] = 'x'")]

    def both(self, values):
        engine = Engine(project(self.fields))
        server = engine.evaluate_full(context(values))["derived"].get("target")
        page = engine.evaluate_browser({"event": CLASSIC, "values": {CLASSIC: values}, "record": "r1", "today": "2024-02-29"})["pages"]["late"]["probe"]["state"]
        return server, page

    def test_only_unannotated_text_the_default_fills_on_both(self):
        server, page = self.both({"lv": "L"})
        self.assertEqual(server, "x")
        self.assertEqual(page, "unknown")   # the server's drawing fills the input, so the page's logic is declined, not decided on a blank

    def test_an_annotated_text_value_leaves_the_default_unfilled_on_both(self):
        server, page = self.both({"tx": "t"})
        self.assertIsNone(server)
        self.assertEqual(page, "hidden")   # nothing fills target, so the page reads it blank


if __name__ == "__main__":
    unittest.main()
