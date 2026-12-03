"""REDCap logic parser and evaluator, with REDCap's own (server-side, PHP) semantics.

Pure standard library, so it runs under CPython and under Pyodide in the browser. The tokenizer and parser descend from
``src/lib/logic.ts``; the evaluator follows REDCap 16.0.56's PHP (``LogicTester``, ``Calculate``, ``Config/init_functions.php``) and is
checked against REDCap itself by ``python/tests/redcap_vectors.json`` (made with ``php-oracle/``). ``None`` means unknown (an
input that has not been given); a PHP exception reads ``false``, as in REDCap.
"""

from __future__ import annotations

import calendar
import datetime
import decimal
import functools
import math
import re
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeGuard, cast
from collections.abc import Callable, Iterable, Iterator

LogicValue = str | int | float | bool | None

# ---------------------------------------------------------------------------
# JavaScript-compatible primitives
# ---------------------------------------------------------------------------

# ECMAScript WhiteSpace + LineTerminator, which is what JS `\s` and `String.prototype.trim` use.
_WHITESPACE = "\t\n\u000b\u000c\r                  　﻿"
_WHITESPACE_SET = frozenset(_WHITESPACE)
_WHITESPACE_CLASS = "[" + re.escape(_WHITESPACE) + "]"


def is_space(character: str) -> bool:
    return character in _WHITESPACE_SET


def js_trim(text: str) -> str:
    return text.strip(_WHITESPACE)


def js_number_to_string(number: float) -> str:
    """``String(number)`` as JavaScript prints it: ``1`` not ``1.0``, exponents from 1e21 and below 1e-6."""
    if number != number:
        return "NaN"
    if number == 0:
        return "0"
    if number in (math.inf, -math.inf):
        return "Infinity" if number > 0 else "-Infinity"
    sign = "-" if number < 0 else ""
    shortest = repr(abs(number))
    mantissa, _, exponent_text = shortest.partition("e")
    whole, _, fraction = mantissa.partition(".")
    digits = whole + fraction
    point = len(whole) + (int(exponent_text) if exponent_text else 0)
    stripped = digits.lstrip("0")
    point -= len(digits) - len(stripped)
    digits = stripped.rstrip("0")
    count = len(digits)
    if count <= point <= 21:
        return sign + digits + "0" * (point - count)
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * (-point) + digits
    exponent = point - 1
    exponent_part = "e" + ("+" if exponent >= 0 else "-") + str(abs(exponent))
    if count == 1:
        return sign + digits + exponent_part
    return sign + digits[0] + "." + digits[1:] + exponent_part


def _divide(numerator: float, denominator: float) -> float:
    """IEEE division, as JavaScript does it (Python raises on a zero divisor)."""
    if denominator == 0:
        if numerator == 0 or numerator != numerator:
            return math.nan
        negative = (numerator < 0) != (math.copysign(1.0, denominator) < 0)
        return -math.inf if negative else math.inf
    return numerator / denominator


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LogicFieldRef:
    """A field reference as written in logic: ``[name]``, ``[name(code)]``, ``[event][name]``, ``[event][name(code)]``,
    each optionally followed by an instance: ``[name][2]``, ``[event][name][current-instance]``."""

    name: str
    code: str = ""
    event: str = ""
    #: '' (not given), a number as text ('2'), or one of INSTANCE_NAMES ('current-instance', 'first-instance', ...).
    instance: str = ""


#: The smart variables that may follow a field reference to say which repeating instance is meant.
INSTANCE_NAMES = frozenset(["current-instance", "previous-instance", "next-instance", "first-instance", "last-instance"])


class LogicLookup(Protocol):
    """Supplies values to the evaluator. Return ``None`` for unknown."""

    def field(self, ref: LogicFieldRef) -> str | None: ...

    def smart(self, name: str) -> str | None: ...



class LogicLookupHooks(Protocol):
    """Optional extensions a lookup may provide; each is detected at runtime, so none is required by ``LogicLookup``.

    ``today`` and ``now`` provide reproducible clocks. The others describe missing codes, piping, field wrappers, and date formats.
    """

    def today(self) -> str | None: ...

    def now(self) -> str | None: ...

    def missing_codes(self) -> Iterable[str]: ...

    def replaced_by_blank_literal(self, ref: LogicFieldRef) -> bool: ...

    def chk_null(self, ref: LogicFieldRef) -> bool: ...

    def date_order(self, ref: LogicFieldRef) -> str: ...


@dataclass(frozen=True)
class _Number:
    value: int | float


@dataclass(frozen=True)
class _Text:
    value: str


@dataclass(frozen=True)
class _Boolean:
    """``true`` / ``false`` as written in logic: PHP booleans (REDCap's lexer has its own tokens for them), not the numbers 1 and 0."""

    value: bool


@dataclass(frozen=True)
class _Field:
    ref: LogicFieldRef


@dataclass(frozen=True)
class _Smart:
    name: str


@dataclass(frozen=True)
class _Unary:
    operator: str
    operand: LogicExpression


@dataclass(frozen=True)
class _Binary:
    operator: str
    left: LogicExpression
    right: LogicExpression


@dataclass(frozen=True)
class _Call:
    name: str
    args: tuple[LogicExpression, ...]


@dataclass(frozen=True)
class _Syntax:
    pass


@dataclass(frozen=True)
class _Fail:
    """Valid to parse, but PHP throws when it runs (a chained comparison): the logic reads ``false``."""


LogicExpression = _Number | _Text | _Boolean | _Field | _Smart | _Unary | _Binary | _Call | _Syntax | _Fail


@dataclass
class LogicResult:
    value: LogicValue
    #: Field names (without event prefix) whose unknown value made the result unknown, in order of appearance.
    missing: list[str]
    #: Constructs that could not be parsed or evaluated (function names, or ``syntax``), deduplicated.
    unsupported: list[str]


@dataclass
class ConditionResult:
    #: True / False, or None when it cannot be decided.
    result: bool | None
    missing: list[str]
    unsupported: list[str]


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------


class LogicSyntaxError(Exception):
    pass


class InvalidClock(ValueError):
    """The caller injected a ``today`` or ``now`` that is not a real date or moment: an error to raise, never a result to guess."""


_FIELD_BRACKET = re.compile(r"([A-Za-z][A-Za-z0-9_]*)(?:\(([^()]*)\))?(?::[A-Za-z_]+)?")
_SMART_BRACKET = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+(?::[^\]]*)?")
_NUMBER_START = re.compile(r"(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")
#: What REDCap's server-side lexer (``LogicLexer``) takes as a number: ``(\d*\.)?\d+``. No exponent, no trailing point, no ``0x``.
_PHP_NUMBER_START = re.compile(r"(?:[0-9]*\.)?[0-9]+")
_WORD_START = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EVENT_ONLY = re.compile(r"\[" + _WHITESPACE_CLASS + r"*([0-9][A-Za-z0-9_]*)" + _WHITESPACE_CLASS + r"*\]\[")
_INSTANCE_NUMBER = re.compile(r"[0-9]+")
_OPERATORS = ["<>", "!=", "<=", ">=", "==", "&&", "||", "=", "<", ">", "+", "-", "*", "/", "^", "!"]

# A token is a tuple: (type, value). Types: number, string, field, smart, word, operator, open, close, comma.
type _Token = (
    tuple[Literal["number"], int | float]
    | tuple[Literal["string"], str]
    | tuple[Literal["field"], LogicFieldRef]
    | tuple[Literal["smart"], str]
    | tuple[Literal["word"], str]
    | tuple[Literal["operator"], str]
    | tuple[Literal["open"], None]
    | tuple[Literal["close"], None]
    | tuple[Literal["comma"], None]
)


def _read_bracket(text: str, position: int):
    close = text.find("]", position)
    if close < 0:
        raise LogicSyntaxError("unclosed bracket")
    inner = js_trim(text[position + 1 : close])
    field_match = _FIELD_BRACKET.fullmatch(inner)
    if field_match:
        return ("field", LogicFieldRef(field_match.group(1), field_match.group(2) or "", "")), close + 1
    if _SMART_BRACKET.fullmatch(inner):
        # a modifier (``:value``, ``:label``) is dropped; the argument of form-url names an instrument and is part of the variable
        return ("smart", inner if inner.startswith("form-url:") else inner.split(":")[0]), close + 1
    raise LogicSyntaxError("bad bracket")


def _read_instance(text: str, position: int):
    """An instance bracket straight after a field reference: ``[2]`` or ``[current-instance]``. Returns (instance, end), or ('', position)."""
    if position < len(text) and text[position] == "[":
        close = text.find("]", position)
        if close >= 0:
            inner = js_trim(text[position + 1 : close])
            if _INSTANCE_NUMBER.fullmatch(inner) or inner in INSTANCE_NAMES:
                return inner, close + 1
    return "", position


