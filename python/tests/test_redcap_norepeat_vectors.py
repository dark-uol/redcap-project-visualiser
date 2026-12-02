"""The engine against REDCap 16.0.56 itself, on the longitudinal project with two events and nothing repeating
(``synth_project.py build norepeat``; ``[a][current-instance]`` where no form or event repeats): ``redcap_norepeat_vectors.json``.

Recorded by the same oracle and replayed by the same checks (``ServerChecks`` in ``test_redcap_vectors.py``). See ``php-oracle/README.md``.
"""

import unittest

from tests.redcap_replay import NO_BLANK_INSTANCE, NO_DATA_IN_EVENT, REFUSED_LOGIC
from tests.test_redcap_vectors import ServerChecks


class AgainstRedcapNorepeat(ServerChecks, unittest.TestCase):
    vectors_file = "redcap_norepeat_vectors.json"
    minimum_rows = 83             # 95% of the 88 replayed rows
    minimum_matches = 73          # 95% of the 77 rows REDCap and the engine agree on
    has_rejected_logic = False
    has_byte_cutting_probes = False
    minimum_form_display_logic = 0
    maximum_without_value = {REFUSED_LOGIC: 0, NO_DATA_IN_EVENT: 11, NO_BLANK_INSTANCE: 0}


if __name__ == "__main__":
    unittest.main()
