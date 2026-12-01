"""The Engine facade: evaluate_browser and evaluate agree on the context shape; classic projects; parenthesised references; no invented clock."""

import unittest

from redcap_display import Engine

EVENT = "visit_arm_1"


def field(variable, form, branching="", type="text", calc="", validation=""):
    return {"variable": variable, "type": type, "form": form, "branching": branching, "annotation": "", "calc": calc, "validation": validation, "choices": []}


def parsed(fields, forms, events, repeating_event=False):
    return {
        "forms": [{"id": form} for form in forms],
        "fields": fields,
        "formLogic": [], "missingDataCodes": [],
        "events": events,
        "repeatingEvents": [],
        "repeatingInstruments": [],
    }


class SharedInstanceShape(unittest.TestCase):
    def make(self):
        data = parsed(
            [field("id", "demo"), field("v1", "vis"), field("v2", "vis", branching="[v1] = 1")],
            ["demo", "vis"],
            [{"id": EVENT, "label": "Visit", "arm": "1", "armName": "Arm 1", "forms": ["vis"], "repeating": True}],
        )
        return Engine(data)

    def test_both_calls_see_every_instance_for_either_shape(self):
        engine = self.make()
        shapes = {
            "empty form key": {EVENT: {"": {"1": {"v1": "0"}, "2": {"v1": "1"}}}},
            "per form key": {EVENT: {"vis": {"1": {"v1": "0"}, "2": {"v1": "1"}}}},
        }
        for name, instances in shapes.items():
            context = {"event": EVENT, "values": {}, "instances": instances, "today": "2024-01-01", "complete": True}
            server = engine.evaluate(context)
            self.assertEqual(server["v2#1"]["state"], "hidden", name)
            self.assertEqual(server["v2#2"]["state"], "shown", name)
            pages = engine.evaluate_browser(context)["pages"]
            self.assertEqual({key for key in pages if key.startswith("vis#")}, {"vis#1", "vis#2"}, name)
            self.assertEqual(pages["vis#1"]["v2"]["state"], "hidden", name)
            self.assertEqual(pages["vis#2"]["v2"]["state"], "shown", name)


class ProjectWithoutEvents(unittest.TestCase):
    def test_evaluate_browser_falls_back_to_every_form(self):
        engine = Engine(parsed([field("a", "f"), field("b", "f", branching="[a] = '1'")], ["f"], []))
        for context in ({"values": {"": {"a": "1"}}}, {"event": "", "values": {"": {"a": "1"}}}, {"event": None, "values": {"": {"a": "2"}}}):
            pages = engine.evaluate_browser(context)["pages"]
            self.assertIn("f", pages)
            expected = "shown" if context["values"][""]["a"] == "1" else "hidden"
            self.assertEqual(pages["f"]["b"]["state"], expected)


class ParenthesisedReference(unittest.TestCase):
    def test_a_cross_form_field_in_parentheses_gets_an_input(self):
        engine = Engine(parsed(
            [field("id", "demo"), field("height", "demo"), field("weight", "demo"),
             field("bmi", "visit", type="calc", calc="round(([weight]*10000)/(([height])^(2)),1)")],
            ["demo", "visit"],
            [{"id": EVENT, "label": "Visit", "arm": "1", "armName": "Arm 1", "forms": ["demo", "visit"]}],
        ))
        pages = engine.evaluate_browser({"event": EVENT, "record": "1", "values": {EVENT: {"height": "180", "weight": "81"}}, "today": "2024-01-01"})["pages"]
        self.assertEqual((pages["visit"]["bmi"]["status"], pages["visit"]["bmi"]["value"]), ("ok", "25"))


class NoInventedClock(unittest.TestCase):
    def test_a_missing_now_is_unknown_not_noon(self):
        engine = Engine(parsed(
            [field("id", "f"), field("dt", "f", validation="datetime_ymd_hms"), field("b", "f", branching="datediff([dt], 'now', 'h') < 2")],
            ["f"],
            [{"id": EVENT, "label": "Visit", "arm": "1", "armName": "Arm 1", "forms": ["f"]}],
        ))
        base = {"event": EVENT, "record": "1", "values": {EVENT: {"dt": "2024-01-01 14:00:00"}}, "today": "2024-01-01"}
        self.assertEqual(engine.evaluate_browser(base)["pages"]["f"]["b"]["state"], "unknown")
        given = engine.evaluate_browser({**base, "now": "2024-01-01 15:00:00"})["pages"]["f"]["b"]["state"]
        self.assertEqual(given, "shown")