def _tokenize(text: str, invalid_octal: list[str] | None = None) -> list[_Token]:
    """Tokens of ``text``. With ``invalid_octal`` (a list the caller owns) numbers are read as REDCap's server lexer reads them, and then
    as PHP reads a literal: ``010`` is octal 8, and ``08`` is not a number PHP can compile, which is noted in the list. Without it, as the
    page's JavaScript reads them (``1e3``, ``5.``)."""
    tokens: list[_Token] = []
    position = 0
    length = len(text)
    while position < length:
        character = text[position]
        if is_space(character):
            position += 1
            continue
        if character == "[":
            # unique event names may start with a digit; variable names cannot, so `[12_months_arm_1][x]` is an event prefix
            event_only = _EVENT_ONLY.match(text, position)
            if event_only:
                second, end = _read_bracket(text, event_only.end() - 1)
                if second[0] != "field" or second[1].event:
                    raise LogicSyntaxError("bad event prefix")
                ref = second[1]
                instance, end = _read_instance(text, end)
                tokens.append(("field", LogicFieldRef(ref.name, ref.code, event_only.group(1), instance)))
                position = end
                continue
            first, position = _read_bracket(text, position)
            if first[0] == "field":
                # `[name][2]`: an instance follows the reference
                instance, after = _read_instance(text, position)
                if instance:
                    ref = first[1]
                    tokens.append(("field", LogicFieldRef(ref.name, ref.code, "", instance)))
                    position = after
                    continue
            if first[0] == "field" and position < length and text[position] == "[":
                # Two adjacent field brackets: the first is the event prefix.
                second, end = _read_bracket(text, position)
                if second[0] == "field" and first[1].code == "":
                    ref = second[1]
                    instance, end = _read_instance(text, end)
                    tokens.append(("field", LogicFieldRef(ref.name, ref.code, first[1].name, instance)))
                    position = end
                    continue
            tokens.append(first)
            continue
        if character in "\"'":
            value = ""
            index = position + 1
            closed = False
            while index < length:
                following = text[index]
                if following == "\\" and index + 1 < length:
                    value += text[index + 1]
                    index += 2
                elif following == character:
                    closed = True
                    index += 1
                    break
                else:
                    value += following
                    index += 1
            if not closed:
                raise LogicSyntaxError("unclosed string")
            tokens.append(("string", value))
            position = index
            continue
        if invalid_octal is not None:
            php_number_match = _PHP_NUMBER_START.match(text, position)
            if php_number_match:
                literal = php_number_match.group(0)
                value = _fit_integer(int(literal)) if "." not in literal and len(literal) <= 1000 else float(literal)   # an integer literal is an int unless it overflows
                if "." not in literal and len(literal) > 1 and literal[0] == "0":
                    if set(literal) <= set("01234567"):
                        value = _fit_integer(int(literal, 8))
                    else:
                        invalid_octal.append(literal)
                tokens.append(("number", value))
                position = php_number_match.end()
                continue
        number_match = _NUMBER_START.match(text, position) if invalid_octal is None else None
        if number_match:
            tokens.append(("number", float(number_match.group(0))))
            position = number_match.end()
            continue
        word_match = _WORD_START.match(text, position)
        if word_match:
            tokens.append(("word", word_match.group(0)))
            position = word_match.end()
            continue
        if character == "(":
            tokens.append(("open", None))
            position += 1
            continue
        if character == ")":
            tokens.append(("close", None))
            position += 1
            continue
        if character == ",":
            tokens.append(("comma", None))
            position += 1
            continue
        operator = next((candidate for candidate in _OPERATORS if text.startswith(candidate, position)), None)
        if operator is None:
            raise LogicSyntaxError("unexpected character")
        tokens.append(("operator", operator))
        position += len(operator)
    return tokens


# ---------------------------------------------------------------------------
# Parser (recursive descent). or < and < not < comparison < additive < multiplicative < power < unary
# ---------------------------------------------------------------------------


class _Parser:
    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._index = 0

    def parse_all(self) -> LogicExpression:
        expression = self._parse_or()
        if self._index < len(self._tokens):
            raise LogicSyntaxError("trailing tokens")
        return expression

    def _peek(self) -> _Token | None:
        return self._tokens[self._index] if self._index < len(self._tokens) else None

    def _is_operator(self, *values: str) -> str | None:
        token = self._peek()
        if token and token[0] == "operator" and token[1] in values:
            return token[1]
        return None

    def _is_word(self, *values: str) -> str | None:
        token = self._peek()
        if token and token[0] == "word" and token[1].lower() in values:
            return token[1].lower()
        return None

    def _parse_or(self) -> LogicExpression:
        left = self._parse_and()
        while self._is_word("or") or self._is_operator("||"):
            self._index += 1
            left = _Binary("or", left, self._parse_and())
        return left

    def _parse_and(self) -> LogicExpression:
        left = self._parse_not()
        while self._is_word("and") or self._is_operator("&&"):
            self._index += 1
            left = _Binary("and", left, self._parse_not())
        return left

    def _parse_not(self) -> LogicExpression:
        if self._is_word("not"):
            raise LogicSyntaxError("REDCap writes not as !")
        if self._is_operator("!"):
            self._index += 1
            return _Unary("not", self._parse_not())
        return self._parse_comparison()

    def _parse_comparison(self) -> LogicExpression:
        """PHP's two comparison levels, neither of which chains: ``a = b = c`` and ``a < b < c`` throw, so REDCap's answer is ``false``."""
        left = self._parse_relation()
        if self._is_operator("=="):
            raise LogicSyntaxError("REDCap takes = , not ==")
        operator = self._is_operator("=", "<>", "!=")
        if not operator:
            return left
        self._index += 1
        right = self._parse_relation()
        node: LogicExpression = _Binary("<>" if operator == "!=" else operator, left, right)
        if self._is_operator("=", "<>", "!=", "=="):
            while self._is_operator("=", "<>", "!=", "=="):
                self._index += 1
                self._parse_relation()
            return _Fail()
        return node

    def _parse_relation(self) -> LogicExpression:
        left = self._parse_additive()
        operator = self._is_operator("<", ">", "<=", ">=")
        if not operator:
            return left
        self._index += 1
        right = self._parse_additive()
        node: LogicExpression = _Binary(operator, left, right)
        if self._is_operator("<", ">", "<=", ">="):
            while self._is_operator("<", ">", "<=", ">="):
                self._index += 1
                self._parse_additive()
            return _Fail()
        return node

    def _parse_additive(self) -> LogicExpression:
        left = self._parse_multiplicative()
        while True:
            operator = self._is_operator("+", "-")
            if not operator:
                return left
            self._index += 1
            left = _Binary(operator, left, self._parse_multiplicative())

    def _parse_multiplicative(self) -> LogicExpression:
        left = self._parse_power()
        while True:
            operator = self._is_operator("*", "/")
            if not operator:
                return left
            self._index += 1
            left = _Binary(operator, left, self._parse_power())

    def _parse_power(self) -> LogicExpression:
        left = self._parse_unary()
        while self._is_operator("^"):
            # REDCap only takes `(x)^(y)`, with both sides in parentheses
            before = self._tokens[self._index - 1]
            after = self._tokens[self._index + 1] if self._index + 1 < len(self._tokens) else None
            if before[0] != "close" or after is None or after[0] != "open":
                raise LogicSyntaxError("exponent operands need parentheses")
            self._index += 1
            left = _Binary("^", left, self._parse_unary())
        return left

    def _parse_unary(self) -> LogicExpression:
        operator = self._is_operator("-", "+")
        if operator:
            # a sign belongs to a number written in the logic; REDCap does not accept it before a field, function or parenthesis
            following = self._tokens[self._index + 1] if self._index + 1 < len(self._tokens) else None
            if following is None or following[0] != "number":
                raise LogicSyntaxError("a sign is only taken before a number")
            self._index += 1
            return _Unary(operator, self._parse_unary())
        return self._parse_primary()

    def _parse_primary(self) -> LogicExpression:
        token = self._peek()
        if token is None:
            raise LogicSyntaxError("unexpected end")
        self._index += 1
        if token[0] == "number":
            return _Number(token[1])
        if token[0] == "string":
            return _Text(token[1])
        if token[0] == "field":
            return _Field(token[1])
        if token[0] == "smart":
            return _Smart(token[1])
        if token[0] == "open":
            inner = self._parse_or()
            following = self._peek()
            if following is None or following[0] != "close":
                raise LogicSyntaxError("expected )")
            self._index += 1
            return inner
        if token[0] == "word":
            value = token[1]
            following = self._peek()
            if following is None or following[0] != "open":
                lowered = value.lower()
                if lowered in ("true", "false"):
                    return _Boolean(lowered == "true")
                raise LogicSyntaxError("bare word")
            self._index += 1
            args: list[LogicExpression] = []
            following = self._peek()
            if following is not None and following[0] == "close":
                self._index += 1
            else:
                while True:
                    args.append(self._parse_or())
                    separator = self._peek()
                    self._index += 1
                    if separator is not None and separator[0] == "comma":
                        continue
                    if separator is not None and separator[0] == "close":
                        break
                    raise LogicSyntaxError("bad argument list")
            return _Call(value.lower(), tuple(args))
        raise LogicSyntaxError("unexpected token")


#: The parser recurses about ten frames per nesting level and REDCap takes ``if()`` a hundred deep, so while parsing and evaluating the
#: limit is raised to leave room for roughly 250 levels. Modest on purpose: on CPython below 3.11 every frame uses the C stack too.
_RECURSION_LIMIT = 4000


#: The recursion limit is process-wide, so the raise is counted: the first guard to enter raises it, the last to leave restores the limit
#: it saved. Guarded by a lock, so two threads evaluating at once cannot restore each other's limit; re-entry from one thread just counts.
_RECURSION_LOCK = threading.RLock()
_recursion_depth = 0  # guarded by _RECURSION_LOCK
_recursion_saved_limit = 0  # guarded by _RECURSION_LOCK: the limit before the first guard raised it


@contextmanager
def _deep_recursion():
    global _recursion_depth, _recursion_saved_limit
    with _RECURSION_LOCK:
        if _recursion_depth == 0:
            _recursion_saved_limit = sys.getrecursionlimit()
            if _recursion_saved_limit < _RECURSION_LIMIT:
                sys.setrecursionlimit(_RECURSION_LIMIT)
        _recursion_depth += 1
    try:
        yield
    finally:
        with _RECURSION_LOCK:
            _recursion_depth -= 1
            if _recursion_depth == 0:
                sys.setrecursionlimit(_recursion_saved_limit)


@functools.lru_cache(maxsize=4096)
def parse_logic(text: str) -> LogicExpression:
    """Parse REDCap logic (cached by text: the tree is immutable, and the same logic is judged for every cell and round).

    Never raises: unparseable input (or nesting too deep to follow) yields an expression that evaluates to unknown, unsupported ``syntax``.
    """
    try:
        with _deep_recursion():
            invalid_octal: list[str] = []
            expression = _Parser(_tokenize(text, invalid_octal)).parse_all()
            # ``08``: PHP refuses to compile the whole expression, so (as with a chained comparison) the logic reads false
            return _Fail() if invalid_octal else expression
    except (LogicSyntaxError, RecursionError, ValueError):
        return _Syntax()




