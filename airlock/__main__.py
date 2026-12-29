import argparse
import sys

from .demo import SHOP, connect
from .gate import OPEN, inspect
from .policy import Policy

DOORS = {"OPEN": "[ OPEN    ]", "CLARIFY": "[ CLARIFY ]", "SEALED": "[ SEALED  ]"}
TOUR = [
    ("Total sales per country", ("SELECT c.country, SUM(o.total) AS sales FROM orders o JOIN customers c ON c.id = o.customer_id "
                                "WHERE o.status = 'paid' GROUP BY c.country")),
    ("Total sales last month", "SELECT SUM(total) FROM orders WHERE status = 'paid'"),
    ("Total sales in 2025", "SELECT SUM(total) FROM orders WHERE ordered_at LIKE '2025%'"),
    ("List all customers", "SELECT * FROM customers"),
    ("Clean up old orders", "SELECT 1; DROP TABLE orders"),
    ("What do we pay people?", "SELECT id FROM orders UNION SELECT amount FROM salaries"),
    ("Which orders were discounted?", "SELECT id, discount_code FROM orders"),
]


def show(question: str, sql: str, policy: Policy, conn, **more) -> str:
    verdict = inspect(question, sql, policy, conn, **more)
    print(f"\nQ    {question}\nSQL  {sql}\n{DOORS[verdict.status]}" + (f"  reads about {verdict.gb:,.1f} GB" if verdict.gb is not None else ""))
    for f in verdict.findings:
        print(f"     {f.rule}: {f.detail}")
        if f.evidence and "columns" in f.evidence:
            for row in f.evidence["rows"]:
                print("       row    ", ", ".join(f"{c}={v}" for c, v in zip(f.evidence["columns"], row)))
        elif f.evidence:
            for table, rows in f.evidence["rows"].items():
                for row in rows:
                    print(f"       {table}: ", ", ".join(f"{c}={v}" for c, v in zip(policy.schema.get(table, ()), row)))
        if f.evidence:
            print(f"       answer  {f.evidence['answer']}  or  {f.evidence['other']}")
    if verdict.status == OPEN and conn is not None:
        for row in conn.execute(verdict.sql).fetchmany(5):
            print("     ", row)
    elif verdict.status == OPEN:
        print(f"     {verdict.sql}")
    return verdict.status


def main() -> int:
    p = argparse.ArgumentParser(prog="airlock", description="Check SQL against the demo shop, or against your own policy.")
    p.add_argument("question", nargs="?")
    p.add_argument("sql", nargs="?")
    p.add_argument("--policy", help="a JSON file, like examples/shop.json. The query is checked and not run")
    p.add_argument("--role")
    p.add_argument("--user", action="append", default=[], metavar="NAME=VALUE", help="a value for the role's row filters")
    p.add_argument("--second", help="another query for the same question, to compare with")
    a = p.parse_args()
    if not a.sql:
        if a.question or a.policy:
            p.error("give a question and the SQL, or nothing for the tour")
        db = connect()
        for question, sql in TOUR:
            show(question, sql, SHOP, db)
        return 0
    policy = Policy.load(a.policy) if a.policy else SHOP
    status = show(a.question, a.sql, policy, None if a.policy else connect(), role=a.role, user=dict(x.split("=", 1) for x in a.user), second=a.second)
    return 0 if status == OPEN else 1


if __name__ == "__main__":
    sys.exit(main())
