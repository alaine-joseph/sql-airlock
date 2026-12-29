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
AVERAGE_COLUMN = re.compile(r"av(era)?ge?|mean", re.IGNORECASE)
DATE_COLUMN = re.compile(r"(date|_at|_on|month|year|day|time|season|period|_table_suffix)", re.IGNORECASE)


def lint_intent(question: str, tree: exp.Expression) -> list[tuple[str, str]]:
    doubts = []

    if TIME.search(question) and TIME_WORD.search(question) and not (_filters_on_date(tree) or _names_the_year(question, tree)):
        doubts.append(("lost-time-window", "the question names a period but no date is filtered"))

    if match := TOP_N.search(question):
        wanted, limit = int(match.group(1)), tree.args.get("limit")
        got = limit.expression.name if limit else None
        if got != str(wanted) and not any(x.this == str(wanted) for x in tree.find_all(exp.Literal)):  # ROW_NUMBER() <= 3
            doubts.append(("lost-top-n", f"asked for {wanted} rows, query returns {got or 'all'}"))
        elif got == str(wanted) and not tree.args.get("order"):
            doubts.append(("unordered-top-n", "LIMIT without ORDER BY picks arbitrary rows"))

    if AVERAGE.search(question) and not (tree.find(exp.Avg, exp.Div) or _uses_column(tree, AVERAGE_COLUMN)):
        doubts.append(("lost-average", "the question asks for an average, none is computed"))

    if (match := GROUPED.search(question)) and tree.find(exp.AggFunc) and not tree.find(exp.Group, exp.Window, exp.Div, exp.Avg):
        doubts.append(("lost-grouping", f"asked for a value per {match.group(1)}, nothing is grouped"))

    if EXCLUDE.search(question) and not tree.find(exp.Not, exp.NEQ, exp.Except, exp.Is):
        doubts.append(("lost-exclusion", "the question excludes something, the query does not"))

    return doubts


def _filters_on_date(tree: exp.Expression) -> bool:
    """Or shows a value for each period, which answers "compared to last month"."""
    for select in tree.find_all(exp.Select):
        if select.args.get("group") and any(DATE_COLUMN.search(c.name) for e in select.expressions if not e.find(exp.AggFunc) for c in e.find_all(exp.Column)):
            return True
    clauses = [*tree.find_all(exp.Where), *tree.find_all(exp.Having), *tree.find_all(exp.Join)]
    return any(DATE_COLUMN.search(c.name) for clause in clauses for c in clause.find_all(exp.Column))


def _names_the_year(question: str, tree: exp.Expression) -> bool:
    """`SUM(CASE WHEN year = 2019 ...)` uses the period without filtering on it."""
    years = re.findall(r"\b(?:19|20)\d\d\b", question)
    text = " ".join([*(x.this for x in tree.find_all(exp.Literal)), *(t.name for t in tree.find_all(exp.Table))])
    return bool(years) and all(y in text for y in years)


def _uses_column(tree: exp.Expression, pattern: re.Pattern) -> bool:
    return any(pattern.search(c.name) for c in tree.find_all(exp.Column))
