"""``@IF`` resolved before the value tags, ``:label``/``:value`` with an instance in tag piping, and ``[new-instance]``.

Each case keeps one rule of REDCap 16.0.56 readable; ``redcap_action_tag_vectors.json`` and ``redcap_classic_action_tag_vectors.json`` (probes tg83, tg90-tg111)
and the page vectors (``new-instance``) replay REDCap's own answers for all of it. REDCap source followed: ``Form::replaceIfActionTag`` (Form.php 1273) called
from ``DataEntry::renderForm`` with the page's form and instance; ``Piping.php`` 1371-1450 (``new-instance``) and 2708 (an instance after the whole field token).
"""

import unittest

from redcap_display import Engine
from redcap_display.browser_page import BrowserProject, piped_smart
from redcap_display.visibility import build_model
from tests.test_classic_pages_and_tags import CLASSIC, FIELDS, classic, complete, field

CHOICES_FIELD = field("dd", "main", type="dropdown", choices=["1", "2"])


def derived(annotation, values=None, instances=None, form="pr", **more):
    fields = FIELDS + [CHOICES_FIELD, field("t", form, annotation=annotation)]
    context = complete(values=values or {CLASSIC: {}}, instances=instances, **more)
    return Engine(classic(fields)).evaluate_full(context)["derived"]


class ConditionsAreResolvedFirst(unittest.TestCase):
    def test_the_branch_the_condition_picks_gives_the_value(self):
        text = "@IF([a] = 5, @DEFAULT='yes', @DEFAULT='no')"
        self.assertEqual(derived(text, values={CLASSIC: {"a": "5"}})["t"], "yes")
        self.assertEqual(derived(text, values={CLASSIC: {"a": "4"}})["t"], "no")

    def test_a_tag_in_the_branch_not_picked_is_not_applied(self):
        self.assertNotIn("t", derived("@IF([a] = 5, @SETVALUE='A', '')", values={CLASSIC: {"a": "4"}}))
        self.assertEqual(derived("@IF([a] = 5, @SETVALUE='A', '')", values={CLASSIC: {"a": "5"}})["t"], "A")
        self.assertEqual(derived("@DEFAULT='x' @IF([a] = 5, @SETVALUE='y', '')", values={CLASSIC: {"a": "4"}})["t"], "x")
        self.assertEqual(derived("@IF([a] = 5, @PREFILL='P', @DEFAULT='D')", values={CLASSIC: {"a": "4"}})["t"], "D")

    def test_the_precedence_and_the_form_data_rule_apply_to_what_is_left(self):
        self.assertEqual(derived("@IF([a] = 5, @PREFILL='P', @DEFAULT='D')", values={CLASSIC: {"a": "5"}})["t"], "P")
        self.assertEqual(derived("@DEFAULT='x' @IF([a] = 5, @SETVALUE='y', '')", values={CLASSIC: {"a": "5"}})["t"], "y")
        saved = {CLASSIC: {"a": "4", "note": "saved"}}
        fields = FIELDS + [field("note", "pr", annotation="@READONLY"), field("t", "pr", annotation="@IF([a] = 4, @DEFAULT='D', @SETVALUE='S')")]
        self.assertNotIn("t", Engine(classic(fields)).evaluate_full(complete(values=saved))["derived"])   # @DEFAULT leaves a form with data alone

    def test_nested_conditions(self):
        text = "@IF([a] = 5, @IF([b] = 0, @SETVALUE='ab', @SETVALUE='a'), @DEFAULT='n')"
        fields = FIELDS + [field("b", "main"), field("t", "pr", annotation=text)]
        for values, expected in (({"a": "5", "b": "0"}, "ab"), ({"a": "5", "b": "1"}, "a"), ({"a": "4", "b": "0"}, "n")):
            with self.subTest(values=values):
                self.assertEqual(Engine(classic(fields)).evaluate_full(complete(values={CLASSIC: values}))["derived"]["t"], expected)

    def test_an_unknown_condition_that_matters_makes_the_value_unknown(self):
        context = {"event": CLASSIC, "values": {CLASSIC: {}}, "derive": True, "record": "r1", "today": "2024-02-29"}
        fields = FIELDS + [field("t", "pr", annotation="@IF([a] = 5, @DEFAULT='yes', @DEFAULT='no')"), field("same", "pr", annotation="@IF([a] = 5, @DEFAULT='x', @DEFAULT='x')")]
        outcome = Engine(classic(fields)).evaluate_full(context)["derived"]
        self.assertNotIn("t", outcome)
        self.assertEqual(outcome["same"], "x")   # both branches agree, so the condition does not matter

    def test_the_condition_reads_the_form_and_the_instance_of_the_page(self):
        instances = {CLASSIC: {"rep": {"1": {"rv": ""}, "2": {"rv": ""}}}}
        outcome = derived("@IF([current-instance] = 2, @SETVALUE='two', @SETVALUE='other')", instances=instances, form="rep")
        self.assertEqual((outcome["t#1"], outcome["t#2"]), ("other", "two"))
        for form, expected in (("pr", "p"), ("rep", "r")):
            with self.subTest(form=form):
                outcome = derived("@IF([instrument-name] = 'rep', @SETVALUE='r', @SETVALUE='p')", form=form)
                self.assertEqual(outcome.get("t", outcome.get("t#1")), expected)
        outcome = derived("@IF([last-instance] = 2, @SETVALUE='l2', @SETVALUE='lx') @IF([first-instance] = 1, @PREFILL='f1', '')", instances=instances, form="rep")
        self.assertEqual(outcome["t#1"], "l2")
        self.assertEqual(derived("@IF([instrument-label] = 'pr', @SETVALUE='label', @SETVALUE='nolabel')")["t"], "label")


