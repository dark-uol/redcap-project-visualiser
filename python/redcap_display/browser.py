"""REDCap's *browser* evaluation of logic: what a data entry page does with a field's branching logic and calculation.

The server (``logic.py``) follows REDCap's PHP. A data entry page does not: ``LogicTester::formatLogicToJS`` rewrites the logic into
JavaScript, ``base.js`` supplies ``chkNull``, ``round``, ``concat`` and friends, and the page reads ``document.form.<field>.value``.
JavaScript semantics differ from PHP's (``0`` hides a field, ``+`` concatenates text, ``'10' < '9'`` compares text, a chained
comparison compares booleans, a reference to an input the page does not hold throws), so the same logic can give another answer.

This module evaluates that way, from the same parse tree. It is checked against REDCap's own page JavaScript by
``tests/redcap_browser_vectors.json`` (see ``php-oracle/``). Where it is not sure of REDCap's behaviour it says so (``Unknown``) instead of guessing:
a function it does not implement, a smart variable (REDCap's server pipes those into the page before the browser runs), a syntax the
parser rejects. Nothing here is used unless a caller asks for it.

Values are JavaScript's: float (every number), str, bool, and None for ``undefined``.
"""

import calendar
import functools
import math
import re
import struct
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_UP
from typing import Literal, NamedTuple
from collections.abc import Callable, Mapping

from .logic import (
    LogicFieldRef,
    deep_recursion as _deep_recursion,
    LogicSyntaxError,
    Parser as _Parser,
    tokenize as _tokenize,
    Binary as _Binary,
    Call as _Call,
    Fail as _Fail,
    Field as _Field,
    Number as _Number,
    protected_call as _protected_call,
    Smart as _Smart,
    Syntax as _Syntax,
    Text as _Text,
    Unary as _Unary,
    has_unary_plus as _has_unary_plus,
    civil_from_days as _civil_from_days,
    days_from_civil as _days_from_civil,
    js_number_to_string,
)

JsValue = float | str | bool | None
BrowserMode = Literal["calculation", "branching"]
BrowserStatus = Literal["ok", "error", "unknown"]


class JsError(Exception):
    """JavaScript would throw (an input the page does not hold, a function that is not defined, a bad argument)."""


class Unknown(Exception):
    """This module cannot say what the browser does."""


# ---------------------------------------------------------------------------
# Parsing as JavaScript does (the server's parser follows PHP and rejects or reshapes some of this)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _JsBoolean:
    """The literal ``true`` / ``false``: a JavaScript boolean, not the number the server's parser makes of it (a calculated field
    that ends up a boolean is left blank by the page, since ``isNumeric(true)`` is false)."""

    value: bool


@dataclass(frozen=True)
class _JsUndefinedName:
    """A bare word that is no JavaScript literal (``TRUE``, ``True``, ``FALSE``: only ``true`` and ``false`` are): reading it throws a ReferenceError
    (the server's parser, which ignores case, reads them as booleans)."""

    name: str


@dataclass(frozen=True)
class _Grouped:
    """A field written in parentheses: REDCap's textual blank rewrite (``= ''`` -> ``= 'NaN'``) does not see through them."""

    field: _Field


Grouped = _Grouped


class _JsParser(_Parser):
    """The grammar the page's JavaScript has: ``==`` and chains of comparisons (left to right), a sign or ``!`` before anything (``!`` binds
    tighter than a comparison), ``not(…)`` as a call (which the page does not define), and ``(x)^(y)`` as ``Math.pow``."""

    def _parse_not(self) -> _Binary:  # `!` is a unary operator here, so the base class's `not` level goes straight to equality
        return self._parse_equality()  # type: ignore[return-value]

    def _parse_equality(self):
        left = self._parse_relational()
        while (operator := self._is_operator("=", "==", "<>", "!=")):
            self._index += 1
            left = _Binary("<>" if operator == "!=" else ("=" if operator == "==" else operator), left, self._parse_relational())
        return left

    def _parse_relational(self):
        left = self._parse_additive()
        while (operator := self._is_operator("<", ">", "<=", ">=")):
            self._index += 1
            left = _Binary(operator, left, self._parse_additive())
        return left

    def _parse_power(self):
        left = self._parse_unary()
        while self._is_operator("^"):
            before = self._tokens[self._index - 1]
            after = self._tokens[self._index + 1] if self._index + 1 < len(self._tokens) else None
            self._index += 1
            right = self._parse_unary()
            left = (
                _Call("chkNullMath.pow", ())
                if before[0] != "close" or after is None or after[0] != "open"
                else _Binary("^", left, right)
            )  # what formatLogicToJS leaves for `[a]^2`: not valid JavaScript at run time
        return left

    def _parse_primary(self):
        opened = self._peek()
        word = self._tokens[self._index] if self._index < len(self._tokens) else None
        if word is not None and word[0] == "word" and word[1].lower() in ("true", "false") and (opened is None or opened[0] != "open"):
            following = self._tokens[self._index + 1] if self._index + 1 < len(self._tokens) else None
            if following is None or following[0] != "open":
                self._index += 1
                return _JsBoolean(word[1] == "true") if word[1] in ("true", "false") else _JsUndefinedName(word[1])
        node = super()._parse_primary()
        if opened is not None and opened[0] == "open" and isinstance(node, _Field):
            return _Grouped(node)
        return node

    def _parse_unary(self):
        operator = self._is_operator("-", "+", "!")
        if operator:
            self._index += 1
            operand = self._parse_unary()
            return _Unary("not" if operator == "!" else operator, operand)
        return self._parse_primary()


class _LiteralScan(NamedTuple):
    #: the logic with every JavaScript number literal written as plain decimal (``0x10`` -> ``16``, ``1_000`` -> ``1000``, ``010`` -> ``8``)
    text: str
    #: JavaScript cannot parse the text at all (``1e``, ``1 2``, ``5..2``, ``++5``)
    syntax_error: bool
    #: the text has a literal that strict mode rejects (``010``, ``08``, ``00``): the calculation wrapper's ``"use strict"; return(...)``
    #: form fails to compile, so the page falls back to the same text as a statement, which returns nothing
    legacy_octal: bool
    #: a literal written with a signed exponent (``1e+3``): REDCap writes ``+`` as ``*1+1*`` in calculations, which breaks it
    signed_exponent: bool
    #: something this scan will not interpret (a BigInt suffix, a legacy literal with a fraction)
    undecided: bool


_IDENTIFIER_START = re.compile(r"[A-Za-z_$]")
_LITERAL_FORMS = (
    (re.compile(r"0[xX][0-9a-fA-F]+(?:_[0-9a-fA-F]+)*"), 16),
    (re.compile(r"0[oO][0-7]+(?:_[0-7]+)*"), 8),
    (re.compile(r"0[bB][01]+(?:_[01]+)*"), 2),
)
_LEGACY_LITERAL = re.compile(r"0[0-9]+")
_DECIMAL_LITERAL = re.compile(
    r"(?:(?:0|[1-9](?:_?[0-9])*)(?:\.(?:[0-9](?:_?[0-9])*)?)?|\.[0-9](?:_?[0-9])*)(?:[eE]([+-]?)[0-9](?:_?[0-9])*)?"
)


def _starts_number(text: str, position: int) -> bool:
    if text[position] in "0123456789":
        return True
    return text[position] == "." and position + 1 < len(text) and text[position + 1] in "0123456789"


def scan_literals(text: str) -> _LiteralScan:
    """Reads number literals as JavaScript does (outside strings and ``[…]`` references), since the server's tokenizer takes ``0x10`` for
    ``0`` and ``x10`` and ``010`` for ten. What the page does with each is in ``_LiteralScan``."""
    out: list[str] = []
    string_pieces: set[int] = set()  # indices into ``out`` of the quoted strings, whose contents the ``++``/``--`` check must not read
    position, length = 0, len(text)
    syntax_error = legacy_octal = signed_exponent = undecided = False
    previous_was_number = False
    while position < length:
        character = text[position]
        if character in "\"'":
            index = position + 1
            while index < length and text[index] != character:
                index += 2 if text[index] == "\\" else 1
            index = min(index + 1, length)
            string_pieces.add(len(out))
            out.append(text[position:index])
            position, previous_was_number = index, False
            continue
        if character == "[":
            index = text.find("]", position)
            index = length if index < 0 else index + 1
            out.append(text[position:index])
            position, previous_was_number = index, False
            continue
        if _IDENTIFIER_START.match(character):
            index = position
            while index < length and re.match(r"[A-Za-z0-9_$]", text[index]):
                index += 1
            out.append(text[position:index])
            position, previous_was_number = index, False
            continue
        if _starts_number(text, position):
            if previous_was_number:
                syntax_error = True  # two literals in a row
            replacement = None
            end = position
            for form, base in _LITERAL_FORMS:
                found = form.match(text, position)
                if found:
                    end = found.end()
                    replacement = str(int(found.group(0)[2:].replace("_", ""), base))
                    break
            if replacement is None:
                legacy = _LEGACY_LITERAL.match(text, position)
                if legacy:
                    digits = legacy.group(0)
                    end = legacy.end()
                    legacy_octal = True
                    replacement = str(int(digits, 8 if re.fullmatch(r"[0-7]+", digits) else 10))
                    if end < length and text[end] in ".eE_":
                        undecided = True  # `01.5` is a syntax error but `08.5` is not: not worth deciding
                else:
                    decimal = _DECIMAL_LITERAL.match(text, position)
                    assert decimal is not None
                    end = decimal.end()
                    literal = decimal.group(0)
                    signed_exponent = signed_exponent or decimal.group(1) == "+"
                    replacement = literal.replace("_", "")
            following = text[end : end + 1]
            if following == "n":
                undecided = True
            elif following and (_IDENTIFIER_START.match(following) or following in "0123456789"):
                syntax_error = True  # `1e`, `0x`, `1_`, `0b12`: the identifier or digit that cannot follow a literal
            out.append(replacement)
            position, previous_was_number = end, True
            continue
        if not character.isspace():
            previous_was_number = False
        out.append(character)
        position += 1
    scanned = "".join(out)
    # the check reads the code only: a quoted string is blanked to `''`, so `'a--1'` is no decrement
    code = "".join("''" if index in string_pieces else piece for index, piece in enumerate(out))
    if re.search(r"(?:\+\+|--)\s*[0-9.]|[0-9.]\s*(?:\+\+|--)", code):
        syntax_error = True  # `++5` is an increment of a literal
    return _LiteralScan(scanned, syntax_error, legacy_octal, signed_exponent, undecided)


