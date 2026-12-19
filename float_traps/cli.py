"""Scan Python for floating-point mistakes that quietly go wrong.

A checkout total comes out a cent short. An invoice does not match
the sum of its lines. ``int(19.99 * 100)`` is 1998, not 1999, and
``round(2.675, 2)`` is 2.67. None of that raises. Binary floating
point cannot represent most decimal fractions exactly -- 0.1 is
stored as a hair over 0.1, 19.99 as a hair under -- so money kept
in floats drifts, equality checks miss, and rounding follows
rules (half-to-even, on the stored binary value) that nobody
agreed to with the customer.

float-traps parses Python source with the standard library ``ast``
module and flags the shapes that produce those bugs: money-named
variables assigned float literals or ``float()`` conversions,
``==`` against float literals or float arithmetic, ``round()``
doing money rounding or formatting, ``int(x * 100)`` cents
conversions, ``Decimal(19.99)`` built from a float instead of a
string, NaN comparisons, and friends. Each finding explains what
actually happens numerically and suggests the fix -- usually
``Decimal`` built from a string, integer cents, ``math.isclose``,
or ``Fraction`` where exact ratios matter.

It is a focused trap-finder, not a type checker. It never imports
or executes the code it scans, and it only knows what names and
literal shapes tell it: a variable called ``price`` holding a
``Decimal`` will still draw a finding if you ``int()`` it, because
truncation is truncation either way. Standard library only,
Python 3.9+.
"""

import argparse
import ast
import json
import os
import re
import sys
from decimal import Decimal
from fractions import Fraction
from typing import Dict, List, NamedTuple, Optional, Set

__version__ = "0.1.0"

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}


class Finding(NamedTuple):
    file: str
    line: int
    severity: str  # "error", "warning" or "info"
    code: str
    message: str

    def __str__(self):
        return "%s:%d: %s %s: %s" % (self.file, self.line,
                                     self.severity, self.code,
                                     self.message)

    def as_dict(self):
        return {"file": self.file, "line": self.line,
                "severity": self.severity, "code": self.code,
                "message": self.message}


# ------------------------------------------------------------------
# Name classification. Money rules key off names, because the same
# float that is a bug for a price is perfectly fine for a latitude.
# ------------------------------------------------------------------

MONEY_TOKENS = {
    "price", "cost", "amount", "balance", "total", "subtotal",
    "tax", "fee", "charge", "payment", "paid", "pay", "invoice",
    "bill", "salary", "wage", "revenue", "profit", "loss",
    "refund", "discount", "deposit", "withdrawal", "credit",
    "debit", "money", "cash", "dollar", "cent", "usd", "eur",
    "gbp", "cny", "hkd", "rent", "fare", "tip", "principal",
    "budget", "expense", "income", "premium", "deductible",
    "payout", "gross", "chargeback", "overdue", "due", "owed",
    "vat", "tariff", "commission", "bonus", "dividend", "coupon",
    "principal", "settlement", "ledger", "payable", "receivable",
}

# Strong substrings, for names like unitprice or totalamount that
# arrive without underscores.
MONEY_SUBSTRINGS = (
    "price", "amount", "balance", "invoice", "salary", "subtotal",
    "payment", "revenue", "refund", "discount",
)

NON_MONEY_TOKENS = {
    "lat", "latitude", "lng", "lon", "longitude", "coordinate",
    "coord", "temp", "temperature", "angle", "degree", "radian",
    "probability", "ratio", "weight", "height", "distance",
    "speed", "velocity", "altitude", "bearing", "heading",
    "percent", "percentage", "fraction", "score", "rating",
    "latitude", "longitude", "x", "y", "z",
}


def _tokens(name):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name or "")
    out = []
    for tok in re.split(r"[^A-Za-z]+", parts):
        tok = tok.lower()
        if not tok:
            continue
        if tok.endswith("ies") and len(tok) > 3:
            tok = tok[:-3] + "y"
        elif tok.endswith("es") and tok[:-2] in MONEY_TOKENS:
            tok = tok[:-2]
        elif tok.endswith("s") and tok[:-1] in MONEY_TOKENS:
            tok = tok[:-1]
        out.append(tok)
    return out


def is_money_name(name):
    if not name:
        return False
    toks = _tokens(name)
    if any(t in MONEY_TOKENS for t in toks):
        return True
    lowered = name.lower()
    return any(s in lowered for s in MONEY_SUBSTRINGS)


def is_non_money_name(name):
    if not name or is_money_name(name):
        return False
    return any(t in NON_MONEY_TOKENS for t in _tokens(name))


# ------------------------------------------------------------------
# Small AST helpers.
# ------------------------------------------------------------------

