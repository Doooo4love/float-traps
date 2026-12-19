# float-traps

The checkout charged $19.98 for a $19.99 item. Not every time --
only when the price went through the cents conversion,
`int(price * 100)`. 19.99 has no exact binary representation, so
it is stored as a hair under itself, `19.99 * 100` comes out as
1998.9999999999998, and `int()` truncates that to 1998. No error,
no warning, just a cent quietly missing from some orders and a
reconciliation report that never quite balances.

That class of bug is what this tool is for. Binary floating point
cannot represent most decimal fractions: 0.1 is stored as a hair
over 0.1, so `0.1 + 0.2` is 0.30000000000000004 and
`0.1 + 0.2 == 0.3` is False. `round(2.675, 2)` is 2.67, because
2.675 is stored slightly below itself and Python rounds half to
even besides (`round(2.5)` is 2, `round(3.5)` is 4).
`Decimal(19.99)` faithfully preserves the binary error forever.
`int("19.99")` raises ValueError, which is at least honest; most
of these never raise at all. They just return a slightly wrong
number, and the wrongness surfaces weeks later in an invoice.

float-traps parses Python source with the standard library `ast`
module and flags the shapes that produce those bugs, explaining
in plain English what actually happens numerically and what to
do instead -- usually `Decimal` built from a string, integer
cents, `math.isclose`, or `Fraction` where exact ratios matter.
Point it at files, a directory, or stdin. Standard-library
Python 3.9+, no dependencies, and it never imports or executes
the code it scans.

It is a focused trap-finder, not a type checker or a linter. It
does not know your types; it knows names and literal shapes. A
variable called `price` gets money rules, a variable called
`latitude` does not, and comparisons against exact binary values
like `0.0`, `1.0` and `0.5` are deliberately left alone, because
those comparisons are fine.

It's not on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/Doooo4love/float-traps
float-traps checkout.py
```

Or clone it and run from the checkout:

```bash
git clone https://github.com/Doooo4love/float-traps
cd float-traps
python3 -m float_traps checkout.py
```

## What it looks like

There's a deliberately trap-laden checkout in `examples/`.
Checking it (output trimmed) gives:

```console
$ float-traps examples/checkout.py
examples/checkout.py:15: warning money-float-literal: price is assigned the float literal 19.99: binary floating point cannot store that decimal exactly (it is stored as about 19.989999999999998), so arithmetic on it drifts by fractions of a cent and totals stop matching line items -- use Decimal('19.99') built from a string, or keep integer cents
...
examples/checkout.py:27: warning float-arithmetic-equality: equality against float arithmetic: the computed side carries representation error (0.1 + 0.2 == 0.3 is False; it is 0.30000000000000004), so this can be False for values that are equal on paper -- use math.isclose(a, b) for floats, or keep the quantity in Decimal/Fraction so equality means equality
...
examples/checkout.py:31: warning cents-truncation: int(x * 100) to get cents: x * 100 is often a hair below the whole cent (19.99 * 100 is 1998.9999999999998) and int() truncates toward zero, so the charge comes out a cent short -- use int((Decimal(text) * 100).to_integral_value(rounding=ROUND_HALF_UP)), or at least int(round(x * 100))
examples/checkout.py:33: error int-of-float-string: int('19.99') raises ValueError: int() does not parse a decimal point or exponent in a string -- parse it as Decimal('19.99') and quantize, or int(float(text)) only if truncation and binary error are really acceptable
examples/checkout.py:34: warning banker-rounding-money: round() on money: Python rounds half to even (round(2.5) is 2, round(3.5) is 4) and rounds the stored binary value, so round(2.675, 2) is 2.67, not the 2.68 a customer expects -- round Decimal money explicitly with quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if that is the rule you promised
...
examples/checkout.py:45: info json-money-float: 'price' holds a float: once this dict is serialized to JSON, the other side parses a binary float and 19.99 can come back as 19.989999999999998, breaking cent-exact reconciliation -- send money as a string ('19.99') or integer cents, the way payment APIs do
...
float-traps: 1 file(s), 1 error(s), 18 warning(s), 7 info
```

## Usage

```bash
float-traps checkout.py                # one file
float-traps a.py b.py                  # several
float-traps src/                       # a directory: *.py, recursively
float-traps - < checkout.py            # stdin
float-traps --format json checkout.py  # machine-readable findings
```

Findings print as `file:line: severity rule-id: explanation`,
followed by a one-line summary. Exit codes: 0 if everything is
clean (info findings don't count), 1 if any warning or error
trap was found, 2 for usage problems and unreadable files. That
makes it easy to drop into CI or a pre-commit hook for a billing
codebase. A file that does not parse is reported as a
`syntax-error` finding rather than silently skipped.

## What it checks

| Rule | Severity | What it catches |
| --- | --- | --- |
| `syntax-error` | error | The file does not parse, so nothing in it was scanned; reported instead of skipped |
| `int-of-float-string` | error / warning | `int("19.99")` or `int("1e6")`, which always raise ValueError, and `int(str(x))`, which raises whenever `x` stringifies with a decimal point |
| `money-float-literal` | warning | Money-named variables, parameters, keyword arguments and returns assigned inexact float literals (`price = 19.99`, `tax_rate=0.07`, `discount = subtotal * 0.15`, lists of prices); exact values like 0.5 and non-money names like `latitude` are left alone |
| `money-float-conversion` | warning | Money going through `float()`: `total = float(row["total"])` stores the nearest binary fraction, not the decimal in the text; `lat = float(text)` is fine and not flagged |
| `money-accumulation` | warning | `total += 0.1` and friends: adding inexact fractions one at a time compounds the error (0.1 added ten times is 0.9999999999999999) |
| `float-equality` | warning | `==` / `!=` against an inexact float literal, a `float()`/`round()` result, or a variable tracked as holding an inexact float; `== 0.0`, `== 1.0`, `== 0.5` are exact and not flagged |
| `float-arithmetic-equality` | warning | Equality against computed floats: `0.1 + 0.2 == 0.3` is False, because the left side is 0.30000000000000004 |
| `assert-float-equality` | warning | The same exact-equality comparison inside an `assert`, where it passes or fails on representation error; `math.isclose` / `pytest.approx` say what you mean |
| `banker-rounding-money` | warning | `round()` on money, and halfway literals like `round(2.675, 2)`: Python rounds half to even on the stored binary value, so the result is 2.67, not 2.68; `quantize` with a stated mode is the fix |
| `round-as-format` | warning | `round(x, 2)` inside `print`/`str`/an f-string: it returns a float, so 2.5 prints as `2.5`, not `2.50`; format with `:.2f` at display time |
| `cents-truncation` | warning | `int(price * 100)`: the product is often a hair below the whole cent and `int()` truncates, charging a cent short; `int(round(...))` is recognized and left alone |
| `int-float-truncation` | warning | `int(price)`, `int(a / b)`, `int(float(text))`: truncation toward zero silently drops the fraction, including for negative amounts |
| `decimal-from-float` | warning | `Decimal(19.99)` or `Decimal(float(text))`: Decimal faithfully keeps the binary error; `Decimal("19.99")` keeps the decimal |
| `money-sum-float` | warning | `sum()` over money: left-to-right float addition absorbs small items into a large total; sum Decimal/cents, or `math.fsum` if floats are unavoidable. Summing `Decimal(...)` values is recognized as the fix |
| `money-floor-ceil` | warning | `math.floor`/`math.ceil` and `//` on money: whole-unit rounding toward negative infinity, so refunds and charges round in opposite directions |
| `nan-comparison` | warning | Any comparison against `float("nan")` / `math.nan`: every comparison with NaN is False, so the branch is dead; `math.isnan` is the test |
| `nan-self-compare` | info | `x != x`, the hand-rolled NaN test: correct, but `math.isnan(x)` survives readers who do not know the idiom |
| `absolute-epsilon` | info | `abs(a - b) < 1e-9`: a fixed absolute tolerance is meaningless at large scale, where adjacent floats are already further apart; `math.isclose` scales with the values |
| `float-dict-key` | info | Inexact float literals as dict keys or set members: a computed key misses, since `{0.3: x}[0.1 + 0.2]` raises KeyError |
| `float-sort-key` | info | Sorting or grouping by a `float()` key: last-bit differences break ties arbitrarily and a NaN key poisons the ordering |
| `arange-float-step` | info | `np.arange(0, 1, 0.1)`: repeated addition of an inexact step makes the length and last value wobble; `linspace`, or integer arange divided, is stable |
| `json-money-float` | info | Money-named dict fields holding floats (`{"price": 19.99}`): JSON consumers parse binary floats and cent-exact reconciliation breaks; send a string or integer cents |
| `money-format` | info | Money interpolated into an f-string with no format spec, where a float total can print as 59.96999999999999; `:.2f` at display time |