_contains_unary_plus = _has_unary_plus  # kept for callers of the earlier helper name


def checkbox_input_name(name: str, code: str, suffix: str = "") -> str:
    """The page's input for one checkbox option (``__chk__cb_RC_1``; a dot in the code becomes ``_``), with ``suffix`` (``____I2``) after it."""
    return "__chk__{}_RC_{}{}".format(name, code.replace(".", "_"), suffix)


@functools.lru_cache(maxsize=4096)
def parse_js_logic(text: str):
    """Parse the page's logic (cached by text: the tree is immutable, and each page parses its logic more than once)."""
    scan = scan_literals(text)
    if scan.syntax_error or scan.undecided:
        return _Syntax()
    try:
        with _deep_recursion():
            return _JsParser(_tokenize(scan.text)).parse_all()
    except LogicSyntaxError:
        return _Syntax()
    except RecursionError:
        return _Syntax()  # nesting beyond what this module can follow: unknown


# ---------------------------------------------------------------------------
# JavaScript's conversions and operators
# ---------------------------------------------------------------------------

_JS_SPACE = " \t\n\r\x0b\x0c                 　﻿"
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_FLOAT_PREFIX = re.compile(r"[+-]?(?:Infinity|(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)")
_RADIX_DIGITS = (
    ("0x", 16, re.compile(r"[0-9a-fA-F]+")),
    ("0o", 8, re.compile(r"[0-7]+")),
    ("0b", 2, re.compile(r"[01]+")),
)
_SECONDS_PER_UNIT = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0, "M": 2630016.0, "y": 31556952.0}


def to_number(value: JsValue) -> float:
    """JavaScript's ToNumber."""
    if value is None:
        return math.nan
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, float):
        return value
    text = str(value).strip(_JS_SPACE)
    if text == "":
        return 0.0
    if _DECIMAL.fullmatch(text):
        return float(text)
    if text in ("Infinity", "+Infinity"):
        return math.inf
    if text == "-Infinity":
        return -math.inf
    lowered = text.lower()
    for prefix, base, digit_pattern in _RADIX_DIGITS:
        if lowered.startswith(prefix) and len(text) > 2:
            digits = text[2:]
            if not digit_pattern.fullmatch(digits):
                return math.nan
            try:
                return float(int(digits, base))
            except ValueError:
                return math.nan
            except OverflowError:
                return math.inf
    return math.nan


def to_text(value: JsValue) -> str:
    """JavaScript's ToString."""
    if value is None:
        return "undefined"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return js_number_to_string(value)
    return str(value)


def parse_float(value: JsValue) -> float:
    """JavaScript's ``parseFloat``: the leading number of the text, else NaN."""
    text = to_text(value).lstrip(_JS_SPACE)
    match = _FLOAT_PREFIX.match(text)
    if not match:
        return math.nan
    token = match.group(0)
    if token.endswith("Infinity"):
        return -math.inf if token.startswith("-") else math.inf
    return float(token)


def is_numeric(value: JsValue) -> bool:
    """base.js ``isNumeric``: ``!isNaN(parseFloat(n)) && isFinite(n)``."""
    return not math.isnan(parse_float(value)) and math.isfinite(to_number(value))


def is_nan(value: JsValue) -> bool:
    return math.isnan(to_number(value))


def truthy(value: JsValue) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return not (value == 0 or math.isnan(value))
    return value != ""


def loose_equals(left: JsValue, right: JsValue) -> bool:
    """JavaScript ``==``."""
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool):
        return loose_equals(to_number(left), right)
    if isinstance(right, bool):
        return loose_equals(left, to_number(right))
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    return to_number(left) == to_number(right)


def relational(operator: str, left: JsValue, right: JsValue) -> bool:
    """JavaScript ``<``, ``>``, ``<=``, ``>=`` (text against text compares as text, anything else as numbers; NaN is unordered)."""
    if isinstance(left, str) and isinstance(right, str):
        left_text, right_text = left, right
        if operator == "<":
            return left_text < right_text
        if operator == ">":
            return left_text > right_text
        if operator == "<=":
            return left_text <= right_text
        return left_text >= right_text
    left_number, right_number = to_number(left), to_number(right)
    if operator == "<":
        return left_number < right_number
    if operator == ">":
        return left_number > right_number
    if operator == "<=":
        return left_number <= right_number
    return left_number >= right_number


def _divide(numerator: float, denominator: float) -> float:
    if denominator == 0:
        if numerator == 0 or math.isnan(numerator):
            return math.nan
        negative = (numerator < 0) != (math.copysign(1.0, denominator) < 0)
        return -math.inf if negative else math.inf
    return numerator / denominator


def _multiply(left: float, right: float) -> float:
    if (math.isinf(left) and right == 0) or (math.isinf(right) and left == 0):
        return math.nan
    return left * right


_LOG_LN2_HIGH = 6.93147180369123816490e-01
_LOG_LN2_LOW = 1.90821492927058770002e-10
_LOG_COEFFICIENTS = (
    6.666666666666735130e-01, 3.999999999940941908e-01, 2.857142874366239149e-01, 2.222219843214978396e-01,
    1.818357216161805012e-01, 1.531383769920937332e-01, 1.479819860511658591e-01,
)


def _fdlibm_log(value: float) -> float:
    """V8's ``Math.log`` is fdlibm's ``__ieee754_log``, which is not always the correctly rounded value libm gives
    (``Math.log(3)`` is 1.0986122886681096, libm 1.0986122886681098), so ``log(9,3)`` differs in the last digit."""
    if math.isnan(value) or value < 0:
        return math.nan
    if value == 0:
        return -math.inf
    if math.isinf(value):
        return value
    bits = struct.unpack(">q", struct.pack(">d", value))[0]
    high = bits >> 32
    low = bits & 0xFFFFFFFF
    exponent = 0
    if high < 0x00100000:  # subnormal: scale up
        exponent -= 54
        value *= 18014398509481984.0
        bits = struct.unpack(">q", struct.pack(">d", value))[0]
        high = bits >> 32
        low = bits & 0xFFFFFFFF
    exponent += (high >> 20) - 1023
    high &= 0x000FFFFF
    index = (high + 0x95F64) & 0x100000
    value = struct.unpack(">d", struct.pack(">q", (high | (index ^ 0x3FF00000)) << 32 | low))[0]
    exponent += index >> 20
    f = value - 1.0
    if (0x000FFFFF & (2 + high)) < 3:  # |f| < 2**-20
        if f == 0.0:
            if exponent == 0:
                return 0.0
            return exponent * _LOG_LN2_HIGH + exponent * _LOG_LN2_LOW
        remainder = f * f * (0.5 - 0.33333333333333333 * f)
        if exponent == 0:
            return f - remainder
        return exponent * _LOG_LN2_HIGH - ((remainder - exponent * _LOG_LN2_LOW) - f)
    s = f / (2.0 + f)
    dk = float(exponent)
    z = s * s
    i = high - 0x6147A
    w = z * z
    j = 0x6B851 - high
    t1 = w * (_LOG_COEFFICIENTS[1] + w * (_LOG_COEFFICIENTS[3] + w * _LOG_COEFFICIENTS[5]))
    t2 = z * (_LOG_COEFFICIENTS[0] + w * (_LOG_COEFFICIENTS[2] + w * (_LOG_COEFFICIENTS[4] + w * _LOG_COEFFICIENTS[6])))
    i |= j
    remainder = t2 + t1
    if i > 0:
        half_square = 0.5 * f * f
        if exponent == 0:
            return f - (half_square - s * (half_square + remainder))
        return dk * _LOG_LN2_HIGH - ((half_square - (s * (half_square + remainder) + dk * _LOG_LN2_LOW)) - f)
    if exponent == 0:
        return f - s * (f - remainder)
    return dk * _LOG_LN2_HIGH - ((s * (f - remainder) - dk * _LOG_LN2_LOW) - f)


