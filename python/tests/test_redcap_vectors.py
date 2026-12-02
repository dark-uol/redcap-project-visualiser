"""The engine against REDCap 16.0.56 itself.

``redcap_vectors.json`` holds a synthetic project (two arms, a repeating instrument, a repeating event, checkboxes, date formats),
three records, and about 500 pieces of logic. REDCap evaluated each one for every record, event and instance
(``php-oracle/``: REDCap's own PHP running headless in Docker); the engine must give the same answer. To make the vectors again,
see ``php-oracle/README.md``.

What is checked: branching logic (``REDCap::evaluateLogic``, the server's own reading of it: true unless the result is ``false``),
calculated fields (``Calculate::calculateMultipleFields``), ``@CALCTEXT``/``@CALCDATE``/``@IF``, the value a drawn form puts in a field for ``@DEFAULT`` (only when the form has no data) and ``@SETVALUE`` (``Piping::replaceVariablesInLabel``), form display logic
(``FormDisplayLogic::getEventFormsState``), field and event and instance references, and smart variables. Not covered here: the tags that only change how a field is drawn (``@HIDDEN`` itself is checked in ``test_redcap_tag_vectors.py``).
"""

import collections
import unittest

from tests.redcap_replay import NO_BLANK_INSTANCE, NO_DATA_IN_EVENT, REFUSED_LOGIC, UNEXPLAINED, compact_ids, load, replay