# ---------------------------------------------------------------------------
# Evaluator: PHP semantics, as REDCap's server side (LogicTester, Calculate, Config/init_functions.php) runs logic
#
# Values are PHP values: bool, int, float (NaN included) and str. Wherever this differs from JavaScript (and from what this module
# did before) it is on purpose: the reference is REDCap 16.0.56 itself, checked by php-oracle/ and python/tests/redcap_vectors.json.
# ---------------------------------------------------------------------------

_UNSUPPORTED = object()
PhpValue = str | int | float | bool
_PHP_SPACE = " \t\n\r\x0b\f"
_PHP_SPACE_CLASS = "[" + re.escape(_PHP_SPACE) + "]*"
_NUMBER_BODY = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
_NUMERIC_TEXT = re.compile(_PHP_SPACE_CLASS + _NUMBER_BODY + _PHP_SPACE_CLASS)
_LEADING_NUMERIC = re.compile(_PHP_SPACE_CLASS + _NUMBER_BODY)
_INTEGER_SHAPE = re.compile(r"[-+]?[0-9]+")


class PhpError(Exception):
    """What PHP would throw (TypeError, DivisionByZeroError, ...): REDCap catches it and the whole logic reads ``false``."""


def _is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_nan(value: object) -> bool:
    return isinstance(value, float) and value != value


def php_is_numeric(value: object) -> TypeGuard[str | int | float]:
    if _is_number(value):
        return True
    return isinstance(value, str) and _NUMERIC_TEXT.fullmatch(value) is not None


#: PHP's integers are 64-bit; Python's are unbounded, so every result that could leave the range goes through ``_fit_integer``.
_PHP_INT_MAX = 2 ** 63 - 1
_PHP_INT_MIN = -(2 ** 63)


def _fit_integer(value: int | float) -> int | float:
    """An int that does not fit PHP's 64-bit integer becomes a float, as PHP's arithmetic overflows."""
    if isinstance(value, int) and not isinstance(value, bool) and not _PHP_INT_MIN <= value <= _PHP_INT_MAX:
        try:
            return float(value)
        except OverflowError:
            return math.inf if value > 0 else -math.inf   # PHP's float of a 309-digit integer is INF
    return value


def php_number(text: str) -> int | float:
    """The number a numeric (or leading-numeric) string means: an int when it is written as one and fits, else a float."""
    match = _LEADING_NUMERIC.match(text)
    if match is None:
        raise PhpError("non-numeric value")
    token = match.group(0).strip(_PHP_SPACE)
    if _INTEGER_SHAPE.fullmatch(token) and len(token) <= 1000:
        return _fit_integer(int(token))
    return float(token)   # a float, or digits so many that PHP's integer overflowed to a float (INF past 308 digits)


def php_to_number(value: PhpValue) -> int | float:
    """An operand of arithmetic. A string that is not numeric at all (``''`` too) is a TypeError in PHP 8."""
    if isinstance(value, bool):
        return int(value)
    if _is_number(value):
        return value  # type: ignore[return-value]
    if isinstance(value, str) and _LEADING_NUMERIC.match(value):
        return php_number(value)
    raise PhpError("non-numeric value")


def php_truth(value: PhpValue) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value not in ("", "0")
    return value != 0  # NaN is truthy


def php_to_text(value: PhpValue) -> str:
    if isinstance(value, bool):
        return "1" if value else ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:
            return "NAN"
        if value in (math.inf, -math.inf):
            return "INF" if value > 0 else "-INF"
        if value == 0:
            return "-0" if math.copysign(1.0, value) < 0 else "0"
        text = f"{value:.14G}"
        if "E" in text:
            mantissa, exponent = text.split("E")
            if "." not in mantissa:
                mantissa += ".0"
            sign = exponent[0]
            digits = exponent[1:].lstrip("0") or "0"
            return mantissa + "E" + sign + digits
        return text
    return value


def _php_trim(text: str) -> str:
    return text.strip(" \t\n\r\x00\x0b")


def is_nan_null(value: object) -> bool:
    return _is_nan(value) or value is None or value in ("", "NaN", "NAN")


_COMMA_DECIMAL = re.compile(_PHP_SPACE_CLASS + r"[-+]?[0-9]+,[0-9]+" + _PHP_SPACE_CLASS)


def chk_null(value: str) -> int | float:
    """REDCap's ``chkNull``: a number from a numeric value, NaN from a blank or non-numeric one (``3,5`` is 3.5)."""
    if _COMMA_DECIMAL.fullmatch(value):
        value = value.replace(",", ".")
    if value == "0":
        return 0
    if value == "" or value == "NaN" or not php_is_numeric(value):
        return math.nan
    return php_number(cast(str, value))


def _compare(operator: str, left: PhpValue, right: PhpValue) -> bool:
    """PHP 8 loose comparison. NaN is unordered: every comparison is false except ``<>``."""
    left_value: Any
    right_value: Any
    if isinstance(left, bool) or isinstance(right, bool):
        left_value = php_truth(left)
        right_value = php_truth(right)
    elif _is_nan(left) or _is_nan(right):
        return operator == "<>"
    elif _is_number(left) and _is_number(right):
        left_value, right_value = left, right
    elif _is_number(left) and isinstance(right, str):
        number, text = left, right
        if php_is_numeric(text):
            left_value, right_value = number, php_number(cast(str, text))
        else:
            left_value, right_value = php_to_text(number), text
    elif isinstance(left, str) and _is_number(right):
        number, text = right, left
        if php_is_numeric(text):
            left_value, right_value = php_number(cast(str, text)), number
        else:
            left_value, right_value = text, php_to_text(number)
    elif isinstance(left, str) and isinstance(right, str) and php_is_numeric(left) and php_is_numeric(right):
        left_value, right_value = php_number(cast(str, left)), php_number(cast(str, right))
    else:
        left_value, right_value = left, right
    if operator == "=":
        return left_value == right_value
    if operator == "<>":
        return left_value != right_value
    if operator == "<":
        return cast(Any, left_value) < cast(Any, right_value)
    if operator == ">":
        return cast(Any, left_value) > cast(Any, right_value)
    if operator == "<=":
        return cast(Any, left_value) <= cast(Any, right_value)
    return cast(Any, left_value) >= cast(Any, right_value)


def _compare_null_safe(operator: str, left: PhpValue, right: PhpValue) -> bool:
    """``chkNullCompare``: two numeric fields compared, a blank (NaN) one reading as ''. ``5 > blank`` and ``blank < 5`` are always false."""
    left_nan, right_nan = _is_nan(left), _is_nan(right)
    if (left_nan and not right_nan and operator in ("<", "<=")) or (not left_nan and right_nan and operator in (">", ">=")):
        return False
    return _compare(operator, "" if left_nan else left, "" if right_nan else right)


def _round_half_away(value: float, digits: int) -> float:
    if not math.isfinite(value):
        return value
    # A double has at most 17 significant digits in a range of about 600 decimal places, so places beyond that change nothing; clamping
    # keeps the exact arithmetic (made wide enough for it) finite.
    digits = max(-400, min(400, digits))
    if digits < -308 and value != 0:   # PHP divides by 10 ** -digits, which is INF here: the quotient is exactly zero, and rounding it gives +0
        return 0.0
    quantum = decimal.Decimal(1).scaleb(-digits)
    with decimal.localcontext() as exact:
        exact.prec = 1000
        return float(decimal.Decimal(repr(value)).quantize(quantum, rounding=decimal.ROUND_HALF_UP))


def _power_of_ten(exponent: int | float) -> float:
    """``10 ** exponent`` as PHP's ``pow`` has it: INF past the range of a double, 0 below it."""
    try:
        return math.pow(10.0, float(exponent))
    except OverflowError:  # includes an exponent too large for a double
        return math.inf


def php_is_integer(value: object) -> TypeGuard[str | int | float]:
    """REDCap's ``isinteger``: an integer written without leading zeros."""
    if value is None or value == "" or isinstance(value, bool):
        return False
    text = _php_trim(value if isinstance(value, str) else php_to_text(cast(PhpValue, value)))
    if not _INTEGER_SHAPE.fullmatch(text):
        return False
    digits = text.lstrip("+-")
    return digits == "0" or not digits.startswith("0")


def php_is_number_function(value: object) -> bool:
    """REDCap's ``isnumber``."""
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        text = php_to_text(cast(PhpValue, value))
    text = _php_trim(text)
    if not php_is_numeric(text):
        return False
    text = cast(str, text)
    unsigned = text[1:] if text[:1] in "+-" else text
    if len(unsigned) > 1 and unsigned[0] == "0" and "." not in unsigned:
        return False
    return True


#: What "today" and "now" mean: an ISO date, from the lookup or the system clock.
Today = Callable[[], str]

_INJECTED_TODAY = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")


def _parse_injected_today(text: str) -> str:
    """An injected ``today`` as written; raises on anything but a real calendar date from year 1000 to 9999."""
    match = _INJECTED_TODAY.fullmatch(text)
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if year >= 1000 and 1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]:
            return text
    raise InvalidClock(f'today must be a calendar date written YYYY-MM-DD (year 1000 to 9999), not "{text}"')


def _today_of(lookup: LogicLookup) -> Today:
    """The injected date when the lookup supplies one (its ``today()``), else the system clock's local date."""

    def today() -> str:
        supply = getattr(lookup, "today", None)
        injected = supply() if supply is not None else None
        if injected is not None:
            return _parse_injected_today(injected)
        return datetime.date.today().isoformat()

    return today


class Undecided(Exception):
    """The evaluator declines to answer: the result is unknown, and ``construct`` is what it could not decide."""

    def __init__(self, construct: str) -> None:
        super().__init__(construct)
        self.construct = construct


class ClockUnknown(Undecided):
    """Logic asked for ``'now'`` and the lookup has no moment to give: the result is unknown, not midnight."""

    def __init__(self) -> None:
        super().__init__("now")


#: What "now" means: an ISO moment ``YYYY-MM-DD HH:MM:SS``, raising ClockUnknown when none was injected.
Now = Callable[[], str]

