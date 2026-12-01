"""The engine against REDCap 16.0.56 on action tags that change a field's value: ``redcap_action_tag_vectors.json``.

``php-oracle/tagprobe``-style probes put a whole annotation (``@DEFAULT='x'``, ``@SETVALUE=...``, ``@NOW``, ``@TODAY``, ``@PREFILL``, piping inside the
quoted text, ...) on a text field of the synthetic project, for each record, event and instance; REDCap says what a drawn form puts in the blank
field (``value``) and whether the form already had data (``truth``; ``@DEFAULT`` then does nothing). The engine, with derive and complete on, must give
the same value. ``@IF`` is resolved by the probe as REDCap's form does, so those rows are compared too; ``@DEFAULT='@TODAY'`` is literal text in REDCap and is compared.
``test_redcap_classic_action_tag_vectors.py`` runs the same checks on the classic project.
"""

import collections
import unittest

from tests.redcap_replay import compact_ids, load, replay_tags


class ActionTagChecks:
    vectors_file = "redcap_action_tag_vectors.json"
    minimum_rows = 2314            # 95% of the 2,436 replayed rows (every one of them matches today)
    minimum_matches = 2314

    @classmethod
    def setUpClass(cls):
        cls.vectors = load(cls.vectors_file)
        cls.rows = replay_tags(cls.vectors)

    def test_there_are_vectors(self):
        self.assertGreater(len(self.rows), self.minimum_rows)
        self.assertTrue([row for row in self.rows if row["had_data"]])
        self.assertTrue([row for row in self.rows if row["redcap"]])

    def test_conditions_and_clock_tags_are_compared(self):
        self.assertTrue([row for row in self.rows if "@IF" in row["logic"]])
        self.assertTrue([row for row in self.rows if "@TODAY" in row["logic"] or "@NOW" in row["logic"]])

    def test_a_clock_tag_inside_an_if_is_filled_exactly_when_redcap_keeps_it(self):
        rows = [row for row in self.rows if row["clock_kept"] is not None]
        self.assertTrue([row for row in rows if row["clock_kept"]])
        self.assertTrue([row for row in rows if not row["clock_kept"]])
        self.assertEqual([row for row in rows if row["verdict"] != "match"][:5], [])

    def test_every_decided_value_is_redcaps(self):
        wrong = [row for row in self.rows if row["verdict"] == "MISMATCH"]
        self.assertEqual([(row["probe"], row["logic"], row["record"], row["event"], row["instance"], row["redcap"], row["python"]) for row in wrong[:15]], [], compact_ids(self.rows))

    def test_nothing_is_left_undecided(self):
        undecided = [row for row in self.rows if row["verdict"] == "unknown"]
        self.assertEqual([(row["probe"], row["logic"], row["record"], row["redcap"]) for row in undecided[:15]], [], compact_ids(self.rows, ("unknown",)))

    def test_most_vectors_match(self):
        self.assertGreater(collections.Counter(row["verdict"] for row in self.rows)["match"], self.minimum_matches)


class AgainstRedcapActionTags(ActionTagChecks, unittest.TestCase):
    pass


if __name__ == "__main__":
    unittest.main()
