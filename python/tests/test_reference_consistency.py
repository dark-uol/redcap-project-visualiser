"""The regex extractor (references.py) decides the dependency graph; the logic tokenizer (logic.py) decides evaluation.

docs/python-first-plan.md (Decisions) says they may differ only in named classes. This runs both over every logic string
of redcap_vectors.json and over hand-written cases, and asserts that

* the regex finds every name (variable or event prefix) the tokenizer does, except for a name over 120 characters, and
* wherever the regex finds more, the string falls in one of CLASSES; an unlisted class fails.

The corpus is synthetic evaluation probes. Before relying on "no class where the tokenizer finds more", also run this
module's ``difference_class`` over a real project's logic (kept local, never committed).
"""

import json
import os
import unittest

from redcap_display.logic import _Fail, _Field, _Syntax, _walk, parse_logic
from redcap_display.references import _TOKEN, extract_refs

DIRECTORY = os.path.dirname(os.path.abspath(__file__))
MAXIMUM_NAME = 120


def tokenizer_names(text: str) -> set[str]:
    names: set[str] = set()
    for node in _walk(parse_logic(text)):
        if isinstance(node, _Field):
            names.add(node.ref.name)
            if node.ref.event:
                names.add(node.ref.event)
    return names


def regex_names(text: str) -> set[str]:
    return {token.name for token in extract_refs(text)}


def _quoted_spans(text: str):
    spans = []
    quote = None
    start = 0
    for index, character in enumerate(text):
        if quote is None and character in "'\"":
            quote, start = character, index
        elif character == quote:
            spans.append((start, index))
            quote = None
    return spans


def _token_in_quotes(text: str) -> bool:
    spans = _quoted_spans(text)
    return any(
        start < match.start() < end
        for match in _TOKEN.finditer(text)
        for start, end in spans
    )


def _token_in_comment(text: str) -> bool:
    return (
        any(match.start() > text.find("//") for match in _TOKEN.finditer(text))
        if "//" in text
        else False
    )


def _has_rejected_node(text: str) -> bool:
    return any(isinstance(node, (_Syntax, _Fail)) for node in _walk(parse_logic(text)))


#: name -> predicate(text, kind). The first that holds names the class, so the specific ones come before the catch-all of logic that does not parse.
CLASSES = {
    "not an expression (@DEFAULT / @SETVALUE text, calcdate and calctext arguments)": lambda text, kind: kind
    not in ("branching", "calc", "if"),
    "reference inside a quoted string": lambda text, kind: _token_in_quotes(text),
    "reference inside a // comment": lambda text, kind: _token_in_comment(text),
    "unclosed bracket": lambda text, kind: text.count("[") > text.count("]"),
    "logic REDCap rejects or that does not parse (^, ==, unary minus, not(), chained comparison, whole or in part)": lambda text, kind: _has_rejected_node(
        text
    ),
}


def difference_class(text: str, kind: str = "branching") -> str | None:
    """None when the two agree (or only the allowed long-name gap), else the name of the class the difference is in; raises for an unlisted class."""
    tokenizer, regex = tokenizer_names(text), regex_names(text)
    missed = tokenizer - regex
    if missed and not all(len(name) > MAXIMUM_NAME for name in missed):
        raise AssertionError(
            f"the tokenizer finds {sorted(missed)!r} that the regex misses in {text!r}"
        )
    if not regex - tokenizer:
        return None
    for name, predicate in CLASSES.items():
        if predicate(text, kind):
            return name
    raise AssertionError(
        f"unlisted class: the regex finds {sorted(regex - tokenizer)!r} more than the tokenizer in {text!r}"
    )


HAND_WRITTEN = [
    ("[a] = 1 and [b] = 2", "branching", None),
    ("[a] = '[b]'", "branching", "reference inside a quoted string"),
    ('[a] = "x [b] y"', "branching", "reference inside a quoted string"),
    ("[a] = 1 // [b]", "branching", "reference inside a // comment"),
    ("[a] = 1 and [b", "branching", "unclosed bracket"),
    ("[" + "a" * 130 + "] = 1", "branching", None),
    ("[a][2] = 1", "branching", None),
    ("[a][current-instance] = 1", "branching", None),
    ("[a(1)] = 1", "branching", None),
    ("[a:value] = 1", "branching", None),
    ("[a(1)(2)] = 1", "branching", None),
    ("[baseline_arm_1][a] = 1", "branching", None),
    ("[12_months_arm_1][a] = 1", "branching", None),
    ("[12_months_arm_1][a][2] = 1", "branching", None),
    ("[ a ] = 1", "branching", None),
    ("[a] = 1\nand\n[b] = 2", "branching", None),
    ("[a] ^ 2", "branching", "logic REDCap rejects"),
    ("[a] == 1", "branching", "logic REDCap rejects"),
    ("-[a]", "branching", "logic REDCap rejects"),
    ("not([a] = 1)", "branching", "logic REDCap rejects"),
    ("[a] = 1 = 1", "branching", "logic REDCap rejects"),
    ("ID-[s]", "default", "not an expression"),
    ("[dymd], 3, 'd'", "calcdate", "not an expression"),
    ("[event-name] = 'x'", "branching", None),
]


class ExtractorConsistency(unittest.TestCase):
    def test_hand_written_cases_fall_in_their_named_class(self):
        for text, kind, expected in HAND_WRITTEN:
            with self.subTest(text=text):
                found = difference_class(text, kind)
                if expected is None:
                    self.assertIsNone(found)
                else:
                    self.assertIsNotNone(found)
                    self.assertTrue(
                        found.startswith(expected) or expected in found, found
                    )

    def test_a_name_over_120_characters_is_the_one_case_where_the_regex_sees_less(self):
        text = "[" + "a" * 130 + "] = 1"
        self.assertEqual(regex_names(text), set())
        self.assertEqual(tokenizer_names(text), {"a" * 130})

    def test_the_regex_finds_every_reference_the_tokenizer_does_in_every_recorded_logic_string(
        self,
    ):
        with open(
            os.path.join(DIRECTORY, "redcap_vectors.json"), encoding="utf-8"
        ) as handle:
            probes = json.load(handle)["probes"]
        kinds = {}
        for probe in probes:
            kinds.setdefault(probe["logic"], probe["kind"])
        self.assertGreater(len(kinds), 1000)
        seen = set()
        for text, kind in kinds.items():
            found = difference_class(
                text, kind
            )  # raises for a miss or an unlisted class
            if found:
                seen.add(found)
        # the corpus exercises the non-expression and rejected-logic classes; the others are covered by the hand-written cases
        self.assertEqual(len(seen), 2, seen)


if __name__ == "__main__":
    unittest.main()
