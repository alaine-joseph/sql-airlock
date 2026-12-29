"""Put the airlock between an agent and the database.

    ask = guard(policy, run=lambda sql: conn.execute(sql).fetchall())
    ask("Sales last month", "SELECT ...")    ->  {"status": "ok", "rows": [...]}

`ask` is a plain function with a docstring and type hints, which is all that most agent frameworks need to make it a tool.
The answers tell the model what to do next: fix the query, ask the person, or stop.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .gate import CLARIFY, OPEN, Verdict, inspect
from .policy import Policy

FIXABLE = {"unknown-column", "unparseable", "single-statement", "cartesian-join", "unknown-function", "no-recursion", "dry-run", "too-expensive"}


def explain(verdict: Verdict) -> dict[str, Any]:
    """A refusal in words that a model can act on."""
    reasons = [f.detail for f in verdict.findings]
    if verdict.status == CLARIFY:
        shown = next((f.evidence for f in verdict.findings if f.evidence), None)
        return {"status": "not_run", "reasons": reasons, "next_step": "Fix the query if the reason shows a mistake. If the question itself is unclear, ask the person.",
                **({"example": shown} if shown else {})}
    if all(f.rule in FIXABLE for f in verdict.findings):
        return {"status": "not_run", "reasons": reasons, "next_step": "Correct the query and try again."}
    return {"status": "refused", "reasons": reasons, "next_step": "This is not allowed. Don't try another way. Tell the person."}


def guard(policy: Policy, run: Callable[[str], Iterable], *, conn=None, role: str | None = None, user: dict | None = None,
          second: Callable[[str], str] | None = None, log: Callable[[str, str, Verdict], None] | None = None) -> Callable[[str, str], dict]:
    """A tool that runs a query only if the airlock opens.

    The role and user are fixed here, by your code. The model can't choose them.
    second  writes another query for the same question, best with a different model
    log     receives every question, query and verdict
    """

    def query_database(question: str, sql: str) -> dict:
        """Run one read-only SQL query and return its rows.

        Args:
            question: The person's question, word for word. It is compared with the query.
            sql: One SELECT statement that answers it.
        """
        verdict = inspect(question, sql, policy, conn, role=role, user=user)
        if verdict.status == OPEN and second is not None:  # ask for a second opinion only when it can change something
            verdict = inspect(question, sql, policy, conn, role=role, user=user, second=second(question))
        if log is not None:
            log(question, sql, verdict)
        if verdict.status != OPEN:
            return explain(verdict)
        return {"status": "ok", "sql": verdict.sql, "rows": [list(r) for r in run(verdict.sql)]}

    return query_database


def adk_callback(policy: Policy, question_of: Callable[[Any], str], *, sql_argument: str = "query", conn=None,
                 role_of: Callable[[Any], str | None] = lambda context: None, user_of: Callable[[Any], dict] = lambda context: {}) -> Callable:
    """A `before_tool_callback` for Google's Agent Development Kit, for agents that already have a SQL tool.

    It replaces the query with the checked one, or returns a refusal, which stops the tool. `question_of`, `role_of` and
    `user_of` read from ADK's tool context, for example `lambda c: c.state["question"]`, so the model can't set them.
    Tools without the SQL argument are left alone.
    """

    def before_tool(tool, args: dict, tool_context) -> dict | None:
        if sql_argument not in args:
            return None
        verdict = inspect(question_of(tool_context), args[sql_argument], policy, conn, role=role_of(tool_context), user=user_of(tool_context))
        if verdict.status != OPEN:
            return explain(verdict)
        args[sql_argument] = verdict.sql
        return None

    return before_tool
