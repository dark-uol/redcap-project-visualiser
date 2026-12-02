import unittest

from redcap_display.logic import PhpError, _calcdate, _datediff, _php_int, evaluate_logic, parse_logic


class Lookup:
    def field(self, reference):
        return None

    def smart(self, name):
        return None


class ReviewLogic(unittest.TestCase):
    def evaluate(self, expression):
        return evaluate_logic(parse_logic(expression), Lookup()).value

    def test_long_integer_literals_do_not_raise(self):
        expression = "1" * 5000 + " > 1"

        self.assertIs(self.evaluate(expression), True)
        self.assertEqual(_php_int("9" * 5000), 0)

    def test_mod_uses_exact_integer_remainders(self):
        self.assertEqual(self.evaluate("mod(9007199254740993, 2)"), 1)
        self.assertEqual(self.evaluate("mod(-7, 3)"), -1)

    def test_raw_value_without_arguments_is_empty(self):
        self.assertEqual(self.evaluate("raw_value()"), "")

    def test_calcdate_rejects_non_ascii_or_underscored_date_parts(self):
        for start in ("2_024-01-01", "٢٠٢٤-01-01"):
            with self.subTest(start=start):
                with self.assertRaises(PhpError):
                    _calcdate(start, 0, "d", "date", lambda: "2024-01-01", lambda: "2024-01-01 00:00:00")

    def test_datediff_reads_today_once(self):
        calls = []

        def today():
            calls.append(None)
            return "2024-01-01"

        result = _datediff("2024-01-01", "2024-01-02", "d", False, "", today, lambda: "")

        self.assertEqual(result, 1.0)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()