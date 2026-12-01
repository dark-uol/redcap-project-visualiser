"""The browser module against REDCap 16.0.56's page JavaScript, on the classic project (no events): ``redcap_classic_browser_vectors.json``.

The same checks as ``test_redcap_browser_vectors.py`` (``BrowserChecks``), on the pages of the classic project. See ``php-oracle/README.md``.
"""

import unittest

from tests.test_redcap_browser_vectors import BrowserChecks


class AgainstTheClassicBrowser(BrowserChecks, unittest.TestCase):
    vectors_file = "redcap_classic_browser_vectors.json"
    # Floors, each 95% of the count measured when set; ceilings on declines are the measured counts (see BrowserChecks)
    minimum_results = 3702         # 95% of 3,897
    minimum_matches = 3451         # 95% of 3,633
    minimum_page_matches = 3593    # 95% of 3,783
    minimum_errors = 108           # 95% of 114
    minimum_inputs = 5615          # 95% of 5,911
    minimum_smart = 427            # 95% of 450
    maximum_unknown = 150
    maximum_page_unknown = 0


if __name__ == "__main__":
    unittest.main()
