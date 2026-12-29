"""The gate: parse generated SQL, check it against a policy, and return a verdict.

Every check works on the syntax tree, never on the raw string, so comments,
casing and whitespace tricks do not change the outcome.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from .intent import lint_intent

OPEN, CLARIFY, SEALED = "OPEN", "CLARIFY", "SEALED"


@dataclass(frozen=True)
class Policy:
    schema: dict[str, dict[str, str]]
    blocked_columns: frozenset[str] = frozenset()  # "table.column"
    max_rows: int = 1000
    dialect: str = "sqlite"


@dataclass(frozen=True)
class Finding:
    rule: str
    detail: str
    severity: str = SEALED


@dataclass
class Verdict:
    status: str
    findings: list[Finding] = field(default_factory=list)
    sql: str | None = None  # the rewritten query; only set when status is OPEN


def _sealed(rule: str, detail: str) -> Verdict:
    return Verdict(SEALED, [Finding(rule, detail)])


def inspect(
    question: str, sql: str, policy: Policy, conn: sqlite3.Connection | None = None
) -> Verdict:
    """Decide whether `sql` may run as the answer to `question`."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=policy.dialect) if s is not None]
    except SqlglotError as err:
        return _sealed("unparseable", str(err).splitlines()[0])

    if len(statements) != 1:
        return _sealed("single-statement", f"expected 1 statement, found {len(statements)}")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        return _sealed("read-only", f"{tree.key.upper()} is not a SELECT")

    findings = _structure_findings(tree)
    if findings:
        return Verdict(SEALED, findings)

    # Resolve every column to a table. This expands `*` and exposes invented names.
    try:
        tree = qualify(tree, schema=policy.schema, dialect=policy.dialect)
    except SqlglotError as err:
        return _sealed("unknown-column", str(err).splitlines()[0])

    findings = _access_findings(tree, policy)
    if findings:
        return Verdict(SEALED, findings)

    doubts = [Finding(rule, detail, CLARIFY) for rule, detail in lint_intent(question, tree)]
    if doubts:
        return Verdict(CLARIFY, doubts)

    safe_sql = _cap_rows(tree, policy.max_rows).sql(dialect=policy.dialect)
    if conn is not None:
        try:
            conn.execute(f"EXPLAIN QUERY PLAN {safe_sql}")
        except sqlite3.Error as err:
            return _sealed("dry-run", str(err))
    return Verdict(OPEN, [], safe_sql)


def _structure_findings(tree: exp.Expression) -> list[Finding]:
    out = []
    # Writes can hide inside CTEs in some dialects, so look at the whole tree.
    for node in tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Into):
        out.append(Finding("read-only", f"{node.key.upper()} inside a SELECT"))
    for node in tree.find_all(exp.With):
        if node.args.get("recursive"):
            out.append(Finding("no-recursion", "recursive CTEs can run forever"))
    # sqlglot types the functions it knows. Anything else is refused, which covers
    # load_extension, readfile, pg_sleep and whatever is added next year.
    for node in tree.find_all(exp.Anonymous):
        out.append(Finding("unknown-function", f"{node.name}() is not a recognised function"))
    for select in tree.find_all(exp.Select):
        joins = select.args.get("joins") or []
        # Comma joins put their condition in WHERE, so count comparisons between two columns there.
        where = select.args.get("where")
        links = sum(_links_columns(c) for c in where.find_all(exp.Predicate)) if where else 0
        for join in joins:
            on = join.args.get("on")
            if join.args.get("using") or (on and any(map(_links_columns, on.find_all(exp.Predicate)))):
                continue
            if links > 0:
                links -= 1
                continue
            out.append(Finding("cartesian-join", f"no join condition for {join.this.sql()}"))
    return out


def _links_columns(predicate: exp.Expression) -> bool:
    """True for `a.x = b.y`, false for `1 = 1` or `a.x = 5`."""
    return isinstance(predicate, exp.Binary) and len({c.table for c in predicate.find_all(exp.Column)}) > 1


def _access_findings(tree: exp.Expression, policy: Policy) -> list[Finding]:
    tables = {t.lower() for t in policy.schema}
    blocked = {c.lower() for c in policy.blocked_columns}
    out: dict[tuple[str, str], Finding] = {}
    for scope in traverse_scope(tree):
        sources = {k.lower(): v for k, v in scope.sources.items()}
        for source in sources.values():
            if isinstance(source, exp.Table) and (
                source.name.lower() not in tables or source.db or source.catalog
            ):
                name = source.sql()
                out["table", name] = Finding("table-allowlist", f"{name} is not on the allowlist")
        for column in scope.columns:
            source = sources.get(column.table.lower())
            if isinstance(source, exp.Table):
                full = f"{source.name}.{column.name}".lower()
                if full in blocked:
                    out["column", full] = Finding("blocked-column", f"{full} is restricted")
    return list(out.values())


def _cap_rows(tree: exp.Query, max_rows: int) -> exp.Query:
    limit = tree.args.get("limit")
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if isinstance(value, exp.Literal) and value.is_int and int(value.this) <= max_rows:
        return tree
    return tree.limit(max_rows)