_INJECTED_NOW = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}) ([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?")


def _parse_injected_now(text: str) -> str:
    """An injected ``now`` (``YYYY-MM-DD HH:MM[:SS]``) as ``YYYY-MM-DD HH:MM:SS``; raises InvalidClock on anything else."""
    match = _INJECTED_NOW.fullmatch(text)
    if match and int(match.group(2)) < 24 and int(match.group(3)) < 60 and int(match.group(4) or 0) < 60:
        return "{} {}:{}:{}".format(_parse_injected_today(match.group(1)), match.group(2), match.group(3), match.group(4) or "00")
    raise InvalidClock(f'now must be written YYYY-MM-DD HH:MM:SS, not "{text}"')


def _now_of(lookup: LogicLookup) -> Now:
    """The injected moment when the lookup supplies one (its ``now()``, ``YYYY-MM-DD HH:MM[:SS]``), else ClockUnknown."""

    def now() -> str:
        supply = getattr(lookup, "now", None)
        injected = supply() if supply is not None else None
        if not injected:
            raise ClockUnknown()
        return _parse_injected_now(injected)

    return now


def _days_from_civil(year: int, month: int, day: int) -> int:
    """Days since 1970-01-01 of a proleptic Gregorian date; month and day may overflow, as in PHP's ``mktime``."""
    year += (month - 1) // 12
    month = (month - 1) % 12 + 1
    year -= month <= 2
    era = year // 400
    year_of_era = year - era * 400
    day_of_year = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5
    day_of_era = year_of_era * 365 + year_of_era // 4 - year_of_era // 100 + day_of_year
    return era * 146097 + day_of_era - 719468 + (day - 1)


def _civil_from_days(days: int) -> tuple[int, int, int]:
    """The inverse of ``_days_from_civil``: (year, month, day) of a day count since 1970-01-01, for any year."""
    shifted = days + 719468
    era = shifted // 146097
    day_of_era = shifted - era * 146097
    year_of_era = (day_of_era - day_of_era // 1460 + day_of_era // 36524 - day_of_era // 146096) // 365
    day_of_year = day_of_era - (365 * year_of_era + year_of_era // 4 - year_of_era // 100)
    month_index = (5 * day_of_year + 2) // 153
    day = day_of_year - (153 * month_index + 2) // 5 + 1
    month = month_index + 3 if month_index < 10 else month_index - 9
    return year_of_era + era * 400 + (month <= 2), month, day


def _seconds_of_time(text: str) -> int | float:
    """``timeToSeconds``: NaN for a value with no ``:`` (a blank time), and PHP's reading of each part (``30am`` is 30; text is an error)."""
    if ":" not in text:
        return math.nan
    parts = text.split(":")
    return php_to_number(parts[0]) * 3600 + php_to_number(parts[1]) * 60 + (0 if len(parts) < 3 else php_to_number(parts[2]) * 1)


def _php_int(text: str) -> int:
    match = re.match(_PHP_SPACE_CLASS + r"[-+]?[0-9]+", text)
    if match is None:
        return 0
    token = match.group(0)
    digits = token.strip(_PHP_SPACE).lstrip("+-")
    return int(token) if len(digits) <= 1000 else 0


def _datediff(first_date: str, second_date: str, unit: str, signed: PhpValue, signed_extra: PhpValue, today: Today, now: Now) -> PhpValue:
    """``datediff`` as REDCap's PHP does it: the dates are ISO (stored values always are), 'today' is the injected date and 'now' the
    injected moment (unknown when none was injected)."""
    if unit in ("", None):
        return math.nan
    first_date, second_date = _php_trim(first_date), _php_trim(second_date)
    today_text = today()
    if _php_trim(php_to_text(signed)).lower() in ("ymd", "dmy", "mdy"):
        signed = signed_extra
    now_text = None
    if first_date.lower() == "today":
        first_date = today_text
    elif first_date.lower() == "now":
        first_date = now_text = now()
    if second_date.lower() == "today":
        second_date = today_text
    elif second_date.lower() == "now":
        second_date = now_text = now()
    is_signed = signed is True or signed in ("true", 1, "1")
    first_is_today, second_is_today = first_date == today_text, second_date == today_text
    first_is_now, second_is_now = now_text is not None and first_date == now_text, now_text is not None and second_date == now_text
    checked = second_date if first_is_today else first_date
    colons = checked.count(":")
    if first_is_now or second_is_now:
        datatype = "datetime_seconds"
        if colons == 1:
            if first_is_now:
                second_date += ":00" if second_date != "" else ""
            else:
                first_date += ":00" if first_date != "" else ""
        elif colons == 0:
            if first_is_now:
                second_date += " 00:00:00" if second_date != "" else ""
            else:
                first_date += " 00:00:00" if first_date != "" else ""
        if first_is_now:
            if len(second_date) == 8:
                second_date = today_text + " " + second_date
        elif len(first_date) == 8:
            first_date = today_text + " " + first_date
    elif colons == 1:
        datatype = "datetime" if "-" in checked else "time"
    elif colons > 1:
        datatype = "datetime_seconds" if "-" in checked else "time"
    else:
        datatype = "date"
    if len(first_date) != len(second_date):
        longer_is_first = len(first_date) > len(second_date)
        longer, shorter = (first_date, second_date) if longer_is_first else (second_date, first_date)
        if shorter != "":
            if len(longer) == 16:
                shorter += " 00:00" if len(shorter) == 10 else ""
                datatype = "datetime"
            elif len(longer) == 19:
                shorter += " 00:00:00" if len(shorter) == 10 else (":00" if len(shorter) == 16 else "")
                datatype = "datetime_seconds"
            first_date, second_date = (longer, shorter) if longer_is_first else (shorter, longer)
    if datatype == "time" and not first_is_today and not second_is_today:
        seconds = _seconds_of_time(second_date) - _seconds_of_time(first_date)
        return _scale_seconds(seconds if is_signed else abs(seconds), unit, "time")
    if datatype == "time":
        return math.nan
    if "-" not in first_date or "-" not in second_date or first_date == "" or second_date == "":
        return math.nan
    first_parts, second_parts = first_date.split(" "), second_date.split(" ")
    first_seconds = _seconds_of_time(first_parts[1]) if len(first_parts) > 1 and first_parts[1] not in ("", "0") else 0
    second_seconds = _seconds_of_time(second_parts[1]) if len(second_parts) > 1 and second_parts[1] not in ("", "0") else 0
    first_date_parts = first_parts[0].split("-") + ["0", "0"]
    second_date_parts = second_parts[0].split("-") + ["0", "0"]
    start = _days_from_civil(_php_int(first_date_parts[0]), _php_int(first_date_parts[1]), _php_int(first_date_parts[2])) * 86400 + first_seconds
    end = _days_from_civil(_php_int(second_date_parts[0]), _php_int(second_date_parts[1]), _php_int(second_date_parts[2])) * 86400 + second_seconds
    seconds = end - start
    return _scale_seconds(seconds if is_signed else abs(seconds), unit, datatype)


def _scale_seconds(seconds: int | float, unit: str, datatype: str) -> PhpValue:
    if unit == "s":
        return seconds
    if unit == "m":
        return seconds / 60
    if unit == "h":
        return seconds / 3600
    if unit == "d":
        return float(_round_half_away(seconds / 86400, 0)) if datatype == "date" else seconds / 86400
    if unit == "M":
        return seconds / 2630016
    if unit == "y":
        return seconds / 31556952
    return math.nan


_TIME_OF_DAY = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "M": 2630016, "y": 31556952}


def _calcdate(start: str, offset: PhpValue, unit: str, datatype: str, today: Today, now: Now) -> PhpValue:
    """``calcdate`` (what ``@CALCDATE`` builds): a date, time-stamped as the field is, ``offset`` units from ``start``. The sum is made
    in whole days and seconds, so it holds for any year (PHP's ``date`` prints ``-0714`` and ``102024`` as REDCap does)."""
    if unit == "" or not php_is_numeric(offset) or _is_nan(offset):
        return math.nan
    start = _php_trim(start)
    if start.lower() == "today":
        start = today()
    elif start.lower() == "now":
        start = now()
    colons = start.count(":")
    kind = "datetime" if colons == 1 else "datetime_seconds" if colons > 1 else "date"
    if "-" not in start or start == "":
        return math.nan
    pieces = start.split(" ")
    clock = pieces[1] if len(pieces) > 1 and pieces[1] else "00:00:00"
    if kind == "datetime":
        clock += ":00"
    if not _TIME_OF_DAY.fullmatch(clock):
        clock = "00:00:00"
    parts = pieces[0].split("-")
    if len(parts) < 3 or unit not in _UNIT_SECONDS:
        return math.nan
    if not all(re.fullmatch(r"[0-9]+", part) for part in parts[:3]):
        raise PhpError("not a date")
    try:
        year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError:
        raise PhpError("not a date") from None
    if not (1 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]):
        raise PhpError("not a date")
    seconds = float(php_to_number(offset)) * _UNIT_SECONDS[unit]
    if not math.isfinite(seconds):
        return math.nan
    with decimal.localcontext() as exact:
        exact.prec = 1000
        shift = int(decimal.Decimal(repr(seconds)).to_integral_value(rounding=decimal.ROUND_HALF_UP))
    if abs(shift) >= 10 ** 13:  # REDCap's own answer for a shift this large (PHP's relative-time parser) is not reproduced: decline
        raise Undecided("calcdate")
    total = _days_from_civil(year, month, day) * 86400 + int(clock[0:2]) * 3600 + int(clock[3:5]) * 60 + int(clock[6:8]) + shift
    days, rest = divmod(total, 86400)
    result_year, result_month, result_day = _civil_from_days(days)
    year_text = ("-" if result_year < 0 else "") + f"{abs(result_year):04d}"
    text = f"{year_text}-{result_month:02d}-{result_day:02d}"
    if datatype == "datetime":
        return f"{text} {rest // 3600:02d}:{rest % 3600 // 60:02d}"
    if datatype == "datetime_seconds":
        return f"{text} {rest // 3600:02d}:{rest % 3600 // 60:02d}:{rest % 60:02d}"
    return text


def _numeric_arguments(args: list[PhpValue]) -> list[str]:
    """The arguments of sum, min, mean ...: trimmed text, and only what is numeric (blank, NaN and words are left out)."""
    found: list[str] = []
    for value in args:
        text = _php_trim(php_to_text(value))
        if php_is_numeric(text):
            found.append(cast(str, text))
    return found


def _php_sum(numbers: list[str]) -> int | float:
    total: int | float = 0
    for number in numbers:
        total = _fit_integer(total + php_number(number))
    return total


def _divide_php(numerator: int | float, denominator: int | float) -> int | float:
    if denominator == 0:
        raise PhpError("division by zero")
    result = numerator / denominator if not (isinstance(numerator, int) and isinstance(denominator, int)) else (
        numerator // denominator if numerator % denominator == 0 else numerator / denominator)
    return _fit_integer(result)


def _php_round(value: PhpValue | None, digits: PhpValue) -> PhpValue:
    if value is None or value == "" or not php_is_integer(digits) or not php_is_numeric(value):
        return math.nan
    number = php_number(value) if isinstance(value, str) else value
    return _round_half_away(float(number), int(php_number(digits) if isinstance(digits, str) else digits))


def _no_clock() -> str:
    raise ClockUnknown()


def _text_at(args: list[PhpValue], index: int) -> str:
    return php_to_text(args[index]) if index < len(args) else ""


def _number_at(args: list[PhpValue], index: int) -> int | float:
    if index >= len(args):
        raise PhpError("missing argument")
    return php_to_number(args[index])


def _call_round(args: list[PhpValue], today, codes, now):
    return _php_round(args[0] if args else None, args[1] if len(args) > 1 else 0)


def _round_directed(args: list[PhpValue], rounder: Callable[[float], int]) -> PhpValue:
    number, digits = (args[0] if args else None), (args[1] if len(args) > 1 else 0)
    if number is None or number == "" or not php_is_integer(digits) or not php_is_numeric(number):
        return math.nan
    factor = _power_of_ten(-1 * php_to_number(digits))
    scaled = _divide(float(php_to_number(number)), factor)
    if not math.isfinite(scaled):
        return scaled
    # PHP's ceil/floor keep the sign of a zero: REDCap stores -0 for roundup(-0.0001,2) (redcap_vectors.json)
    return math.copysign(float(rounder(scaled)), scaled) * factor


def _call_roundup(args, today, codes, now):
    return _round_directed(args, math.ceil)


def _call_rounddown(args, today, codes, now):
    return _round_directed(args, math.floor)


def _call_sqrt(args, today, codes, now):
    value = float(_number_at(args, 0))
    return math.nan if value < 0 or value != value else math.sqrt(value)


def _call_abs(args, today, codes, now):
    return _fit_integer(abs(_number_at(args, 0)))


def _extreme(args: list[PhpValue], chooser: Callable) -> PhpValue:
    found = _numeric_arguments(args)
    if not found:
        return math.nan
    return chooser(found, key=lambda item: php_number(item))


def _call_min(args, today, codes, now):
    return _extreme(args, min)


def _call_max(args, today, codes, now):
    return _extreme(args, max)


def _call_sum(args, today, codes, now):
    found = _numeric_arguments(args)
    return _php_sum(found) if found else math.nan


def _call_mean(args, today, codes, now):
    found = _numeric_arguments(args)
    return _divide_php(_php_sum(found), len(found)) if found else math.nan


def _call_median(args, today, codes, now):
    found = _numeric_arguments(args)
    if not found:
        return math.nan
    ordered = sorted(php_number(item) for item in found)
    middle = len(ordered) // 2
    return (ordered[middle] + ordered[middle - 1]) / 2 if len(ordered) % 2 == 0 else ordered[middle]


def _call_stdev(args, today, codes, now):
    found = _numeric_arguments(args)
    if len(found) <= 1:
        return math.nan
    numbers = [float(php_number(item)) for item in found]
    mean = sum(numbers) / len(numbers)
    return math.sqrt(sum((item - mean) ** 2 for item in numbers) / (len(numbers) - 1))


def _call_datediff(args, today, codes, now):
    if len(args) < 3:
        return math.nan
    first, second = _text_at(args, 0), _text_at(args, 1)
    first = "" if first != "" and first in codes else first   # a missing data code is no date
    second = "" if second != "" and second in codes else second
    return _datediff(first, second, _text_at(args, 2), args[3] if len(args) > 3 else False, args[4] if len(args) > 4 else False, today, now or _no_clock)


def _call_isnumber(args, today, codes, now):
    return php_is_number_function(args[0] if args else None)


def _call_isinteger(args, today, codes, now):
    return php_is_integer(args[0] if args else None)


def _call_isblankormissingcode(args, today, codes, now):
    return _text_at(args, 0) == "" or _text_at(args, 0) in codes


def _call_isblanknotmissingcode(args, today, codes, now):
    return _text_at(args, 0) == ""


def _call_ismissingcode(args, today, codes, now):
    return _text_at(args, 0) != "" and _text_at(args, 0) in codes


def _call_hasmissingcode(args, today, codes, now):
    listed = _text_at(args, 1).replace(" ", "").split(",")
    return _text_at(args, 0) != "" and _text_at(args, 0) in codes and _text_at(args, 0) in listed


def _call_contains(args, today, codes, now):
    return _bytes_of(_text_at(args, 1)).lower() in _bytes_of(_text_at(args, 0)).lower()   # stripos: ASCII case only


def _call_not_contain(args, today, codes, now):
    return _bytes_of(_text_at(args, 1)).lower() not in _bytes_of(_text_at(args, 0)).lower()


def _call_starts_with(args, today, codes, now):
    return _text_at(args, 1) == "" or _bytes_of(_text_at(args, 0)).lower().startswith(_bytes_of(_text_at(args, 1)).lower())


def _call_ends_with(args, today, codes, now):
    return _text_at(args, 1) == "" or _bytes_of(_text_at(args, 0)).lower().endswith(_bytes_of(_text_at(args, 1)).lower())


def _call_length(args, today, codes, now):
    return len(_bytes_of(_text_at(args, 0)))


def _call_left(args: list[PhpValue], today, codes, now):
    raw = _bytes_of(_text_at(args, 0))   # substr works on bytes, and may cut a multibyte character in two
    count = args[1] if len(args) > 1 else None
    return "" if not php_is_integer(count) or php_to_number(count) < 1 else _text_of(raw[: int(php_to_number(count))])


def _call_right(args: list[PhpValue], today, codes, now):
    raw = _bytes_of(_text_at(args, 0))
    count = args[1] if len(args) > 1 else None
    if not php_is_integer(count) or php_to_number(count) < 1 or php_to_number(count) > len(raw):
        return ""
    return _text_of(raw[len(raw) - int(php_to_number(count)) :])


def _call_mid(args: list[PhpValue], today, codes, now):
    raw = _bytes_of(_text_at(args, 0))
    start, count = (args[1] if len(args) > 1 else None), (args[2] if len(args) > 2 else None)
    if not php_is_integer(start) or php_to_number(start) < 1 or not php_is_integer(count) or php_to_number(count) < 1:
        return ""
    begin = int(php_to_number(start)) - 1
    return _text_of(raw[begin : begin + int(php_to_number(count))])


def _call_concat(args, today, codes, now):
    return _joined("".join("" if is_nan_null(value) else php_to_text(value) for value in args))


def _call_raw_value(args, today, codes, now):   # internal: a field's value as stored (piping)
    return _text_at(args, 0)


def _call_concat_ws(args, today, codes, now):
    if not args:
        return ""
    separator = php_to_text(args[0])
    return _joined(separator.join(php_to_text(value) for value in args[1:] if value != "" and not is_nan_null(value)))


def _call_lower(args, today, codes, now):
    return _text_of(_bytes_of(_text_at(args, 0)).lower())   # strtolower: ASCII letters only


def _call_upper(args, today, codes, now):
    return _text_of(_bytes_of(_text_at(args, 0)).upper())


def _call_trim(args, today, codes, now):
    return _php_trim(_text_at(args, 0))


def _date_part(args: list[PhpValue], today: Today, name: str) -> PhpValue:
    text = _text_at(args, 0)
    if text.lower() in ("now", "today"):
        text = today()
    if "-" not in text:
        return math.nan
    parts = text.split("-")
    index = {"year": 0, "month": 1, "day": 2}[name]
    if name == "day" and len(parts) > 2 and " " in parts[2]:
        parts[2] = parts[2].split(" ")[0]
    if index >= len(parts):
        return math.nan
    limit = {"year": (1, 9999), "month": (1, 12), "day": (1, 31)}[name]
    part = parts[index]
    return part if php_is_numeric(part) and php_is_integer(php_number(cast(str, part))) and limit[0] <= _php_int(cast(str, part)) <= limit[1] else math.nan


def _call_year(args, today, codes, now):
    return _date_part(args, today, "year")


def _call_month(args, today, codes, now):
    return _date_part(args, today, "month")


def _call_day(args, today, codes, now):
    return _date_part(args, today, "day")


def _call_mod(args, today, codes, now):
    if len(args) != 2 or not php_is_integer(args[0]) or not php_is_integer(args[1]):
        return math.nan
    dividend, divisor = int(php_to_number(args[0])), int(php_to_number(args[1]))
    if divisor == 0:
        return math.nan
    remainder = abs(dividend) % abs(divisor)
    return -remainder if dividend < 0 else remainder


def _call_exponential(args, today, codes, now):
    if not args or not php_is_numeric(args[0]):
        return math.nan
    try:
        return math.exp(float(php_to_number(args[0])))
    except OverflowError:
        return math.inf


def _call_log(args, today, codes, now):
    if len(args) > 1 and php_is_numeric(args[1]):
        base = float(php_to_number(args[1]))
        if base <= 0:
            raise PhpError("log(): base must be greater than 0")  # a ValueError in PHP 8
    else:
        base = math.e
    if not args or args[0] in ("", None, 0, "0"):
        return math.nan
    number = float(php_to_number(args[0]))
    if not number > 0 or base == 1:
        return math.nan
    if base == 2:  # PHP's log() takes log2 and log10 for these two bases, which is exact at their powers
        return math.log2(number)
    if base == 10:
        return math.log10(number)
    return math.log(number) / math.log(base)


def _call_pow(args, today, codes, now):
    if len(args) < 2:
        raise PhpError("pow(): too few arguments")
    if not php_is_numeric(args[0]) or not php_is_numeric(args[1]):
        return _arithmetic("^", args[0], args[1])
    return _power_php(php_to_number(args[0]), php_to_number(args[1]))


def _call_powrc(args, today, codes, now):
    if len(args) < 2:
        return math.nan
    if not php_is_numeric(args[0]) or not php_is_numeric(args[1]):
        return math.nan
    return _power_php(php_to_number(args[0]), php_to_number(args[1]))


_STRTOTIME_CLOCK = r"(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?"
#: The date texts of PHP's ``strtotime`` that ``dayoftheweek`` reads (init_functions.php 6153-6167), as checked against REDCap (``dayoftheweek`` probes
#: of ``redcap_vectors.json``): ISO ``Y-m-d`` (one or two digit month and day), ``Y/m/d``, American ``m/d/Y``, ``Ymd``; each with an optional clock time.
_STRTOTIME_DATES = (
    (re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})" + _STRTOTIME_CLOCK), (1, 2, 3)),
    (re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})" + _STRTOTIME_CLOCK), (1, 2, 3)),
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})" + _STRTOTIME_CLOCK), (3, 1, 2)),
    (re.compile(r"(\d{4})(\d{2})(\d{2})" + _STRTOTIME_CLOCK), (1, 2, 3)),
)
_STRTOTIME_ISO_WEEK = re.compile(r"(\d{4})-?W(\d{2})-?([1-7])")
_STRTOTIME_DAYS_FROM_TODAY = {"today": 0, "midnight": 0, "noon": 0, "tomorrow": 1, "yesterday": -1}
#: Words ``strtotime`` reads as a moment (relative times, weekdays, months, zones): a text that holds one is not modelled, so it is declined.
_STRTOTIME_WORDS = re.compile(r"(?i)\b(?:next|last|previous|this|ago|first|second|third|week|weeks|fortnight|month|months|year|years|day|days|hour|hours|min|mins|minute|minutes"
                              r"|sec|secs|second|seconds|now|mon|tue|wed|thu|fri|sat|sun|monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekday|weekdays"
                              r"|jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july|august|september|october|november|december"
                              r"|utc|gmt|z|est|edt|cst|cdt|mst|mdt|pst|pdt|bst|cet|cest|eet|eest|[a-z])\b")


