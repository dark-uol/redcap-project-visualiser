"""A page with no instance pipes current/previous/next-instance as '' and leaves `[field][]` (REDCap's own answers: the classic project's
page vectors for projects without events, the main ones for longitudinal projects with repeating forms)."""

import unittest

from redcap_display.browser import BrowserField, BrowserPage, evaluate, shown, stored


def make_page(events, repeating=False):
    """``events`` names the page's events: more than one means a longitudinal project here (the page is told so explicitly)."""
    fields = {"a": BrowserField("f", "text", "integer", ()), "rv": BrowserField("f", "text", "", ())}
    smart = {"current-instance": "''", "previous-instance": "''", "next-instance": "''"}
    return BrowserPage(event="e", form="f", instance=1, inputs={"form": {"a": "5", "rv": "y", "rv____I1": "x"}}, fields=fields, repeating_forms={("e", "elsewhere")} if repeating else set(),
                       repeating_events=set(), events_of_form={"f": set(events)}, missing_codes=set(), mode="branching", smart=smart,
                       today="2024-01-01", now="2024-01-01 12:00:00", saved_instances={},
                       longitudinal=len(events) > 1)


class WithoutEvents(unittest.TestCase):
    def test_all_three_read_blank(self):
        page = make_page(["e"])
        for name in ("current-instance", "previous-instance", "next-instance"):
            self.assertTrue(shown(evaluate("[rv][%s] = ''" % name, page)), name)
            self.assertFalse(shown(evaluate("[a][%s]" % name, page)), name)   # blank, not chkNull's truthy 'NaN'
        page.mode = "calculation"
        self.assertEqual(stored(evaluate("[a][current-instance]", page)), "")


class WithoutTheProject(unittest.TestCase):
    def test_a_page_that_does_not_know_its_project_does_not_guess(self):
        page = make_page(["e"])
        page.longitudinal = None
        self.assertIsNone(shown(evaluate("[rv][current-instance] = ''", page)))
        self.assertTrue(shown(evaluate("[a] = 5", page)))   # a reference without an instance does not depend on it


class WithEvents(unittest.TestCase):
    def test_current_instance_reads_the_plain_input(self):
        # DataEntry::getBranchingFields strips `][current-instance]` only for a longitudinal project that has repeating forms or events
        page = make_page(["e", "other"], repeating=True)
        self.assertFalse(shown(evaluate("[rv][current-instance] = 'x'", page)))
        self.assertTrue(shown(evaluate("[rv][current-instance] = 'y'", page)))


    def test_without_repeating_forms_it_reads_blank_as_in_a_classic_project(self):
        page = make_page(["e", "other"])
        self.assertTrue(shown(evaluate("[rv][current-instance] = ''", page)))


if __name__ == "__main__":
    unittest.main()
