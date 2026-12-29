"""The gate: parse generated SQL, check it against a policy, and return a verdict.

Every check works on the syntax tree, never on the raw string, so comments,
casing and whitespace tricks do not change the outcome.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from .compare import differ
from .contract import check_metrics
from .cost import Rejected, SqlitePlanner, estimate
from .intent import lint_intent
from .policy import Policy, Role

OPEN, CLARIFY, SEALED = "OPEN", "CLARIFY", "SEALED"

# Functions that sqlglot has no type for and that only calculate.
CALCULATES = {
    "sqlite": {"julianday", "unixepoch", "printf", "total"},
    "postgres": {"to_timestamp", "age", "date_bin", "make_date", "similarity", "quote_literal"},
    "bigquery": {"st_area", "st_dwithin", "st_intersects", "st_intersection", "st_geogfromtext", "st_contains", "st_length", "st_union_agg",
                 "st_within", "net.host", "net.reg_domain", "range_bucket"},
    "snowflake": {"to_timestamp", "to_timestamp_ntz", "to_timestamp_ltz", "to_timestamp_tz", "try_to_timestamp", "try_to_timestamp_ntz", "st_area", "st_geogfromwkb",
                  "st_geographyfromwkb", "st_within", "st_dwithin", "st_intersects", "st_contains", "st_union_agg", "try_to_geography"},
    "duckdb": set(),
}
# Functions that sqlglot does have a type for, and that do more than calculate.
REACHES_OUT = tuple(getattr(exp, n) for n in ["AIAgg", "AIClassify", "AIEmbed", "AIForecast", "AIGenerate", "AISimilarity", "AISummarizeAgg", "GenerateBool", "GenerateDouble", "GenerateEmbedding", "GenerateInt", "GenerateTable", "GenerateText", "Generator", "MLForecast", "Predict", "ReadCSV", "ReadParquet", "VectorSearch", "CurrentAccount", "CurrentAccountName", "CurrentAvailableRoles", "CurrentCatalog", "CurrentClient", "CurrentDatabase", "CurrentIpAddress", "CurrentOrganizationName", "CurrentOrganizationUser", "CurrentPath", "CurrentRegion", "CurrentRole", "CurrentRoleType", "CurrentSchema", "CurrentSchemas", "CurrentSecondaryRoles", "CurrentSession", "CurrentStatement", "CurrentTransaction", "CurrentUser", "CurrentUserId", "CurrentVersion", "CurrentWarehouse", "SessionUser", "Seq1", "Seq2", "Seq4", "Seq8", "StarMap"] if hasattr(exp, n))
LONGEST_SERIES = 100_000
WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Into, exp.Merge, exp.Create, exp.Command, exp.Lock)


@dataclass(frozen=True)
class Finding:
    rule: str
    detail: str
    severity: str = SEALED
    evidence: dict | None = field(default=None, compare=False)  # the invented rows that show the problem


@dataclass
class Verdict:
    status: str
    findings: list[Finding] = field(default_factory=list)
    sql: str | None = None  # the rewritten query; only set when status is OPEN
    gb: float | None = None  # estimated data read, when the policy has table sizes
    tested: list[str] = field(default_factory=list)  # the metrics that were checked by experiment


def _sealed(rule: str, detail: str) -> Verdict:
    return Verdict(SEALED, [Finding(rule, detail)])


def inspect(question: str, sql: str, policy: Policy, conn=None, *, role: str | None = None, user: dict | None = None,
            second: str | None = None, today: date | None = None) -> Verdict:
    """Decide whether `sql` may run as the answer to `question`.

    conn    a sqlite3 connection, or a planner from airlock.cost, for a dry run
    role    one of policy.roles. Required if the policy has roles
    user    values for the placeholders in the role's row filters
    second  another query for the same question, best from a different model. A disagreement becomes CLARIFY
    """
    limits = policy.roles.get(role) if role is not None else None if policy.roles else Role()
    if limits is None:
        return _sealed("unknown-role", f"there is no role {role!r}" if role is not None else "this policy has roles and none was given")
    tree, findings = _read(sql, policy, limits)
    if findings:
        return Verdict(SEALED, findings)

    gb = estimate(tree, policy)
    top = min((x for x in (limits.max_gb, policy.max_gb) if x is not None), default=None)
    if conn is None and (problem := _cost_finding(gb, top)):  # a database knows better than the estimate, so it is asked below
        return Verdict(SEALED, [problem], gb=gb)

    doubts, tested, dated = check_metrics(question, tree, policy, today)
    doubts = [Finding(rule, detail, CLARIFY, evidence) for rule, detail, evidence in doubts]
    doubts += [Finding(rule, detail, CLARIFY) for rule, detail in lint_intent(question, tree) if not (dated and rule == "lost-time-window")]
    if second is not None:
        other, problems = _read(second, policy, limits)
        found = None if problems else differ(tree.sql(policy.dialect), other.sql(policy.dialect), policy)
        if problems:
            doubts.append(Finding("second-opinion", f"the second query was sealed: {problems[0].detail}", CLARIFY))
        elif found:
            doubts.append(Finding("second-opinion", found.failed or "two queries for this question give different answers on the rows shown", CLARIFY,
                                  {"rows": found.world, "answer": found.first, "other": found.second}))
    if doubts:
        return Verdict(CLARIFY, doubts, gb=gb, tested=tested)

    try:
        tree = _filter_rows(tree, policy, limits, user or {})
    except ValueError as err:
        return _sealed("row-filter", str(err))
    safe_sql = _cap_rows(tree, min(policy.max_rows, limits.max_rows or policy.max_rows)).sql(dialect=policy.dialect)
    if conn is not None:
        planner = SqlitePlanner(conn) if isinstance(conn, sqlite3.Connection) else conn
        try:
            measured = planner.gb(safe_sql)
        except Rejected as err:
            return _sealed("dry-run", str(err))
        gb = gb if measured is None else measured
        if problem := _cost_finding(gb, top):
            return Verdict(SEALED, [problem], gb=gb)
    return Verdict(OPEN, [], safe_sql, gb, tested)


def _cost_finding(gb: float | None, top: float | None) -> Finding | None:
    if top is None:
        return None
    if gb is None:
        return Finding("unknown-cost", "a table in this query has no size in the policy, so its cost can't be checked")
    return Finding("too-expensive", f"reads about {gb:,.4g} GB, the limit is {top:g} GB") if gb > top else None


def _read(sql: str, policy: Policy, limits: Role) -> tuple[exp.Expression, list[Finding]]:
    """The query with every name resolved, or the reasons to refuse it."""
    nothing = exp.Null()
    try:
        statements = [s for s in sqlglot.parse(sql, read=policy.dialect) if s is not None and not isinstance(s, exp.Semicolon)]
    except (SqlglotError, RecursionError) as err:
        return nothing, [Finding("unparseable", (str(err).splitlines() or ["the query is nested too deeply"])[0])]
    if len(statements) != 1:
        return nothing, [Finding("single-statement", f"expected 1 statement, found {len(statements)}")]
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        return nothing, [Finding("read-only", f"{tree.key.upper()} is not a SELECT")]
    try:
        if findings := _structure_findings(tree, policy):
            return tree, findings
        columns = _resolve_tables(tree, policy)
        # Resolve every column to a table. This expands `*` and exposes invented names.
        tree = qualify(tree, schema=columns, dialect=policy.dialect)
        return tree, _access_findings(tree, policy, limits) + _join_findings(tree, policy)
    except SqlglotError as err:
        return tree, [Finding("unknown-column", str(err).splitlines()[0])]
    except RecursionError:
        return tree, [Finding("unparseable", "the query is nested too deeply")]


def _physical_tables(tree: exp.Expression):
    """Real tables only: a CTE with the same name hides a table."""
    seen = set()
    for scope in traverse_scope(tree):
        for source in scope.sources.values():
            if isinstance(source, exp.Table) and id(source) not in seen:
                seen.add(id(source))
                yield source


def _resolve_tables(tree: exp.Expression, policy: Policy) -> MappingSchema:
    """Write each known table's full name into the query, and return their columns in the form sqlglot wants.

    Databases disagree about upper and lower case, so columns take the spelling that the query's own names have
    after the dialect's rules. The database has the last word, and every check here ignores case."""
    dialect = Dialect.get_or_raise(policy.dialect)

    def spelled(identifier: exp.Identifier, is_table: bool = False) -> str:
        copy = identifier.copy()
        if is_table:
            copy = exp.Table(this=copy).this
        return dialect.normalize_identifier(copy).name

    used = {(name := spelled(c.this)).lower(): name for c in tree.find_all(exp.Column) if isinstance(c.this, exp.Identifier)}
    schema: dict = {}
    for table in list(_physical_tables(tree)):
        key = policy.find([p.name for p in table.parts])
        if key is None:
            continue
        parts, given = key.split("."), len(table.parts)
        for arg, name in zip(("db", "catalog"), reversed(parts[:-1])):
            if not table.args.get(arg) and len(parts) > given:
                table.set(arg, exp.to_identifier(name))
        columns = {used.get(c.lower()) or spelled(exp.to_identifier(c)): kind for c, kind in policy.schema[key].items()}
        if key.endswith("*"):
            columns.setdefault(used.get("_table_suffix", "_TABLE_SUFFIX"), "STRING")
        level, full = schema, [spelled(p, True) for p in table.parts]
        for part in full[:-1]:
            level = level.setdefault(part, {})
        level[full[-1]] = columns
    return MappingSchema(schema, dialect=policy.dialect, normalize=False)