def _js_math_round(value: float) -> float:
    if not math.isfinite(value):
        return value
    floor = math.floor(value)
    return float(floor + 1 if value - floor >= 0.5 else floor)


def _to_fixed(value: float, digits: int) -> str:
    """``Number.prototype.toFixed``: exact decimal expansion, a tie rounds away from zero."""
    if math.isnan(value):
        return "NaN"
    if abs(value) >= 1e21 or math.isinf(value):
        return to_text(value)
    quantum = Decimal(1).scaleb(-digits)
    text = format(Decimal(abs(value)).quantize(quantum, rounding=ROUND_HALF_UP, context=Context(prec=400)), "f")
    return ("-" if value < 0 else "") + text


def _round_family(name: str, number: JsValue, digits: JsValue = None) -> JsValue:
    """base.js ``round`` / ``roundup`` / ``rounddown``."""
    if number is None:
        return "NaN"
    function = {"round": _js_math_round, "roundup": lambda x: x if not math.isfinite(x) else float(math.ceil(x)), "rounddown": lambda x: x if not math.isfinite(x) else float(math.floor(x))}[name]
    if not truthy(digits):
        return function(to_number(number))
    places = to_number(digits)
    if not (places >= 0 and places <= 100) or math.isnan(places):
        raise JsError("toFixed digits out of range")
    places = int(places)
    exponent = math.pow(10, to_number(digits))
    scaled = function(_multiply(to_number(number), exponent))
    result = _divide(scaled, exponent)
    return parse_float(_to_fixed(result, places))


# ---------------------------------------------------------------------------
# base.js functions
# ---------------------------------------------------------------------------


def _is_counted_number(argument: JsValue) -> bool:
    """base.js: ``isNumeric(x) && x != 'NaN' && !isNaN(x)``."""
    return is_numeric(argument) and not loose_equals(argument, "NaN") and not is_nan(argument)


def _is_skipped(argument: JsValue) -> bool:
    """base.js: ``x == null || x == "undefined" || x == "" || x == "NaN" || isNaN(x)``, with JavaScript's loose ``==`` (so ``false`` is
    skipped, since ``false == ""``, while ``true`` is neither skipped nor a number)."""
    return (
        argument is None
        or loose_equals(argument, "undefined")
        or loose_equals(argument, "")
        or loose_equals(argument, "NaN")
        or is_nan(argument)
    )


def _usable_numbers(arguments: list[JsValue]):
    """The numeric arguments, or ``None`` when one is neither a number nor skippable (min, max, median, stdev return 'NaN' then)."""
    numbers: list[JsValue] = []
    for argument in arguments:
        if _is_counted_number(argument):
            numbers.append(argument)
        elif not _is_skipped(argument):
            return None
    return numbers


def _minimum_or_maximum(name: str, arguments: list[JsValue]) -> JsValue:
    numbers = _usable_numbers(arguments)
    if numbers is None:
        return "NaN"
    values = [to_number(number) for number in numbers]
    if not values:
        return math.inf if name == "min" else -math.inf
    return min(values) if name == "min" else max(values)


def _sum_of(arguments: list[JsValue]) -> JsValue:
    total, used = 0.0, False
    for argument in arguments:
        if _is_counted_number(argument):
            total += parse_float(argument)
            used = True
    return total if used else "NaN"


def _mean_of(arguments: list[JsValue]) -> JsValue:
    total, count = 0.0, len(arguments)
    for argument in arguments:
        if _is_counted_number(argument):
            total += parse_float(argument)
        elif _is_skipped(argument):
            count -= 1
        else:
            return "NaN"
    return _divide(total, float(count))


def _median_of(arguments: list[JsValue]) -> JsValue:
    numbers = _usable_numbers(arguments)
    if numbers is None:
        return "NaN"
    ordered = sorted(numbers, key=to_number)
    count = len(ordered)
    half = count // 2
    if count % 2 == 0:
        if count == 0:
            return math.nan
        return (to_number(ordered[half]) + to_number(ordered[half - 1])) / 2
    return ordered[half]


def _standard_deviation_of(arguments: list[JsValue]) -> JsValue:
    numbers = _usable_numbers(arguments)
    if numbers is None or not numbers:
        return "NaN"
    values = [to_number(number) for number in numbers]
    total = 0.0
    for value in values:  # left to right, as base.js adds (Python's sum() may compensate)
        total += value
    mean = total / len(values)
    squares = 0.0
    for value in values:
        deviation = value - mean
        squares += deviation * deviation
    return math.sqrt(_divide(squares, float(len(values) - 1)))


def _is_integer(value: JsValue) -> bool:
    return is_numeric(value) and re.fullmatch(r"[-+]?\d+", to_text(value)) is not None


def _utf16_units(text: str) -> bytes:
    """The text as JavaScript holds it: UTF-16 code units (a character beyond the basic plane is two), lone surrogates kept."""
    return text.encode("utf-16-le", "surrogatepass")


def _utf16_length(text: str) -> int:
    return len(_utf16_units(text)) // 2


def _utf16_slice(text: str, begin: int, count: int) -> str:
    """``text.substr(begin, count)`` over code units; cutting a pair apart leaves a lone surrogate, as in JavaScript."""
    units = _utf16_units(text)
    return units[2 * begin : 2 * (begin + count)].decode("utf-16-le", "surrogatepass")


def _substring(text: str, start: JsValue, length: JsValue) -> str:
    if not _is_integer(start) or to_number(start) < 1 or not _is_integer(length) or to_number(length) < 1:
        return ""
    begin = int(to_number(start)) - 1
    return _utf16_slice(text, begin, int(to_number(length)))


def _concatenate(arguments: list[JsValue]) -> str:
    return "".join("" if argument == "NaN" and isinstance(argument, str) else to_text(argument) for argument in arguments)


def _concatenate_with_separator(arguments: list[JsValue]) -> str:
    if not arguments:
        return ""
    separator = to_text(arguments[0])
    return separator.join(to_text(item) for item in arguments[1:] if not (isinstance(item, str) and item in ("", "NaN")))


def _modulo(arguments: list[JsValue]) -> JsValue:
    if len(arguments) != 2 or not _is_integer(arguments[0]) or not _is_integer(arguments[1]):
        return "NaN"
    dividend, divisor = int(parse_float(arguments[0])), int(parse_float(arguments[1]))
    return "NaN" if divisor == 0 else float(math.fmod(dividend, divisor))


def _stripos(haystack: JsValue, needle: JsValue) -> int:
    return to_text(haystack).lower().find(to_text(needle).lower())


def _is_number_text(value: JsValue) -> bool:
    """base.js ``isnumber``: numeric, and without a leading zero (``007``) unless it has a decimal point."""
    if not is_numeric(value):
        return False
    text = to_text(value)
    if is_nan(text):
        return False
    if text[:1] in "+-":
        text = text[1:]
    if len(text) > 1 and text[0] == "0" and "." not in text:
        return False
    return not (len(text) >= 2 and text[:2] == "00")


def _must_be_text(value: JsValue) -> str:
    if not isinstance(value, str):
        raise JsError("not a string")
    return value


def _parse_int(value: JsValue) -> float:
    """JavaScript ``parseInt(x, 10)``."""
    match = re.match(r"\s*([+-]?[0-9]+)", to_text(value))
    return float(match.group(1)) if match else math.nan


def _utc_milliseconds(year: float, month_index: float, day: float, seconds: JsValue) -> float:
    """``Date.UTC(year, month, day, 0, 0, seconds).valueOf()`` (out-of-range parts roll over; a NaN anywhere gives NaN)."""
    second = to_number(seconds)
    if any(math.isnan(part) or math.isinf(part) for part in (year, month_index, day, second)):
        return math.nan
    year, month_index, day = int(year), int(month_index), int(day)
    if 0 <= year <= 99:
        year += 1900
    year += month_index // 12
    month_index %= 12
    days = _days_from_civil(year, month_index + 1, 1) + day - 1
    return (days * 86400 + second) * 1000


def _time_to_seconds(time: str | None) -> JsValue:
    if time is None or ":" not in time:
        return "NaN"
    parts = time.split(":")
    third = 0.0 if len(parts) < 3 else to_number(parts[2])
    return to_number(parts[0]) * 3600 + to_number(parts[1]) * 60 + third


def _second_diff(first: JsValue, second: JsValue, unit: str, signed: bool) -> JsValue:
    seconds = to_number(second) - to_number(first)
    if not signed:
        seconds = abs(seconds)
    seconds_per_unit = _SECONDS_PER_UNIT.get(unit)
    return "NaN" if seconds_per_unit is None else seconds / seconds_per_unit


