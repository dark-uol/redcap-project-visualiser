"""Find the references in REDCap logic, piping and label text: a fresh port of ``extractRefs`` / ``extractEmbeds`` /
``extractSmart`` from ``src/lib/parser.ts``.

These regular expressions, not the logic tokenizer in ``logic.py``, decide the dependency graph: they also see piping inside
labels, ``{embeds}`` and action-tag text, which are not expressions. The two may differ only in the classes named in
``docs/python-first-plan.md`` (pinned by ``python/tests/test_reference_consistency.py``).

JavaScript's regular expressions and ``String.prototype.trim`` differ from Python's in what counts as white space, in what
``\\d`` and ``$`` match and in what a "character" is, so each is spelled out here to give the same answer as the TypeScript:

* white space is the ECMAScript set (``JS_WHITESPACE``), not Python's ``\\s`` (which adds U+001C-U+001F and U+0085 and lacks U+FEFF);
* digits are ``[0-9]`` (Python's ``\\d`` matches every Unicode digit) and a whole-string match uses ``fullmatch`` (not ``$``, which
  also matches before a trailing newline);
* the 120 in the token pattern counts UTF-16 code units in JavaScript and code points here, so a bracket holding more than 60
  astral characters (emoji, rare scripts) is cut at a different place. REDCap names are ASCII, so this never matters in practice.
"""

import re
from typing import List, NamedTuple, Optional

#: ECMAScript WhiteSpace + LineTerminator, the characters ``/\s/`` matches and ``String.prototype.trim`` strips.
JS_WHITESPACE = "\t\n\v\f\r                  　﻿"
_WHITESPACE_RUN = "[" + JS_WHITESPACE + "]"

_TOKEN = re.compile(r"\[([^\[\]\r\n]{1,120}?)\]")
_EVENT_PREFIX = re.compile(r"[0-9][A-Za-z0-9_]*")
_NAME = re.compile(r"([A-Za-z][A-Za-z0-9_]*)(?:\(([^)]*)\))?(?::([A-Za-z0-9_]+))?")
_EMBED = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)(?::([A-Za-z0-9_]+))?\}")
_SMART = re.compile(r"\[([a-z]+(?:-[a-z]+)+)\]")
_BRACKET_GAP = re.compile(r"\]" + _WHITESPACE_RUN + r"*\[")


def js_trim(text: str) -> str:
    """``String.prototype.trim``."""
    return text.strip(JS_WHITESPACE)


def has_bracket_gap(text: str) -> bool:
    """``/\\]\\s*\\[/.test(text)``: two bracketed tokens side by side (a ``[event][field]`` reference)."""
    return _BRACKET_GAP.search(text) is not None


class RefToken(NamedTuple):
    """One ``[name]``, ``[name(code)]`` or ``[name:mod]`` reference found in a logic string."""

    name: str
    code: str
    mod: str
    #: Another ``[..]`` follows immediately, so this token may be an event prefix (``[event][var]``).
    adjacent_next: bool


class EmbedToken(NamedTuple):
    """One ``{name}`` or ``{name:mod}`` field embedding."""

    name: str
    mod: str


def extract_refs(text: Optional[str]) -> List[RefToken]:
    """Every ``[variable]`` reference in a logic / piping / action-tag string, in order.

    Smart variables (``[event-name]``) are skipped because REDCap variable names never contain a hyphen. A token that is
    immediately followed by another bracket and is digit-led (``[12_months_arm_1][var]``) is kept as an event prefix:
    variable names cannot start with a digit. Any other token that is not a name with an optional ``(code)`` and ``:modifier``
    is dropped.
    """
    found: List[RefToken] = []
    if not text:
        return found
    matches = list(_TOKEN.finditer(text))
    for index, match in enumerate(matches):
        following = matches[index + 1] if index + 1 < len(matches) else None
        adjacent_next = following is not None and following.start() == match.end()
        raw = js_trim(match.group(1))
        if adjacent_next and _EVENT_PREFIX.fullmatch(raw):
            found.append(RefToken(raw, "", "", adjacent_next))
            continue
        parts = _NAME.fullmatch(raw)
        if parts is None:
            continue
        found.append(RefToken(parts.group(1), parts.group(2) or "", parts.group(3) or "", adjacent_next))
    return found


def extract_embeds(text: Optional[str]) -> List[EmbedToken]:
    """Field embeddings (``{name}``, ``{name:mod}``) in a label, note or section header, in order (not deduplicated)."""
    if not text:
        return []
    return [EmbedToken(match.group(1), match.group(2) or "") for match in _EMBED.finditer(text)]


def extract_smart(text: Optional[str]) -> List[str]:
    """Smart variables (``[event-name]``, ``[current-instance]`` ...): lower-case hyphenated tokens, in order (not deduplicated)."""
    return [match.group(1) for match in _SMART.finditer(text or "")]