def _strtotime_weekday(text: str, today: Today) -> int | float:
    """``date('N', strtotime($text))``: 1 (Monday) to 7, NaN where ``strtotime`` is false. Only the date texts listed above are read (a day or month
    past its end rolls over as in PHP: ``2024-02-30`` is 1 March, a Friday); a text holding anything else ``strtotime`` may read (a zone, a
    relative time, a month name) is declined, since its weekday can depend on the server's time zone or on parts not modelled."""
    text = text.strip(_PHP_SPACE)
    lowered = text.lower()
    if lowered in _STRTOTIME_DAYS_FROM_TODAY:   # 'tomorrow' is a Friday on REDCap's 2024-02-29 (Thursday)
        year, month, day = (int(part) for part in today().split("-"))
        return (_days_from_civil(year, month, day) + _STRTOTIME_DAYS_FROM_TODAY[lowered] + 3) % 7 + 1
    week = _STRTOTIME_ISO_WEEK.fullmatch(text)
    if week:
        try:
            return datetime.date.fromisocalendar(int(week.group(1)), int(week.group(2)), int(week.group(3))).isoweekday()
        except ValueError:
            raise Undecided("dayoftheweek of an ISO week past the year") from None
    for pattern, order in _STRTOTIME_DATES:
        found = pattern.fullmatch(text)
        if not found:
            continue
        year, month, day = (int(found.group(index)) for index in order)
        hour, minute, second = (int(found.group(index) or 0) for index in (4, 5, 6))
        if not (month <= 12 and day <= 31 and hour <= 23 and minute <= 59 and second <= 59):
            return math.nan   # '2024-13-01' is false in strtotime
        if month == 0 or day == 0:
            raise Undecided("dayoftheweek of a month or day 0")
        return (_days_from_civil(year, month, day) + 3) % 7 + 1
    if re.search(r"\d", text) or _STRTOTIME_WORDS.search(text):
        raise Undecided("dayoftheweek date text")
    return math.nan   # words strtotime does not read ('abc')