def _float_literal(node):
    """Return the float value if *node* is a float literal, else None.

    Handles a leading unary minus/plus, so -19.99 counts.
    """
    if isinstance(node, ast.UnaryOp) and isinstance(
            node.op, (ast.USub, ast.UAdd)):
        value = _float_literal(node.operand)
        if value is None:
            return None
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Constant) and isinstance(node.value, float):
        return node.value
    return None


def _is_exact_float(value):
    """True for floats that are exact binary fractions with a small
    denominator: 0.0, 1.0, 0.5, 2.75. Comparing against those is
    not a trap, so equality rules stay quiet. 0.1, 19.99 and
    2.675 are not exact -- no finite binary fraction equals them.
    """
    if value != value or value in (float("inf"), float("-inf")):
        return False
    frac = Fraction(Decimal(repr(value)))
    denom = frac.denominator
    return denom & (denom - 1) == 0 and denom <= 1024


def _call_name(node):
    """'float', 'round', 'math.floor', 'np.arange', ... or ''."""
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        base = func.value
        if isinstance(base, ast.Name):
            return "%s.%s" % (base.id, func.attr)
        return func.attr
    return ""


def _expr_name(node):
    """The name an expression is known by, if any: a variable, an
    attribute, or a string subscript key like row["price"]."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value
    return None


def _walk(node):
    return ast.walk(node)


def _contains_inexact_literal(node):
    for child in _walk(node):
        value = _float_literal(child)
        if value is not None and not _is_exact_float(value):
            return True
    return False


def _contains_money_name(node):
    for child in _walk(node):
        name = _expr_name(child)
        if name and is_money_name(name):
            return True
    return False


def _is_nan_expr(node):
    if isinstance(node, ast.Call) and _call_name(node) == "float" \
            and node.args:
        arg = node.args[0]
        return isinstance(arg, ast.Constant) \
            and isinstance(arg.value, str) \
            and arg.value.strip().lower() in ("nan", "+nan", "-nan")
    name = _expr_name(node)
    if name in ("nan", "NaN", "NAN"):
        # math.nan / np.nan arrive as attributes; a bare variable
        # called nan is treated the same way.
        return True
    return False


class _Scanner(ast.NodeVisitor):
    def __init__(self, text, filename):
        self.text = text
        self.filename = filename
        self.findings = []  # type: List[Finding]
        self.parents = {}   # type: Dict[int, ast.AST]
        self.float_vars = set()  # type: Set[str]

    # -- plumbing -------------------------------------------------

    def add(self, node, severity, code, message):
        line = getattr(node, "lineno", 1) or 1
        self.findings.append(
            Finding(self.filename, line, severity, code, message))

    def run(self):
        try:
            tree = ast.parse(self.text)
        except SyntaxError as exc:
            line = exc.lineno or 1
            self.findings.append(Finding(
                self.filename, line, "error", "syntax-error",
                "this file does not parse (%s), so nothing in it "
                "was scanned -- fix the syntax error and re-run; "
                "a file the tool cannot read is reported, never "
                "silently skipped" % (exc.msg or "syntax error")))
            return self.findings
        except ValueError as exc:
            # e.g. null bytes in the source.
            self.findings.append(Finding(
                self.filename, 1, "error", "syntax-error",
                "this file does not parse (%s), so nothing in it "
                "was scanned" % exc))
            return self.findings
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[id(child)] = parent
        self._collect_float_vars(tree)
        self.visit(tree)
        seen = set()
        unique = []
        for finding in self.findings:
            key = (finding.line, finding.code, finding.message)
            if key not in seen:
                seen.add(key)
                unique.append(finding)
        unique.sort(key=lambda f: (f.line,
                                   SEVERITY_RANK[f.severity],
                                   f.code))
        return unique

    def _collect_float_vars(self, tree):
        """Names assigned an inexact float value, in source order.

        Deliberately crude -- no scopes, no branches -- but enough
        to catch ``rate = 0.1`` followed by ``rate == 0.1``. A
        later non-float assignment clears the name.
        """
        assigns = [n for n in ast.walk(tree)
                   if isinstance(n, (ast.Assign, ast.AnnAssign,
                                     ast.AugAssign))]
        assigns.sort(key=lambda n: (n.lineno, n.col_offset))
        for node in assigns:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign):
                targets, value = [node.target], node.value
            else:
                targets, value = [node.target], node.value
            if value is None:
                continue
            is_float = self._looks_like_float(value)
            for target in targets:
                for child in ast.walk(target):
                    if isinstance(child, ast.Name):
                        if is_float or isinstance(node, ast.AugAssign) \
                                and child.id in self.float_vars:
                            self.float_vars.add(child.id)
                        elif not isinstance(node, ast.AugAssign):
                            self.float_vars.discard(child.id)

    def _looks_like_float(self, node):
        value = _float_literal(node)
        if value is not None:
            return not _is_exact_float(value)
        if isinstance(node, ast.Call):
            if _call_name(node) in ("float", "round"):
                return True
            return False
        if isinstance(node, ast.BinOp):
            return _contains_inexact_literal(node) or any(
                isinstance(c, ast.Call) and _call_name(c) == "float"
                for c in ast.walk(node))
        if isinstance(node, ast.Name):
            return node.id in self.float_vars
        return False

    def _is_float_expr(self, node):
        if self._looks_like_float(node):
            return True
        if isinstance(node, ast.BinOp):
            return any(self._is_float_expr(c)
                       for c in (node.left, node.right))
        return False

    def _parent(self, node):
        return self.parents.get(id(node))

    def _ancestor(self, node, kinds):
        current = self._parent(node)
        while current is not None:
            if isinstance(current, kinds):
                return current
            current = self._parent(current)
        return None

    def _in_assert(self, node):
        return self._ancestor(node, ast.Assert) is not None

    def _assigned_name(self, node):
        """Name this expression is being assigned to, if direct."""
        parent = self._parent(node)
        if isinstance(parent, (ast.Assign, ast.AnnAssign,
                               ast.AugAssign)):
            targets = parent.targets if isinstance(
                parent, ast.Assign) else [parent.target]
            for target in targets:
                name = _expr_name(target)
                if name:
                    return name
        if isinstance(parent, ast.keyword):
            return parent.arg
        return None

    # -- assignments: money in floats -----------------------------

    def _check_money_assignment(self, targets, value, node):
        names = []
        for target in targets:
            for child in ast.walk(target):
                name = _expr_name(child)
                if name:
                    names.append(name)
        money_names = [n for n in names if is_money_name(n)]
        if not money_names:
            # float(price_str) into a neutrally named variable is
            # still money becoming a float.
            if isinstance(value, ast.Call) \
                    and _call_name(value) == "float" and value.args \
                    and _contains_money_name(value.args[0]) \
                    and not any(is_non_money_name(n) for n in names):
                self._flag_float_conversion(value, None)
            return
        name = money_names[0]
        literal = _float_literal(value)
        if literal is not None:
            if not _is_exact_float(literal):
                self.add(
                    node, "warning", "money-float-literal",
                    "%s is assigned the float literal %r: binary "
                    "floating point cannot store that decimal "
                    "exactly (it is stored as about %.17g), so "
                    "arithmetic on it drifts by fractions of a "
                    "cent and totals stop matching line items -- "
                    "use Decimal(%r) built from a string, or keep "
                    "integer cents" % (name, literal, literal,
                                       repr(literal)))
            return
        if isinstance(value, (ast.List, ast.Tuple)):
            bad = [v for v in (_float_literal(e) for e in value.elts)
                   if v is not None and not _is_exact_float(v)]
            if bad:
                self.add(
                    node, "warning", "money-float-literal",
                    "%s is a list of float literals (%s): each is "
                    "stored as the nearest binary fraction, not "
                    "the decimal written, so summing them drifts "
                    "-- use Decimal values built from strings, "
                    "or integer cents"
                    % (name, ", ".join(repr(v) for v in bad[:3])))
            return
        if isinstance(value, ast.Call) \
                and _call_name(value) == "float":
            self._flag_float_conversion(value, name)
            return
        if isinstance(value, ast.BinOp) \
                and _contains_inexact_literal(value):
            self.add(
                node, "warning", "money-float-literal",
                "%s is computed with an inexact float literal: "
                "0.1-style decimals have no exact binary form, so "
                "the result carries a small error that compounds "
                "across lines and orders -- do money arithmetic "
                "in Decimal (from strings) or integer cents, "
                "applying rates as Decimal too" % name)

    def _flag_float_conversion(self, node, name):
        label = name or "a money value"
        self.add(
            node, "warning", "money-float-conversion",
            "%s goes through float(): float('19.99') is the "
            "nearest binary fraction, about 19.989999999999998, "
            "not 19.99, and every later sum, comparison and "
            "rounding inherits that error -- parse money with "
            "Decimal(text) instead, which keeps the decimal "
            "exactly as written" % label)

    def visit_Assign(self, node):
        self._check_money_assignment(node.targets, node.value, node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self._check_money_assignment([node.target], node.value,
                                         node)
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        name = _expr_name(node.target)
        if name and is_money_name(name) and isinstance(
                node.op, (ast.Add, ast.Sub)):
            value = node.value
            if _float_literal(value) is not None \
                    and not _is_exact_float(_float_literal(value)) \
                    or (isinstance(value, ast.Call)
                        and _call_name(value) == "float") \
                    or (isinstance(value, ast.Name)
                        and value.id in self.float_vars) \
                    or _contains_inexact_literal(value):
                self.add(
                    node, "warning", "money-accumulation",
                    "%s accumulates a float in place: adding "
                    "inexact binary fractions one at a time "
                    "compounds the error (0.1 added ten times is "
                    "0.9999999999999999, not 1.0), so a running "
                    "total slowly separates from the sum of its "
                    "lines -- accumulate Decimal or integer "
                    "cents, or math.fsum if floats are truly "
                    "unavoidable" % name)
        self.generic_visit(node)

    def visit_Return(self, node):
        if node.value is not None:
            func = self._ancestor(
                node, (ast.FunctionDef, ast.AsyncFunctionDef))
            if func is not None and is_money_name(func.name):
                literal = _float_literal(node.value)
                if literal is not None \
                        and not _is_exact_float(literal):
                    self.add(
                        node, "warning", "money-float-literal",
                        "%s() returns the float literal %r: the "
                        "caller receives the nearest binary "
                        "fraction (about %.17g), not the decimal "
                        "written -- return Decimal(%r) or integer "
                        "cents" % (func.name, literal, literal,
                                   repr(literal)))
                elif isinstance(node.value, ast.Call) \
                        and _call_name(node.value) == "float":
                    self._flag_float_conversion(node.value,
                                                func.name)
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        self._check_defaults(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def _check_defaults(self, node):
        args = node.args
        positional = list(args.posonlyargs) + list(args.args)
        defaults = [None] * (len(positional) - len(args.defaults)) \
            + list(args.defaults)
        pairs = list(zip(positional, defaults))
        pairs += list(zip(args.kwonlyargs, args.kw_defaults))
        for arg, default in pairs:
            if default is None or not is_money_name(arg.arg):
                continue
            literal = _float_literal(default)
            if literal is not None and not _is_exact_float(literal):
                self.add(
                    default, "warning", "money-float-literal",
                    "parameter %s defaults to the float literal "
                    "%r: every caller who omits it gets the "
                    "nearest binary fraction, about %.17g, not "
                    "the decimal written -- default to "
                    "Decimal(%r) or integer cents"
                    % (arg.arg, literal, literal, repr(literal)))

    # -- comparisons ----------------------------------------------

    def visit_Compare(self, node):
        operands = [node.left] + list(node.comparators)
        for op, left, right in zip(node.ops, operands, operands[1:]):
            self._check_comparison(node, op, left, right)
        self.generic_visit(node)

    def _check_comparison(self, node, op, left, right):
        # Absolute-epsilon comparisons get their own info rule.
        if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            if self._check_epsilon(node, left, right):
                return
        if _is_nan_expr(left) or _is_nan_expr(right):
            self.add(
                node, "warning", "nan-comparison",
                "comparison against NaN: every comparison with "
                "NaN is False, including NaN == NaN and NaN < x, "
                "so this branch is dead (or, with !=, always "
                "taken) -- test with math.isnan(x) instead")
            return
        # x == x / x != x, the hand-rolled NaN test.
        if isinstance(op, (ast.Eq, ast.NotEq)):
            ln, rn = _expr_name(left), _expr_name(right)
            if ln and ln == rn and type(left) is type(right):
                self.add(
                    node, "info", "nan-self-compare",
                    "%s compared with itself: that only differs "
                    "from the obvious answer when the value is "
                    "NaN (NaN != NaN is True, everything else "
                    "equals itself) -- math.isnan(%s) says what "
                    "you mean and survives a reader who does not "
                    "know the idiom" % (ln, ln))
                return
        if not isinstance(op, (ast.Eq, ast.NotEq)):
            return
        # Equality against a float.
        arith = any(isinstance(side, ast.BinOp)
                    and self._is_float_expr(side)
                    for side in (left, right))
        plain = any(self._equality_float_side(side)
                    for side in (left, right))
        if not (arith or plain):
            return
        if self._in_assert(node):
            self.add(
                node, "warning", "assert-float-equality",
                "assert compares floats for exact equality: "
                "0.1 + 0.2 is 0.30000000000000004, not 0.3, so "
                "this passes or fails on representation error "
                "rather than on the value you mean -- assert "
                "with math.isclose(actual, expected) or "
                "pytest.approx, and compare Decimal money "
                "exactly")
        elif arith:
            self.add(
                node, "warning", "float-arithmetic-equality",
                "equality against float arithmetic: the computed "
                "side carries representation error (0.1 + 0.2 "
                "== 0.3 is False; it is 0.30000000000000004), so "
                "this can be False for values that are equal on "
                "paper -- use math.isclose(a, b) for floats, or "
                "keep the quantity in Decimal/Fraction so "
                "equality means equality")
        else:
            self.add(
                node, "warning", "float-equality",
                "equality against a float value: most decimals "
                "have no exact binary form (0.1 is stored as "
                "about 0.1000000000000000055), so a computed "
                "value that should match often does not, bit "
                "for bit -- use math.isclose(a, b) with a "
                "tolerance that fits the scale, or compare "
                "Decimal/integer cents exactly")

    def _equality_float_side(self, node):
        value = _float_literal(node)
        if value is not None:
            # 0.0, 1.0, 0.5 and friends are exact; leave them.
            return not _is_exact_float(value)
        if isinstance(node, ast.Call) and _call_name(node) in (
                "float", "round"):
            return True
        if isinstance(node, ast.Name) and node.id in self.float_vars:
            return True
        return False

    def _check_epsilon(self, node, left, right):
        """abs(a - b) < 1e-9 and friends. Returns True if flagged."""
        for diff_side, eps_side in ((left, right), (right, left)):
            if not (isinstance(diff_side, ast.Call)
                    and _call_name(diff_side) == "abs"
                    and diff_side.args
                    and isinstance(diff_side.args[0], ast.BinOp)
                    and isinstance(diff_side.args[0].op, ast.Sub)):
                continue
            eps = _float_literal(eps_side)
            eps_name = _expr_name(eps_side)
            small = eps is not None and 0 < abs(eps) <= 0.01
            named = eps_name and any(
                t in ("eps", "epsilon", "tolerance", "tol")
                for t in _tokens(eps_name))
            if small or named:
                self.add(
                    node, "info", "absolute-epsilon",
                    "abs(a - b) compared with a fixed absolute "
                    "epsilon: that tolerance is meaningless at "
                    "large scale, where adjacent floats are "
                    "already more than 1e-9 apart (spacing near "
                    "1e9 is about 1.2e-7), and needlessly strict "
                    "or loose elsewhere -- math.isclose(a, b, "
                    "rel_tol=..., abs_tol=...) scales with the "
                    "values")
                return True
        return False

    # -- calls ------------------------------------------------------

    def visit_Call(self, node):
        name = _call_name(node)
        short = name.rsplit(".", 1)[-1]
        # Keyword money arguments: charge(price=19.99).
        for keyword in node.keywords:
            if keyword.arg and is_money_name(keyword.arg):
                literal = _float_literal(keyword.value)
                if literal is not None \
                        and not _is_exact_float(literal):
                    self.add(
                        keyword.value, "warning",
                        "money-float-literal",
                        "%s=%r passes a float literal as money: "
                        "the callee receives the nearest binary "
                        "fraction, about %.17g -- pass "
                        "Decimal(%r) or integer cents"
                        % (keyword.arg, literal, literal,
                           repr(literal)))
                elif isinstance(keyword.value, ast.Call) \
                        and _call_name(keyword.value) == "float":
                    self._flag_float_conversion(keyword.value,
                                                keyword.arg)
        if short == "round" and name in ("round",):
            self._check_round(node)
        elif short == "int" and name == "int":
            self._check_int(node)
        elif short == "Decimal":
            self._check_decimal(node)
        elif short == "sum" and name == "sum":
            self._check_sum(node)
        elif short in ("floor", "ceil") and name in (
                "floor", "ceil", "math.floor", "math.ceil"):
            self._check_floor_ceil(node, short)
        elif short == "arange":
            self._check_arange(node)
        elif short in ("sorted", "sort", "groupby"):
            self._check_sort_key(node, short)
        self.generic_visit(node)

    def _check_round(self, node):
        if not node.args:
            return
        arg = node.args[0]
        ndigits = None
        if len(node.args) > 1:
            nd = node.args[1]
            if isinstance(nd, ast.Constant) \
                    and isinstance(nd.value, int):
                ndigits = nd.value
        for keyword in node.keywords:
            if keyword.arg == "ndigits" and isinstance(
                    keyword.value, ast.Constant):
                ndigits = keyword.value.value
        assigned = self._assigned_name(node)
        money = _contains_money_name(arg) or (
            assigned and is_money_name(assigned))
        # Formatting context: str(round(x, 2)), print(...),
        # f"{round(x, 2)}", "...".format(round(x, 2)).
        parent = self._parent(node)
        formatting = False
        if isinstance(parent, ast.FormattedValue):
            formatting = True
        elif isinstance(parent, ast.Call):
            pname = _call_name(parent)
            if pname in ("str", "print", "repr") or \
                    pname.endswith(".format"):
                formatting = True
        if formatting and ndigits == 2:
            self.add(
                node, "warning", "round-as-format",
                "round(x, 2) used as formatting: round returns "
                "a float, so 2.5 prints as '2.5', not '2.50', "
                "and round(2.675, 2) is 2.67 because 2.675 is "
                "stored slightly below itself -- format at the "
                "edge with f'{x:.2f}', and keep the underlying "
                "money in Decimal so the digits are the ones "
                "you wrote")
            return
        # A literal that sits exactly on the decimal halfway
        # point: round(2.675, 2), round(0.125, 2).
        literal = _float_literal(arg)
        halfway = False
        if literal is not None and ndigits is not None:
            text = repr(abs(literal))
            if "." in text and "e" not in text:
                decimals = text.split(".")[1]
                halfway = len(decimals) == ndigits + 1 \
                    and decimals.endswith("5")
        if money or halfway:
            self.add(
                node, "warning", "banker-rounding-money",
                "round() on money: Python rounds half to even "
                "(round(2.5) is 2, round(3.5) is 4) and rounds "
                "the stored binary value, so round(2.675, 2) "
                "is 2.67, not the 2.68 a customer expects -- "
                "round Decimal money explicitly with "
                "quantize(Decimal('0.01'), "
                "rounding=ROUND_HALF_UP) if that is the rule "
                "you promised")

    def _check_int(self, node):
        if not node.args:
            return
        arg = node.args[0]
        # int("19.99") -- always a ValueError.
        if isinstance(arg, ast.Constant) \
                and isinstance(arg.value, str):
            text = arg.value.strip()
            if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?",
                            text) and any(c in text for c in ".eE"):
                self.add(
                    node, "error", "int-of-float-string",
                    "int(%r) raises ValueError: int() does not "
                    "parse a decimal point or exponent in a "
                    "string -- parse it as Decimal(%r) and "
                    "quantize, or int(float(text)) only if "
                    "truncation and binary error are really "
                    "acceptable" % (arg.value, arg.value))
            return
        if isinstance(arg, ast.Call) and _call_name(arg) == "str":
            self.add(
                node, "warning", "int-of-float-string",
                "int(str(...)): if the value stringifies with a "
                "decimal point ('19.99', '1e+06') int() raises "
                "ValueError -- keep the number numeric: "
                "Decimal for money, or round explicitly before "
                "converting")
            return
        # int(x * 100), the cents conversion.
        if isinstance(arg, ast.BinOp) \
                and isinstance(arg.op, ast.Mult):
            for side, other in ((arg.left, arg.right),
                                (arg.right, arg.left)):
                factor = _float_literal(other)
                if factor is None and isinstance(
                        other, ast.Constant) \
                        and isinstance(other.value, int):
                    factor = float(other.value)
                if factor == 100.0 and not (
                        isinstance(side, ast.Constant)
                        and isinstance(side.value, int)):
                    if isinstance(side, ast.Call) and \
                            _call_name(side) in ("round", "Decimal"):
                        return
                    detail = ""
                    lit = _float_literal(side)
                    if lit is not None:
                        detail = " (int(%r * 100) is %d, not %d)" % (
                            lit, int(lit * 100), round(lit * 100))
                    self.add(
                        node, "warning", "cents-truncation",
                        "int(x * 100) to get cents%s: x * 100 is "
                        "often a hair below the whole cent "
                        "(19.99 * 100 is 1998.9999999999998) and "
                        "int() truncates toward zero, so the "
                        "charge comes out a cent short -- use "
                        "int((Decimal(text) * 100).to_integral_"
                        "value(rounding=ROUND_HALF_UP)), or at "
                        "least int(round(x * 100))" % detail)
                    return
        # int() of anything float-shaped truncates.
        if isinstance(arg, ast.Call) and _call_name(arg) in (
                "round", "Decimal", "int"):
            return
        money = _contains_money_name(arg)
        division = isinstance(arg, ast.BinOp) \
            and isinstance(arg.op, ast.Div)
        if money or division or self._is_float_expr(arg):
            self.add(
                node, "warning", "int-float-truncation",
                "int() truncates toward zero: int(19.99) is 19 "
                "and int(-19.99) is -19, so cents (or a "
                "fractional share) silently vanish instead of "
                "rounding -- round explicitly first, "
                "int(round(x)), or quantize Decimal money to "
                "whole units with a stated rounding mode")

    def _check_decimal(self, node):
        if not node.args:
            return
        arg = node.args[0]
        literal = _float_literal(arg)
        from_float_call = isinstance(arg, ast.Call) \
            and _call_name(arg) == "float"
        tracked = isinstance(arg, ast.Name) \
            and arg.id in self.float_vars
        if literal is not None and not _is_exact_float(literal):
            self.add(
                node, "warning", "decimal-from-float",
                "Decimal(%r) built from a float: Decimal "
                "faithfully keeps the binary error, giving "
                "Decimal('%s...') rather than %r -- build it "
                "from the string, Decimal(%r), so the value "
                "is the decimal you wrote"
                % (literal, str(Decimal(literal))[:24], literal,
                   repr(literal)))
        elif from_float_call or tracked:
            self.add(
                node, "warning", "decimal-from-float",
                "Decimal() built from a float value: the float "
                "already lost the exact decimal (19.99 became "
                "about 19.989999999999998) and Decimal keeps "
                "that error forever -- pass the original "
                "string or integer cents to Decimal instead")

    def _check_sum(self, node):
        if not node.args:
            return
        arg = node.args[0]
        assigned = self._assigned_name(node)
        # sum of Decimal(...) is the fix, not the trap.
        if any(isinstance(c, ast.Call)
               and _call_name(c).rsplit(".", 1)[-1] == "Decimal"
               for c in ast.walk(arg)):
            return
        money = _contains_money_name(arg) or (
            assigned and is_money_name(assigned))
        float_list = isinstance(arg, (ast.List, ast.Tuple)) and any(
            _float_literal(e) is not None
            and not _is_exact_float(_float_literal(e))
            for e in arg.elts)
        gen_float = isinstance(arg, ast.GeneratorExp) and (
            _contains_money_name(arg.elt)
            or (isinstance(arg.elt, ast.Call)
                and _call_name(arg.elt) == "float"))
        if money or float_list or gen_float:
            self.add(
                node, "warning", "money-sum-float",
                "sum() over float money: built-in sum adds left "
                "to right, so small line items get absorbed "
                "into a large running total and the result "
                "drifts from the true sum -- sum Decimal values "
                "or integer cents for money; math.fsum is the "
                "accurate option when floats are unavoidable")

    def _check_floor_ceil(self, node, short):
        if not node.args:
            return
        arg = node.args[0]
        assigned = self._assigned_name(node)
        if _contains_money_name(arg) or (
                assigned and is_money_name(assigned)):
            direction = "down" if short == "floor" else "up"
            self.add(
                node, "warning", "money-floor-ceil",
                "math.%s() on money rounds %s to a whole unit: "
                "math.floor(19.99) is 19, discarding the cents, "
                "and math.floor(-1.2) is -2, not the -1 that "
                "truncation would give -- if whole units are "
                "intended, quantize Decimal money with an "
                "explicit rounding mode so refunds and charges "
                "follow the same stated rule" % (short, direction))

    def _check_arange(self, node):
        values = [_float_literal(a) for a in node.args]
        step = values[2] if len(values) > 2 else None
        for keyword in node.keywords:
            if keyword.arg == "step":
                step = _float_literal(keyword.value)
        floaty = step is not None or (
            len(values) >= 2 and values[0] is not None
            and values[1] is not None)
        if floaty:
            self.add(
                node, "info", "arange-float-step",
                "arange with a float step: repeated addition of "
                "an inexact step (0.1 has no exact binary form) "
                "makes the length and the last value wobble -- "
                "np.arange(0, 1, 0.1) can end at "
                "0.9999999999999999 -- prefer np.linspace(start, "
                "stop, count), or arange over integers and "
                "divide")

    def _check_sort_key(self, node, short):
        key = None
        for keyword in node.keywords:
            if keyword.arg == "key":
                key = keyword.value
        if key is None:
            return
        float_key = any(
            isinstance(c, ast.Call) and _call_name(c) == "float"
            for c in ast.walk(key)) or _contains_inexact_literal(key)
        if float_key:
            verb = "grouping" if short == "groupby" else "sorting"
            self.add(
                node, "info", "float-sort-key",
                "%s by a float key: values that are equal on "
                "paper can differ in the last bit, so ties "
                "break arbitrarily, and a NaN key poisons the "
                "ordering entirely (every comparison with NaN "
                "is False) -- key on Decimal/integer cents, "
                "and add a stable tiebreaker" % verb)

    # -- containers, f-strings, floor division --------------------

    def visit_Dict(self, node):
        for key, value in zip(node.keys, node.values):
            if key is None:
                continue
            key_value = _float_literal(key)
            if key_value is not None \
                    and not _is_exact_float(key_value):
                self.add(
                    key, "info", "float-dict-key",
                    "float literal %r as a dict key: lookup "
                    "needs the exact same binary value, and a "
                    "computed key misses -- {0.3: x}[0.1 + 0.2] "
                    "raises KeyError because 0.1 + 0.2 is "
                    "0.30000000000000004 -- key on Decimal, "
                    "integer cents, or a rounded string"
                    % key_value)
            if isinstance(key, ast.Constant) \
                    and isinstance(key.value, str) \
                    and is_money_name(key.value):
                literal = _float_literal(value)
                if literal is not None \
                        and not _is_exact_float(literal) or (
                        isinstance(value, ast.Call)
                        and _call_name(value) == "float"):
                    self.add(
                        value, "info", "json-money-float",
                        "%r holds a float: once this dict is "
                        "serialized to JSON, the other side parses "
                        "a binary float and 19.99 can come back "
                        "as 19.989999999999998, breaking cent-"
                        "exact reconciliation -- send money as a "
                        "string ('19.99') or integer cents, the "
                        "way payment APIs do" % key.value)
        self.generic_visit(node)

    def visit_Set(self, node):
        for elt in node.elts:
            value = _float_literal(elt)
            if value is not None and not _is_exact_float(value):
                self.add(
                    elt, "info", "float-dict-key",
                    "float literal %r in a set: membership needs "
                    "the exact binary value, so a computed equal "
                    "value (0.1 + 0.2 for 0.3) is not found -- "
                    "use Decimal or integer cents for exact "
                    "decimal membership" % value)
        self.generic_visit(node)

    def visit_JoinedStr(self, node):
        for part in node.values:
            if not isinstance(part, ast.FormattedValue):
                continue
            if part.format_spec is not None:
                continue
            name = _expr_name(part.value)
            money = (name and is_money_name(name)) or \
                _contains_money_name(part.value)
            # round(...) inside is reported as round-as-format.
            if isinstance(part.value, ast.Call) \
                    and _call_name(part.value) == "round":
                continue
            if money:
                self.add(
                    part, "info", "money-format",
                    "money interpolated with no format spec: a "
                    "float total can print as 59.96999999999999 "
                    "or 2.5 instead of 59.97 / 2.50 -- format "
                    "with :.2f at display time, and keep the "
                    "value itself in Decimal so the rounded "
                    "digits are the promised ones")
        self.generic_visit(node)

    def visit_BinOp(self, node):
        if isinstance(node.op, ast.FloorDiv) and (
                _contains_money_name(node.left)
                or _contains_money_name(node.right)):
            self.add(
                node, "warning", "money-floor-ceil",
                "floor division on money rounds toward negative "
                "infinity: -19.99 // 1 is -20.0, not -19, so "
                "refunds and charges round in opposite "
                "directions -- split money with Decimal "
                "quantize/divmod and a stated rounding mode, "
                "and decide explicitly where the remainder "
                "cent goes")
        self.generic_visit(node)


def scan_text(text, filename="<stdin>"):
    """Scan Python source *text* and return a list of Finding.

    A file that does not parse yields one ``syntax-error`` finding
    rather than an exception or a silent skip.
    """
    return _Scanner(text, filename).run()


def scan_file(path):
    """Read and scan one file. Raises OSError if unreadable."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return scan_text(raw.decode("utf-8", errors="replace"),
                     filename=path)