def _structure_findings(tree: exp.Expression, policy: Policy) -> list[Finding]:
    out = []
    # Writes can hide inside CTEs in some dialects, so look at the whole tree.
    for node in tree.find_all(*WRITES):
        out.append(Finding("read-only", f"{node.key.upper()} inside a SELECT"))
    for node in tree.find_all(exp.With):
        if node.args.get("recursive"):
            out.append(Finding("no-recursion", "recursive CTEs can run forever"))
    # sqlglot types the functions it knows. Anything else is refused, which covers
    # load_extension, readfile, pg_sleep and whatever is added next year.
    allowed = CALCULATES[policy.dialect] | {f.lower() for f in policy.functions}
    for node in tree.find_all(exp.Anonymous, exp.AnonymousAggFunc):
        parent = node.parent
        name = f"{parent.this.sql()}.{node.name}" if isinstance(parent, exp.Dot) and parent.expression is node else node.name
        if name.lower() not in allowed:
            out.append(Finding("unknown-function", f"{name}() is not a recognised function"))
    for node in tree.find_all(*REACHES_OUT):
        if node.key.lower() not in allowed:
            out.append(Finding("unknown-function", f"{node.key.upper()} does more than calculate"))
    for node in tree.find_all(exp.GenerateSeries, exp.ExplodingGenerateSeries):
        ends = [node.args.get(a) for a in ("start", "end")]
        if all(isinstance(e, exp.Literal) and e.is_int for e in ends) and abs(int(ends[1].this) - int(ends[0].this)) > LONGEST_SERIES:
            out.append(Finding("too-expensive", f"{node.sql(policy.dialect)} makes more than {LONGEST_SERIES:,} rows"))
    for node in tree.find_all(exp.Parameter, exp.Placeholder, exp.SessionParameter):
        out.append(Finding("placeholder", f"{node.sql(policy.dialect)} hides which column or value is meant"))
    for table in tree.find_all(exp.Table):
        alias = table.args.get("alias")
        if alias and alias.args.get("columns") and isinstance(table.this, exp.Identifier):
            out.append(Finding("renamed-columns", f"{table.sql(policy.dialect)} gives a table's columns new names"))
        if isinstance(table.this, exp.Func) and not isinstance(table.this, exp.Anonymous) or table.args.get("changes") or table.args.get("rows_from") or not isinstance(table.this, (exp.Identifier, exp.Anonymous)):
            out.append(Finding("table-allowlist", f"{table.sql(policy.dialect)} is not a plain table"))
    return out


