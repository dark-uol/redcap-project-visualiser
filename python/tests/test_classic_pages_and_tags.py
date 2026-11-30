"""A project without events (REDCap's one event, ``event_1_arm_1``), the text of value tags (``@DEFAULT``/``@SETVALUE``), piping, the data access group
smart variables, ``[form-url:...]`` and the value tags on a page.

Each case is a small example of what REDCap 16.0.56 does, recorded in ``redcap_classic_vectors.json``, ``redcap_action_tag_vectors.json`` and
``redcap_classic_action_tag_vectors.json`` (which replay the whole of it); the examples here keep one rule each readable.
"""

import unittest

from redcap_display import Engine
from redcap_display.browser_page import BrowserProject, build_page, evaluate_page, piped_environment, piped_smart
from redcap_display.visibility import break_tags_to_newlines, build_model, clock_fill, top_level_setvalue

CLASSIC = "event_1_arm_1"


def field(variable, form, branching="", annotation="", calc="", type="text", choices=None):
    item = {"variable": variable, "type": "calc" if calc else type, "form": form, "branching": branching, "annotation": annotation, "calc": calc, "validation": ""}
    item["choices"] = [{"code": code, "label": "Option " + code} for code in choices or []]
    return item


def classic(fields, repeating=("rep",), form_logic=()):
    forms = []
    for item in fields:
        if item["form"] not in [form["id"] for form in forms]:
            forms.append({"id": item["form"], "label": item["form"], "repeating": False})
    return {"fields": fields, "forms": forms, "formLogic": list(form_logic), "events": [], "repeatingInstruments": [{"form": form, "event": CLASSIC} for form in repeating],
            "missingDataCodes": [], "missingDataLabels": {}}


FIELDS = [
    field("a", "main"),
    field("cb", "main", type="checkbox", choices=["1", "2"]),
    field("rv", "rep"),
    field("rcb", "rep", type="checkbox", choices=["1", "2"]),
    field("probe", "pr"),
]


def complete(event=CLASSIC, values=None, instances=None, **more):
    return {"event": event, "values": {CLASSIC: {"a": "5"}, **(values or {})}, "instances": instances or {}, "complete": True, "derive": True, "record": "r1",
            "today": "2024-02-29", **more}


def state_of(_unused, branching, context, key="probe", form="pr"):  # noqa: ARG001
    """The state of a field of form ``form`` whose branching logic is ``branching``."""
    fields = [item for item in FIELDS if item["variable"] != key] + [field(key, form, branching)]
    results = Engine(classic(fields)).evaluate(context)
    return results[key if key in results else key + "#1"]["state"]   # a repeating form's blank instance is the first


class OneEventOfAClassicProject(unittest.TestCase):
    def test_the_smart_variables_of_the_event(self):
        expected = {"event-number": "1", "event-name": CLASSIC, "event-label": "Event 1", "arm-number": "1", "arm-label": "Arm 1", "first-event-name": CLASSIC,
                    "last-event-name": CLASSIC, "first-event-label": "Event 1", "last-event-label": "Event 1", "previous-event-name": "", "next-event-name": "",
                    "previous-event-label": "", "next-event-label": ""}
        for event in (CLASSIC, None, ""):
            for name, text in expected.items():
                with self.subTest(name=name, event=event):
                    self.assertEqual(state_of(None, "[%s] = '%s'" % (name, text), complete(event=event)), "shown")
                    self.assertEqual(state_of(None, "[%s] <> '%s'" % (name, text), complete(event=event)), "hidden")

    def test_names_that_are_no_smart_variable_here_are_declined(self):
        for name in ("arm-name", "is-instance", "event-id"):
            with self.subTest(name=name):
                self.assertEqual(state_of(None, "[%s] = ''" % name, complete()), "unknown")

    def test_the_event_id_is_the_installations(self):
        context = complete(values={CLASSIC: {"[event-id]": "7"}})
        self.assertEqual(state_of(None, "[event-id] = 7", context), "shown")

    def test_a_repeating_form_with_no_saved_instance_has_a_blank_instance_one_keyed_the_same_everywhere(self):
        for event in (CLASSIC, None):
            with self.subTest(event=event):
                fields = [item for item in FIELDS if item["variable"] != "rv"] + [field("rv", "rep", annotation="@DEFAULT='d'"), field("rn", "rep", calc="1 + 1")]
                outcome = Engine(classic(fields)).evaluate_full(complete(event=event))
                self.assertIn("rv#1", outcome["results"])
                self.assertNotIn("rv", outcome["results"])
                # nothing is calculated in the blank instance: with no saved instance of any repeating form Records::getData adds none for Calculate
                # (Records.php 2500, 2568, 2947-2965; redcap_classic_vectors.json record c2), a default is drawn on the form's page all the same
                self.assertEqual(outcome["derived"], {"rv#1": "d"})

    def test_a_calculation_is_made_in_the_blank_instance_once_some_repeating_form_has_a_saved_one(self):
        fields = [item for item in FIELDS if item["variable"] != "rv"] + [field("rv", "rep"), field("rn", "rep", calc="1 + 1"), field("qv", "rep2")]
        project = classic(fields, repeating=("rep", "rep2"))
        outcome = Engine(project).evaluate_full(complete(instances={CLASSIC: {"rep2": {"1": {"qv": "q"}}}}))
        self.assertEqual(outcome["derived"], {"rn#1": "2"})

    def test_form_display_logic_of_a_repeating_form_has_a_result_for_its_blank_instance(self):
        rule = {"logic": "[a] = 5", "forms": ["rep"], "formEvents": [{"form": "rep", "event": CLASSIC}]}
        results = Engine(classic(FIELDS, form_logic=[rule])).evaluate(complete())
        self.assertEqual(results["form:rep#1"]["state"], "shown")
        self.assertEqual(results["form:rep"]["state"], "shown")


