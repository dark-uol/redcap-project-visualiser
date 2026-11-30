"""Does a field's annotation hide it? REDCap's own answer (``Form::hasHiddenOrHiddenFormActionTag`` / ``hasHiddenOrHiddenSurveyActionTag``, run by
``php-oracle/tagprobe.php``) against the engine. REDCap compares whole, case-sensitive words split on spaces, tabs and line breaks, so ``@hidden``,
``@HIDDEN,``, ``x@HIDDEN`` and ``@HIDDEN=1`` do not hide anything."""

import unittest

from redcap_display.visibility import _tag_contribution
from tests.redcap_replay import load


class AgainstRedcap(unittest.TestCase):
    def test_hidden_tags(self):
        vectors = load("redcap_tag_vectors.json")
        condition = lambda text, cell: type("Result", (), {"result": True, "missing": []})()  # noqa: E731
        compared = 0
        for item in vectors:
            if "@IF" in item["text"]:
                continue  # conditions are covered by the field vectors
            for mode in ("form", "survey"):
                self.assertEqual(_tag_contribution(item["text"], mode, condition, None).state == "hidden", item[mode], (item["text"], mode))
                compared += 1
        self.assertGreater(compared, 58)   # 95% of the 62 hidden-tag comparisons


if __name__ == "__main__":
    unittest.main()