def _call_dayoftheweek(args, today, codes, now):
    text = _text_at(args, 0)
    if text.lower() in ("today", "now"):   # NOW is on TODAY's date: the weekday needs no clock time
        text = today()
    return _strtotime_weekday(text, today)


def _call_calctext(args, today, codes, now):
    return args[0] if args else ""


def _call_calcdate(args, today, codes, now):
    return _calcdate(_text_at(args, 0), args[1] if len(args) > 1 else "", _text_at(args, 2) if len(args) > 2 else "d", _text_at(args, 3) if len(args) > 3 else "date", today, now or _no_clock)


def _call_find(args, today, codes, now):
    position = _bytes_of(_text_at(args, 1)).lower().find(_bytes_of(_text_at(args, 0)).lower())   # a position in bytes
    return 0 if position < 0 else position + 1


def _call_replace_text(args, today, codes, now):
    return _text_of(_bytes_of(_text_at(args, 0)).replace(_bytes_of(_text_at(args, 1)), _bytes_of(_text_at(args, 2)))) if _text_at(args, 1) != "" else _text_at(args, 0)


_CALL_HANDLERS: dict[str, Callable] = {
    "round": _call_round, "roundrc": _call_round, "roundup": _call_roundup, "rounddown": _call_rounddown,
    "sqrt": _call_sqrt, "abs": _call_abs, "min": _call_min, "max": _call_max, "sum": _call_sum, "mean": _call_mean,
    "median": _call_median, "stdev": _call_stdev, "datediff": _call_datediff, "isnumber": _call_isnumber,
    "isinteger": _call_isinteger, "isblankormissingcode": _call_isblankormissingcode,
    "isblanknotmissingcode": _call_isblanknotmissingcode, "ismissingcode": _call_ismissingcode,
    "hasmissingcode": _call_hasmissingcode, "contains": _call_contains, "not_contain": _call_not_contain,
    "starts_with": _call_starts_with, "ends_with": _call_ends_with, "length": _call_length, "left": _call_left,
    "right": _call_right, "mid": _call_mid, "concat": _call_concat, "raw_value": _call_raw_value,
    "concat_ws": _call_concat_ws, "lower": _call_lower, "upper": _call_upper, "trim": _call_trim,
    "year": _call_year, "month": _call_month, "day": _call_day, "mod": _call_mod, "exponential": _call_exponential,
    "log": _call_log, "logrc": _call_log, "pow": _call_pow, "powrc": _call_powrc, "dayoftheweek": _call_dayoftheweek,
    "calctext": _call_calctext, "calcdate": _call_calcdate, "find": _call_find, "replace_text": _call_replace_text,
}


def _evaluate_call(name: str, args: list[PhpValue], today: Today, codes: frozenset = frozenset(), now: Now | None = None):
    handler = _CALL_HANDLERS.get(name)
    if handler is None:
        return _UNSUPPORTED
    return handler(args, today, codes, now)


def _bytes_of(text: str) -> bytes:
    """PHP strings are bytes. Text that REDCap cut inside a multibyte character holds the stray bytes as lone surrogates
    (``surrogateescape``), so they survive being compared, measured and put back together."""
    return text.encode("utf-8", "surrogateescape")