def long_chain(terms, last="[x]"):
    """``[x]+[x]+…+last``: deeper than the recursion limit for ``terms`` around 1,000 and more."""
    return "+".join(["[x]"] * (terms - 1) + [last])


class LongChainOfTerms(unittest.TestCase):
    """A chain of about 1,500 terms is deeper than the default recursion limit. Its own field is evaluated (page and server alike, 1500),
    and the other fields of the form still evaluate: the walks over the parsed expression must not raise RecursionError."""

    def make(self):
        long = long_chain(1500)
        return Engine(parsed(
            [field("x", "f"), field("y", "f", branching="[x] = 1"), field("c", "f", calc=long), field("b", "f", branching=long + " = 1"),
             field("z", "f", branching="[x] = 2")],
            ["f"],
            [{"id": EVENT, "label": "Visit", "arm": "1", "armName": "Arm 1", "forms": ["f"]}],
        ))

    def test_the_server_evaluates_the_chain_and_the_other_fields(self):
        context = {"event": EVENT, "values": {EVENT: {"x": "1"}}, "today": "2024-01-01", "derive": True}
        for name, outcome in (("evaluate_full", self.make().evaluate_full(context)), ("evaluate", self.make().evaluate(context))):
            with self.subTest(name=name):
                results = outcome["results"] if name == "evaluate_full" else outcome
                self.assertEqual(results["y"]["state"], "shown")
                self.assertEqual(results["b"]["state"], "hidden")
                self.assertEqual(results["z"]["state"], "hidden")
        self.assertEqual(self.make().evaluate_full(context)["derived"], {"c": "1500"})

    def test_the_page_evaluates_the_chain_and_the_other_fields(self):
        # the page's calculation check used to hit the default recursion limit and decline the chain (unknown) by accident
        context = {"event": EVENT, "values": {EVENT: {"x": "1"}}, "today": "2024-01-01", "derive": True}
        page = self.make().evaluate_browser(context)["pages"]["f"]
        self.assertEqual((page["c"]["status"], page["c"]["value"]), ("ok", "1500"))
        self.assertEqual(page["y"]["state"], "shown")
        self.assertEqual(page["b"]["state"], "hidden")
        self.assertEqual(page["z"]["state"], "hidden")

    def test_a_unary_plus_at_the_end_of_a_long_chain_is_still_found(self):
        from redcap_display.logic import evaluate_calculation, parse_logic, _has_unary_plus

        class Lookup:
            def field(self, reference):
                return "1"

            def smart(self, name):
                return None

        text = long_chain(1500, last=" +1")  # `… + +1`: a binary plus, then a unary one (not `++`)
        self.assertTrue(_has_unary_plus(parse_logic(text)))
        self.assertEqual(evaluate_calculation(text, Lookup())[0], "")  # a sign is a PHP syntax error: the calculation stores blank

    def test_references_come_in_source_order(self):
        from redcap_display.browser_page import _references
        from redcap_display.browser import parse_js_logic

        names = [reference.name for reference in _references(parse_js_logic("[a] + f([b], [c] * ([d] - g([e], [f]))) - [g]"))]
        self.assertEqual(names, ["a", "b", "c", "d", "e", "f", "g"])


