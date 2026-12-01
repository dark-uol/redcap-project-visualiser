"""The engine against REDCap 16.0.56 itself, on the classic project (no events, no arms): ``redcap_classic_vectors.json``.

The same project as ``redcap_vectors.json`` made without longitudinal data (``synth_project.py build classic``), recorded by the same
oracle, replayed by the same checks (``ServerChecks`` in ``test_redcap_vectors.py``). See ``php-oracle/README.md``.
"""

import unittest

from tests.redcap_replay import NO_BLANK_INSTANCE, NO_DATA_IN_EVENT, REFUSED_LOGIC
from tests.test_redcap_vectors import ServerChecks


class AgainstRedcapClassic(ServerChecks, unittest.TestCase):
    vectors_file = "redcap_classic_vectors.json"
    minimum_rows = 4843            # 95% of the 5,098 replayed rows
    minimum_matches = 4728         # 95% of the 4,977 rows REDCap and the engine agree on
    has_byte_cutting_probes = False
    minimum_form_display_logic = 34   # 95% of the 36 form display logic rows
    maximum_without_value = {REFUSED_LOGIC: 24, NO_DATA_IN_EVENT: 0, NO_BLANK_INSTANCE: 25}


if __name__ == "__main__":
    unittest.main()
