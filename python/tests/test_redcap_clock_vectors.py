"""``@NOW`` / ``@TODAY`` (and ``-SERVER``, ``-UTC``): what REDCap's page writes into a blank field, from its own helpers and the branch logic of
``DataEntrySurveyCommon.js`` with a fixed clock (``php-oracle/clock_oracle.mjs``), against ``clock_fill`` and through the engine."""

import unittest

from redcap_display import Engine
from redcap_display.visibility import clock_fill
from tests.redcap_replay import load


class AgainstRedcap(unittest.TestCase):
    def setUp(self):
        self.vectors = load("redcap_clock_vectors.json")

    def test_every_case(self):
        for case in self.vectors["cases"]:
            self.assertEqual(clock_fill(case["tag"], case["fv"], self.vectors["today"], self.vectors["now"]), case["value"], case)

    def test_the_engine_fills_a_blank_field_and_leaves_a_set_one(self):
        engine = Engine({
            "forms": [{"id": "f"}], "events": [], "formLogic": [], "missingDataCodes": [],
            "fields": [
                {"variable": "id", "type": "text", "form": "f", "validation": "", "choices": []},
                {"variable": "d", "type": "text", "form": "f", "validation": "date_dmy", "choices": [], "annotation": "@TODAY"},
                {"variable": "t", "type": "text", "form": "f", "validation": "datetime_ymd", "choices": [], "annotation": "@NOW-SERVER @HIDDEN-PDF"},
            ],
        })
        context = {"values": {"": {}}, "today": self.vectors["today"], "now": self.vectors["now"], "derive": True, "complete": True}
        derived = engine.evaluate_full(context)["derived"]
        self.assertEqual(derived["d"], "29-02-2024")
        self.assertEqual(derived["t"], "2024-02-29 13:45")
        context["values"] = {"": {"d": "01-01-2020"}}
        self.assertNotIn("d", engine.evaluate_full(context)["derived"])


if __name__ == "__main__":
    unittest.main()
