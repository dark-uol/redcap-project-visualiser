"""The browser module against REDCap 16.0.56's page JavaScript, on the longitudinal project with two events and nothing repeating
(``synth_project.py build norepeat``; ``[a][current-instance]`` where no form or event repeats): ``redcap_norepeat_browser_vectors.json``.

The same checks as ``test_redcap_browser_vectors.py`` (``BrowserChecks``), on the pages of that project. See ``php-oracle/README.md``.
"""

import unittest

from tests.test_redcap_browser_vectors import BrowserChecks


class AgainstTheBrowserNorepeat(BrowserChecks, unittest.TestCase):
    vectors_file = "redcap_norepeat_browser_vectors.json"
    minimum_results = 83             # 95% of 88
    minimum_matches = 83          # 95% of 88
    minimum_page_matches = 83     # 95% of 88
    minimum_errors = 0              # no page throws
    minimum_inputs = 91           # 95% of 96
    minimum_smart = 3             # 95% of 4
    maximum_unknown = 0
    maximum_page_unknown = 0


if __name__ == "__main__":
    unittest.main()