class ClassicProjectKeys(unittest.TestCase):
    """A project without events has one event, ``event_1_arm_1``; ``complete`` mode reads the record the same under it and under ``""``."""

    CLASSIC = "event_1_arm_1"

    def engine(self):
        data = parsed([field("id", "f"), field("a", "f"), field("b", "f", branching="[a] = 'yes'"), field("c", "f", branching="[a] = 'no'")], ["f"], [])
        return Engine(data)

    def states(self, values, event=None, instances=None):
        context = {"values": values, "event": event, "complete": True, "record": "1", "today": "2024-01-01"}
        if instances:
            context["instances"] = instances
        results = self.engine().evaluate(context)
        return results["b"]["state"], results["c"]["state"]

    def test_values_under_the_event_name_are_read_with_no_event(self):
        self.assertEqual(self.states({self.CLASSIC: {"a": "yes"}}), ("shown", "hidden"))

    def test_values_under_no_event_are_read_with_the_event_name(self):
        self.assertEqual(self.states({"": {"a": "yes"}}, event=self.CLASSIC), ("shown", "hidden"))

    def test_each_key_with_each_event_choice(self):
        for key in ("", self.CLASSIC):
            for event in (None, self.CLASSIC):
                self.assertEqual(self.states({key: {"a": "no"}}, event=event), ("hidden", "shown"), (key, event))

    def test_both_keys_with_different_variables_are_merged(self):
        self.assertEqual(self.states({"": {"id": "1"}, self.CLASSIC: {"a": "yes"}}), ("shown", "hidden"))

    def test_both_keys_with_the_same_value_are_fine(self):
        self.assertEqual(self.states({"": {"a": "yes"}, self.CLASSIC: {"a": "yes"}}), ("shown", "hidden"))

    def test_both_keys_disagreeing_raise(self):
        with self.assertRaises(ValueError):
            self.states({"": {"a": "yes"}, self.CLASSIC: {"a": "no"}})

    def test_instances_under_either_key_are_read_under_both(self):
        data = parsed([field("id", "f"), field("a", "f"), field("b", "f", branching="[a] = 'yes'")], ["f"], [])
        data["repeatingInstruments"] = [{"form": "f", "event": self.CLASSIC}]
        for key in ("", self.CLASSIC):
            for event in (None, self.CLASSIC):
                results = Engine(data).evaluate({"values": {}, "event": event, "complete": True, "record": "1", "instances": {key: {"f": {1: {"a": "yes"}}}}})
                self.assertEqual(results["b#1"]["state"], "shown", (key, event))

    def test_instances_disagreeing_raise(self):
        data = parsed([field("id", "f"), field("a", "f")], ["f"], [])
        data["repeatingInstruments"] = [{"form": "f", "event": self.CLASSIC}]
        with self.assertRaises(ValueError):
            Engine(data).evaluate({"values": {}, "complete": True, "instances": {"": {"f": {1: {"a": "x"}}}, self.CLASSIC: {"f": {"1": {"a": "y"}}}}})

    def test_the_defaults_form_data_rule_sees_both_keys(self):
        data = parsed([field("id", "f"), field("a", "f", type="checkbox"), field("d", "f")], ["f"], [])
        data["fields"][2]["annotation"] = "@DEFAULT='x'"
        data["fields"][1]["choices"] = [{"code": "1", "label": "one"}]
        for key in ("", self.CLASSIC):
            result = Engine(data).evaluate_full({"values": {key: {"a": ["1"]}}, "complete": True, "derive": True, "record": "1"})
            self.assertNotIn("d", result["derived"], key)   # a checkbox value is data, so @DEFAULT leaves the saved form alone


class OldMetadataIsRefused(unittest.TestCase):
    """The engine needs what ``pythonMetadata`` sends; a project without it would be read with the wrong semantics, so ``Engine`` says so."""

    def project(self, fields=None, **more):
        fields = fields if fields is not None else [{"variable": "a", "type": "text", "form": "f", "branching": "", "annotation": "", "calc": "", "validation": "", "choices": []}]
        return {"forms": [{"id": "f"}], "fields": fields, "formLogic": [], "events": [], "missingDataCodes": [], **more}

    def test_a_project_without_missing_data_codes_is_refused_by_name(self):
        old = self.project()
        del old["missingDataCodes"]
        with self.assertRaises(ValueError) as caught:
            Engine(old)
        self.assertIn("missingDataCodes", str(caught.exception))

    def test_a_field_without_validation_or_choices_is_refused_by_name(self):
        for key in ("validation", "choices"):
            field = {"variable": "old_field", "type": "text", "form": "f", "branching": "", "annotation": "", "calc": "", "validation": "", "choices": []}
            del field[key]
            with self.subTest(missing=key), self.assertRaises(ValueError) as caught:
                Engine(self.project([field]))
            self.assertIn("old_field", str(caught.exception))
            self.assertIn("no %s key" % key, str(caught.exception))

    def test_a_project_given_as_json_text_is_refused_the_same_way(self):
        import json

        old = self.project()
        del old["missingDataCodes"]
        with self.assertRaises(ValueError):
            Engine(json.dumps(old))

    def test_empty_values_are_what_a_project_without_any_carries(self):
        Engine(self.project())   # validation "", choices [] and missingDataCodes []: accepted