def _datediff(first: JsValue, second: JsValue, unit: JsValue, date_format: JsValue, signed: JsValue, page: BrowserPage) -> JsValue:
    """base.js ``datediff`` (dates as the page shows them: the field's own format)."""
    if unit is None:
        return None  # alert(), returns undefined
    codes = page.missing_codes
    d1, d2 = to_text(first), to_text(second)
    if codes:
        if d1 != "" and d1 in codes:
            d1 = ""
        if d2 != "" and d2 in codes:
            d2 = ""
    d1, d2 = d1.lower(), d2.lower()
    format_provided = date_format is not None and not isinstance(date_format, bool)
    if not format_provided and date_format is not None and signed is None:
        signed = date_format
    if format_provided and date_format != "":
        if not isinstance(date_format, str):
            raise JsError("toLowerCase")
        date_format = date_format.lower()
    if date_format not in ("mdy", "dmy"):
        date_format = "ymd"
    if date_format == "mdy":
        format_key: Literal["ymd", "mdy", "dmy"] = "mdy"
    elif date_format == "dmy":
        format_key = "dmy"
    else:
        format_key = "ymd"
    signed_flag = False if signed is None else (signed is True or signed == "true" or (isinstance(signed, float) and signed == 1) or signed == "1")
    unit_text = to_text(unit)
    today, now = page.today, page.now
    if today is None or now is None:
        if (today is None and "today" in (d1, d2)) or (now is None and "now" in (d1, d2)):
            raise Unknown("clock")
        today = "\0" if today is None else today
        now = "\0" if now is None else now
    today_forms = {"ymd": today, "mdy": today[5:] + "-" + today[:4] if len(today) == 10 else today, "dmy": today[8:] + "-" + today[5:7] + "-" + today[:4] if len(today) == 10 else today}
    now_forms = {"ymd": now, "mdy": now[5:10] + "-" + now[:4] + now[10:] if len(now) >= 10 else now, "dmy": now[8:10] + "-" + now[5:7] + "-" + now[:4] + now[10:] if len(now) >= 10 else now}
    if d1 == "now":
        d1 = now
    elif d1 == "today":
        d1 = today
    if d2 == "now":
        d2 = now
    elif d2 == "today":
        d2 = today
    d1_is_now, d2_is_now = d1 == now, d2 == now
    d1_is_today, d2_is_today = d1 == today, d2 == today
    format_check = d2 if (d1_is_today or d1_is_now) else d1
    colons = format_check.count(":")
    if d1_is_now or d2_is_now:
        datatype = "datetime_seconds"
        if colons == 1:
            if d1_is_now:
                d2 = d2 + ":00" if d2 != "" else d2
            else:
                d1 = d1 + ":00" if d1 != "" else d1
        elif colons == 0:
            if d1_is_now:
                d2 = d2 + " 00:00:00" if d2 != "" else d2
            else:
                d1 = d1 + " 00:00:00" if d1 != "" else d1
        if d1_is_now:
            d1 = now_forms[format_key]
            if len(d2) == 8:
                d2 = today_forms[format_key] + " " + d2
        else:
            d2 = now_forms[format_key]
            if len(d1) == 8:
                d1 = today_forms[format_key] + " " + d1
    elif colons == 1:
        datatype = "datetime" if "-" in format_check else "time"
    elif colons > 1:
        datatype = "datetime_seconds" if "-" in format_check else "time"
    else:
        datatype = "date"
    if len(d1) != len(d2):
        today_label = today_forms["mdy" if date_format == "mdy" else "dmy"]
        if len(d1) > len(d2) and d2 != "":
            if len(d1) == 16:
                if len(d2) == 10:
                    d2 += " 00:00"
                datatype = "datetime"
                d2_is_now = d2_is_today = False
                if date_format != "ymd" and d2[:10] == today:
                    d2 = today_label + " 00:00"
            elif len(d1) == 19:
                if len(d2) == 10:
                    d2 += " 00:00:00"
                elif len(d2) == 16:
                    d2 += ":00"
                datatype = "datetime_seconds"
                d2_is_now = d2_is_today = False
                if date_format != "ymd" and d2[:10] == today:
                    d2 = today_label + " 00:00:00"
        elif len(d2) > len(d1) and d1 != "":
            if len(d2) == 16:
                if len(d1) == 10:
                    d1 += " 00:00"
                datatype = "datetime"
                d1_is_now = d1_is_today = False
                if date_format != "ymd" and d1[:10] == today:
                    d1 = today_label + " 00:00"
            elif len(d2) == 19:
                if len(d1) == 10:
                    d1 += " 00:00:00"
                elif len(d1) == 16:
                    d1 += ":00"
                datatype = "datetime_seconds"
                d1_is_now = d1_is_today = False
                if date_format != "ymd" and d1[:10] == today:
                    d1 = today_label + " 00:00:00"
        colons = max(len(d1.split(":")), len(d2.split(":"))) - 1
    if datatype == "time" and not d1_is_today and not d2_is_today:
        return _second_diff(_time_to_seconds(d1), _time_to_seconds(d2), unit_text, signed_flag)
    if datatype == "time" and (d1_is_today or d2_is_today):
        return "NaN"
    if (d1_is_today or d2_is_today) and colons >= 1:
        datatype = "date"
        if d1_is_today:
            d2 = d2[:10]
        else:
            d1 = d1[:10]
    if datatype == "date":
        if d1_is_today:
            d1 = today_forms[format_key]
        if d2_is_today:
            d2 = today_forms[format_key]
        if "-" not in d1 or "-" not in d2:
            return "NaN"
    if d1 == "" or d2 == "":
        return "NaN"
    if date_format in ("mdy", "dmy"):
        correct1, correct2 = d1[2:3] == "-" and d1[5:6] == "-", d2[2:3] == "-" and d2[5:6] == "-"
    else:
        correct1, correct2 = d1[4:5] == "-" and d1[7:8] == "-", d2[4:5] == "-" and d2[7:8] == "-"
    if not (correct1 and correct2):
        return None  # the page alerts and the calculation returns undefined
    seconds1 = seconds2 = 0.0
    if datatype != "date":
        parts1, parts2 = d1.split(" "), d2.split(" ")
        d1, d2 = parts1[0], parts2[0]
        seconds1 = _time_to_seconds(parts1[1] if len(parts1) > 1 else None)
        seconds2 = _time_to_seconds(parts2[1] if len(parts2) > 1 else None)
    first_parts, second_parts = d1.split("-"), d2.split("-")

    def part(parts: list[str], index: int) -> float:
        return _parse_int(parts[index]) if index < len(parts) else math.nan

    if date_format == "ymd":
        order = (0, 1, 2)
    elif date_format == "mdy":
        order = (2, 0, 1)
    else:
        order = (2, 1, 0)
    start = _utc_milliseconds(part(first_parts, order[0]), part(first_parts, order[1]) - 1, part(first_parts, order[2]), seconds1)
    end = _utc_milliseconds(part(second_parts, order[0]), part(second_parts, order[1]) - 1, part(second_parts, order[2]), seconds2)
    seconds = (end - start) / 1000
    if not signed_flag:
        seconds = abs(seconds)
    seconds_per_unit = _SECONDS_PER_UNIT.get(unit_text)
    if seconds_per_unit is None:
        return "NaN"
    if unit_text == "d" and datatype == "date":
        return _js_math_round(seconds / seconds_per_unit)
    return seconds / seconds_per_unit


_YMD_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}(?::\d{2})?)?")


def _datediff_call(node: _Call, page: BrowserPage, evaluate_node: Callable) -> JsValue:
    """``datediff(...)`` as ``formatLogicToJS`` leaves it: with the field's date format added as the format argument (and a literal
    ``YYYY-MM-DD`` date rewritten into that format) when the field is mdy or dmy and the equation names no format."""
    arguments = list(node.args)
    if not 3 <= len(arguments) <= 5:
        raise Unknown("datediff arguments")
    first_nodes = arguments[:2]
    if not all(isinstance(argument, (_Field, _Text)) for argument in first_nodes):
        raise Unknown("datediff of an expression")
    values = [evaluate_node(argument, page) for argument in arguments]
    field_node = next((argument for argument in first_nodes if isinstance(argument, _Field)), None)
    field_format = ""
    if field_node is not None:
        field = page.fields.get(field_node.ref.name)
        field_format = (field.validation or "")[-3:] if field else ""
    fourth_argument = arguments[3] if len(arguments) >= 4 else None
    third_is_boolean = isinstance(fourth_argument, _Number)
    if isinstance(fourth_argument, _Number) and fourth_argument.value not in (0.0, 1.0):
        raise Unknown("datediff fourth argument")
    insert = field_format in ("mdy", "dmy") and (len(arguments) == 3 or third_is_boolean)
    if insert:
        for index in (0, 1):
            argument = arguments[index]
            if isinstance(argument, _Text) and _YMD_DATE.fullmatch(argument.value):
                text = argument.value
                year, month, day, rest = text[:4], text[5:7], text[8:10], text[10:]
                values[index] = (month + "-" + day if field_format == "mdy" else day + "-" + month) + "-" + year + rest
    if len(arguments) == 3:
        date_format, signed = (field_format if insert else None), None
    elif isinstance(fourth_argument, _Number):
        boolean = fourth_argument.value == 1.0
        if insert:
            date_format, signed = field_format, (values[4] if len(arguments) == 5 else boolean)
            if len(arguments) == 5:
                raise Unknown("datediff with five arguments")
        else:
            date_format, signed = boolean, None
    else:
        date_format = values[3]
        signed = values[4] if len(arguments) == 5 else None
    return _datediff(values[0], values[1], values[2], date_format, signed, page)