def _join_findings(tree: exp.Expression, policy: Policy) -> list[Finding]:
    """Runs after every column has its table, so `ON id = customer_id` is understood."""
    out = []
    for select in tree.find_all(exp.Select):
        joins = select.args.get("joins") or []
        # Comma joins put their condition in WHERE, so count comparisons between two columns there.
        where = select.args.get("where")
        links = sum(_links_columns(c) for c in where.find_all(exp.Predicate, exp.Func)) if where else 0
        for join in joins:
            on = join.args.get("on")
            if join.args.get("using") or (on and any(map(_links_columns, on.find_all(exp.Predicate, exp.Func)))):
                continue
            if _is_nested(join.this) or _one_row(join.this, tree):
                continue  # a row's own array or a single row can't multiply the result
            if links > 0:
                links -= 1
                continue
            out.append(Finding("cartesian-join", f"no join condition for {join.this.sql(policy.dialect)}"))
    return out


def _links_columns(predicate: exp.Expression) -> bool:
    """True for `a.x = b.y` or `ST_WITHIN(a.x, b.y)`, false for `1 = 1` or `a.x = 5`."""
    return not isinstance(predicate, exp.Exists) and len({c.table for c in predicate.find_all(exp.Column)}) > 1


def _is_nested(source: exp.Expression) -> bool:
    """UNNEST(orders.items) or LATERAL FLATTEN(...): the rows come from a column."""
    return isinstance(source, (exp.Unnest, exp.Lateral)) and source.find(exp.Column) is not None


