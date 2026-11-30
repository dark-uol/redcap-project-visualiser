"""The browser module against REDCap 16.0.56's own page JavaScript.

``redcap_browser_vectors.json`` holds what REDCap's data entry page did with the synthetic project's logic: ``php-oracle/jsprobe.php``
builds each page the way ``DataEntry`` does (``getBranchingFields``/``getCalcFields`` -> ``BranchingLogic``/``Calculate`` ->
``exportBranchingJS``/``exportJS``, smart variables piped by REDCap, the hidden inputs of other forms, events and instances) and
``php-oracle/js_oracle.mjs`` runs that JavaScript with REDCap's own ``base.js`` in Node: calculations first, in page order, each result
written back into its field, then branching, where a result ``== false`` hides the field.

``redcap_display.browser`` must agree on everything it decides; what it does not implement it declines (``unknown``) rather than guesses.
"""

import unittest

from tests.browser_replay import BASE_URL, SERVER_VECTORS, load, plain_environment, replay, replay_pages
from tests.redcap_replay import load as load_vectors


class BrowserChecks:
    """The checks, for any browser vectors file of this shape (with events, and classic): a subclass names the file and the sizes expected of it."""

    vectors_file = "redcap_browser_vectors.json"
    # Floors, each 95% of the count measured when it was set (see the comments). A test failing on one means rows vanished: find out why
    # before lowering it. Raise a floor only with more vectors behind it.
    minimum_results = 34961        # 95% of the 36,801 results the replay gives
    minimum_matches = 33675        # 95% of the 35,448 replay answers REDCap's page agrees with
    minimum_page_matches = 33923   # 95% of the 35,709 answers of the whole page as the engine does it (also the engine-level check)
    minimum_errors = 1037          # 95% of the 1,092 pages whose JavaScript threw, matched by the module throwing too
    minimum_inputs = 38340         # 95% of the 40,358 page inputs built from the records and checked against REDCap's
    minimum_smart = 855            # 95% of the 900 smart variables the engine derives itself (environment ones are not counted)
    # Ceilings on declines. They are the counts measured when set: lower them as the module learns to decide more, never raise them.
    maximum_unknown = 261          # the replay's declines (unknown) of the 36,801 results: the environment-dependent [form-url:…] it is not given
    maximum_page_unknown = 0       # the whole-page replay's declines

    @classmethod
    def setUpClass(cls):
        cls.vectors = load(cls.vectors_file)
        cls.tally, cls.rows = replay(cls.vectors, vectors_file=cls.vectors_file)
        cls.page_tally, cls.page_rows = replay_pages(cls.vectors, vectors_file=cls.vectors_file)

    def test_there_are_vectors(self):
        self.assertGreater(sum(self.tally.values()), self.minimum_results)

    def test_every_decided_answer_is_the_pages(self):
        wrong = [row for row in self.rows if row["verdict"] == "MISMATCH"]
        self.assertEqual([(row["logic"], row["kind"], row["event"], row["instance"], row["expected"], row["got"]) for row in wrong[:15]], [],
                         "%d rows; fields (record/form/field): %s" % (len(wrong), sorted({"%s/%s/%s" % (row["record"], row["form"], row["field"]) for row in wrong})[:40]))

    def test_most_answers_are_decided(self):
        self.assertGreater(self.tally["match"], self.minimum_matches)

    def test_a_page_that_throws_is_matched_by_a_throw(self):
        if self.minimum_errors:
            self.assertGreater(self.tally["error"], self.minimum_errors)
        else:
            self.assertEqual(self.tally["error"], 0)   # a project whose pages never throw

    def test_declines_stay_within_the_recorded_count(self):
        self.assertLessEqual(self.tally["unknown"], self.maximum_unknown)

    def test_pages_built_from_the_records_are_redcaps_pages(self):
        """The inputs built from a record equal the inputs REDCap rendered, and so do the smart variables it pipes (bar what depends on where REDCap runs)."""
        tally = self.page_tally
        self.assertEqual(tally["inputs DIFFER"], 0)
        self.assertGreater(tally["inputs match"], self.minimum_inputs)
        self.assertEqual(tally["smart DIFFER"], 0)
        self.assertGreater(tally["smart match"], self.minimum_smart)

    def test_a_whole_page_evaluated_as_the_engine_does_it_is_the_pages(self):
        tally, rows = self.page_tally, self.page_rows
        self.assertEqual(rows[:10], [], "%d mismatches" % tally["MISMATCH"])
        self.assertEqual(tally["MISMATCH"], 0)
        self.assertGreater(tally["match"], self.minimum_page_matches)

    def test_whole_page_declines_stay_within_the_recorded_count(self):
        self.assertLessEqual(self.page_tally["unknown"], self.maximum_page_unknown)

    def test_the_engine_evaluates_pages_as_the_browser_does(self):
        from redcap_display import Engine

        engine = Engine(load_vectors(SERVER_VECTORS[self.vectors_file])["project"])
        records = {record["name"]: record for record in self.vectors["records"]}
        compared = 0
        differing = []
        for page in self.vectors["pages"]:
            record = records[page["record"]]
            answer = engine.evaluate_browser({
                "event": page["event"], "record": page["record"], "values": record["events"], "instances": record["repeat"], "today": self.vectors["today"], "now": self.vectors["today"] + " 12:00:00",
                "environment": {**plain_environment(page["smart"]), "redcap-base-url": BASE_URL},
            })["pages"].get(page["form"] if page["instance"] is None else "%s#%d" % (page["form"], page["instance"]), {})
            for result in page["results"]:
                got = answer.get(result["field"], {"state": "absent"})   # no answer at all is a disagreement, listed with the rest
                if result["status"] != "ok" or got.get("status") == "unknown" or got.get("state") == "unknown":
                    continue
                expected = ("shown" if result["shown"] else "hidden") if result["kind"] == "branching" else result["value"]
                compared += 1
                if (got["state"] if result["kind"] == "branching" else got.get("value")) != expected:
                    differing.append("%s/%s/%s" % (page["record"], page["form"], result["field"]))
        self.assertEqual(differing[:20], [], "%d differ (record/form/field)" % len(differing))
        self.assertGreater(compared, self.minimum_page_matches)


class AgainstTheBrowser(BrowserChecks, unittest.TestCase):
    pass


if __name__ == "__main__":
    unittest.main()