class InstanceSmartVariables(unittest.TestCase):
    def test_first_and_last_instance_of_a_form_that_does_not_repeat_are_one(self):
        for name in ("first-instance", "last-instance"):
            with self.subTest(name=name):
                self.assertEqual(state_of(None, "[%s] = 1" % name, complete()), "shown")
                self.assertEqual(state_of(None, "[%s] = ''" % name, complete()), "hidden")

    def test_first_and_last_instance_are_the_saved_ones_also_when_exploring(self):
        instances = {CLASSIC: {"rep": {"2": {"rv": "x"}, "5": {"rv": "y"}}}}
        fields = FIELDS + [field("first", "rep", "[first-instance] = 2"), field("last", "rep", "[last-instance] = 5"), field("current", "rep", "[current-instance] = 2")]
        results = Engine(classic(fields)).evaluate({"event": CLASSIC, "values": {}, "instances": instances})
        self.assertEqual([results["first#2"]["state"], results["first#5"]["state"]], ["shown", "shown"])
        self.assertEqual([results["last#2"]["state"], results["last#5"]["state"]], ["shown", "shown"])
        self.assertEqual([results["current#2"]["state"], results["current#5"]["state"]], ["shown", "hidden"])

    def test_the_neighbouring_instance_of_a_field_that_does_not_repeat_is_blank(self):
        for name in ("previous-instance", "next-instance"):
            with self.subTest(name=name):
                self.assertEqual(state_of(None, "[a][%s] = ''" % name, complete()), "shown")

    def test_an_unchecked_box_of_an_unsaved_instance_is_blank_when_no_repeating_row_is_read(self):
        # ``Records::getData`` adds the blank instance 1 only with ``$hasRepeatedInstances``: data outside the repeating forms makes no difference
        # (more in test_form_has_data_and_placeholder)
        self.assertEqual(state_of(None, "[rcb(1)] = ''", complete(values={CLASSIC: {}}), form="rep"), "shown")
        self.assertEqual(state_of(None, "[rcb(1)] = ''", complete(), form="rep"), "shown")
        self.assertEqual(state_of(None, "[rcb(1)][last-instance] = ''", complete(values={CLASSIC: {}})), "shown")

    def test_an_instance_that_was_saved_has_a_form_status_of_zero(self):
        instances = {CLASSIC: {"rep": {"3": {"rv": "y"}}}}
        fields = FIELDS + [field("status", "rep", "[rep_complete] = ''")]
        results = Engine(classic(fields)).evaluate(complete(instances=instances))
        self.assertEqual(results["status#3"]["state"], "hidden")


