"""The browser module against REDCap 16.0.56's page JavaScript, on the longitudinal project whose one repeating form is used in two events, with instances saved in only one of them (``synth_project.py build crossevent``): ``redcap_crossevent_browser_vectors.json``.

The same checks as ``test_redcap_browser_vectors.py`` (``BrowserChecks``), on the pages of that project. See ``php-oracle/README.md``.
"""

import unittest

from tests.test_redcap_browser_vectors import BrowserChecks


class AgainstTheBrowserCrossevent(BrowserChecks, unittest.TestCase):
    vectors_file = "redcap_crossevent_browser_vectors.json"
    minimum_results = 87             # 95% of 92
    minimum_matches = 83          # 95% of 88
    minimum_page_matches = 83     # 95% of 88
    minimum_errors = 3              # 95% of 4
    minimum_inputs = 153          # 95% of 162
    minimum_smart = 8             # 95% of 9
    maximum_unknown = 0
    maximum_page_unknown = 0


if __name__ == "__main__":
    unittest.main()
