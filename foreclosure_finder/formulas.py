"""Formulas from the settings file: metrics, flags and filter rules.

A small, safe subset of Python expressions. Nothing here can call code, read
files or reach the network. Unknown data stays unknown: any math or comparison
with a missing value gives None.
"""
from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import fields

from .models import Deal

_HIDDEN = {"owners", "flags", "metrics", "extra", "row_key", "bid_expected"}
NAMES = frozenset(f.name for f in fields(Deal) if f.name not in _HIDDEN) | {
    "owner", "value_sources", "bid_expected"}

_MATH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
            ast.Eq: operator.eq, ast.NotEq: operator.ne}


def _round(value, digits=0):
    # A huge digit count would take forever to work out.
    return round(value, max(-12, min(12, int(digits)))) if digits else round(value)


_FUNCTIONS = {"min": min, "max": max, "abs": abs, "round": _round}


class FormulaError(Exception):
    pass


def field_name(metric) -> str:
    """How a metric is written in later formulas: "My Score %" -> my_score."""
    return re.sub(r"[^a-z0-9]+", "_", metric.lower()).strip("_")


class Formula:
    def __init__(self, source, names=NAMES):
        self.source = str(source).strip()
        if len(self.source) > 1000:
            raise FormulaError("is too long")
        try:
            self.tree = ast.parse(self.source, mode="eval").body
            self._check(self.tree, names)
            self.uses = {n.id for n in ast.walk(self.tree) if isinstance(n, ast.Name)}
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            raise FormulaError(f"is not a valid formula: {self.source!r}") from None

    def _check(self, node, names):
        if isinstance(node, ast.Name):
            if node.id not in names:
                raise FormulaError(f"uses an unknown name {node.id!r} (see: foreclosure-finder columns)")
            return
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float, str)):
                raise FormulaError(f"cannot use {node.value!r}")
            return
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else ""
            if name not in _FUNCTIONS and name != "missing" or node.keywords or not node.args:
                raise FormulaError("can only call missing, min, max, abs and round")
            if name in ("missing", "abs") and len(node.args) != 1 or \
                    name == "round" and len(node.args) > 2:
                raise FormulaError(f"gives {name} the wrong number of values")
            children = node.args
        elif isinstance(node, ast.BinOp) and type(node.op) in _MATH:
            children = [node.left, node.right]
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
            children = [node.operand]
        elif isinstance(node, ast.BoolOp):
            children = node.values
        elif isinstance(node, ast.Compare) and all(
                type(op) in _COMPARE or isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            children = [node.left, *node.comparators]
        elif isinstance(node, ast.IfExp):
            children = [node.test, node.body, node.orelse]
        elif isinstance(node, (ast.List, ast.Tuple)):
            children = node.elts
        else:
            raise FormulaError(f"uses something formulas do not support: {self.source!r}")
        for child in children:
            self._check(child, names)

    def __call__(self, data):
        """The result, or None when it depends on missing data."""
        try:
            result = self._run(self.tree, data)
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            return None
        return None if isinstance(result, float) and not math.isfinite(result) else result

    def _run(self, node, data):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            value = data.get(node.id)
            return None if value == "" else value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self._run(n, data) for n in node.elts]
        if isinstance(node, ast.Call):
            values = [self._run(n, data) for n in node.args]
            if node.func.id == "missing":
                return values[0] is None
            return None if None in values else _FUNCTIONS[node.func.id](*values)
        if isinstance(node, ast.BinOp):
            left, right = self._run(node.left, data), self._run(node.right, data)
            if left is None or right is None:
                return None
            if isinstance(left, (str, list)) or isinstance(right, (str, list)):
                raise TypeError("math on text")
            return _MATH[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp):
            value = self._run(node.operand, data)
            if value is None:
                return None
            return not value if isinstance(node.op, ast.Not) else -value
        if isinstance(node, ast.IfExp):
            test = self._run(node.test, data)
            return None if test is None else self._run(node.body if test else node.orelse, data)
        if isinstance(node, ast.BoolOp):
            decisive = isinstance(node.op, ast.Or)     # one True settles an "or"
            unknown = False
            for child in node.values:
                value = self._run(child, data)
                if value is None:
                    unknown = True
                elif bool(value) == decisive:
                    return decisive
            return None if unknown else not decisive
        left = self._run(node.left, data)
        unknown = False
        for op, child in zip(node.ops, node.comparators):
            right = self._run(child, data)
            if left is None or right is None:
                unknown = True
            else:
                if isinstance(op, (ast.In, ast.NotIn)):
                    where = [_fold(x) for x in right] if isinstance(right, list) else _fold(right)
                    answer = (_fold(left) in where) == isinstance(op, ast.In)
                else:
                    answer = _COMPARE[type(op)](_fold(left), _fold(right))
                if not answer:
                    return False
            left = right
        return None if unknown else True


def _fold(value):
    return value.casefold() if isinstance(value, str) else value


def facts(deal) -> dict:
    """What a formula can see about one house."""
    data = {name: getattr(deal, name, None) for name in NAMES}
    data["owner"] = "; ".join(deal.owners)
    data["value_sources"] = sum(v is not None for v in (deal.auction_value, deal.zestimate))
    for more in (deal.extra, deal.metrics):
        data.update({field_name(str(name)): value for name, value in more.items()
                     if field_name(str(name)) not in NAMES})
    return data