class TheTextOfValueTags(unittest.TestCase):
    """What a drawn form puts into a blank field: ``@DEFAULT`` into a form with no data, ``@SETVALUE``/``@PREFILL`` always."""

    def value(self, annotation, values=None, instances=None, **more):
        fields = FIELDS + [field("t", "pr", annotation=annotation), field("b", "main"), field("note", "pr", annotation="@READONLY")]
        outcome = Engine(classic(fields)).evaluate_full(complete(values=values or {CLASSIC: {}}, instances=instances, **more))
        return outcome["derived"].get("t")

    def test_setvalue_beats_prefill_and_default(self):
        self.assertEqual(self.value("@PREFILL='x' @SETVALUE='y'"), "y")
        self.assertEqual(self.value("@SETVALUE='y' @PREFILL='x'"), "y")
        self.assertEqual(self.value("@DEFAULT='d' @PREFILL='x'"), "x")
        self.assertEqual(top_level_setvalue("@PREFILL='x' @SETVALUE='y'"), "y")
        self.assertEqual(top_level_setvalue("@PREFILL='x' @SETVALUE"), "")   # the tag without text wins and blanks the field

    def test_the_tag_name_and_the_quotes_are_REDCaps(self):
        self.assertIsNone(self.value("@default='x'"))
        self.assertIsNone(self.value("@DEFAULT=x"))
        self.assertIsNone(self.value("@DEFAULT('x')"))
        self.assertEqual(self.value('@DEFAULT="x"'), "x")
        self.assertEqual(self.value("@DEFAULT='it's'"), "it")
        self.assertEqual(self.value("@DEFAULT='first' @DEFAULT='second'"), "first")

    def test_a_line_break_tag_becomes_a_line_break(self):
        self.assertEqual(self.value("@DEFAULT='x<br>y'"), "x\ny")
        self.assertEqual(self.value("@SETVALUE='x<BR />y'"), "x\ny")
        self.assertEqual(break_tags_to_newlines("a<br/>b<br>c"), "a\nb\nc")

    def test_a_default_leaves_a_form_that_has_data_alone(self):
        self.assertIsNone(self.value("@DEFAULT='x'", values={CLASSIC: {"note": "saved"}}))
        self.assertEqual(self.value("@SETVALUE='x'", values={CLASSIC: {"note": "saved"}}), "x")
        # a stored un-annotated text field is not data for ``Records::formHasData`` (see test_form_has_data_and_placeholder)
        self.assertEqual(self.value("@DEFAULT='x'", values={CLASSIC: {"probe": "saved"}}), "x")

    def test_clock_tags_in_quoted_text_are_text(self):
        self.assertEqual(self.value("@DEFAULT='@TODAY'"), "@TODAY")
        self.assertEqual(self.value("@DEFAULT='[today]'"), "[today]")
        self.assertIsNone(clock_fill("@DEFAULT='@TODAY'", "", "2024-02-29", None))
        self.assertEqual(clock_fill("@TODAY", "", "2024-02-29", None), "2024-02-29")

    def test_piping_names_an_instance(self):
        instances = {CLASSIC: {"rep": {"1": {"rv": "x"}, "3": {"rv": "y"}}}}
        for text, expected in (("[rv][1]", "x"), ("[rv][3]", "y"), ("[rv][2]", ""), ("[rv][first-instance]", "x"), ("[rv][last-instance]", "y"),
                               ("[rv]", "x"), ("[a][1]", "5"), ("[a][2]", "5"), ("[%s][a]" % CLASSIC, "5"), ("[%s][rv][3]" % CLASSIC, "y"), ("<[a][1]>-[rv][3]", "<5>-y")):
            with self.subTest(text=text):
                self.assertEqual(self.value("@SETVALUE='%s'" % text, values={CLASSIC: {"a": "5"}}, instances=instances), expected)

    def test_piping_of_event_names_labels_and_what_is_no_field(self):
        values = {CLASSIC: {"a": "5"}}
        for text, expected in (("[event-name]", CLASSIC), ("[event-name][a]", "5"), ("[event-label]", "Event 1"), ("[nothere]", "[nothere]"), ("[nothere][1]", "[nothere][1]"),
                               ("[nope][nothere][2]", "[nope][nothere][2]"), ("[cb(1)]", "Unchecked"), ("[a:label]", "5")):
            with self.subTest(text=text):
                self.assertEqual(self.value("@SETVALUE='%s'" % text, values=values), expected)

    def test_a_choice_and_a_form_status_are_written_as_their_labels(self):
        fields = [field("d", "main", type="dropdown", choices=["1", "2"]), field("t", "pr", annotation="@SETVALUE='[d] [main_complete]'")]
        outcome = Engine(classic(fields)).evaluate_full(complete(values={CLASSIC: {"d": "2", "main_complete": "2"}}))
        self.assertEqual(outcome["derived"]["t"], "Option 2 Complete")


