"""Smart variables: neighbouring and first/last events, and the instance smart variables the browser page pipes."""

import unittest

from redcap_display import Engine
from redcap_display.browser import BrowserPage, evaluate
from redcap_display.browser_page import BrowserProject, piped_smart
from redcap_display.visibility import build_model
from tests.redcap_replay import load

_PROJECT = load("redcap_vectors.json")["project"]


def field(variable, form, branching=""):
    return {"variable": variable, "type": "text", "form": form, "branching": branching, "annotation": "", "validation": "", "choices": []}


def event(name, arm, forms, label=None):
    return {"id": name, "label": label or name, "arm": arm, "armName": "Arm " + arm, "forms": forms}


class NeighbouringEvents(unittest.TestCase):
    def setUp(self):
        self.engine = Engine({
            "forms": [{"id": "f"}],
            "fields": [
                field("previous_name", "f", branching="[previous-event-name] = 'visit_arm_1'"),
                field("next_name", "f", branching="[next-event-name] = 'enrol_arm_2'"),
                field("previous_blank", "f", branching="[previous-event-name] = ''"),
                field("next_blank", "f", branching="[next-event-name] = ''"),
                field("first_label", "f", branching="[first-event-label] = 'Base'"),
                field("last_label", "f", branching="[last-event-label] = 'Visit'"),
                field("next_label", "f", branching="[next-event-label] = 'Enrol'"),
                field("number", "f", branching="[event-number] = 2"),
            ],
            "formLogic": [], "missingDataCodes": [],
            "events": [event("baseline_arm_1", "1", ["f"], "Base (Arm 1: Arm 1)"), event("visit_arm_1", "1", ["f"], "Visit (Arm 1: Arm 1)"),
                       event("enrol_arm_2", "2", ["f"], "Enrol (Arm 2: Arm 2)")],
        })

    def states(self, name):
        return {key: info["state"] for key, info in self.engine.evaluate({"event": name, "complete": True, "values": {name: {}}}).items() if key in
                ("previous_name", "next_name", "previous_blank", "next_blank", "first_label", "last_label", "next_label", "number")}

    def test_exploring_mode_derives_them_too(self):
        # they come from the model and the viewed event, not the record's data, so exploring (not complete) mode works them out as well
        exploring = {key: info["state"] for key, info in self.engine.evaluate({"event": "visit_arm_1", "values": {"visit_arm_1": {}}}).items()}
        self.assertEqual(exploring["previous_name"], "hidden")
        self.assertEqual(exploring["next_name"], "shown")
        self.assertEqual(exploring["first_label"], "shown")
        self.assertEqual(exploring["number"], "shown")
        self.assertEqual({key: exploring[key] for key in exploring if key in self.states("visit_arm_1")}, self.states("visit_arm_1"))

    def test_previous_and_next_cross_arms(self):
        self.assertEqual(self.states("enrol_arm_2")["previous_name"], "shown")
        self.assertEqual(self.states("enrol_arm_2")["next_blank"], "shown")
        self.assertEqual(self.states("visit_arm_1")["next_name"], "shown")
        self.assertEqual(self.states("baseline_arm_1")["previous_blank"], "shown")

    def test_first_last_and_number_stay_in_the_arm(self):
        self.assertEqual(self.states("visit_arm_1")["first_label"], "shown")
        self.assertEqual(self.states("visit_arm_1")["last_label"], "shown")
        self.assertEqual(self.states("visit_arm_1")["number"], "shown")
        self.assertEqual(self.states("enrol_arm_2")["number"], "hidden")  # first of its arm

    def test_event_labels_are_decided(self):
        self.assertEqual(self.states("visit_arm_1")["next_label"], "shown")


class PipedInstances(unittest.TestCase):
    def setUp(self):
        self.project = BrowserProject(build_model(_PROJECT))

    def test_previous_and_next_instance_are_the_neighbouring_numbers_when_saved(self):
        saved = {("baseline_arm_1", "rep"): [1, 3]}
        piped = lambda number: piped_smart(self.project, "r5", "baseline_arm_1", "rep", number, saved)  # noqa: E731
        self.assertEqual((piped(1)["previous-instance"], piped(1)["next-instance"]), ("''", "''"))
        self.assertEqual((piped(3)["previous-instance"], piped(3)["next-instance"]), ("''", "''"))
        saved = {("baseline_arm_1", "rep"): [1, 2, 3]}
        self.assertEqual((piped(2)["previous-instance"], piped(2)["next-instance"]), ("'1'", "'3'"))

    def test_event_number_counts_within_the_arm(self):
        self.assertEqual(piped_smart(self.project, "r1", "enrol_arm_2", "pr", None, {})["event-number"], "1")

    def test_an_event_the_project_does_not_have_has_no_event_number(self):
        # left out, like any smart variable the page does not know, so logic that uses it is unknown rather than comparing a made-up 1
        smart = piped_smart(self.project, "r1", "no_such_event", "pr", None, {})
        self.assertNotIn("event-number", smart)
        page = BrowserPage(event="no_such_event", form="pr", instance=None, inputs={"pr": {}}, fields={}, repeating_forms=set(),
                           repeating_events=set(), events_of_form={}, missing_codes=set(), smart=smart, today="2024-01-01", now=None,
                           saved_instances={})
        self.assertEqual(evaluate("[event-number] = 1", page).status, "unknown")


if __name__ == "__main__":
    unittest.main()


class AnEventTheProjectDoesNotHave(unittest.TestCase):
    """Nothing is made up from the name of an event the project lacks: the event smart variables are left out, so logic reading them is declined."""

    def test_event_variables_are_left_out(self):
        project = BrowserProject(build_model(_PROJECT))
        smart = piped_smart(project, "r1", "nowhere_arm_9", "pr", None, {})
        for name in ("event-name", "event-label", "arm-label", "arm-number", "first-event-name", "last-event-name", "previous-event-name", "next-event-name",
                     "event-number"):
            self.assertNotIn(name, smart)
        self.assertIn("record-name", smart)
        self.assertIn("event-name", piped_smart(project, "r1", _PROJECT["events"][0]["id"], "pr", None, {}))