def _collect_paths(paths):
    """Expand directories to their *.py files, recursively."""
    files = []
    errors = []
    for path in paths:
        if path == "-":
            files.append(path)
        elif os.path.isdir(path):
            found = []
            for root, dirs, names in os.walk(path):
                dirs.sort()
                if "__pycache__" in dirs:
                    dirs.remove("__pycache__")
                for name in sorted(names):
                    if name.endswith(".py"):
                        found.append(os.path.join(root, name))
            if not found:
                errors.append("float-traps: no *.py files under %s"
                              % path)
            files.extend(found)
        elif os.path.isfile(path):
            files.append(path)
        else:
            errors.append(
                "float-traps: %s: no such file or directory" % path)
    return files, errors


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="float-traps",
        description="Scan Python for floating-point mistakes that "
                    "run fine and quietly produce wrong numbers: "
                    "money in floats, == against float literals, "
                    "round() doing money rounding, int(x * 100) "
                    "cents conversions, Decimal built from a "
                    "float. Exit code: 0 clean (info findings "
                    "don't count), 1 findings, 2 usage problems "
                    "or unreadable files.")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="Python files to scan; a directory is "
                             "scanned recursively for *.py, and - "
                             "reads standard input")
    parser.add_argument("--format", choices=("text", "json"),
                        default="text", help="output format")
    parser.add_argument("--version", action="version",
                        version="float-traps " + __version__)
    args = parser.parse_args(argv)
    if not args.paths:
        parser.error("give at least one Python file, directory, "
                     "or - for stdin")

    files, errors = _collect_paths(args.paths)
    for message in errors:
        print(message, file=sys.stderr)
    unreadable = bool(errors)

    all_findings = []
    scanned = 0
    for path in files:
        try:
            if path == "-":
                found = scan_text(sys.stdin.read(),
                                  filename="<stdin>")
            else:
                found = scan_file(path)
        except OSError as exc:
            print("float-traps: %s: %s" % (path, exc.strerror or exc),
                  file=sys.stderr)
            unreadable = True
            continue
        scanned += 1
        all_findings.extend(found)

    counts = {"error": 0, "warning": 0, "info": 0}
    for finding in all_findings:
        counts[finding.severity] += 1

    if args.format == "json":
        print(json.dumps({
            "files": scanned,
            "findings": [f.as_dict() for f in all_findings],
            "summary": counts,
        }, indent=2))
    else:
        for finding in all_findings:
            print(finding)
        print("float-traps: %d file(s), %d error(s), %d "
              "warning(s), %d info"
              % (scanned, counts["error"], counts["warning"],
                 counts["info"]))

    if unreadable:
        return 2
    if counts["error"] or counts["warning"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
