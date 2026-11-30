"""The engine against REDCap 16.0.56 on action tags that change a field's value, on the classic project: ``redcap_classic_action_tag_vectors.json``.

The same checks as ``test_redcap_action_tag_vectors.py`` (``ActionTagChecks``). See ``php-oracle/README.md``.
"""

import unittest

from tests.test_redcap_action_tag_vectors import ActionTagChecks


class AgainstRedcapClassicActionTags(ActionTagChecks, unittest.TestCase):
    vectors_file = "redcap_classic_action_tag_vectors.json"
    minimum_rows = 991             # 95% of the 1,044 replayed rows (every one of them matches today)
    minimum_matches = 991


if __name__ == "__main__":
    unittest.main()
