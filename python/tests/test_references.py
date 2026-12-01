"""The regex extractors, ported from src/lib/parser.ts: what they find, and the JavaScript behaviours they reproduce."""

import unittest

from redcap_display.references import extract_embeds, extract_refs, extract_smart, has_bracket_gap, js_trim


def names(text):
    return [token.name for token in extract_refs(text)]


class ExtractRefs(unittest.TestCase):
    def test_finds_plain_references_in_order_with_repeats(self):
        self.assertEqual(names("[a] + [b] * [a]"), ["a", "b", "a"])

    def test_empty_and_missing_text(self):
        self.assertEqual(extract_refs(None), [])
        self.assertEqual(extract_refs(""), [])

    def test_code_and_modifier(self):
        token = extract_refs("[sym(3)]")[0]
        self.assertEqual((token.name, token.code, token.mod), ("sym", "3", ""))
        token = extract_refs("[sym:value]")[0]
        self.assertEqual((token.name, token.code, token.mod), ("sym", "", "value"))
        token = extract_refs("[sym(3):label]")[0]
        self.assertEqual((token.name, token.code, token.mod), ("sym", "3", "label"))

    def test_smart_variables_and_hyphenated_names_are_skipped(self):
        self.assertEqual(names("[event-name] = 'x' and [a]"), ["a"])

    def test_adjacent_tokens_are_marked_so_the_graph_can_skip_event_prefixes(self):
        tokens = extract_refs("[visit_arm_1][a] and [b] [c]")
        self.assertEqual([(t.name, t.adjacent_next) for t in tokens], [("visit_arm_1", True), ("a", False), ("b", False), ("c", False)])

    def test_a_digit_led_name_is_kept_only_as_an_event_prefix(self):
        self.assertEqual(names("[12_months_arm_1][a]"), ["12_months_arm_1", "a"])
        self.assertEqual(names("[12_months_arm_1]"), [])  # not followed by a bracket: not a variable name, dropped
        self.assertEqual(names("[12_months_arm_1] [a]"), ["a"])  # a space breaks the adjacency

    def test_an_instance_suffix_is_not_a_reference_but_keeps_its_predecessor_adjacent(self):
        tokens = extract_refs("[a][2] + [b][current-instance]")
        self.assertEqual([(t.name, t.adjacent_next) for t in tokens], [("a", True), ("b", True)])

    def test_the_bracket_text_is_trimmed_with_javascripts_white_space(self):
        self.assertEqual(names("[ a ]"), ["a"])
        self.assertEqual(names("[﻿a ]"), ["a"])  # U+FEFF and U+00A0 are white space to JavaScript
        self.assertEqual(names("[\u0085a]"), [])  # U+0085 is not, though Python's str.strip would remove it

    def test_a_token_never_spans_a_newline_or_a_nested_bracket(self):
        self.assertEqual(names("[a\nb]"), [])
        self.assertEqual(names("[[a]]"), ["a"])

    def test_names_over_120_characters_are_not_seen(self):
        self.assertEqual(names("[" + "a" * 120 + "]"), ["a" * 120])
        self.assertEqual(names("[" + "a" * 121 + "]"), [])

    def test_digits_are_ascii_only(self):
        self.assertEqual(names("[١a][b]"), ["b"])  # an Arabic-Indic digit does not make an event prefix
        self.assertEqual(names("[١a]"), [])

    def test_a_name_must_match_whole(self):
        self.assertEqual(names("[a b]"), [])
        self.assertEqual(names("[1a]"), [])
        self.assertEqual(names("[a\n]"), [])


class ExtractEmbeds(unittest.TestCase):
    def test_embeds_with_and_without_modifier_in_order(self):
        tokens = extract_embeds("Other: {specify} and {x:value} {specify}")
        self.assertEqual([(t.name, t.mod) for t in tokens], [("specify", ""), ("x", "value"), ("specify", "")])

    def test_text_that_is_not_an_embed(self):
        self.assertEqual(extract_embeds("{1a} {a-b} {a b} {} {a:}"), [])
        self.assertEqual(extract_embeds(None), [])


class ExtractSmart(unittest.TestCase):
    def test_hyphenated_lower_case_tokens_only(self):
        self.assertEqual(extract_smart("[event-name] [a] [current-instance] [Event-Name] [a_b-c]"), ["event-name", "current-instance"])
        self.assertEqual(extract_smart(None), [])

    def test_repeats_are_kept(self):
        self.assertEqual(extract_smart("[event-name][event-name]"), ["event-name", "event-name"])


class JavaScriptWhiteSpace(unittest.TestCase):
    def test_trim(self):
        self.assertEqual(js_trim("﻿  a  \n"), "a")
        self.assertEqual(js_trim("\u0085a\u001c"), "\u0085a\u001c")

    def test_bracket_gap(self):
        self.assertTrue(has_bracket_gap("[a] [b]"))
        self.assertTrue(has_bracket_gap("[a] \n[b]"))
        self.assertFalse(has_bracket_gap("[a] + [b]"))
        self.assertFalse(has_bracket_gap("[a]\u0085[b]"))


if __name__ == "__main__":
    unittest.main()
