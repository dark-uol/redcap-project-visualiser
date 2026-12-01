"""Number literals as REDCap's server lexer and PHP read them, and text functions with PHP's byte semantics (REDCap 16.0.56's answers in
redcap_vectors.json, groups "number literals" and "non-ASCII strings")."""

import unittest

from redcap_display.logic import LogicFieldRef, evaluate_calculation, evaluate_condition, evaluate_logic, evaluate_value, parse_logic


class Lookup:
    def __init__(self, values=None):
        self.values = values or {}

    def field(self, ref: LogicFieldRef):
        return self.values.get(ref.name)

    def smart(self, name):
        return None


def value_of(text, values=None):
    return evaluate_logic(parse_logic(text), Lookup(values)).value


def calculation_of(text, values=None):
    return evaluate_calculation(text, Lookup(values))[0]


def condition_of(text, values=None):
    return evaluate_condition(text, Lookup(values)).result


class HugeNumericText(unittest.TestCase):
    """Numeric text of 309 digits or more is INF as a float (REDCap 16.0.56, redcap_vectors.json probes e777-e783, c777-c783): nothing overflows."""

    def test_arithmetic_on_it_is_infinity(self):
        for digits in (309, 400, 5000):
            with self.subTest(digits=digits):
                self.assertEqual(calculation_of("'%s' * 1" % ("9" * digits)), "INF")
                self.assertEqual(evaluate_value("concat('%s' * 1, '')" % ("9" * digits), Lookup())[0], "INF")
                self.assertEqual(calculation_of("concat('%s' * 1, '')" % ("9" * digits)), "")

    def test_the_largest_power_of_ten_is_a_float(self):
        self.assertEqual(calculation_of("'1%s' * 1" % ("0" * 308)), "1.0E+308")

    def test_a_numeric_text_is_stored_as_it_is(self):
        # ``is_numeric($parseVar) ? $parseVar : ''`` (LogicParser.php 349): the string is kept, not turned into a number
        self.assertEqual(calculation_of("concat('%s', '')" % ("9" * 309)), "9" * 309)
        self.assertEqual(calculation_of("concat('1.50', '')"), "1.50")
        self.assertEqual(calculation_of("concat(round(-0.0001, 2), '')"), "-0")


class SignInCalculatedText(unittest.TestCase):
    """The ``+`` of every calculated field is rewritten to ``*1+1*`` (LogicParser.php 332-338), so a sign is a syntax error in ``@CALCTEXT`` too (t177, t179)."""

    def test_calctext_with_a_sign_is_blank(self):
        self.assertEqual(evaluate_value("+5", Lookup(), calculated=True)[0], "")
        self.assertEqual(evaluate_value("concat(+5, '')", Lookup(), calculated=True)[0], "")
        self.assertEqual(evaluate_value("+5", Lookup())[0], "5")   # piped text is not an equation


class NumberLiteralTest(unittest.TestCase):
    def test_leading_zero_is_octal(self):
        self.assertEqual(calculation_of("010"), "8")
        self.assertEqual(calculation_of("010 + 1"), "9")
        self.assertEqual(calculation_of("007"), "7")
        self.assertEqual(calculation_of("00"), "0")
        self.assertIs(value_of("010 = 10"), False)
        self.assertEqual(evaluate_value("010", Lookup())[0], "8")

    def test_invalid_octal_makes_the_logic_false(self):
        self.assertIs(condition_of("08"), False)
        self.assertIs(condition_of("08 + 1"), False)
        self.assertIs(condition_of("08 = 8"), False)
        self.assertEqual(calculation_of("08"), "")
        self.assertEqual(evaluate_value("08", Lookup())[0], "")

    def test_a_point_makes_a_leading_zero_decimal(self):
        self.assertEqual(calculation_of("08.5"), "8.5")
        self.assertEqual(calculation_of("0.5"), "0.5")
        self.assertEqual(calculation_of(".5"), "0.5")

    def test_only_digits_with_an_optional_point_in_front_are_numbers(self):
        for text in ("1e3", "1E3", "5.", "1.5e3", "1.e3", "1e-3", "1e+3", "0x10", "1_000", "0b11", "0o7", "1e", "1 2", "5..2", "++5",
                     "1e20", "1e-7", "1e15", "1e300*1e10", "concat(1e3,'')"):
            with self.subTest(text=text):
                self.assertIsNone(condition_of(text))
                self.assertIsNone(calculation_of(text))

    def test_signs(self):
        self.assertEqual(float(calculation_of("-0")), 0)
        self.assertEqual(calculation_of("- 5"), "-5")
        self.assertEqual(value_of("+5"), 5)

    def test_a_calculation_cannot_start_with_a_plus_sign(self):
        self.assertEqual(calculation_of("+5"), "")   # every "+" becomes "*1+1*" before the equation runs
        self.assertEqual(calculation_of("2 * +3"), "")
        self.assertEqual(calculation_of("2 + 3"), "5")