def _date_to_ymd(raw: str, validation: str) -> str:
    """base.js ``date_mdy2ymd`` / ``date_dmy2ymd`` (a value shown in the field's own format, as YYYY-MM-DD)."""
    value = raw.strip(_JS_SPACE)
    if value == "":
        return ""
    time = ""
    if " " in value:
        pieces = value.split(" ")
        value, time = pieces[0], " " + pieces[1] if len(pieces) > 1 else " undefined"
    parts = value.split("-")
    if len(parts) != 3:
        return ""
    parts[0], parts[1] = parts[0].rjust(2, "0"), parts[1].rjust(2, "0")
    if validation.find("_mdy") > 0:
        return parts[2] + "-" + parts[0] + "-" + parts[1] + time
    return parts[2] + "-" + parts[1] + "-" + parts[0] + time


def _element_as_ymd(raw: str, validation: str | None) -> str:
    """base.js ``convertDateToYMD`` of an input element; an input without a format attribute is returned as an object, which the callers cannot use."""
    if not validation:
        raise JsError("element has no fv")
    if validation.find("_mdy") > 0 or validation.find("_dmy") > 0:
        return _date_to_ymd(raw, validation)
    return raw


def _date_part(kind: str, source_text: str | None, raw: str | None, validation: str | None, today: str | None) -> str:
    """base.js ``yearRC`` / ``monthRC`` / ``dayRC`` (the argument is the input element, or a text literal)."""
    if source_text is not None:
        if source_text.lower() in ("now", "today"):
            if today is None:
                raise Unknown("clock")
            source_text = today
        if "-" not in source_text:
            return "NaN"
        value = source_text
    else:
        value = _element_as_ymd(raw or "", validation)
    parts = value.split("-")
    if kind == "day" and len(parts) > 2 and value.find(" ") > 0:
        parts[2] = parts[2].split(" ")[0]
    index = {"year": 0, "month": 1, "day": 2}[kind]
    limit = {"year": (1, 9999), "month": (1, 12), "day": (1, 31)}[kind]
    if index >= len(parts):
        return "NaN"
    number = to_number(parts[index])
    is_valid = _is_integer(number) and limit[0] <= number <= limit[1]
    return parts[index] if is_valid else "NaN"


class _Moment(NamedTuple):
    year: int
    month: int
    day: int
    hour: int
    minute: int
    second: int


def _javascript_date_seconds(year: int, month: int, day: int, hour: int, minute: int, second: int) -> int | None:
    """Seconds since 1970 (UTC) of what V8's ``Date`` makes of a year-month-day and clock time it reads field by field: a month 1-12, a day 1-31 that
    rolls over into the next month (``2020-02-30`` is 1 March), an hour 0-24 (24 only as ``24:00:00``, the next midnight), a minute and second 0-59.
    Anything else is an Invalid Date (None). The year is taken literally; the caller decides about two-digit years."""
    if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 24 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    if hour == 24 and (minute or second):
        return None
    days = _days_from_civil(year, month, 1) + day - 1
    return days * 86400 + hour * 3600 + minute * 60 + second


