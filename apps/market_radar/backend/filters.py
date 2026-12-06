"""Post-match filter expressions such as ``rs_rating >= 80 and relative_volume > 1.5``.

The grammar is deliberately small and parsed without ``eval``:

    expression := clause ( "and" clause )*
    clause     := field operator value
    field      := row field, or ``evidence.<key>`` for a setup evidence value
    operator   := > >= < <= == !=
    value      := number | true | false

A clause whose field is missing or null evaluates to false, so a filter never
lets a row through on absent data.
"""
from __future__ import annotations

import operator
import re
from dataclasses import dataclass
from math import isfinite
from typing import Any

MAX_EXPRESSION_LENGTH = 400
MAX_CLAUSES = 12
OPERATORS = {
    ">=": operator.ge,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    "<": operator.lt,
}
ROW_FIELDS = frozenset({
    "setup_quality", "price", "change_1", "relative_volume", "dollar_volume", "avg_volume_20",
    "rs_rating", "rs_rating_market", "rs_score", "rs_change_5", "rs_change_20", "tod_rvol", "return_5", "return_20",
})
_CLAUSE = re.compile(r"^\s*(?P<field>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\s*(?P<op>>=|<=|==|!=|>|<)\s*(?P<value>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|true|false)\s*$", re.IGNORECASE)
_SPLIT = re.compile(r"\s+and\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Clause:
    field: str
    op: str
    value: float | bool

    def text(self) -> str:
        value = str(self.value).lower() if isinstance(self.value, bool) else f"{self.value:g}"
        return f"{self.field} {self.op} {value}"


def parse_filter(expression: str | None, allowed_fields: frozenset[str] | None = None) -> list[Clause]:
    """`allowed_fields` defaults to the scan-result row vocabulary (`ROW_FIELDS`) for
    every existing caller. Passing a different set (e.g. FeatureSnapshot's registry,
    see backend/feature_snapshot.py::compile_scan_dsl) compiles this exact same safe
    grammar against a different field vocabulary -- no second parser, no eval/exec."""
    fields = allowed_fields if allowed_fields is not None else ROW_FIELDS
    if expression is None or not expression.strip():
        return []
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ValueError(f"filter_expression longer than {MAX_EXPRESSION_LENGTH} characters")
    parts = _SPLIT.split(expression.strip())
    if len(parts) > MAX_CLAUSES:
        raise ValueError(f"filter_expression allows at most {MAX_CLAUSES} clauses")
    clauses = []
    for part in parts:
        match = _CLAUSE.match(part)
        if not match:
            raise ValueError(f"invalid filter clause: {part.strip()[:60]!r}")
        field, op, raw = match.group("field"), match.group("op"), match.group("value")
        if "." in field:
            prefix = field.split(".", 1)[0]
            if prefix != "evidence":
                raise ValueError(f"unknown filter field: {field}")
        elif field not in fields:
            raise ValueError(f"unknown filter field: {field}; use one of {sorted(fields)} or evidence.<key>")
        lowered = raw.lower()
        if lowered in {"true", "false"}:
            if op not in {"==", "!="}:
                raise ValueError(f"boolean filter values only support == and !=: {part.strip()[:60]!r}")
            value: float | bool = lowered == "true"
        else:
            value = float(raw)
            if not isfinite(value):
                raise ValueError("filter values must be finite")
        clauses.append(Clause(field, op, value))
    return clauses


def _lookup(row: dict[str, Any], field: str) -> Any:
    if field.startswith("evidence."):
        return (row.get("evidence") or {}).get(field.split(".", 1)[1])
    return row.get(field)


def evaluate(clauses: list[Clause], row: dict[str, Any]) -> list[str]:
    """Return the text of every failed clause; an empty list means the row passes."""
    failed = []
    for clause in clauses:
        actual = _lookup(row, clause.field)
        if isinstance(clause.value, bool):
            ok = isinstance(actual, bool) and OPERATORS[clause.op](actual, clause.value)
        elif isinstance(actual, bool) or not isinstance(actual, (int, float)):
            ok = False
        else:
            ok = OPERATORS[clause.op](float(actual), clause.value)
        if not ok:
            failed.append(clause.text())
    return failed
