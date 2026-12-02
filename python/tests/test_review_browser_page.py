import unittest

from redcap_display.browser_page import BrowserProject, build_page, piped_smart
from redcap_display.visibility import build_model


class BrowserPageReview(unittest.TestCase):
    def setUp(self):
        parsed = {
            "forms": [{"id": "main"}, {"id": "other"}],
            "fields": [
                {"variable": "record_id", "type": "text", "form": "main"},
                {
                    "variable": "probe",
                    "type": "text",
                    "form": "main",
                    "branching": "[some_other_event][known_field] = 1 and [some_other_event][nonexistent_field][2] = 1",
                },
                {"variable": "known_field", "type": "text", "form": "other"},
            ],
            "events": [
                {"id": "page_event", "label": "Page", "arm": "1", "armName": "Arm 1", "forms": ["main"]},
                {"id": "some_other_event", "label": "Other", "arm": "1", "armName": "Arm 1", "forms": ["other"]},
            ],
            "repeatingInstruments": [{"form": "other", "event": "some_other_event"}],
            "missingDataCodes": [],
        }
        self.project = BrowserProject(build_model(parsed))

    def test_unknown_repeating_instrument_other_event_reference_gets_a_blank_input(self):
        page = build_page(self.project, {"values": {}, "instances": {}}, "page_event", "main", None)

        self.assertEqual(page.inputs["form__some_other_event"]["nonexistent_field____I2"], "")

    def test_form_url_is_resolved_by_get(self):
        smart = piped_smart(
            self.project,
            "record-1",
            "page_event",
            "main",
            None,
            {},
            {
                "redcap-base-url": "'http://example.test/'",
                "redcap-version": "'16.0.56'",
                "project-id": "3",
                "event-id": "9",
            },
        )

        self.assertEqual(
            smart.get("form-url:other"),
            "'http://example.test/redcap_v16.0.56/DataEntry/index.php?pid=3&page=other&id=record-1&event_id=9&instance=1'",
        )


if __name__ == "__main__":
    unittest.main()