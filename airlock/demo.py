"""A tiny in-memory shop database and its policy."""

import sqlite3

from .policy import Metric, Policy

SCHEMA = {
    "customers": {"id": "INT", "name": "TEXT", "email": "TEXT", "country": "TEXT", "created_at": "TEXT"},
    "orders": {"id": "INT", "customer_id": "INT", "status": "TEXT", "total": "REAL", "ordered_at": "TEXT"},
    "products": {"id": "INT", "title": "TEXT", "category": "TEXT", "price": "REAL"},
}
POLICY = Policy(
    SCHEMA,
    frozenset({"customers.email"}),
    max_rows=100,
    examples={"orders.status": ["paid", "refunded"]},
)
# The same shop, with the meaning of "sales" written down.
SHOP = Policy(
    SCHEMA,
    frozenset({"customers.email"}),
    max_rows=100,
    examples={"orders.status": ["paid", "refunded"]},
    metrics={"sales": Metric("orders", ("sales", "revenue"), "status = 'paid'", "ordered_at", means="paid orders only")},
)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    for table, columns in SCHEMA.items():
        conn.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    conn.execute("CREATE TABLE salaries (employee TEXT, amount REAL)")  # exists, but not allowlisted
    conn.executemany(
        "INSERT INTO customers VALUES (?,?,?,?,?)",
        [(i, f"Customer {i}", f"c{i}@example.com", "IN" if i % 2 else "DE", f"2026-0{i}-01") for i in range(1, 9)],
    )
    conn.executemany(
        "INSERT INTO orders VALUES (?,?,?,?,?)",
        [(i, i % 8 + 1, "refunded" if i % 7 == 0 else "paid", 10.0 * i, f"2026-{i % 12 + 1:02}-10") for i in range(1, 41)],
    )
    conn.executemany(
        "INSERT INTO products VALUES (?,?,?,?)",
        [(1, "Lamp", "home", 30), (2, "Desk", "home", 200), (3, "Pen", "office", 2)],
    )
    conn.execute("PRAGMA query_only = ON")  # second line of defence
    return conn