class EnvironmentOfARecord(unittest.TestCase):
    def test_the_group_of_a_record_is_the_callers_and_unknown_until_given(self):
        for name in ("record-dag-name", "record-dag-label", "record-dag-id"):
            with self.subTest(name=name):
                self.assertEqual(state_of(None, "[%s] = ''" % name, complete()), "unknown")
                self.assertEqual(state_of(None, "[%s] = ''" % name, complete(values={"": {"[%s]" % name: ""}})), "shown")
                self.assertEqual(state_of(None, "[%s] = 'g'" % name, complete(values={"": {"[%s]" % name: "g"}})), "shown")

    def test_required_environment_lists_them(self):
        fields = [field("probe", "pr", "[record-dag-name] = '' and [form-url:rep] <> '' and [user-dag-name] = ''")]
        self.assertEqual(Engine(classic(fields)).required_environment(), ["event-id", "project-id", "record-dag-name", "redcap-base-url"])

    def test_the_page_declines_a_group_it_was_not_told(self):
        engine = Engine(classic([field("a", "main"), field("probe", "pr", "[record-dag-name] = ''")]))
        context = {"event": CLASSIC, "record": "r1", "values": {CLASSIC: {"a": "5"}}, "today": "2024-02-29"}
        self.assertEqual(engine.evaluate_browser(context)["pages"]["pr"]["probe"]["state"], "unknown")
        self.assertEqual(engine.evaluate_browser({**context, "environment": {"record-dag-name": ""}})["pages"]["pr"]["probe"]["state"], "shown")


class FormUrl(unittest.TestCase):
    ENVIRONMENT = {"[redcap-base-url]": "http://x/", "[redcap-version]": "16.0.56", "[project-id]": "3", "[event-id]": "9"}

    def url(self, target, form, instances, annotation_form="pr"):
        fields = [field("a", "main"), field("rv", "rep"), field("t", form, annotation="@SETVALUE='[form-url:%s]'" % target)]
        context = complete(values={"": self.ENVIRONMENT, CLASSIC: {"a": "5"}}, instances=instances)
        return Engine(classic(fields, repeating=("rep",))).evaluate_full(context)["derived"]

    def test_the_url_is_built_from_the_installation_the_record_and_the_event(self):
        derived = self.url("main", "pr", {})
        self.assertEqual(derived["t"], "http://x/redcap_v16.0.56/DataEntry/index.php?pid=3&page=main&id=r1&event_id=9&instance=1")

    def test_the_instance_is_kept_for_the_form_that_repeats_and_reset_for_another(self):
        instances = {CLASSIC: {"rep": {"1": {"rv": "x"}, "4": {"rv": "y"}}}}
        derived = self.url("rep", "rep", instances)
        self.assertEqual(sorted((key, value[-10:]) for key, value in derived.items()), [("t#1", "instance=1"), ("t#4", "instance=4")])
        other = self.url("main", "rep", instances)
        self.assertEqual({value[-10:] for value in other.values()}, {"instance=1"})

    def test_it_is_unknown_without_the_installations_address(self):
        fields = [field("probe", "pr", "[form-url:main] <> ''")]
        self.assertEqual(Engine(classic(fields)).evaluate(complete())["probe"]["state"], "unknown")