def _local_weekday(text: str) -> JsValue:
    """base.js ``dayoftheweek``: ``new Date(text).getDay()`` of ``YYYY-MM-DD HH:MM[:SS]`` (V8's legacy date reading: out-of-range days roll over, and
    a year of 0-99 means 2000-2049 for 0-49 and 1950-1999 for 50-99), run with the local zone at UTC as REDCap's recorded vectors were."""
    if text == "" or not re.search(r"\d", text):
        return "NaN"  # nothing a Date could read (a missing data code such as NA)
    # what else REDCap's page was recorded reading (redcap_browser_vectors.json, dayoftheweek probes; Node, zone UTC): an Invalid Date for
    # '20240101', '2024-W01-1' and a letter after the date ('2024-01-01x'); spaces around the text are skipped; 'T' before the time, a one-digit
    # month or day, 'Y/m/d' and 'm/d/Y' are local dates
    if re.fullmatch(r"[0-9]{8}|[0-9]{4}-W[0-9]{2}-[0-9]|[0-9]{4}-[0-9]{2}-[0-9]{2}[A-SU-Ya-su-y]", text):
        return "NaN"
    text = text.strip(" ")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        text += " 00:00:00"
    if "T" in text:   # only the ISO date-time form was recorded with a 'T', and only with a day the month has
        iso = re.fullmatch(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?", text)
        if not iso or not 1 <= int(iso.group(2)) <= 12 or not 1 <= int(iso.group(3)) <= calendar.monthrange(int(iso.group(1)), int(iso.group(2)))[1]:
            raise Unknown("date text format")
        text = text.replace("T", " ")
    clock = r"(?: ([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?)?"
    found = re.fullmatch(r"([0-9]{4})[-/]([0-9]{1,2})[-/]([0-9]{1,2})" + clock, text)
    order = (1, 2, 3)
    if found is None:
        found = re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})" + clock, text)
        order = (3, 1, 2)
    if not found or ("-" in text and "/" in text[:10]):
        raise Unknown("date text format")
    year, month, day = (int(found.group(index)) for index in order)
    hour, minute, second = (int(found.group(index) or 0) for index in (4, 5, 6))
    if 1 <= year <= 31:
        # V8's legacy reading takes a leading number of 1-31 as something other than the year (Node: "0001-01-28 00:00:00" is a Saturday, not the
        # Sunday 28 January 2001 is); the rule is not modelled, so it is declined
        raise Unknown("dayoftheweek of a year 1 to 31")
    if year < 50:
        year += 2000
    elif year < 100:
        year += 1900
    seconds = _javascript_date_seconds(year, month, day, hour, minute, second)
    if seconds is None:
        return "NaN"
    return float((seconds // 86400 + 4) % 7 or 7)


def _calcdate(arguments: list[JsValue], page: BrowserPage) -> JsValue:
    """base.js ``calcdate(d1, offset, unit, dateformat, datatype_return, dateformat_return)`` (the page builds the last three itself)."""

    padded = list(arguments) + [None] * (6 - len(arguments))
    d1, offset, unit, date_format, datatype_return, format_return = padded[:6]
    if unit is None:
        unit = "date"
    d1_text = to_text(d1)
    if page.missing_codes and d1_text != "" and d1_text in page.missing_codes:
        d1_text = ""
    datatype_return = "date" if datatype_return is None else datatype_return
    if not is_numeric(offset):
        return "NaN"
    d1_text = d1_text.lower()
    if date_format is not None and date_format != "":
        date_format = to_text(date_format).lower()
    if date_format not in ("mdy", "dmy"):
        date_format = "ymd"
    if format_return is None:
        format_return = date_format
    elif format_return not in ("mdy", "dmy"):
        format_return = "ymd"
    if d1_text in ("now", "today"):
        clock = page.now if d1_text == "now" else page.today
        if clock is None:
            raise Unknown("clock")
        if date_format == "mdy":
            d1_text = clock[5:10] + "-" + clock[:4] + clock[10:]
        elif date_format == "dmy":
            d1_text = clock[8:10] + "-" + clock[5:7] + "-" + clock[:4] + clock[10:]
        else:
            d1_text = clock
    colons = d1_text.count(":")
    datatype = "datetime" if colons == 1 else "datetime_seconds" if colons > 1 else "date"
    if datatype == "date" and "-" not in d1_text:
        return "NaN"
    if d1_text == "":
        return "NaN"
    correct = d1_text[2:3] == "-" and d1_text[5:6] == "-" if date_format in ("mdy", "dmy") else d1_text[4:5] == "-" and d1_text[7:8] == "-"
    if not correct:
        return None  # the page alerts; the calculation returns undefined
    clock_part = "T00:00:00Z"
    if datatype != "date":
        pieces = d1_text.split(" ")
        d1_text = pieces[0]
        if len(pieces) < 2:
            raise JsError("no time part")
        time_parts = pieces[1].split(":")
        clock_part = "T{}:{}:{}Z".format(time_parts[0], time_parts[1], "00" if len(time_parts) < 3 else time_parts[2])
    pieces = d1_text.split("-")
    order = {"ymd": (0, 1, 2), "mdy": (2, 0, 1), "dmy": (2, 1, 0)}[date_format]
    year, month, day = (pieces[index] if index < len(pieces) else "undefined" for index in order)
    seconds_per_unit = _SECONDS_PER_UNIT.get(to_text(unit))
    if seconds_per_unit is None:
        return "NaN"
    offset_seconds = to_number(offset) * seconds_per_unit
    iso = f"{year}-{month}-{day}{clock_part}"
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", iso):
        pieces_of_clock = [int(number) for number in re.split(r"[-T:Z]", iso) if number != ""]
        original_seconds = _javascript_date_seconds(*pieces_of_clock)
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", iso):
        # digits that are not ASCII ('２０２４'): Date reads none of them, so it is an Invalid Date (REDCap's page: NaN-NaN-NaN, redcap_browser_vectors.json)
        original_seconds = None
    else:
        raise Unknown("date text format")
    shifted = _js_math_round(offset_seconds * 1000)
    # JavaScript Date arithmetic in milliseconds since 1970 (proleptic Gregorian, any year); beyond +-8.64e15 ms the Date is invalid.
    total_milliseconds = None
    if original_seconds is not None and math.isfinite(shifted):
        total_milliseconds = original_seconds * 1000 + int(shifted)
        if abs(total_milliseconds) > 8640000000000000:
            total_milliseconds = None
    if total_milliseconds is None:
        # an Invalid Date: every part is NaN (the time is added as text all the same)
        result = "NaN-NaN-NaN"
        clock_text = {"date": "", "datetime_seconds": " NaN:NaN:NaN"}.get(datatype_return, " NaN:NaN")
        return result + clock_text
    total_seconds, _ = divmod(total_milliseconds, 1000)
    total_days, second_of_day = divmod(total_seconds, 86400)
    moved_year, moved_month, moved_day = _civil_from_days(total_days)
    moved = _Moment(moved_year, moved_month, moved_day, second_of_day // 3600, second_of_day // 60 % 60, second_of_day % 60)
    result = f"{moved.year}-{moved.month:02d}-{moved.day:02d}"
    if format_return in ("mdy", "dmy"):
        # date_ymd2mdy / date_ymd2dmy split the text at every hyphen: a negative year makes four parts, and they give ''
        if moved.year < 0:
            result = ""
        elif format_return == "mdy":
            result = f"{moved.month:02d}-{moved.day:02d}-{moved.year}"
        else:
            result = f"{moved.day:02d}-{moved.month:02d}-{moved.year}"
    if datatype_return == "date":
        return result
    if datatype_return == "datetime_seconds":
        return result + f" {moved.hour:02d}:{moved.minute:02d}:{moved.second:02d}"
    return result + f" {moved.hour:02d}:{moved.minute:02d}"


def _nth_argument(arguments: list[JsValue], index: int) -> JsValue:
    return arguments[index] if len(arguments) > index else None


def _function_is_number(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _is_number_text(_nth_argument(arguments, 0))


def _function_contains(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _stripos(_nth_argument(arguments, 0), _nth_argument(arguments, 1)) != -1


def _function_not_contain(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _stripos(_nth_argument(arguments, 0), _nth_argument(arguments, 1)) == -1


def _function_starts_with(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first, second = _nth_argument(arguments, 0), _nth_argument(arguments, 1)
    return to_text(second) == "" or _stripos(first, second) == 0


def _function_ends_with(arguments: list[JsValue], codes: set[str]) -> JsValue:
    haystack, needle = _must_be_text(_nth_argument(arguments, 0)), _must_be_text(_nth_argument(arguments, 1))
    return needle == "" or _stripos(haystack[::-1], needle[::-1]) == 0


def _function_replace_text(arguments: list[JsValue], codes: set[str]) -> JsValue:
    replacement = to_text(_nth_argument(arguments, 2))
    if "$" in replacement:
        raise Unknown("replace_text with $")
    return _must_be_text(_nth_argument(arguments, 0)).replace(to_text(_nth_argument(arguments, 1)), replacement)


def _function_exponential(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first = _nth_argument(arguments, 0)
    if is_nan(first):
        return "NaN"
    try:
        return math.exp(to_number(first))
    except OverflowError:
        return math.inf


def _function_log(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first, second = _nth_argument(arguments, 0), _nth_argument(arguments, 1)
    if first is None:
        return "NaN"
    natural = _fdlibm_log(to_number(first))
    if not is_numeric(second):
        return natural
    base_log = _fdlibm_log(to_number(second))
    return _divide(natural, base_log)


def _function_pow(arguments: list[JsValue], codes: set[str]) -> JsValue:
    raise JsError("pow is not defined")


def _function_is_missing_code(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first = _nth_argument(arguments, 0)
    if first is None:
        return False
    text = to_text(first)
    return text != "" and bool(codes) and text in codes


def _function_is_blank_or_missing_code(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first = _nth_argument(arguments, 0)
    if first is None:
        return True
    text = to_text(first)
    return text == "" or (bool(codes) and text in codes)


def _function_is_blank_not_missing_code(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first = _nth_argument(arguments, 0)
    return True if first is None else to_text(first) == ""


def _function_has_missing_code(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first = _nth_argument(arguments, 0)
    if first is None:
        return False
    text = to_text(first)
    wanted = [piece for piece in re.sub(r"\s+", "", to_text(_nth_argument(arguments, 1))).split(",")]
    return text != "" and bool(codes) and text in codes and any(text == piece for piece in wanted)


def _function_round(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _round_family("round", _nth_argument(arguments, 0), _nth_argument(arguments, 1))


def _function_round_up(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _round_family("roundup", _nth_argument(arguments, 0), _nth_argument(arguments, 1))


def _function_round_down(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _round_family("rounddown", _nth_argument(arguments, 0), _nth_argument(arguments, 1))


def _function_abs(arguments: list[JsValue], codes: set[str]) -> JsValue:
    first = _nth_argument(arguments, 0)
    return abs(to_number(first)) if is_numeric(first) else "NaN"


def _function_min(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _minimum_or_maximum("min", arguments)


def _function_max(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _minimum_or_maximum("max", arguments)


def _function_sum(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _sum_of(arguments)


def _function_mean(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _mean_of(arguments)


def _function_median(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _median_of(arguments)


def _function_stdev(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _standard_deviation_of(arguments)


def _function_length(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return float(_utf16_length(to_text(_nth_argument(arguments, 0))))


def _function_concat(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _concatenate(arguments)


def _function_concat_ws(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _concatenate_with_separator(arguments)


def _function_upper(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return to_text(_nth_argument(arguments, 0)).upper()


def _function_lower(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return to_text(_nth_argument(arguments, 0)).lower()


def _function_trim(arguments: list[JsValue], codes: set[str]) -> JsValue:
    text = to_text(_nth_argument(arguments, 0))
    return "" if text == "" else text.strip(_JS_SPACE)


def _function_left(arguments: list[JsValue], codes: set[str]) -> JsValue:
    text, second = to_text(_nth_argument(arguments, 0)), _nth_argument(arguments, 1)
    return "" if not _is_integer(second) or to_number(second) < 1 else _substring(text, 1.0, second)


def _function_right(arguments: list[JsValue], codes: set[str]) -> JsValue:
    text, second = to_text(_nth_argument(arguments, 0)), _nth_argument(arguments, 1)
    if not _is_integer(second) or to_number(second) < 1 or to_number(second) > _utf16_length(text):
        return ""
    return _substring(text, float(_utf16_length(text) + 1 - int(to_number(second))), second)


def _function_mid(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _substring(to_text(_nth_argument(arguments, 0)), _nth_argument(arguments, 1), _nth_argument(arguments, 2))


def _function_find(arguments: list[JsValue], codes: set[str]) -> JsValue:
    haystack, needle = to_text(_nth_argument(arguments, 1)).lower(), to_text(_nth_argument(arguments, 0)).lower()
    position = haystack.find(needle)
    return float(0 if position < 0 else _utf16_length(haystack[:position]) + 1)


def _function_is_integer(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _is_integer(_nth_argument(arguments, 0))


def _function_mod(arguments: list[JsValue], codes: set[str]) -> JsValue:
    return _modulo(arguments)


def _function_sqrt(arguments: list[JsValue], codes: set[str]) -> JsValue:
    # formatLogicToJS writes sqrt(x) as Math.pow(x, 0.5)
    try:
        return math.pow(to_number(_nth_argument(arguments, 0)), 0.5)
    except ValueError:
        return math.nan
    except OverflowError:
        return math.inf


_FUNCTION_HANDLERS: dict[str, Callable[[list[JsValue], set[str]], JsValue]] = {
    "isnumber": _function_is_number,
    "contains": _function_contains,
    "not_contain": _function_not_contain,
    "starts_with": _function_starts_with,
    "ends_with": _function_ends_with,
    "replace_text": _function_replace_text,
    "exponential": _function_exponential,
    "log": _function_log,
    "pow": _function_pow,
    "ismissingcode": _function_is_missing_code,
    "isblankormissingcode": _function_is_blank_or_missing_code,
    "isblanknotmissingcode": _function_is_blank_not_missing_code,
    "hasmissingcode": _function_has_missing_code,
    "round": _function_round,
    "roundup": _function_round_up,
    "rounddown": _function_round_down,
    "abs": _function_abs,
    "min": _function_min,
    "max": _function_max,
    "sum": _function_sum,
    "mean": _function_mean,
    "median": _function_median,
    "stdev": _function_stdev,
    "length": _function_length,
    "concat": _function_concat,
    "concat_ws": _function_concat_ws,
    "upper": _function_upper,
    "lower": _function_lower,
    "trim": _function_trim,
    "left": _function_left,
    "right": _function_right,
    "mid": _function_mid,
    "find": _function_find,
    "isinteger": _function_is_integer,
    "mod": _function_mod,
    "sqrt": _function_sqrt,
}


def _function(name: str, arguments: list[JsValue], codes: set[str]) -> JsValue:
    handler = _FUNCTION_HANDLERS.get(name)
    if handler is None:
        raise Unknown(name)
    return handler(arguments, codes)


_FUNCTION_NAMES = frozenset(_FUNCTION_HANDLERS)


# ---------------------------------------------------------------------------
# chkNull and the page
# ---------------------------------------------------------------------------


def chk_null(value: str, missing_codes: set[str]) -> JsValue:
    """base.js ``chkNull``: a number, or the text 'NaN' (a missing data code is returned as it is)."""
    text = value
    if is_numeric(text.replace(",", ".", 1)):
        text = text.replace(",", ".", 1)
    if missing_codes and text in missing_codes:
        return text
    if text != "0" and (text == "NaN" or text == "" or is_nan(text) or not is_numeric(text)):
        return "NaN"
    return to_number(text)


_NUMBER_VALIDATIONS = re.compile(r"^(number.*|float|integer|int)$")


@dataclass
class BrowserField:
    form: str
    type: str = "text"
    validation: str = ""
    codes: tuple[str, ...] = ()


@dataclass
class BrowserPage:
    """What a data entry page holds: the current event, form and instance, and its inputs by HTML form name (``form`` for the current
    event, ``form__<event>`` for another) and input name. A reference to an input that is not there throws, as in the browser."""

    event: str
    form: str
    instance: int
    inputs: dict[str, dict[str, str]]
    fields: dict[str, BrowserField]
    #: (event, form) pairs that repeat, and events that repeat as a whole.
    repeating_forms: set[tuple[str, str]]
    repeating_events: set[str]
    #: Events in which each form is used.
    events_of_form: dict[str, set[str]]
    missing_codes: set[str]
    #: ``calculation`` for a calculated field, else branching.
    mode: BrowserMode = "branching"
    #: What REDCap's server pipes into the logic for a smart variable before the page runs, as the text it substitutes (``'baseline_arm_1'``,
    #: ``1``, or the token itself when it is not piped). The caller supplies it (as the server's own lookup does for ``logic.py``).
    smart: Mapping[str, str] | None = None
    #: The date ``today`` means (``YYYY-MM-DD``) and ``now`` (``YYYY-MM-DD HH:MM:SS``); the page reads them from the server's clock.
    today: str | None = None
    now: str | None = None
    #: Saved instances of repeating forms and events, keyed by (event, form), form being '' for a repeating event; resolves
    #: ``[x][first-instance]`` and ``[x][last-instance]``.
    saved_instances: dict[tuple[str, str], list[int]] | None = None
    #: Inputs of calculated fields whose result this module could not decide: reading one is unknown, not stale.
    undecided: set[str] | None = None
    #: Is the project longitudinal (does it define events)? ``None``: not known, taken from ``events_of_form`` (see ``strips_current_instance``).
    longitudinal: bool | None = None

    def unpiped_digit_names(self, text: str) -> list[str]:
        """Bracketed names in the logic that the server leaves unpiped (the smart dictionary holds them as themselves) and that contain a
        ``-`` before a digit, as ``[event-1]``."""
        if not self.smart:
            return []
        return [name for name in re.findall(r"\[([a-z][_.a-zA-Z0-9:()-]*-[0-9][_.a-zA-Z0-9:()-]*)\]", text) if self.smart.get(name, "").strip() == "[" + name + "]"]

    def smart_value(self, name: str) -> JsValue:
        if self.smart is None or name not in self.smart:
            raise Unknown("smart variable " + name)
        text = self.smart[name].strip()
        if text == "[" + name + "]":
            raise JsError("not piped: " + name)  # left in the logic, it becomes `document.form.<name>.value`, an input the page does not have
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
            return text[1:-1]
        number = to_number(text)
        if math.isnan(number):
            raise Unknown("smart variable value " + text)
        return number

    def numbered(self, ref: LogicFieldRef) -> LogicFieldRef:
        """A reference with ``current-instance``, ``previous-instance``, ... as a number (REDCap's server pipes those in)."""
        if not ref.instance or (ref.instance.isascii() and ref.instance.isdecimal()):
            return ref
        if self.saved_instances is None:
            raise Unknown("instance " + ref.instance)
        field = self.fields.get(ref.name)
        event = ref.event or self.event
        key = (event, "" if event in self.repeating_events else (field.form if field else ""))
        saved = self.saved_instances.get(key, [])
        number = {
            "current-instance": self.instance,
            "previous-instance": self.instance - 1,
            "next-instance": self.instance + 1,
            "first-instance": min(saved) if saved else 1,
            "last-instance": max(saved) if saved else 1,
        }.get(ref.instance)
        if number is None:
            raise Unknown("instance " + ref.instance)
        return LogicFieldRef(ref.name, ref.code, ref.event, str(number))

    def wrapped(self, name: str) -> bool:
        """Does ``formatLogicToJS`` wrap this field in ``chkNull``?"""
        field = self.fields.get(name)
        if field is None:
            return False
        if field.type in ("calc", "slider") or _NUMBER_VALIDATIONS.match(field.validation or ""):
            return True
        if self.mode == "calculation":
            numeric_codes = bool(field.codes) and all(re.fullmatch(r"-?\d+(?:\.\d+)?", code) for code in field.codes)
            if (field.type in ("radio", "select", "dropdown", "checkbox", "yesno", "truefalse") and (numeric_codes or field.type in ("yesno", "truefalse"))) or field.type == "file":
                return True
        return False

    def input_name(self, ref: LogicFieldRef) -> tuple[str, str]:
        """The HTML form and input name ``LogicTester::replaceInstanceCallback`` gives a reference."""
        field = self.fields.get(ref.name)
        event = ref.event or self.event
        instance: str | None = ref.instance if ref.instance.isascii() and ref.instance.isdecimal() else None
        if ref.instance and instance is None:
            raise Unknown("instance " + ref.instance)  # smart instance names are piped by the server before the page runs
        form_of_field = field.form if field else ""
        if instance is None and (event in self.repeating_events or ((event, form_of_field) in self.repeating_forms and form_of_field == self.form)):
            instance = str(self.instance)
        html_form = "form" if event == self.event else "form__" + event
        on_current_page = instance is not None and int(instance) == self.instance and event == self.event and form_of_field == self.form
        suffix = "____I" + instance if instance is not None and not on_current_page else ""
        if ref.code:
            return html_form, checkbox_input_name(ref.name, ref.code, suffix)
        return html_form, ref.name + suffix

    def strips_current_instance(self) -> bool:
        """Does REDCap take ``][current-instance]`` out of the logic before piping it?

        ``DataEntry::getBranchingFields`` (DataEntry.php 7254, 7262-7265) does ``str_replace("][current-instance]", "]", logic)`` only when
        ``$Proj->longitudinal && isset($_GET['event_id']) && $Proj->hasRepeatingFormsEvents()``. The calculation fields (``getCalcFields``) are
        treated alike in the recorded pages. Otherwise ``[rv][current-instance]`` reaches ``Piping::pipeSpecialTags`` whole.
        """
        longitudinal = self.longitudinal
        if longitudinal is None:
            raise Unknown("whether the project is longitudinal")  # a page built without its project cannot tell (one event does not mean classic)
        return bool(longitudinal and (self.repeating_events or self.repeating_forms))

    def piped_as_blank_literal(self, ref: LogicFieldRef) -> bool:
        """Does the server's piping leave a literal ``''`` where this reference stood (``[field][current-instance]`` on a page with no instance, where
        REDCap does not strip ``][current-instance]``)?"""
        return (ref.instance in ("current-instance", "previous-instance", "next-instance") and not self.strips_current_instance()
                and self.smart is not None and self.smart.get("current-instance", "").strip() == "''")

    def raw_input(self, ref: LogicFieldRef) -> str:
        """Read an input's raw value, before ``chkNull`` or checkbox conversion."""
        strips = ref.instance in ("current-instance", "previous-instance", "next-instance") and self.strips_current_instance()
        if ref.instance == "current-instance" and strips:
            ref = LogicFieldRef(ref.name, ref.code, ref.event, "")
        if self.piped_as_blank_literal(ref):
            return ""
        ref = self.numbered(ref)
        html_form, name = self.input_name(ref)
        values = self.inputs.get(html_form)
        if values is None or name not in values:
            raise JsError("no input " + name)
        if self.undecided and html_form == "form" and name in self.undecided:
            raise Unknown("input of an undecided calculation")
        return values[name]

    def read(self, ref: LogicFieldRef) -> JsValue:
        if self.piped_as_blank_literal(ref):
            return ""
        raw = self.raw_input(ref)
        if ref.code:
            return 0.0 if raw == "" else 1.0  # (if(…value=='',0,1))
        return chk_null(raw, self.missing_codes) if self.wrapped(ref.name) else raw


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _is_blank_literal(node, page: BrowserPage | None = None) -> bool:
    """The literal ``''``, or (given the page) a reference the server's piping replaced by one."""
    if isinstance(node, _Field) and page is not None:
        return page.piped_as_blank_literal(node.ref)
    return isinstance(node, _Text) and node.value == ""


def _comparison(node: _Binary, page: BrowserPage, evaluate: Callable) -> JsValue:
    operator = node.operator
    left, right = node.left, node.right
    # `''` beside a comparison operator: REDCap rewrites it to 'NaN' (calculations: Calculate::replaceEqualNull, any operand; branching: only
    # `chkNull`-wrapped fields compared with = or <>); for a plain `.value` the calculation rewrite is undone again.
    replace_left_with_nan = replace_right_with_nan = False
    for is_right_operand, literal, other in ((True, right, left), (False, left, right)):
        if not _is_blank_literal(literal, page):
            continue
        if page.mode == "calculation" and not _protected_call(other):
            if not (isinstance(other, _Field) and not page.wrapped(other.ref.name) and not other.ref.code and operator in ("=", "<>", "==", "!=")):
                if is_right_operand:
                    replace_right_with_nan = True
                else:
                    replace_left_with_nan = True
        elif (
            page.mode == "branching"
            and operator in ("=", "<>", "==", "!=")
            and isinstance(other, _Field)
            and page.wrapped(other.ref.name)
            and not other.ref.code
            and "____I" not in page.input_name(page.numbered(other.ref))[1]
        ):
            if is_right_operand:
                replace_right_with_nan = True
            else:
                replace_left_with_nan = True
    if replace_left_with_nan:
        left = _Text("NaN")
    if replace_right_with_nan:
        right = _Text("NaN")
    left_value, right_value = evaluate(left, page), evaluate(right, page)
    if operator in ("=", "=="):
        return loose_equals(left_value, right_value)
    if operator in ("<>", "!="):
        return not loose_equals(left_value, right_value)
    return relational(operator, left_value, right_value)


def _date_part_call(node: _Call, page: BrowserPage) -> JsValue:
    if len(node.args) != 1 or not isinstance(node.args[0], (_Field, _Text)):
        raise Unknown(node.name + " of an expression")
    argument = node.args[0]
    if isinstance(argument, _Text):
        return _date_part(node.name, argument.value, None, None, page.today)
    if argument.ref.code:
        raise Unknown(node.name + " of a checkbox")
    raw = page.raw_input(argument.ref)
    field = page.fields.get(argument.ref.name)
    return _date_part(node.name, None, raw, (field.validation if field else "") or None, page.today)


def _day_of_the_week_call(node: _Call, page: BrowserPage) -> JsValue:
    if not node.args or len(node.args) > 2 or not isinstance(node.args[0], (_Field, _Text)):
        raise Unknown("dayoftheweek arguments")
    first = node.args[0]
    text = to_text(_evaluate(first, page))
    if text.lower() in ("now", "today"):
        clock = page.now if text.lower() == "now" else page.today
        if clock is None:
            raise Unknown("clock")
        text = clock
    if isinstance(first, _Field) and len(node.args) == 1:
        if first.ref.code or first.ref.event or first.ref.instance:
            raise Unknown("dayoftheweek of a qualified reference")
        element = page.raw_input(first.ref)
        field = page.fields.get(first.ref.name)
        text = _element_as_ymd(element, (field.validation if field else "") or None)
    elif len(node.args) == 2:
        raise Unknown("dayoftheweek with a second argument")
    return _local_weekday(text)


def _missing_code_function_call(node: _Call, page: BrowserPage) -> JsValue:
    if node.name not in _FUNCTION_NAMES:
        raise Unknown(node.name)
    raw_first = node.name in ("ismissingcode", "isblankormissingcode", "isblanknotmissingcode") or (node.name == "hasmissingcode" and len(node.args) == 1)
    arguments = []
    for index, argument in enumerate(node.args):
        if raw_first and index == 0 and isinstance(argument, _Field) and not argument.ref.code:  # REDCap unwraps chkNull(field) inside these
            arguments.append(page.raw_input(argument.ref))
        else:
            arguments.append(_evaluate(argument, page))
    return _function(node.name, arguments, page.missing_codes)


def _evaluate_call(node: _Call, page: BrowserPage) -> JsValue:
    if node.name == "if":
        if len(node.args) != 3:
            raise Unknown("if")
        return _evaluate(node.args[1] if truthy(_evaluate(node.args[0], page)) else node.args[2], page)
    if node.name == "datediff":
        return _datediff_call(node, page, _evaluate)
    if node.name in ("year", "month", "day"):
        return _date_part_call(node, page)
    if node.name == "dayoftheweek":
        return _day_of_the_week_call(node, page)
    if node.name == "calcdate":
        return _calcdate([_evaluate(argument, page) for argument in node.args], page)
    if node.name in ("not", "chkNullMath.pow"):
        raise JsError(node.name + " is not defined")
    return _missing_code_function_call(node, page)


def _evaluate(node, page: BrowserPage) -> JsValue:
    if isinstance(node, _JsBoolean):
        return node.value
    if isinstance(node, _JsUndefinedName):
        raise JsError(node.name + " is not defined")
    if isinstance(node, _Number):
        return float(node.value)
    if isinstance(node, _Text):
        return node.value
    if isinstance(node, _Smart):
        return page.smart_value(node.name)
    if isinstance(node, (_Syntax, _Fail)):
        raise Unknown(type(node).__name__)
    if isinstance(node, _Field):
        return page.read(node.ref)
    if isinstance(node, _Grouped):
        return page.read(node.field.ref)
    if isinstance(node, _Unary):
        if node.operator == "not":
            return not truthy(_evaluate(node.operand, page))
        number = to_number(_evaluate(node.operand, page))
        return -number if node.operator == "-" else number
    if isinstance(node, _Binary):
        operator = node.operator
        if operator in ("and", "or"):
            left = _evaluate(node.left, page)
            if operator == "and":
                return _evaluate(node.right, page) if truthy(left) else left
            return left if truthy(left) else _evaluate(node.right, page)
        if operator in ("+", "-", "*", "/"):
            left, right = _evaluate(node.left, page), _evaluate(node.right, page)
            if operator == "+":
                if page.mode == "calculation":  # `+` is written `*1+1*` so that it never concatenates
                    return to_number(left) + to_number(right)
                if isinstance(left, str) or isinstance(right, str):
                    return to_text(left) + to_text(right)
                return to_number(left) + to_number(right)
            if operator == "-":
                return to_number(left) - to_number(right)
            if operator == "*":
                return _multiply(to_number(left), to_number(right))
            return _divide(to_number(left), to_number(right))
        if operator == "^":
            base, exponent = to_number(_evaluate(node.left, page)), to_number(_evaluate(node.right, page))
            if math.isnan(exponent) or (abs(base) == 1 and math.isinf(exponent)):
                return math.nan
            try:
                return math.pow(base, exponent)
            except ValueError:
                if base == 0 and exponent < 0:
                    negative = math.copysign(1.0, base) < 0 and exponent.is_integer() and int(exponent) % 2 != 0
                    return -math.inf if negative else math.inf
                return math.nan
            except OverflowError:
                negative = base < 0 and math.isfinite(exponent) and exponent.is_integer() and int(exponent) % 2 != 0
                return -math.inf if negative else math.inf
        return _comparison(node, page, _evaluate)
    if isinstance(node, _Call):
        return _evaluate_call(node, page)
    raise Unknown("node")


@dataclass
class BrowserOutcome:
    #: 'ok', 'error' (JavaScript throws; the page leaves the field as it is) or 'unknown'.
    status: BrowserStatus
    value: JsValue = None
    reason: str = ""


def evaluate(text: str, page: BrowserPage) -> BrowserOutcome:
    try:
        scan = scan_literals(text)
        if scan.syntax_error:
            raise JsError("syntax error")
        for name in page.unpiped_digit_names(text):
            # `LogicTester::replaceInstanceCallback` (LogicTester.php 1106-1160) turns any `[name]` it is given, field or not, into
            # `document.form.<name>.value`; for `[event-1]` that is `document.form.event-1.value`, where `1.value` is a number followed by an
            # identifier: a SyntaxError when the page's script is compiled, whatever else the logic says.
            raise JsError("syntax error: " + name)
        parsed = parse_js_logic(text)
        calculation = page.mode == "calculation"
        if calculation and (scan.signed_exponent or _has_unary_plus(parsed)):
            raise JsError("syntax error")  # `+` is written `*1+1*` in a calculation
        with _deep_recursion():
            value = _evaluate(parsed, page)
        if calculation and scan.legacy_octal:
            value = None  # strict mode rejects the literal; the statement form of the same text runs and returns nothing
        return BrowserOutcome("ok", value)
    except JsError as error:
        return BrowserOutcome("error", reason=str(error))
    except Unknown as error:
        return BrowserOutcome("unknown", reason=str(error))
    except RecursionError:
        return BrowserOutcome("unknown", reason="nesting too deep")
    except (ArithmeticError, ValueError, TypeError) as error:  # a numeric or conversion surprise is not something the page does: decline instead of crashing
        return BrowserOutcome("unknown", reason=f"internal {type(error).__name__}")


def shown(outcome: BrowserOutcome) -> bool | None:
    """Is the field shown? ``applyBranchingLogicResult`` hides it when the result ``== false``. None when it is not known or the page's
    JavaScript threw (the field then keeps whatever state the page gave it)."""
    if outcome.status != "ok":
        return None
    return not loose_equals(outcome.value, False)


def stored(outcome: BrowserOutcome, calculated_field: bool = True) -> str | None:
    """What the page writes into a calculated field: a number, or blank; ``@CALCTEXT``/``@CALCDATE`` keep text (not 'NaN' or blank)."""
    if outcome.status != "ok":
        return None
    value = outcome.value
    if calculated_field:
        return to_text(value) if is_numeric(value) else ""
    return to_text(value) if to_text(value) != "" and not loose_equals(value, "NaN") else ""
