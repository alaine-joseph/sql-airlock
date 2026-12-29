"""The browser page about wrong answers. It runs the same package as everything else."""

import json
from datetime import date

from airlock import Metric, Policy, inspect

TODAY = date.today()
YEAR = TODAY.year if TODAY.month > 1 else TODAY.year - 1
MONTH = f"{YEAR}-{TODAY.month - 1 or 12:02}"
POLICY = Policy(
    {"customers": {"id": "INT", "name": "TEXT", "country": "TEXT"},
     "orders": {"id": "INT", "customer_id": "INT", "status": "TEXT", "total": "REAL", "ordered_at": "TEXT"}},
    examples={"orders.status": ["paid", "refunded", "cancelled"], "customers.country": ["DE", "IN"]},
    metrics={
        "sales": Metric("orders", ("sales",), "status = 'paid'", "ordered_at", means="paid orders only"),
        "buyers": Metric("orders", ("buyers",), "status = 'paid'", "ordered_at", "customer_id", "people with a paid order, each counted once"),
    },
)
TASKS = [
    ("What were our total sales last month?", "Sales means paid orders only.",
     f"SELECT SUM(total)\nFROM orders\nWHERE status = 'paid'\n  AND strftime('%m', ordered_at) = '{MONTH[5:]}'"),
    ("What are our sales per country?", "Sales means paid orders only.",
     "SELECT c.country, SUM(o.total) AS sales\nFROM orders o\nJOIN customers c ON c.id = o.customer_id\nGROUP BY c.country"),
    ("How many buyers do we have?", "A buyer has at least one paid order, and counts once.", "SELECT COUNT(customer_id)\nFROM orders\nWHERE status = 'paid'"),
]


def tasks() -> str:
    return json.dumps(TASKS)


def check(task: int, sql: str) -> str:
    verdict = inspect(TASKS[task][0], sql, POLICY)
    return json.dumps({"status": verdict.status, "findings": [{"rule": f.rule, "detail": f.detail, "proof": f.evidence} for f in verdict.findings]})
