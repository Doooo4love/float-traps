import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from float_traps import main, scan_file, scan_text  # noqa: E402


def codes(source):
    return [f.code for f in scan_text(source)]


def run_cli(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if stdin_text is None:
            rc = main(argv)
        else:
            with mock.patch.object(sys, "stdin",
                                   io.StringIO(stdin_text)):
                rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class MoneyFloatLiteral(unittest.TestCase):
    def test_price_literal(self):
        self.assertIn("money-float-literal", codes("price = 19.99"))

    def test_balance_literal(self):
        self.assertIn("money-float-literal", codes("balance = 0.1"))

    def test_negative_literal(self):
        self.assertIn("money-float-literal", codes("refund = -4.99"))

    def test_annotated(self):
        self.assertIn("money-float-literal",
                      codes("total: float = 59.97"))

    def test_attribute(self):
        self.assertIn("money-float-literal",
                      codes("order.total = 59.97"))

    def test_list_of_prices(self):
        self.assertIn("money-float-literal",
                      codes("prices = [19.99, 4.50, 0.99]"))

    def test_percent_arithmetic(self):
        self.assertIn("money-float-literal",
                      codes("discount = subtotal * 0.15"))

    def test_tax_rate_default(self):
        self.assertIn("money-float-literal",
                      codes("def f(tax_rate=0.07):\n    pass"))

    def test_keyword_argument(self):
        self.assertIn("money-float-literal",
                      codes("charge(price=19.99)"))

    def test_return_from_money_function(self):
        self.assertIn("money-float-literal",
                      codes("def total_price():\n    return 19.99"))

    def test_latitude_ok(self):
        self.assertNotIn("money-float-literal",
                         codes("latitude = 51.5074"))

    def test_temperature_ok(self):
        self.assertNotIn("money-float-literal",
                         codes("temperature = 36.6"))

    def test_exact_literal_ok(self):
        # 0.5 is an exact binary fraction.
        self.assertNotIn("money-float-literal", codes("price = 0.5"))

    def test_decimal_string_ok(self):
        self.assertNotIn("money-float-literal",
                         codes("price = Decimal('19.99')"))

    def test_integer_cents_ok(self):
        self.assertNotIn("money-float-literal",
                         codes("price_cents = 1999"))


class MoneyFloatConversion(unittest.TestCase):
    def test_float_of_money_name(self):
        self.assertIn("money-float-conversion",
                      codes("total = float(row['total'])"))

    def test_float_into_money_name(self):
        self.assertIn("money-float-conversion",
                      codes("amount = float(text)"))

    def test_float_of_price_string(self):
        self.assertIn("money-float-conversion",
                      codes("value = float(price_text)"))

    def test_latitude_conversion_ok(self):
        self.assertNotIn("money-float-conversion",
                         codes("lat = float(text)"))

    def test_longitude_conversion_ok(self):
        self.assertNotIn("money-float-conversion",
                         codes("longitude = float(row['lng'])"))

    def test_decimal_parse_ok(self):
        self.assertNotIn("money-float-conversion",
                         codes("amount = Decimal(text)"))


class MoneyAccumulation(unittest.TestCase):
    def test_add_literal(self):
        self.assertIn("money-accumulation", codes("total += 0.1"))

    def test_subtract_float_call(self):
        self.assertIn("money-accumulation",
                      codes("balance -= float(fee_text)"))

    def test_add_tracked_float(self):
        self.assertIn("money-accumulation",
                      codes("rate = 0.1\ntotal += rate"))

    def test_add_decimal_ok(self):
        self.assertNotIn("money-accumulation",
                         codes("total += Decimal('0.10')"))

    def test_add_integer_ok(self):
        self.assertNotIn("money-accumulation",
                         codes("count += 1"))


class FloatEquality(unittest.TestCase):
    def test_against_literal(self):
        self.assertIn("float-equality", codes("if total == 59.97:\n    pass"))

    def test_not_equal_literal(self):
        self.assertIn("float-equality", codes("if ratio != 0.1:\n    pass"))

    def test_against_float_call(self):
        self.assertIn("float-equality",
                      codes("if x == float(text):\n    pass"))

    def test_tracked_float_variable(self):
        self.assertIn("float-equality",
                      codes("rate = 0.1\nif rate == other:\n    pass"))

    def test_zero_ok(self):
        self.assertNotIn("float-equality", codes("if x == 0.0:\n    pass"))

    def test_one_ok(self):
        self.assertNotIn("float-equality", codes("if x == 1.0:\n    pass"))

    def test_half_ok(self):
        self.assertNotIn("float-equality", codes("if x == 0.5:\n    pass"))

    def test_integer_ok(self):
        self.assertNotIn("float-equality", codes("if count == 3:\n    pass"))

    def test_string_ok(self):
        self.assertNotIn("float-equality",
                         codes("if name == 'x':\n    pass"))

    def test_isclose_ok(self):
        self.assertEqual([], codes("if math.isclose(a, 0.3):\n    pass"))

    def test_ordering_ok(self):
        self.assertNotIn("float-equality", codes("if total > 59.97:\n    pass"))


class FloatArithmeticEquality(unittest.TestCase):
    def test_sum_against_literal(self):
        self.assertIn("float-arithmetic-equality",
                      codes("if 0.1 + 0.2 == 0.3:\n    pass"))

    def test_division_equality(self):
        self.assertIn("float-arithmetic-equality",
                      codes("rate = 0.1\nif rate / 3 == other:\n    pass"))

    def test_integer_arithmetic_ok(self):
        self.assertNotIn("float-arithmetic-equality",
                         codes("if count + 1 == 3:\n    pass"))


class AssertFloatEquality(unittest.TestCase):
    def test_assert_literal(self):
        self.assertIn("assert-float-equality",
                      codes("assert total == 59.97"))

    def test_assert_arithmetic(self):
        self.assertIn("assert-float-equality",
                      codes("assert 0.1 + 0.2 == 0.3"))

    def test_assert_isclose_ok(self):
        self.assertEqual([], codes("assert math.isclose(a, 0.3)"))

    def test_assert_integer_ok(self):
        self.assertEqual([], codes("assert count == 3"))


class BankerRounding(unittest.TestCase):
    def test_round_money(self):
        self.assertIn("banker-rounding-money",
                      codes("total = round(total, 2)"))

    def test_round_price_no_ndigits(self):
        self.assertIn("banker-rounding-money",
                      codes("dollars = round(price)"))

    def test_halfway_literal(self):
        self.assertIn("banker-rounding-money",
                      codes("x = round(2.675, 2)"))

    def test_round_score_ok(self):
        self.assertNotIn("banker-rounding-money",
                         codes("score = round(score, 2)"))

    def test_quantize_ok(self):
        self.assertEqual(
            [], codes("total = total.quantize(Decimal('0.01'))"))


class RoundAsFormat(unittest.TestCase):
    def test_print_round(self):
        self.assertIn("round-as-format", codes("print(round(total, 2))"))

    def test_str_round(self):
        self.assertIn("round-as-format", codes("s = str(round(x, 2))"))

    def test_fstring_round(self):
        self.assertIn("round-as-format",
                      codes("s = f'{round(x, 2)}'"))

    def test_format_spec_ok(self):
        self.assertEqual([], codes("s = f'{total:.2f}'"))


class IntOfFloatString(unittest.TestCase):
    def test_decimal_string(self):
        found = scan_text("x = int('19.99')")
        self.assertIn("int-of-float-string", [f.code for f in found])
        self.assertEqual("error", found[0].severity)

    def test_exponent_string(self):
        self.assertIn("int-of-float-string", codes("x = int('1e6')"))

    def test_str_call(self):
        self.assertIn("int-of-float-string",
                      codes("x = int(str(price))"))

    def test_integer_string_ok(self):
        self.assertEqual([], codes("x = int('42')"))

    def test_negative_integer_string_ok(self):
        self.assertEqual([], codes("x = int('-7')"))


class CentsTruncation(unittest.TestCase):
    def test_price_times_100(self):
        self.assertIn("cents-truncation", codes("c = int(price * 100)"))

    def test_100_times_price(self):
        self.assertIn("cents-truncation", codes("c = int(100 * price)"))

    def test_literal_detail(self):
        found = scan_text("c = int(19.99 * 100)")
        self.assertIn("1998", found[0].message)

    def test_round_first_ok(self):
        self.assertNotIn("cents-truncation",
                         codes("c = int(round(price * 100))"))

    def test_integer_times_100_ok(self):
        self.assertNotIn("cents-truncation", codes("c = int(19 * 100)"))


class IntFloatTruncation(unittest.TestCase):
    def test_int_price(self):
        self.assertIn("int-float-truncation", codes("d = int(price)"))

    def test_int_division(self):
        self.assertIn("int-float-truncation", codes("q = int(a / b)"))

    def test_int_float_call(self):
        self.assertIn("int-float-truncation",
                      codes("d = int(float(text))"))

    def test_int_count_ok(self):
        self.assertEqual([], codes("d = int(count)"))

    def test_int_round_ok(self):
        # Rounding first is the fix for truncation (round() on
        # money draws its own banker-rounding finding).
        self.assertNotIn("int-float-truncation",
                         codes("d = int(round(price))"))


class DecimalFromFloat(unittest.TestCase):
    def test_literal(self):
        self.assertIn("decimal-from-float", codes("d = Decimal(19.99)"))

    def test_float_call(self):
        self.assertIn("decimal-from-float",
                      codes("d = Decimal(float(text))"))

    def test_tracked_variable(self):
        self.assertIn("decimal-from-float",
                      codes("rate = 0.1\nd = Decimal(rate)"))

    def test_string_ok(self):
        self.assertEqual([], codes("d = Decimal('19.99')"))

    def test_integer_ok(self):
        self.assertEqual([], codes("d = Decimal(1999) / 100"))

    def test_exact_literal_ok(self):
        self.assertNotIn("decimal-from-float", codes("d = Decimal(0.5)"))


class MoneySum(unittest.TestCase):
    def test_generator_of_prices(self):
        self.assertIn("money-sum-float",
                      codes("t = sum(i.price for i in items)"))

    def test_sum_into_total(self):
        self.assertIn("money-sum-float", codes("total = sum(values)"))

    def test_sum_float_list(self):
        self.assertIn("money-sum-float", codes("t = sum([0.1, 0.2])"))

    def test_sum_scores_ok(self):
        self.assertNotIn("money-sum-float", codes("t = sum(scores)"))

    def test_sum_decimals_ok(self):
        self.assertNotIn(
            "money-sum-float",
            codes("total = sum(Decimal(p) for p in texts)"))

    def test_fsum_ok(self):
        self.assertNotIn("money-sum-float",
                         codes("total = math.fsum(values)"))


class MoneyFloorCeil(unittest.TestCase):
    def test_floor_price(self):
        self.assertIn("money-floor-ceil",
                      codes("d = math.floor(price)"))

    def test_ceil_total(self):
        self.assertIn("money-floor-ceil", codes("d = math.ceil(total)"))

    def test_floor_division(self):
        self.assertIn("money-floor-ceil", codes("share = price // 3"))

    def test_floor_score_ok(self):
        self.assertNotIn("money-floor-ceil",
                         codes("d = math.floor(score)"))

    def test_integer_floor_division_ok(self):
        self.assertEqual([], codes("pages = count // 10"))


class NanRules(unittest.TestCase):
    def test_equals_nan(self):
        self.assertIn("nan-comparison",
                      codes("if x == float('nan'):\n    pass"))

    def test_less_than_math_nan(self):
        self.assertIn("nan-comparison",
                      codes("if x < math.nan:\n    pass"))

    def test_isnan_ok(self):
        self.assertEqual([], codes("if math.isnan(x):\n    pass"))

    def test_self_not_equal_info(self):
        found = scan_text("if x != x:\n    pass")
        self.assertIn("nan-self-compare", [f.code for f in found])
        self.assertEqual("info", found[0].severity)

    def test_self_equal_info(self):
        self.assertIn("nan-self-compare", codes("if x == x:\n    pass"))

    def test_different_names_ok(self):
        self.assertNotIn("nan-self-compare",
                         codes("if x == y:\n    pass"))


class AbsoluteEpsilon(unittest.TestCase):
    def test_tiny_epsilon(self):
        self.assertIn("absolute-epsilon",
                      codes("if abs(a - b) < 1e-9:\n    pass"))

    def test_named_epsilon(self):
        self.assertIn("absolute-epsilon",
                      codes("if abs(a - b) <= epsilon:\n    pass"))

    def test_large_threshold_ok(self):
        self.assertNotIn("absolute-epsilon",
                         codes("if abs(a - b) < 0.5:\n    pass"))

    def test_isclose_ok(self):
        self.assertEqual(
            [], codes("if math.isclose(a, b, rel_tol=1e-9):\n    pass"))


class FloatKeysAndSort(unittest.TestCase):
    def test_dict_key(self):
        self.assertIn("float-dict-key", codes("d = {0.1: 'a'}"))

    def test_set_member(self):
        self.assertIn("float-dict-key", codes("s = {0.1, 0.2}"))

    def test_string_key_ok(self):
        self.assertEqual([], codes("d = {'0.1': 'a'}"))

    def test_exact_key_ok(self):
        self.assertNotIn("float-dict-key", codes("d = {0.5: 'a'}"))

    def test_sort_float_key(self):
        self.assertIn(
            "float-sort-key",
            codes("items = sorted(items, key=lambda i: float(i.price))"))

    def test_sort_decimal_key_ok(self):
        self.assertNotIn(
            "float-sort-key",
            codes("items = sorted(items, key=lambda i: i.price)"))

    def test_groupby_float_key(self):
        self.assertIn(
            "float-sort-key",
            codes("g = groupby(rows, key=lambda r: float(r.amount))"))


class Arange(unittest.TestCase):
    def test_float_step(self):
        self.assertIn("arange-float-step",
                      codes("xs = np.arange(0, 1, 0.1)"))

    def test_float_bounds(self):
        self.assertIn("arange-float-step",
                      codes("xs = np.arange(0.0, 1.0, 0.25)"))

    def test_integer_arange_ok(self):
        self.assertEqual([], codes("xs = np.arange(10)"))

    def test_linspace_ok(self):
        self.assertEqual([], codes("xs = np.linspace(0, 1, 11)"))


class JsonMoneyFloat(unittest.TestCase):
    def test_price_literal(self):
        self.assertIn("json-money-float",
                      codes("payload = {'price': 19.99}"))

    def test_total_float_call(self):
        self.assertIn("json-money-float",
                      codes("payload = {'total': float(text)}"))

    def test_price_string_ok(self):
        self.assertEqual([], codes("payload = {'price': '19.99'}"))

    def test_latitude_field_ok(self):
        self.assertEqual([], codes("payload = {'lat': 51.5074}"))


class MoneyFormat(unittest.TestCase):
    def test_bare_total(self):
        self.assertIn("money-format", codes("s = f'Total: {total}'"))

    def test_formatted_total_ok(self):
        self.assertEqual([], codes("s = f'Total: {total:.2f}'"))

    def test_bare_latitude_ok(self):
        self.assertEqual([], codes("s = f'lat {latitude}'"))


class SyntaxErrorHandling(unittest.TestCase):
    def test_syntax_error_is_finding(self):
        found = scan_text("def broken(:\n")
        self.assertEqual(1, len(found))
        self.assertEqual("syntax-error", found[0].code)
        self.assertEqual("error", found[0].severity)

    def test_empty_source_clean(self):
        self.assertEqual([], scan_text(""))

    def test_comments_and_strings_ignored(self):
        source = "# price = 19.99\ns = 'total == 59.97'\n"
        self.assertEqual([], codes(source))

    def test_never_executes(self):
        # Would raise / hang if executed; scanning must not run it.
        source = "raise SystemExit\nwhile True:\n    pass\n"
        self.assertEqual([], codes(source))


class Cli(unittest.TestCase):
    def write(self, directory, name, text):
        path = os.path.join(directory, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_clean_file_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "ok.py", "count = 3\n")
            rc, out, _ = run_cli([path])
        self.assertEqual(0, rc)
        self.assertIn("0 warning(s)", out)

    def test_warning_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "bad.py", "price = 19.99\n")
            rc, out, _ = run_cli([path])
        self.assertEqual(1, rc)
        self.assertIn("money-float-literal", out)
        self.assertIn("bad.py:1:", out)

    def test_info_only_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "info.py",
                              "if x != x:\n    pass\n")
            rc, out, _ = run_cli([path])
        self.assertEqual(0, rc)
        self.assertIn("1 info", out)

    def test_missing_file_exit_2(self):
        rc, _, err = run_cli(["/nonexistent/nope.py"])
        self.assertEqual(2, rc)
        self.assertIn("no such file", err)

    def test_no_paths_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli([])
        self.assertEqual(2, ctx.exception.code)

    def test_stdin(self):
        rc, out, _ = run_cli(["-"], stdin_text="price = 19.99\n")
        self.assertEqual(1, rc)
        self.assertIn("<stdin>:1:", out)

    def test_stdin_clean(self):
        rc, out, _ = run_cli(["-"], stdin_text="count = 3\n")
        self.assertEqual(0, rc)

    def test_json_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "bad.py", "price = 19.99\n")
            rc, out, _ = run_cli(["--format", "json", path])
        self.assertEqual(1, rc)
        data = json.loads(out)
        self.assertEqual(1, data["files"])
        self.assertEqual("money-float-literal",
                         data["findings"][0]["code"])
        self.assertEqual(1, data["summary"]["warning"])

    def test_directory_recursive(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, "a.py", "price = 19.99\n")
            self.write(tmp, "sub/b.py", "total = 59.97\n")
            self.write(tmp, "notes.txt", "price = 19.99\n")
            rc, out, _ = run_cli([tmp])
        self.assertEqual(1, rc)
        self.assertIn("2 file(s)", out)
        self.assertIn("2 warning(s)", out)

    def test_empty_directory_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, _, err = run_cli([tmp])
        self.assertEqual(2, rc)
        self.assertIn("no *.py files", err)

    def test_scan_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "bad.py", "price = 19.99\n")
            found = scan_file(path)
        self.assertEqual(["money-float-literal"],
                         [f.code for f in found])
        self.assertEqual(path, found[0].file)

    def test_version(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli(["--version"])
        self.assertEqual(0, ctx.exception.code)


if __name__ == "__main__":
    unittest.main()