## What it is not

It is not a linter, a type checker, or a proof that your money
math is right. It will not tell you whether half-up or half-even
is the rounding rule your contracts promise, where the remainder
cent of a split should go, or whether a `Decimal` has the right
context precision. It finds the places where binary floating
point quietly disagrees with the decimal arithmetic everyone
thinks they wrote, and explains the disagreement.

## Limitations

Honest ones, so you know where the edges are:

- It has no types. Money rules key off names (`price`, `total`,
  `balance`, `tax_rate`, ...), so money in a variable called `x`
  slips past the name-based rules, and a `Decimal` in a variable
  called `price` still draws a finding when you `int()` or
  `round()` it -- truncation and half-even rounding are worth
  a second look either way, but the finding is a prompt, not a
  verdict.
- Float-variable tracking is deliberately crude: a name assigned
  an inexact float anywhere in the file counts as a float, with
  no scopes or branch analysis. Reusing one name for a float and
  later for something else can produce a finding you have to
  dismiss by eye.
- Equality between two variables of unknown origin is not
  flagged, and neither is ordering (`<`, `>`) against floats:
  both are too often legitimate to call. Exact binary values
  (0.0, 1.0, 0.5, 2.75) are never flagged in comparisons,
  because they compare exactly.
- It reads one file at a time and does not follow imports, so a
  `float()` conversion three modules away from the money it
  feeds is invisible unless a name gives it away.
- Only `*.py` files are picked up when scanning a directory.
  Notebooks and code embedded in strings have to be extracted
  first -- or piped in through stdin.

## Contributing

Issues and pull requests are welcome. A new rule needs a positive
and a negative test, a stable rule id, and a message that
explains the actual numeric behavior -- what the stored value
is, what the comparison or rounding really does -- plus the fix.
Rules that would fire on ordinary non-money float code
(coordinates, temperatures, probabilities) will be asked to
narrow themselves by name or shape first; keeping false
positives low is the whole point.

## Development

```bash
python3 -m unittest discover -s tests -v
```

MIT licensed.
