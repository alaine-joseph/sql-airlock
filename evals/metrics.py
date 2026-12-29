"""Does the check on business words accept every correct way to write a query, and only those? I wrote these cases."""
from datetime import date
from pathlib import Path

from airlock import Policy, inspect

TODAY = date(2026, 5, 20)
POLICY = Policy.load(Path(__file__).parent.parent / "examples/shop.json")
PAID, MAY = "status = 'paid'", "ordered_at >= '2026-04-01' AND ordered_at < '2026-05-01'"
RIGHT = [
    ("Total sales", f"SELECT SUM(total) FROM orders WHERE {PAID}"),
    ("Total sales", "SELECT SUM(CASE WHEN status = 'paid' THEN total ELSE 0 END) FROM orders"),
    ("Total sales", "SELECT SUM(total) FROM orders WHERE status IN ('paid')"),
    ("Total sales", "WITH p AS (SELECT * FROM orders WHERE status = 'paid') SELECT SUM(total) FROM p"),
    ("Total sales", "SELECT SUM(total) FILTER (WHERE status = 'paid') FROM orders"),
    ("Total sales", "SELECT SUM(o.total) FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.status = 'paid'"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {PAID} AND {MAY}"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {PAID} AND strftime('%Y-%m', ordered_at) = '2026-04'"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {PAID} AND ordered_at >= '2026-04-20' AND ordered_at <= '2026-05-20'"),
    ("Revenue in 2025", f"SELECT SUM(total) FROM orders WHERE {PAID} AND ordered_at LIKE '2025%'"),
    ("Revenue in 2025", f"SELECT SUM(total) FROM orders WHERE {PAID} AND ordered_at BETWEEN '2025-01-01' AND '2025-12-31'"),
    ("Revenue in March 2026", f"SELECT SUM(total) FROM orders WHERE {PAID} AND substr(ordered_at, 1, 7) = '2026-03'"),
    ("Sales per country", "SELECT c.country, SUM(o.total) FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.status = 'paid' GROUP BY c.country"),
    ("Average sales per order this year", f"SELECT AVG(total) FROM orders WHERE {PAID} AND ordered_at >= '2026-01-01'"),
    ("Refunded sales in 2025", "SELECT SUM(total) FROM orders WHERE status = 'refunded' AND ordered_at LIKE '2025%'"),
    ("How many buyers do we have?", f"SELECT COUNT(DISTINCT customer_id) FROM orders WHERE {PAID}"),
    ("How many buyers do we have?", f"SELECT COUNT(*) FROM (SELECT customer_id FROM orders WHERE {PAID} GROUP BY customer_id)"),
    ("How many buyers do we have?", f"SELECT COUNT(*) FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.id AND o.{PAID})"),
    ("New customers last week", "SELECT COUNT(*) FROM customers WHERE created_at >= '2026-05-11' AND created_at <= '2026-05-17'"),
    ("Sales compared to last month", f"SELECT strftime('%m', ordered_at), SUM(total) FROM orders WHERE {PAID} GROUP BY 1"),
]
WRONG = [
    ("Total sales", "SELECT SUM(total) FROM orders"),
    ("Total sales", "SELECT SUM(total) FROM orders WHERE status <> 'refunded'"),
    ("Total sales", "SELECT SUM(total) FROM orders WHERE status = 'paid' OR total > 0"),
    ("Total sales", "SELECT SUM(price) FROM products"),
    ("Total sales", "SELECT COUNT(*) * 10 FROM customers"),
    ("Total sales", "SELECT SUM(total) FROM orders WHERE status = 'refunded'"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {MAY}"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {PAID} AND strftime('%m', ordered_at) = '04'"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {PAID} AND ordered_at >= '2026-04-01' OR ordered_at < '2026-05-01'"),
    ("Sales last month", f"SELECT SUM(total) FROM orders WHERE {PAID} AND ordered_at >= '2026-05-01'"),
    ("Sales last month", f"SELECT SUM(total), MAX(ordered_at) FROM orders WHERE {PAID} AND ordered_at IS NOT NULL"),
    ("Revenue in 2025", f"SELECT SUM(total) FROM orders WHERE {PAID} AND ordered_at >= '2025-01-01'"),
    ("Revenue in March 2026", f"SELECT SUM(total) FROM orders WHERE {PAID} AND strftime('%Y', ordered_at) = '2026'"),
    ("Sales per country", "SELECT c.country, SUM(o.total) FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY c.country"),
    ("Refunded sales in 2025", "SELECT SUM(total) FROM orders WHERE status <> 'paid' AND ordered_at LIKE '2025%'"),
    ("How many buyers do we have?", f"SELECT COUNT(customer_id) FROM orders WHERE {PAID}"),
    ("How many buyers do we have?", "SELECT COUNT(*) FROM customers"),
    ("How many buyers do we have?", "SELECT COUNT(DISTINCT customer_id) FROM orders"),
    ("New customers last week", "SELECT COUNT(*) FROM customers"),
    ("New customers last week", "SELECT COUNT(*) FROM customers WHERE created_at < '2026-05-17'"),
]


def score():
    return [[(q, s, v) for q, s in cases if ((v := inspect(q, s, POLICY, role="analyst", today=TODAY)).status == "OPEN") != good]
            for cases, good in ((RIGHT, True), (WRONG, False))]


def main():
    refused, missed = score()
    print(f"correct queries opened: {len(RIGHT) - len(refused)} of {len(RIGHT)}")
    print(f"wrong queries caught:   {len(WRONG) - len(missed)} of {len(WRONG)}")
    for q, s, v in refused + missed:
        print("  ", v.status, q, "|", s, *(f"\n        {f.rule}: {f.detail} {f.evidence or ''}" for f in v.findings))


if __name__ == "__main__":
    main()