def _one_row(source: exp.Expression, tree: exp.Expression) -> bool:
    """A subquery or CTE that always returns one row: an aggregate without GROUP BY, or LIMIT 1."""
    query = source.this if isinstance(source, exp.Subquery) else None
    if isinstance(source, exp.Table) and not source.args.get("db"):
        query = next((c.this for c in tree.find_all(exp.CTE) if c.alias.lower() == source.name.lower()), None)
    if not isinstance(query, exp.Select):
        return False
    limit = query.args.get("limit")
    if isinstance(limit, exp.Limit) and limit.expression.name == "1" or not query.args.get("from_"):
        return True
    return not query.args.get("group") and all(
        e.find(exp.AggFunc) and not e.find(exp.Window) or not e.find(exp.Column) for e in query.expressions) and any(
        e.find(exp.AggFunc) for e in query.expressions)


def _access_findings(tree: exp.Expression, policy: Policy, limits: Role) -> list[Finding]:
    blocked = {c.lower() for c in policy.blocked_columns | limits.blocked_columns}
    mine = None if limits.tables is None else {t.lower() for t in limits.tables}
    out: dict[tuple[str, str], Finding] = {}
    # `SELECT c FROM customers c` returns the whole row, restricted columns included.
    rows = {t.alias_or_name.lower() for t in _physical_tables(tree)}
    for node in tree.find_all(exp.TableColumn, exp.Star):
        whole = node.name.lower() in rows if isinstance(node, exp.TableColumn) else not isinstance(node.parent_select or node, exp.Star) and not node.find_ancestor(exp.Count)
        if whole:
            out["row", node.sql()] = Finding("whole-row", "name the columns you need: a whole row includes the restricted ones")
    for scope in traverse_scope(tree):
        sources = {k.lower(): v for k, v in scope.sources.items()}
        for source in sources.values():
            if isinstance(source, exp.Table):
                key = policy.find([p.name for p in source.parts])
                if key is None or len(source.parts) != len(key.split(".")) or mine is not None and key.lower() not in mine:
                    name = ".".join(p.name for p in source.parts)
                    out["table", name] = Finding("table-allowlist", f"{name} is not on the allowlist")
        for column in scope.columns:
            source = sources.get(column.table.lower())
            if isinstance(source, exp.Table):
                key = policy.find([p.name for p in source.parts])
                full = f"{key}.{column.name}".lower()
                if full in blocked:
                    out["column", full] = Finding("blocked-column", f"{full} is restricted")
    if any(kind == "table" for kind, _ in out):
        out = {k: v for k, v in out.items() if k[0] != "row"}  # the table is the reason
    return list(out.values())


def _filter_rows(tree: exp.Query, policy: Policy, limits: Role, user: dict) -> exp.Query:
    """Replace each filtered table by `(SELECT * FROM table WHERE filter)`, so nothing in the query can go around it."""
    if not limits.row_filters:
        return tree
    filters = {k.lower(): v for k, v in limits.row_filters.items()}
    for table in list(_physical_tables(tree)):
        text = filters.get((policy.find([p.name for p in table.parts]) or "").lower())
        if text is None:
            continue
        if any(table.args.get(a) for a in ("pivots", "sample", "joins", "laterals", "when", "version")):
            raise ValueError(f"can't limit the rows of {table.name} in this form")
        condition = sqlglot.parse_one(text, read=policy.dialect, into=exp.Condition)
        for hole in list(condition.find_all(exp.Placeholder)):
            if hole.name not in user:
                raise ValueError(f"the row filter on {table.name} needs a value for {hole.name!r}")
            hole.replace(exp.convert(user[hole.name]))
        bare = table.copy()
        bare.set("alias", None)
        table.replace(exp.select("*").from_(bare).where(condition).subquery(table.alias_or_name))
    return tree


def _cap_rows(tree: exp.Query, max_rows: int) -> exp.Query:
    limit = tree.args.get("limit")
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if isinstance(value, exp.Literal) and value.is_int and int(value.this) <= max_rows:
        return tree
    return tree.limit(max_rows)