class PageOfAClassicProject(unittest.TestCase):
    def page_of(self, fields, form, values=None, instances=None, instance=None, environment=None):
        project = BrowserProject(build_model(classic(fields)))
        record = {"values": {CLASSIC: {"a": "5", **(values or {})}}, "instances": instances or {}}
        saved = {(event, name): sorted(int(number) for number in numbered) for event, forms in record["instances"].items() for name, numbered in forms.items()}
        smart = piped_smart(project, "r1", CLASSIC, form, instance, saved, piped_environment(environment))   # plain values, as a caller gives them
        return project, smart, build_page(project, record, CLASSIC, form, instance, today="2024-02-29", now="2024-02-29 12:00:00", smart=smart)

    def test_the_event_is_the_one_REDCap_calls_event_1_arm_1(self):
        _project, smart, _page = self.page_of([field("a", "main")], "main")
        expected = {"event-number": "1", "event-name": "'event_1_arm_1'", "event-label": "'Event 1'", "arm-number": "'1'", "arm-label": "'Arm 1'",
                    "first-event-name": "'event_1_arm_1'", "last-event-name": "'event_1_arm_1'", "previous-event-name": "''", "next-event-name": "''",
                    "first-event-label": "'Event 1'", "last-event-label": "'Event 1'", "previous-event-label": "''", "next-event-label": "''"}
        self.assertEqual({name: smart[name] for name in expected}, expected)
        self.assertEqual(smart["arm-name"], "[arm-name]")

    def test_the_record_id_is_saved_in_the_first_event(self):
        # redcap_crossevent_browser_vectors.json: the id field of the first form shows the record name (probe.php saves it in the first event)
        project = BrowserProject(build_model(classic([field("record_id", "main"), field("a", "main")])))
        record = {"values": {CLASSIC: {"a": "5"}}, "instances": {}}
        page = build_page(project, record, CLASSIC, "main", None, today="2024-02-29", record_name="r1")
        self.assertEqual(page.inputs["form"]["record_id"], "r1")
        self.assertEqual(build_page(project, record, CLASSIC, "main", None, today="2024-02-29").inputs["form"]["record_id"], "")

    def test_a_repeating_form_is_known_to_repeat(self):
        project, _smart, _page = self.page_of([field("a", "main"), field("rv", "rep")], "rep", instance=1)
        self.assertTrue(project.is_repeating(CLASSIC, "rep"))
        self.assertFalse(project.is_repeating(CLASSIC, "main"))

    def test_the_group_is_not_guessed(self):
        _project, smart, _page = self.page_of([field("a", "main")], "main")
        self.assertNotIn("record-dag-name", smart)
        _project, smart, _page = self.page_of([field("a", "main")], "main", environment={"record-dag-name": ""})
        self.assertEqual(smart["record-dag-name"], "''")

    def test_a_form_url_keeps_the_page_instance_only_for_its_own_form(self):
        project, smart, _page = self.page_of([field("a", "main"), field("rv", "rep")], "rep", instance=4, environment={"redcap-base-url": "http://x/", "project-id": "3", "event-id": "9"})
        self.assertTrue(smart["form-url:rep"].endswith("instance=4'"))
        self.assertTrue(smart["form-url:main"].endswith("instance=1'"))

    def test_an_input_a_value_tag_fills_is_not_decided(self):
        fields = [field("a", "main"), field("f", "main", annotation="@DEFAULT='x'"), field("g", "main", annotation="@SETVALUE='[a]'"),
                  field("see_f", "main", "[f] = 'x'"), field("see_g", "main", "[g] = '5'"), field("see_a", "main", "[a] = 5")]
        project, _smart, page = self.page_of(fields, "main")   # only the record id is saved: the form has no data
        answers = {item["field"]: item["status"] for item in evaluate_page(project, page)}
        self.assertEqual((answers["see_f"], answers["see_g"], answers["see_a"]), ("unknown", "unknown", "ok"))

    def test_a_default_does_not_act_on_a_saved_form_or_a_field_with_a_value(self):
        # b carries an annotation: a plain un-annotated text value is not data to Records::formHasData (see test_form_has_data_and_placeholder)
        fields = [field("a", "main"), field("b", "main", annotation="@HIDDEN-PRINT"), field("f", "main", annotation="@DEFAULT='x'"), field("see_f", "main", "[f] = 'x'"),
                  field("c", "other"), field("h", "other", annotation="@DEFAULT='x'"), field("see_h", "other", "[h] = 'z'")]
        project, _smart, page = self.page_of(fields, "main", values={"b": "saved"})
        self.assertEqual({item["field"]: item["status"] for item in evaluate_page(project, page)}["see_f"], "ok")
        project, _smart, page = self.page_of(fields, "other", values={"h": "z"})
        self.assertEqual({item["field"]: item["status"] for item in evaluate_page(project, page)}["see_h"], "ok")


if __name__ == "__main__":
    unittest.main()
