"""Intent lint: does the SQL even attempt what the question asked?

Safe SQL can still be the wrong SQL. These rules catch parts of a question that
vanished during generation. They return doubts to raise with the user, not errors.
"""

from __future__ import annotations

import re

from sqlglot import exp

TIME = re.compile(
    r"\b(today|yesterday|last|past|this|previous)\s*(\d+\s*)?(day|week|month|quarter|year)?s?\b"
    r"|\b(19|20)\d\d\b|\bsince\b",
    re.IGNORECASE,
)
TIME_WORD = re.compile(r"\b(today|yesterday|day|week|month|quarter|year|since)s?\b|\b(19|20)\d\d\b", re.IGNORECASE)
TOP_N = re.compile(r"\b(?:top|first|bottom)\s+(\d+)\b", re.IGNORECASE)
AVERAGE = re.compile(r"\b(average|avg|mean)\b", re.IGNORECASE)
GROUPED = re.compile(r"\b(?:per|by each|for each|broken down by|split by)\s+(\w+)", re.IGNORECASE)
EXCLUDE = re.compile(r"\b(excluding|except|without|not including|ignoring)\b", re.IGNORECASE)
DATE_COLUMN = re.compile(r"(date|_at|_on|month|year|day|time)", re.IGNORECASE)


def lint_intent(question: str, tree: exp.Expression) -> list[tuple[str, str]]:
    doubts = []

    if TIME.search(question) and TIME_WORD.search(question) and not _filters_on_date(tree):
        doubts.append(("lost-time-window", "the question names a period but no date is filtered"))

    if match := TOP_N.search(question):
        wanted, limit = int(match.group(1)), tree.args.get("limit")
        got = limit.expression.name if limit else None
        if got != str(wanted):
            doubts.append(("lost-top-n", f"asked for {wanted} rows, query returns {got or 'all'}"))
        elif not tree.args.get("order"):
            doubts.append(("unordered-top-n", "LIMIT without ORDER BY picks arbitrary rows"))

    if AVERAGE.search(question) and not (tree.find(exp.Avg) or tree.find(exp.Div)):
        doubts.append(("lost-average", "the question asks for an average, none is computed"))

    if (match := GROUPED.search(question)) and not (tree.find(exp.Group) or tree.find(exp.Window)):
        doubts.append(("lost-grouping", f"asked for a value per {match.group(1)}, nothing is grouped"))

    if EXCLUDE.search(question) and not tree.find(exp.Not, exp.NEQ, exp.Except, exp.Is):
        doubts.append(("lost-exclusion", "the question excludes something, the query does not"))

    return doubts


def _filters_on_date(tree: exp.Expression) -> bool:
    clauses = [*tree.find_all(exp.Where), *tree.find_all(exp.Having), *tree.find_all(exp.Join)]
    return any(DATE_COLUMN.search(c.name) for clause in clauses for c in clause.find_all(exp.Column))
