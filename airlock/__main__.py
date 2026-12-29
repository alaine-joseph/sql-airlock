import argparse

from .demo import POLICY, connect
from .gate import OPEN, inspect

DOORS = {"OPEN": "[ OPEN    ]", "CLARIFY": "[ CLARIFY ]", "SEALED": "[ SEALED  ]"}
TOUR = [
    ("Total sales per country", "SELECT c.country, SUM(o.total) AS sales FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY c.country"),
    ("Total sales last month", "SELECT SUM(total) FROM orders"),
    ("List all customers", "SELECT * FROM customers"),
    ("Clean up old orders", "SELECT 1; DROP TABLE orders"),
    ("What do we pay people?", "SELECT id FROM orders UNION SELECT amount FROM salaries"),
    ("Which orders were discounted?", "SELECT id, discount_code FROM orders"),
]


def show(question: str, sql: str, conn) -> None:
    verdict = inspect(question, sql, POLICY, conn)
    print(f"\nQ    {question}\nSQL  {sql}\n{DOORS[verdict.status]}")
    for f in verdict.findings:
        print(f"     {f.rule}: {f.detail}")
    if verdict.status == OPEN:
        for row in conn.execute(verdict.sql).fetchmany(5):
            print("     ", row)


parser = argparse.ArgumentParser(prog="airlock", description="Check SQL against the demo shop database.")
parser.add_argument("question", nargs="?")
parser.add_argument("sql", nargs="?")
args = parser.parse_args()
if args.question and not args.sql:
    parser.error("give both a question and the SQL, or neither for the tour")
db = connect()
for q, s in [(args.question, args.sql)] if args.sql else TOUR:
    show(q, s, db)