if __name__ == "__main__":
    unittest.main()


class ExplainedParts(unittest.TestCase):
    CONDITION = "[a] = '1' and ([b] = 2 or [a] = 'x') or [c] = 5"

    def make(self):
        return Engine(parsed(
            [field("a", "f"), field("b", "f"), field("c", "f"), field("d", "f", branching=self.CONDITION), field("e", "f", branching="[b] = 2")],
            ["f"],
            [{"id": EVENT, "label": "Visit", "arm": "1", "armName": "Arm 1", "forms": ["f"]}],
        ))

    def test_each_part_is_judged_as_the_server_judges_the_whole(self):
        # PHP compares numeric strings as numbers, so '1.0' = '1' holds (JavaScript's text comparison says no)
        context = {"event": EVENT, "values": {EVENT: {"a": "1.0", "b": "3", "c": "5"}}, "today": "2024-01-01"}
        outcome = self.make().evaluate_full(context)
        self.assertEqual(outcome["results"]["d"]["state"], "shown")
        self.assertEqual(outcome["parts"][self.CONDITION], [
            {"joiner": "", "text": "[a] = '1'", "result": True},
            {"joiner": "and", "text": "([b] = 2 or [a] = 'x')", "result": False},
            {"joiner": "or", "text": "[c] = 5", "result": True},
        ])
        self.assertEqual(outcome["parts"]["[b] = 2"], [{"joiner": "", "text": "[b] = 2", "result": False}])

    def test_a_part_that_cannot_be_decided_is_unknown(self):
        context = {"event": EVENT, "values": {EVENT: {}}, "today": "2024-01-01"}
        parts = self.make().evaluate_full(context)["parts"]
        self.assertEqual([part["text"] for part in parts[self.CONDITION]], ["[a] = '1'", "([b] = 2 or [a] = 'x')", "[c] = 5"])
        self.assertTrue(all(part["result"] in (True, False, None) for part in parts[self.CONDITION]))


class SplitLogicParts(unittest.TestCase):
    def test_splits_like_the_typescript_splitter(self):
        from redcap_display.visibility import split_logic_parts
        cases = {
            "[a] = 1": [("", "[a] = 1")],
            "[a] = 1 AND [b] = 2 || [c] = 3": [("", "[a] = 1"), ("AND", "[b] = 2"), ("||", "[c] = 3")],
            "([a] = 1 and [b] = 2) or 'x and y' = [c]": [("", "([a] = 1 and [b] = 2)"), ("or", "'x and y' = [c]")],
            "[brand] = 1 && [b][2] = 'it\\'s or not'": [("", "[brand] = 1"), ("&&", "[b][2] = 'it\\'s or not'")],
            "": [],
        }
        for text, expected in cases.items():
            self.assertEqual(split_logic_parts(text), expected, text)


class DeclinedReasons(unittest.TestCase):
    """``evaluate_full`` names why a calculated field has no entry in ``derived`` (extra information; the results are the same without it)."""

    def make(self):
        data = parsed(
            [field("id", "demo"), field("a", "demo"), field("bad", "demo", calc="[a] +* 2"), field("fine", "demo", calc="[a] * 2"),
             field("arm", "demo", calc="[arm-name]"), field("waiting", "demo", calc="[b] * 2"), field("b", "demo")],
            ["demo"],
            [],
        )
        return Engine(data)

    def test_each_reason_is_named(self):
        outcome = self.make().evaluate_full({"values": {"": {"id": "1", "a": "3"}}, "derive": True, "complete": True, "record": "1"})
        self.assertEqual(outcome["derived"]["fine"], "6")
        self.assertEqual(outcome["declined"], {"bad": "refused-logic", "arm": "refused-logic"})

    def test_an_input_nobody_has_is_named_unknown_without_complete(self):
        outcome = self.make().evaluate_full({"values": {"": {"id": "1", "a": "3"}}, "derive": True})
        self.assertEqual(outcome["declined"]["waiting"], "unknown-input")
        self.assertEqual(outcome["declined"]["bad"], "refused-logic")
        self.assertNotIn("fine", outcome["declined"])

    def test_nothing_is_declined_without_derive(self):
        self.assertEqual(self.make().evaluate_full({"values": {"": {"a": "3"}}})["declined"], {})
