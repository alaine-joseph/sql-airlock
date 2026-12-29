"""The airlock as an MCP server, for Claude Code, Cursor and other clients: python -m airlock.mcp_server policy.json shop.db

Needs: pip install "sql-airlock[mcp]". It serves one SQLite file, opened read-only. For other databases, write the same few
lines around `guard` with your own connection.
"""

from __future__ import annotations

import argparse
import sqlite3
import threading
from pathlib import Path

from .agent import guard
from .policy import Policy


def read_only(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)


def timed(conn: sqlite3.Connection, seconds: float):
    """Run a query, and interrupt it if it takes too long."""

    def run(sql: str) -> list[tuple]:
        timer = threading.Timer(seconds, conn.interrupt)
        timer.start()
        try:
            return conn.execute(sql).fetchall()
        finally:
            timer.cancel()

    return run


def tools(policy: Policy, conn: sqlite3.Connection, role: str | None = None, user: dict | None = None, seconds: float = 10):
    limits = policy.roles.get(role) if role else None

    def describe_database() -> dict:
        """List the tables, columns and business definitions. Call this before writing a query."""
        hidden = policy.blocked_columns | (limits.blocked_columns if limits else frozenset())
        seen = [t for t in policy.schema if not limits or limits.tables is None or t in limits.tables]
        return {"dialect": policy.dialect,
                "tables": {t: {c: k for c, k in policy.schema[t].items() if f"{t}.{c}" not in hidden} for t in seen},
                "definitions": {n: {"words": list(m.words), "table": m.table, "means": m.means or m.where} for n, m in policy.metrics.items() if m.table in seen}}

    return describe_database, guard(policy, timed(conn, seconds), conn=conn, role=role, user=user)


def main() -> None:
    p = argparse.ArgumentParser(prog="airlock.mcp_server", description=__doc__.splitlines()[0])
    p.add_argument("policy", type=Path)
    p.add_argument("database")
    p.add_argument("--role")
    p.add_argument("--user", action="append", default=[], metavar="NAME=VALUE", help="a value for the role's row filters")
    a = p.parse_args()
    try:
        from mcp.server import MCPServer as Server
    except ImportError:
        from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x
    server = Server("sql-airlock")
    for tool in tools(Policy.load(a.policy), read_only(a.database), a.role, dict(x.split("=", 1) for x in a.user)):
        server.tool()(tool)
    server.run()


if __name__ == "__main__":
    main()