class ServerChecks:
    """The checks, for any vectors file of this shape (the project with events, and the classic project without): a subclass names the file."""

    vectors_file = "redcap_vectors.json"
    # Floors, each 95% of the count measured when set: a failure means rows vanished, so find out why before lowering one.
    minimum_rows = 25453           # 95% of the 26,793 replayed rows
    minimum_matches = 20938        # 95% of the 22,040 rows REDCap and the engine agree on
    has_rejected_logic = True        # REDCap refuses some of the logic (the small projects have none)
    has_byte_cutting_probes = True   # the longitudinal project's record r6 holds text that left()/mid() cut inside a character
    minimum_form_display_logic = 102   # 95% of the 108 form display logic rows
    #: How many calculated results REDCap left without a value, by reason (each row of the replay names one; ``redcap_replay.no_value_reason``). A count may fall,
    #: when a reason is understood or the oracle sees more; it must not grow.
    #: (NO_DATA_IN_EVENT went from 3217 to 3442 with the fourth round of probes: their calculated fields in the events records r2..r6 hold no data in.)
    maximum_without_value = {REFUSED_LOGIC: 906, NO_DATA_IN_EVENT: 3442, NO_BLANK_INSTANCE: 0}

    @classmethod
    def setUpClass(cls):
        cls.vectors = load(cls.vectors_file)
        cls.rows = replay(cls.vectors)

    def test_there_are_vectors(self):
        self.assertGreater(len(self.rows), self.minimum_rows)

    def test_every_decided_answer_is_redcaps(self):
        wrong = [row for row in self.rows if row["verdict"] == "MISMATCH"]
        self.assertEqual([(row["probe"], row["record"], row["event"], row["instance"], row["logic"], row["redcap"], row["python"]) for row in wrong[:15]], [], compact_ids(self.rows))

    def test_nothing_is_left_undecided(self):
        # the environment smart variables ([user-name], [project-id] ...) are supplied by the replay, as a caller must
        # Deliberate declines, by probe id and logic: d8 (calcdate([dymd], 1000000000, 'd')) asks for 1,000,000,000 days; REDCap's PHP answers 14699-08-09 through the overflow of
        # its relative-time parser, which the engine does not imitate, so it says unknown rather than guess.
        # e809/c809 (dayoftheweek('2024-01-01x')): strtotime reads the 'x' as a military time zone (UTC-11), so the weekday depends on the server's own zone
        # (REDCap's 1 is for a server at UTC); the engine does not know that zone, so it says unknown.
        deliberate = {("d8", "[dymd], 1000000000, 'd'"), ("e809", "dayoftheweek('2024-01-01x')"), ("c809", "dayoftheweek('2024-01-01x')")}
        # A server @CALCTEXT whose REDCap value is invalid UTF-8 (a multibyte character cut by left()/mid()/right(): ``value_hex`` in the vector) is declined on
        # purpose (unsupported "invalid-utf8"); the replay counts those as "declined: invalid UTF-8", not unknown, and only when the logic module gives that reason.
        undecided = [(row["probe"], row["logic"]) for row in self.rows if row["verdict"] == "unknown"]
        left = [pair for pair in undecided if pair not in deliberate]
        self.assertEqual(left[:10], [], "%d undecided: %s" % (len(left), ", ".join(sorted({probe for probe, _logic in left}))))

    def test_every_calculation_without_a_value_has_a_reason_and_is_compared(self):
        without_value = [row for row in self.rows if "reason" in row]
        self.assertEqual([row for row in without_value if row["reason"] == UNEXPLAINED][:5], [], "REDCap left these without a value for no reason found")
        counts = collections.Counter(row["reason"] for row in without_value)
        for reason, number in counts.items():
            self.assertLessEqual(number, self.maximum_without_value.get(reason, 0), reason)
        verdicts = collections.Counter(row["verdict"] for row in without_value)
        # nothing is skipped: a row with no value is compared (the engine declines or gives blank; a value is a MISMATCH)
        self.assertEqual(set(verdicts) - {"no value: both decline", "no value: blank"}, set())

    def test_the_engine_calculates_nothing_where_redcap_has_no_data(self):
        # the engine's complete mode makes no calculation in an event the record has no data in, as REDCap's server does
        rows = [row for row in self.rows if row.get("reason") == NO_DATA_IN_EVENT]
        self.assertEqual([row["python"] for row in rows if row["python"] not in (None, "")], [])

    def test_a_field_with_no_annotation_is_stored_with_a_null_misc(self):
        """What ``Records::formHasData`` relies on (its ``misc like ...`` test is NULL for a plain text field, so its value does not count as data):
        REDCap's own ``redcap_metadata`` holds NULL, not the empty string, for a field with no annotation."""
        facts = self.vectors["facts"]
        unannotated = [item["variable"] for item in self.vectors["project"]["fields"] if not item["annotation"] and item["variable"] in facts["misc"]]
        self.assertTrue(unannotated)
        for variable in unannotated:
            self.assertTrue(facts["misc"][variable]["misc_is_null"], variable)
            self.assertFalse(facts["misc"][variable]["misc_is_empty_string"], variable)
        self.assertEqual(facts["misc_counts"]["empty_string"], 0)

    def test_invalid_utf8_values_are_declined_on_purpose(self):
        declined = [row for row in self.rows if row["verdict"] == "declined: invalid UTF-8"]
        if not self.has_byte_cutting_probes:
            self.assertEqual(declined, [])
            return
        self.assertTrue(declined)
        self.assertEqual({row["kind"] for row in declined}, {"calctext"})

    def test_form_display_logic_is_compared(self):
        number = len([row for row in self.rows if row["kind"] == "fdl"])
        if self.minimum_form_display_logic:
            self.assertGreater(number, self.minimum_form_display_logic)
        else:
            self.assertEqual(number, 0)   # a project with no form display logic

    def test_logic_redcap_rejects_is_not_decided_either(self):
        rejected = [row for row in self.rows if row["verdict"] in ("both reject",)]
        self.assertEqual(bool(rejected), self.has_rejected_logic)

    def test_most_vectors_are_compared(self):
        counts = collections.Counter(row["verdict"] for row in self.rows)
        self.assertGreater(counts["match"], self.minimum_matches)


class AgainstRedcap(ServerChecks, unittest.TestCase):
    pass


if __name__ == "__main__":
    unittest.main()
