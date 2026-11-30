"""The session/server smart variables that have a "nothing" value: REDCap's own piping (``php-oracle/envprobe.php``) against ``SESSION_DEFAULTS``."""

import unittest

from redcap_display.visibility import SESSION_DEFAULTS
from tests.redcap_replay import load


class AgainstRedcap(unittest.TestCase):
    def test_defaults_are_what_redcap_pipes(self):
        piped = load("redcap_env_vectors.json")
        for name, value in SESSION_DEFAULTS.items():
            if name in piped:   # survey-link / survey-title: REDCap pipes '' too, listed when the probe asked for them
                self.assertEqual(piped[name].strip("'"), value, name)
        self.assertGreaterEqual(len([name for name in SESSION_DEFAULTS if name in piped]), 12)


if __name__ == "__main__":
    unittest.main()
