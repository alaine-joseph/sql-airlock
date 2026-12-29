"""What will the query cost? An estimate from table sizes, or the database's own answer."""

from __future__ import annotations

import json
import sqlite3

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

GB = 1024**3
COLUMNAR = ("bigquery", "snowflake", "duckdb")


class Rejected(Exception):
    """The database would not plan the query."""


def estimate(tree: exp.Expression, policy) -> float | None:
    """GB read if every table is scanned once per mention. Column stores read only the columns used. Filters are ignored."""
    total = 0.0
    for scope in traverse_scope(tree):
        for alias, source in scope.sources.items():
            if not isinstance(source, exp.Table):
                continue
            key = policy.find([p.name for p in source.parts])
            size = policy.stats.get(key)
            if size is None:
                return None
            used = {c.name.lower() for c in scope.columns if c.table == alias}
            columns = [c for c in policy.schema[key] if policy.dialect not in COLUMNAR or c.lower() in used]
            total += size.rows * sum(size.bytes_per_row.get(c, 8) for c in columns)
    return total / GB


class SqlitePlanner:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def gb(self, sql: str) -> None:
        try:
            self.conn.execute(f"EXPLAIN QUERY PLAN {sql}")
        except sqlite3.Error as err:
            raise Rejected(str(err)) from err


class PostgresPlanner:
    """Uses EXPLAIN, which plans without running. `conn` is a psycopg connection. Tables count with their full size on disk."""

    def __init__(self, conn):
        self.conn = conn

    def gb(self, sql: str) -> float:
        try:
            with self.conn.transaction(), self.conn.cursor() as cur:
                cur.execute("EXPLAIN (VERBOSE, FORMAT JSON) " + sql)
                plan = cur.fetchone()[0]
                plan = json.loads(plan) if isinstance(plan, str) else plan
                total = 0
                for table in _scans(plan[0]["Plan"]):
                    cur.execute("SELECT pg_table_size(%s::regclass)", (table,))
                    total += cur.fetchone()[0]
                return total / GB
        except Exception as err:
            raise Rejected(str(err).splitlines()[0]) from err


def _scans(node: dict):
    if "Relation Name" in node:
        yield ".".join('"' + node[k].replace('"', '""') + '"' for k in ("Schema", "Relation Name") if k in node)
    for child in node.get("Plans", []):
        yield from _scans(child)


class BigQueryPlanner:
    """Uses BigQuery's free dry run. `client` is a google.cloud.bigquery.Client and `job_config` a QueryJobConfig(dry_run=True)."""

    def __init__(self, client, job_config):
        if not getattr(job_config, "dry_run", False):
            raise ValueError("job_config must have dry_run=True, or checking a query would run it")
        self.client, self.job_config = client, job_config

    def gb(self, sql: str) -> float:
        try:
            return self.client.query(sql, job_config=self.job_config).total_bytes_processed / GB
        except Exception as err:
            raise Rejected(str(err).splitlines()[0]) from err


class SnowflakePlanner:
    """Uses EXPLAIN USING JSON. `conn` is a snowflake.connector connection."""

    def __init__(self, conn):
        self.conn = conn

    def gb(self, sql: str) -> float:
        try:
            plan = json.loads(self.conn.cursor().execute("EXPLAIN USING JSON " + sql).fetchone()[0])
            return plan["GlobalStats"]["bytesAssigned"] / GB
        except Exception as err:
            raise Rejected(str(err).splitlines()[0]) from err