class AClockTagInsideAnIf(unittest.TestCase):
    """A clock tag survives ``@IF`` only in the branch the condition picks (REDCap's resolved ``tags``, probes tg116, tg117, tr116, tr117)."""

    def fill(self, annotation, values, form="pr", instances=None):
        fields = FIELDS + [field("t", form, annotation=annotation)]
        context = complete(values={CLASSIC: values}, instances=instances, now="2024-02-29 12:00:00")
        return Engine(classic(fields)).evaluate_full(context)["derived"]

    def test_the_clock_is_filled_only_when_the_condition_picks_it(self):
        annotation = "@IF([a] = 5, @TODAY, '')"
        self.assertEqual(self.fill(annotation, {"a": "5"}).get("t"), "2024-02-29")
        self.assertNotIn("t", self.fill(annotation, {"a": "7"}))

    def test_the_other_branch_may_hold_a_default(self):
        annotation = "@IF([a] = 5, @NOW, @DEFAULT='n')"
        self.assertEqual(self.fill(annotation, {"a": "5"}).get("t"), "2024-02-29 12:00:00")
        self.assertEqual(self.fill(annotation, {"a": "7"}).get("t"), "n")

    def test_each_instance_of_a_repeating_form_is_judged_with_its_own_values(self):
        annotation = "@IF([rv] = 'x', @TODAY, '')"
        instances = {CLASSIC: {"rep": {"1": {"rv": "x"}, "2": {"rv": "y"}}}}
        derived_values = self.fill(annotation, {"a": "5"}, form="rep", instances=instances)
        self.assertEqual({key: value for key, value in derived_values.items() if key.startswith("t#")}, {"t#1": "2024-02-29"})


