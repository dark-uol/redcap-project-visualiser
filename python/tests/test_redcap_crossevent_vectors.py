"""The engine against REDCap 16.0.56 itself, on the longitudinal project whose one repeating form is used in two events,
with instances saved in only one of them (``synth_project.py build crossevent``): ``redcap_crossevent_vectors.json``.

Recorded by the same oracle and replayed by the same checks (``ServerChecks`` in ``test_redcap_vectors.py``). See ``php-oracle/README.md``.
"""

import unittest

from tests.redcap_replay import NO_BLANK_INSTANCE, NO_DATA_IN_EVENT, REFUSED_LOGIC
from tests.test_redcap_vectors import ServerChecks


class AgainstRedcapCrossevent(ServerChecks, unittest.TestCase):
    vectors_file = "redcap_crossevent_vectors.json"
    minimum_rows = 87             # 95% of the 92 replayed rows
    minimum_matches = 87          # 95% of the 92 rows REDCap and the engine agree on
    has_rejected_logic = False
    has_byte_cutting_probes = False
    minimum_form_display_logic = 0
    maximum_without_value = {REFUSED_LOGIC: 0, NO_DATA_IN_EVENT: 0, NO_BLANK_INSTANCE: 0}


if __name__ == "__main__":
    unittest.main()