class TextBytesTest(unittest.TestCase):
    def test_length_and_find_count_bytes(self):
        self.assertEqual(value_of("length([u])", {"u": "é"}), 2)
        self.assertEqual(value_of("find('c', [u])", {"u": "ÄBc"}), 4)
        self.assertEqual(value_of("find('B', [u])", {"u": "ÄBc"}), 3)
        self.assertEqual(value_of("find('本', [u])", {"u": "日本"}), 4)
        self.assertEqual(value_of("find('a', [u])", {"u": "😀a"}), 5)

    def test_case_changes_only_ascii_letters(self):
        self.assertEqual(value_of("upper([u])", {"u": "éa"}), "éA")
        self.assertEqual(value_of("lower([u])", {"u": "ÄBc"}), "Äbc")
        self.assertIs(value_of("upper([u]) = 'É'", {"u": "é"}), False)
        self.assertIs(value_of("lower([u]) = 'Äbc'", {"u": "ÄBc"}), True)
        self.assertIs(value_of("contains([u], 'É')", {"u": "é"}), False)
        self.assertIs(value_of("contains([u], 'B')", {"u": "ab"}), True)

    def test_trim_keeps_a_non_breaking_space(self):
        self.assertEqual(value_of("length(trim([u]))", {"u": "\xa0é\xa0"}), 6)

    def test_substrings_cut_bytes(self):
        values = {"u": "ÄBc"}   # c3 84 42 63
        self.assertEqual(value_of("mid([u],1,2)", values), "Ä")
        self.assertEqual(value_of("mid([u],2,2) = 'Bc'", values), False)
        self.assertEqual(value_of("right([u],2)", values), "Bc")
        self.assertIs(value_of("left([u],1) = 'Ä'", values), False)
        self.assertIs(value_of("left([u],1) = mid([u],1,1)", values), True)
        self.assertEqual(value_of("length(left([u],1))", values), 1)

    def test_integers_stay_integers_until_they_overflow(self):
        """PHP's int type (probes c489, c502, c503, c450, t78, c239): plain digits, -0 is 0, an overflow becomes a float."""
        self.assertEqual(calculation_of("123456789012345678"), "123456789012345678")
        self.assertEqual(calculation_of("(10)^(15)"), "1000000000000000")
        self.assertEqual(calculation_of("(10)^(14)"), "100000000000000")
        self.assertEqual(calculation_of("-0"), "0")
        self.assertEqual(calculation_of("0 * -1"), "0")
        self.assertEqual(calculation_of("-0.0"), "-0")   # a float keeps its sign
        self.assertIs(value_of("isinteger(100000000000000)"), True)
        self.assertEqual(calculation_of("9223372036854775807"), "9223372036854775807")
        self.assertEqual(calculation_of("9223372036854775808"), "9.2233720368548E+18")
        self.assertEqual(calculation_of("9223372036854775807 + 1"), "9.2233720368548E+18")
        self.assertEqual(calculation_of("4611686018427387904 * 2"), "9.2233720368548E+18")
        self.assertEqual(calculation_of("(10)^(19)"), "1.0E+19")
        self.assertEqual(calculation_of("6/3"), "2")
        self.assertEqual(calculation_of("round(-2,-400)"), "0")

    def test_cut_pieces_join_again(self):
        self.assertIs(value_of("concat(left([u],1), mid([u],2,1)) = 'é'", {"u": "é"}), True)

    def test_a_cut_character_is_still_true_in_branching(self):
        self.assertIs(condition_of("left([u],1)", {"u": "é"}), True)

    def test_a_cut_character_is_unknown_as_a_value(self):
        outcome = evaluate_value("left([u],1)", Lookup({"u": "é"}))
        self.assertIsNone(outcome[0])
        self.assertEqual(evaluate_value("mid([u],1,2)", Lookup({"u": "é"}))[0], "é")
        self.assertEqual(calculation_of("left([u],1)", {"u": "é"}), "")


if __name__ == "__main__":
    unittest.main()