class AnInstanceAfterALabel(unittest.TestCase):
    def test_label_and_value_of_a_field_on_a_page_without_instances(self):
        self.assertEqual(derived("@SETVALUE='[dd:label][1]'", values={CLASSIC: {"dd": "2"}})["t"], "Option 2")
        self.assertEqual(derived("@SETVALUE='[dd:value][1]'", values={CLASSIC: {"dd": "2"}})["t"], "2")
        self.assertEqual(derived("@SETVALUE='[%s][dd:label][1]'" % CLASSIC, values={CLASSIC: {"dd": "2"}})["t"], "Option 2")

    def test_the_labels_of_the_boxes_ticked_in_an_instance(self):
        instances = {CLASSIC: {"rep": {"1": {"rcb": ["1"]}, "2": {"rcb": ["1", "2"]}}}}
        self.assertEqual(derived("@SETVALUE='[rcb:label][1]'", instances=instances)["t"], "Option 1")
        self.assertEqual(derived("@SETVALUE='[rcb:label][2]'", instances=instances)["t"], "Option 1, Option 2")
        self.assertEqual(derived("@SETVALUE='[%s][rcb:label][2]'" % CLASSIC, instances=instances)["t"], "Option 1, Option 2")


class ANewInstance(unittest.TestCase):
    def test_a_field_of_a_form_that_does_not_repeat_leaves_empty_brackets(self):
        # Piping.php 1440-1446 pipes ``[a][]`` there; ``[a]`` is then replaced and ``[]`` stays text
        self.assertEqual(derived("@SETVALUE='[a][new-instance]'", values={CLASSIC: {"a": "5"}})["t"], "5[]")
        self.assertEqual(derived("@SETVALUE='x-[a][new-instance]-y'", values={CLASSIC: {"a": "5"}})["t"], "x-5[]-y")
        self.assertEqual(derived("@SETVALUE='[a][new-instance]'")["t"], "[]")

    def test_a_field_of_a_repeating_form_reads_the_instance_after_the_highest_saved(self):
        instances = {CLASSIC: {"rep": {"1": {"rv": "x"}, "3": {"rv": "y"}}}}
        self.assertEqual(derived("@SETVALUE='[rv][new-instance]'", instances=instances)["t"], "")   # [rv][4] does not exist
        instances = {CLASSIC: {"rep": {"1": {"rv": "x"}, "2": {"rv": "y"}}}}
        self.assertEqual(derived("@SETVALUE='[rv][new-instance]'", instances=instances)["t"], "")

    def test_the_bare_token_is_the_next_instance_of_the_fields_form(self):
        # Piping.php 1428-1450 with no field: the highest saved instance plus one, 2 when none is saved, nothing where the form does not repeat
        def text_on(form, instances=None):
            return derived("@DEFAULT='[new-instance]'", form=form, instances=instances, values={CLASSIC: {}}).get("t" if form != "rep" else "t#1")
        self.assertEqual(text_on("rep"), "2")
        self.assertEqual(derived("@DEFAULT='n[new-instance]'", form="rep", values={CLASSIC: {}}).get("t#1"), "n2")
        self.assertEqual(text_on("pr"), "")
        fields = FIELDS + [field("t", "rep", annotation="@SETVALUE='[new-instance]'")]
        outcome = Engine(classic(fields)).evaluate_full(complete(instances={CLASSIC: {"rep": {"1": {"rv": "x"}, "3": {"rv": "y"}}}}))
        self.assertEqual({key: value for key, value in outcome["derived"].items() if key.startswith("t#")}, {"t#1": "4", "t#3": "4"})

    def test_the_page_pipes_the_number(self):
        fields = FIELDS
        project = BrowserProject(build_model(classic(fields)))
        for form, instance, saved, expected in (("rep", 1, [1, 2, 3], "'4'"), ("rep", 1, [1], "'2'"), ("rep", 2, [1, 2], "'3'"), ("rep", 1, [], "'2'"), ("main", None, [], "''")):
            with self.subTest(form=form, saved=saved):
                smart = piped_smart(project, "r1", CLASSIC, form, instance, {(CLASSIC, "rep"): saved} if saved else {})
                self.assertEqual(smart["new-instance"], expected)


if __name__ == "__main__":
    unittest.main()