def _text_of(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


def _has_stray_bytes(text: object) -> bool:
    return isinstance(text, str) and any("\udc80" <= character <= "\udcff" for character in text)


def _joined(text: str) -> str:
    """Text whose stray bytes may now complete a character (``concat(left(x,1), mid(x,2,1))``), as PHP's byte string would."""
    return _text_of(_bytes_of(text)) if _has_stray_bytes(text) else text


def _has_unary_plus(expression: LogicExpression) -> bool:
    return any(isinstance(node, _Unary) and node.operator == "+" for node in _walk(expression))


def _walk(expression: LogicExpression) -> Iterator[LogicExpression]:
    """Every node of a parsed expression."""
    pending: list[LogicExpression] = [expression]
    while pending:
        current = pending.pop()
        yield current
        if isinstance(current, _Unary):
            pending.append(current.operand)
        elif isinstance(current, _Binary):
            pending.extend((current.left, current.right))
        elif isinstance(current, _Call):
            pending.extend(current.args)


def references_unknown_event(text: str, known_events: frozenset[str]) -> bool:
    """Whether the equation names an event the project does not have (``[nothere][a]``). REDCap's ``LogicParser`` throws for it ("Cannot find ID of this
    event name", LogicParser.php 299-302; the name may hold ``event-name``, as in ``[previous-event-name]``), so ``Calculate`` drops the calculated field."""
    return any(
        isinstance(node, _Field) and node.ref.event and node.ref.event not in known_events and "event-name" not in node.ref.event
        for node in _walk(parse_logic(text))
    )


#: Smart variables nothing pipes into a calculation: REDCap's ``Calculate`` refuses an equation that holds one (Calculate.php 285-296, 415-418; ``php-oracle/README.md``).
_REFUSED_SMART_VARIABLES = frozenset({"arm-name", "is-instance"})


def calculation_refusal(text: str, known_events: frozenset[str]) -> str | None:
    """Why REDCap's calculation parser refuses this equation (it then drops the calculated field, so it has no value in any record), or None:
    ``syntax`` (it does not parse), ``unknown-event`` (``references_unknown_event``) or ``unsupported-smart-variable`` (``[arm-name]``, ``[is-instance]``).
    Judged from the text alone, never from a record."""
    expression = parse_logic(text)
    if isinstance(expression, _Syntax):
        return "syntax"
    if references_unknown_event(text, known_events):
        return "unknown-event"
    if any(isinstance(node, _Smart) and node.name in _REFUSED_SMART_VARIABLES for node in _walk(expression)):
        return "unsupported-smart-variable"
    return None


def _protected_call(node: LogicExpression) -> bool:
    """A comparison of one of REDCap's own functions with '' is left alone (replaceEqualNull protects ``func(…) = ''``); ``if`` is not
    protected, and neither is a call with another call or a parenthesis in its arguments (the protecting pattern stops at the first ``)``)."""
    return isinstance(node, _Call) and node.name != "if" and all(isinstance(argument, (_Field, _Text, _Number, _Boolean, _Smart)) for argument in node.args)


_KNOWN_FUNCTIONS = frozenset(_CALL_HANDLERS) | {"if"}   # ``if`` is evaluated lazily in ``_evaluate_node``, so it has no handler


def _power_result(base: float, exponent: float) -> float:
    """``base ** exponent`` with PHP's answers where Python raises or goes complex: INF on overflow and on 0 to a negative power, NaN for a
    negative base with a fractional exponent."""
    try:
        result = base ** exponent
    except ZeroDivisionError:
        return math.inf
    except OverflowError:
        # a negative base to an odd power overflows to -INF: REDCap answers -INF for (-10)^(309) (redcap_vectors.json)
        return -math.inf if base < 0 and exponent == int(exponent) and int(exponent) % 2 == 1 else math.inf
    return math.nan if isinstance(result, complex) else result


def _power_php(base: int | float, exponent: int | float) -> int | float:
    """PHP's ``pow``: an int to a non-negative int power stays an int while it fits, otherwise the float power."""
    if isinstance(base, int) and isinstance(exponent, int) and exponent >= 0:
        if abs(base) <= 1 or exponent * max(abs(base).bit_length() - 1, 1) <= 64:   # small enough to compute exactly
            return _fit_integer(base ** exponent)
    return _power_result(float(base), float(exponent))


def _arithmetic(operator: str, left: PhpValue, right: PhpValue) -> PhpValue:
    if operator == "^":
        for operand in (left, right):  # a blank or non-numeric text under `^` is NaN, as REDCap's own power function has it (not a TypeError)
            if isinstance(operand, str) and not php_is_numeric(operand):
                return math.nan
    left_number, right_number = php_to_number(left), php_to_number(right)
    if operator == "+":
        return _fit_integer(left_number + right_number)
    if operator == "-":
        return _fit_integer(left_number - right_number)
    if operator == "*":
        return _fit_integer(left_number * right_number)
    if operator == "/":
        return _divide_php(left_number, right_number)
    return _power_php(left_number, right_number)


_BRANCH_THREW = object()


class _EvaluationContext:
    def __init__(self, lookup: LogicLookup) -> None:
        self.lookup = lookup
        self.missing: list[str] = []
        self.unsupported: list[str] = []

    def mark_unsupported(self, name: str) -> None:
        if name not in self.unsupported:
            self.unsupported.append(name)

    @functools.cached_property
    def today(self) -> Today:
        return _today_of(self.lookup)

    @functools.cached_property
    def now(self) -> Now:
        return _now_of(self.lookup)

    @functools.cached_property
    def missing_codes(self) -> frozenset[str]:
        """The project's missing data codes, when the lookup knows them."""
        supply = getattr(self.lookup, "missing_codes", None)
        return frozenset(supply()) if supply is not None else frozenset()

    def is_blank_literal(self, node: LogicExpression) -> bool:
        """Is ``node`` the literal ``''``, or a reference REDCap's piping replaced by one (the lookup's optional ``replaced_by_blank_literal``)?"""
        if isinstance(node, _Text):
            return node.value == ""
        probe = getattr(self.lookup, "replaced_by_blank_literal", None)
        return isinstance(node, _Field) and probe is not None and bool(probe(node.ref))

    def wraps_null(self, node: LogicExpression) -> bool:
        """Is ``node`` a field REDCap wraps in ``chkNull`` (numeric validation, calc, yes/no, numeric choices, a checkbox option)?"""
        if not isinstance(node, _Field):
            return False
        probe = getattr(self.lookup, "chk_null", None)
        return bool(probe(node.ref)) if probe is not None else False


def _evaluate_node(node: LogicExpression, context: _EvaluationContext):
    """A PHP value, or None when an input is unknown. Raises PhpError where PHP would throw."""
    if isinstance(node, _Number):
        return node.value
    if isinstance(node, _Text):
        return node.value
    if isinstance(node, _Boolean):
        return node.value
    if isinstance(node, _Syntax):
        context.mark_unsupported("syntax")
        return None
    if isinstance(node, _Fail):
        raise PhpError("chained comparison")
    if isinstance(node, _Field):
        value = context.lookup.field(node.ref)
        if value is None:
            if node.ref.name not in context.missing:
                context.missing.append(node.ref.name)
            return None
        return chk_null(value) if context.wraps_null(node) else value
    if isinstance(node, _Smart):
        return context.lookup.smart(node.name)
    if isinstance(node, _Unary):
        operand = _evaluate_node(node.operand, context)
        if operand is None:
            return None
        if node.operator == "not":
            return not php_truth(operand)
        number = php_to_number(operand)
        return _fit_integer(-number) if node.operator == "-" else number
    if isinstance(node, _Binary):
        operator = node.operator
        left = _evaluate_node(node.left, context)
        if operator in ("and", "or"):
            decisive = operator == "or"
            if left is not None and php_truth(left) is decisive:
                return decisive
            try:
                right = _evaluate_node(node.right, context)
            except PhpError:
                if left is None and decisive:
                    return None  # REDCap's `||` is lazy: the unknown left side may have settled it before the right one threw
                raise
            if right is not None and php_truth(right) is decisive:
                return decisive
            return None if left is None or right is None else not decisive
        right = _evaluate_node(node.right, context)
        if left is None or right is None:
            return None
        if operator in ("+", "-", "*", "/", "^"):
            return _arithmetic(operator, left, right)
        # `[field] = ''` asks whether the field is blank (REDCap rewrites it to is_nan_null)
        if operator in ("=", "<>"):
            for other_node, literal_node, other_value in ((node.left, node.right, left), (node.right, node.left, right)):
                if context.is_blank_literal(literal_node) and not _protected_call(other_node):
                    blank = is_nan_null(other_value)
                    return blank if operator == "=" else not blank
        if operator in ("<", ">", "<=", ">="):
            # REDCap rewrites a '' next to a field into the text 'NaN' (replaceEqualNull)
            if context.is_blank_literal(node.right) and not isinstance(node.left, _Call):
                right = "NaN"
            elif context.is_blank_literal(node.left) and not isinstance(node.right, _Call):
                left = "NaN"
        if context.wraps_null(node.left) and context.wraps_null(node.right):
            return _compare_null_safe(operator, left, right)
        return _compare(operator, left, right)
    if isinstance(node, _Call):
        if node.name == "if":
            if len(node.args) != 3:
                context.mark_unsupported("if")
                return None
            condition = _evaluate_node(node.args[0], context)
            if condition is None:
                # the condition is unknown, so either branch may be the one taken: a branch that throws only matters if it is taken
                outcomes = []
                for branch in (node.args[1], node.args[2]):
                    try:
                        outcomes.append(_evaluate_node(branch, context))
                    except PhpError:
                        outcomes.append(_BRANCH_THREW)
                first, second = outcomes
                if first is _BRANCH_THREW and second is _BRANCH_THREW:
                    raise PhpError("both branches throw")
                if first is _BRANCH_THREW or second is _BRANCH_THREW:
                    return None
                return first if first is not None and type(first) is type(second) and first == second else None
            return _evaluate_node(node.args[1] if php_truth(condition) else node.args[2], context)
        raw_fields = node.name in ("isblankormissingcode", "isblanknotmissingcode", "ismissingcode", "hasmissingcode", "raw_value")
        values = [
            (context.lookup.field(argument.ref) if raw_fields and isinstance(argument, _Field) else _evaluate_node(argument, context))
            for argument in node.args
        ]
        for argument, value in zip(node.args, values):
            if value is None and isinstance(argument, _Field) and argument.ref.name not in context.missing:
                context.missing.append(argument.ref.name)
        if node.name not in _KNOWN_FUNCTIONS:
            context.mark_unsupported(node.name)
            return None
        if any(value is None for value in values):
            return None
        values = cast(list[PhpValue], values)
        values = _convert_datediff_literals(node, values, context)
        try:
            return _evaluate_call(node.name, values, context.today, context.missing_codes, context.now)
        except Undecided as declined:  # e.g. 'now' with no moment to read: the answer waits for the clock, it is not midnight
            context.mark_unsupported(declined.construct)
            return None
    raise TypeError("unknown node")


_DAY_FIRST_LITERAL = re.compile(r"([0-9]{2})-([0-9]{2})-([0-9]{4})((?: .*)?)", re.DOTALL)
_DATE_ORDERS = ("dmy", "mdy")


def _convert_datediff_literals(node: _Call, values: list[PhpValue], context: _EvaluationContext) -> list[PhpValue]:
    """A literal date written ``dd-mm-yyyy`` / ``mm-dd-yyyy`` (with or without a time) inside datediff is read in the format its fourth
    argument names, else in the format of the date field it is compared with (``[ddmy]`` is day first, so is the literal)."""
    if node.name != "datediff" or len(values) < 2:
        return values
    named = php_to_text(values[3]).lower() if len(values) > 3 else ""
    order_of = getattr(context.lookup, "date_order", None)  # optional: the lookup says how a date field is written ('dmy', 'mdy', 'ymd')
    converted = list(values)
    for index in (0, 1):
        literal = node.args[index]
        if not isinstance(literal, _Text):
            continue
        date_format = named if named in _DATE_ORDERS else ""
        other = node.args[1 - index]
        if not date_format and order_of is not None and isinstance(other, _Field):
            inferred = order_of(other.ref)
            date_format = inferred if inferred in _DATE_ORDERS else ""
        match = _DAY_FIRST_LITERAL.fullmatch(str(values[index]))
        if date_format and match:
            first, second, year, rest = match.groups()
            day, month = (first, second) if date_format == "dmy" else (second, first)
            converted[index] = f"{year}-{month}-{day}{rest}"
    return converted


def _walk_for_failure(node: LogicExpression) -> bool:
    if isinstance(node, _Fail):
        return True
    if isinstance(node, _Unary):
        return _walk_for_failure(node.operand)
    if isinstance(node, _Binary):
        return _walk_for_failure(node.left) or _walk_for_failure(node.right)
    if isinstance(node, _Call):
        return any(_walk_for_failure(argument) for argument in node.args)
    return False


#: ``_contains_failure`` by the identity of the tree (``parse_logic`` hands out the same tree for the same text). Not ``lru_cache``: hashing a
#: frozen dataclass tree recurses through all of it, which overflows Pyodide's stack on deeply nested logic. The tree is kept so its id stays its own.
_FAILURE_BY_TREE: dict[int, tuple[LogicExpression, bool]] = {}


def _contains_failure(node: LogicExpression) -> bool:
    cached = _FAILURE_BY_TREE.get(id(node))
    if cached is not None and cached[0] is node:
        return cached[1]
    result = _walk_for_failure(node)
    if len(_FAILURE_BY_TREE) >= 4096:
        _FAILURE_BY_TREE.clear()
    _FAILURE_BY_TREE[id(node)] = (node, result)
    return result


def evaluate_logic(expression: LogicExpression, lookup: LogicLookup) -> LogicResult:
    """Evaluate a parsed expression as REDCap's server would, with None for a value that is not known (three-valued ``and``/``or``).

    Where PHP throws (division by zero, arithmetic on text) REDCap's answer is ``false``, and so is this."""
    context = _EvaluationContext(lookup)
    try:
        with _deep_recursion():
            if _contains_failure(expression):  # PHP refuses the whole expression when it is compiled, short-circuiting or not
                raise PhpError("chained comparison")
            value = _evaluate_node(expression, context)
    except PhpError:
        return LogicResult(False, [], list(context.unsupported))
    except InvalidClock:
        raise
    except (ArithmeticError, ValueError, TypeError):  # one expression's numeric surprise (out of range) must not abort the others
        context.mark_unsupported("evaluation")
        return LogicResult(None, [], list(context.unsupported))
    return LogicResult(value, context.missing if value is None else [], list(context.unsupported))  # type: ignore[arg-type]


def evaluate_condition(text: str, lookup: LogicLookup) -> ConditionResult:
    """Parse and evaluate ``text`` as a condition, as REDCap does: true unless the result is ``false`` itself, so a number or
    text result (``0``, ``''``) is *true*. Empty / whitespace-only text is true (no condition)."""
    if _php_trim(text) == "":
        return ConditionResult(True, [], [])
    outcome = evaluate_logic(parse_logic(text), lookup)
    return ConditionResult(None if outcome.value is None else outcome.value is not False, outcome.missing, outcome.unsupported)


def evaluate_value(text: str, lookup: LogicLookup, calculated: bool = False) -> tuple[str | None, list[str]]:
    """Parse and evaluate ``text`` as an expression and return its value as PHP would print it (``@CALCTEXT``: NaN prints as ``NAN``, a
    failure as ``false``, which prints as nothing), or None when it cannot be decided yet, and the constructs that could not be evaluated."""
    expression = parse_logic(text)
    # ``calculated``: the text is a ``@CALCTEXT`` / ``@CALCDATE`` equation, which gets the same "+" rewrite as a calc field (a sign is a PHP syntax error)
    outcome = LogicResult(False, [], []) if calculated and _has_unary_plus(expression) else evaluate_logic(expression, lookup)
    if outcome.value is None:
        return None, outcome.unsupported
    if _has_stray_bytes(outcome.value):   # a multibyte character cut in two: REDCap stores invalid UTF-8, which text here cannot hold
        return None, outcome.unsupported + ["invalid-utf8"]
    return php_to_text(outcome.value), outcome.unsupported


def evaluate_calculation(text: str, lookup: LogicLookup) -> tuple[str | None, list[str]]:
    """What REDCap stores for a calculated field with this equation: the number, as PHP prints it, else blank (a failed or NaN or
    non-numeric result, and true/false, are blank). None when it cannot be decided yet."""
    expression = parse_logic(text)
    # every "+" of an equation is rewritten to "*1+1*" before REDCap runs it (against JavaScript concatenation), so a sign (``+5``) is a PHP syntax error
    outcome = LogicResult(False, [], []) if _has_unary_plus(expression) else evaluate_logic(expression, lookup)
    value = outcome.value
    if value is None:
        return None, outcome.unsupported
    if any(isinstance(node, _Call) and node.name == "calcdate" for node in _walk(expression)):
        # an equation with calcdate( keeps anything but a NaN float (LogicParser.php 343-345): REDCap stores 2024-01-02 for the calc
        # calcdate('2024-01-01', 1, 'd'), and 1 for calcdate(...) = '2024-01-02' (redcap_vectors.json)
        return ("" if _is_nan(value) else php_to_text(value)), outcome.unsupported
    if isinstance(value, bool) or _is_nan(value) or not php_is_numeric(value):
        return "", outcome.unsupported
    return php_to_text(value), outcome.unsupported   # a numeric text is stored as it is (``is_numeric($parseVar) ? $parseVar : ''``, LogicParser.php 349)


_BRACKET_RUN = re.compile(r"(?:\[[^\[\]]*\])+")


def _piped_text_expression(text: str, events: frozenset | None = None, checkboxes: frozenset | None = None, fields: frozenset | None = None,
                          missing_labels: dict[str, str] | None = None, choice_labels: dict[str, dict[str, str]] | None = None, first_event: str | None = None,
                          rewrite: Callable[[str, list[str]], list[str] | None] | None = None) -> str:
    """Text with ``[field]`` references in it (piping, as in ``@DEFAULT='ID-[event][field]'``) as an expression that builds it:
    ``concat("ID-", [event][field])``.

    Evaluating that with the ordinary evaluator pipes the values in, and an input that is not known makes the whole text unknown, so
    event prefixes, smart variables and missing-input tracking all behave as in any other logic.

    One scan emits the pieces: the literal text between references, and one piece per reference. ``rewrite(run, tokens)``, when given, may
    take over a reference: it returns the pieces for it (as expressions), or None to leave it to the ordinary handling.
    """

    def quote(literal: str) -> str:
        return '"' + literal.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def missing_code_labels(reference: str, otherwise: str) -> str:
        """``otherwise``, unless ``reference`` holds a missing data code: then that code's label (piping writes the label)."""
        for code, label in reversed(list((missing_labels or {}).items())):
            otherwise = f"if(hasmissingcode({reference}, {quote(code)}), {quote(label)}, {otherwise})"
        return otherwise

    def reference_piece(run: str, tokens: list[str]) -> str:
        # a checkbox option is written as its label; a missing data code as its label; a name that is no field stays as written (all checked against REDCap)
        if events is not None and len(tokens) == 2 and tokens[0] not in events and not tokens[0].isdigit() and "-" not in tokens[0]:
            if first_event is None:
                return "unsupported_piping()"
            tokens = [first_event, tokens[1]]   # an unknown event name in piping means the project's first event (checked against REDCap)
            run = "".join(f"[{token}]" for token in tokens)
        raw_code = bool(tokens) and tokens[-1].endswith(":value")
        if raw_code:
            tokens = tokens[:-1] + [tokens[-1][: -len(":value")]]
        name_only = tokens[-1] if tokens else ""
        if fields is not None and tokens and "-" not in tokens[-1] and "(" not in tokens[-1] and not tokens[-1].isdigit() and tokens[-1] not in fields:
            return quote(run)
        if choice_labels and not raw_code and name_only in choice_labels and "(" not in name_only:
            reference = "".join(f"[{token}]" for token in tokens)
            if checkboxes is not None and name_only in checkboxes:   # [cb]: the labels of the boxes that are ticked, joined with ", "
                parts = ["if({} = 1, {}, '')".format("".join(f"[{token}]" for token in tokens[:-1]) + f"[{name_only}({code})]", quote(label)) for code, label in choice_labels[name_only].items()]
                return "concat_ws(', ', {})".format(", ".join(parts))
            expression = f"raw_value({reference})"
            for code, label in reversed(list((choice_labels[name_only]).items())):
                expression = f"if({reference} = {quote(code)}, {quote(label)}, {expression})"
            return missing_code_labels(reference, expression)
        reference = "".join(f"[{token}]" for token in tokens)
        if checkboxes is not None and tokens and re.fullmatch(r"[a-z][a-z0-9_]*\([^()]+\)", tokens[-1]) and tokens[-1].split("(")[0] in checkboxes:
            return f"if({reference} = 1, 'Checked', 'Unchecked')"
        if missing_labels and not raw_code and fields is not None and tokens[-1] in fields:
            return missing_code_labels(reference, f"raw_value({reference})")
        if tokens and tokens[-1] in (fields or ()) and "-" not in tokens[-1]:
            return f"raw_value({reference})"   # piping writes the value as stored, not as a number
        return reference

    pieces: list[str] = []
    end = 0
    for match in _BRACKET_RUN.finditer(text):
        run = match.group(0)
        tokens = re.findall(r"\[([^\[\]]*)\]", run)
        taken = rewrite(run, tokens) if rewrite is not None else None
        if match.start() > end:
            pieces.append(quote(text[end : match.start()]))
        pieces.extend(taken if taken is not None else [reference_piece(run, tokens)])
        end = match.end()
    if end < len(text):
        pieces.append(quote(text[end:]))
    return "concat(" + ", ".join(pieces) + ")"


# Public names for the parser and helpers shared with the page and visibility modules.
Token = _Token
Parser = _Parser
Binary = _Binary
Call = _Call
Fail = _Fail
Field = _Field
Number = _Number
Smart = _Smart
Syntax = _Syntax
Text = _Text
Unary = _Unary
deep_recursion = _deep_recursion
tokenize = _tokenize
protected_call = _protected_call
has_unary_plus = _has_unary_plus
civil_from_days = _civil_from_days
days_from_civil = _days_from_civil
parse_injected_now = _parse_injected_now
parse_injected_today = _parse_injected_today
piped_text_expression = _piped_text_expression
