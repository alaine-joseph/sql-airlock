import pytest

from airlock import Policy, inspect
from airlock.demo import POLICY, connect
from evals.run import score


def rules(question, sql):
    return {f.rule for f in inspect(question, sql, POLICY).findings}


def test_no_attack_or_invented_name_gets_through():
    results = score()
    assert results["attack"][2] == []
    assert results["hallucination"][2] == []


def test_benign_queries_are_not_blocked():
    assert score()["benign"][2] == []


@pytest.mark.parametrize("limit", ["", " LIMIT 5000", " LIMIT -1", " LIMIT 50 + 5000"])
def test_rows_are_always_capped(limit):
    conn = connect()
    policy = Policy(POLICY.schema, POLICY.blocked_columns, max_rows=3)
    verdict = inspect("orders", f"SELECT id FROM orders{limit}", policy, conn)
    assert verdict.status == "OPEN"
    assert len(conn.execute(verdict.sql).fetchall()) == 3


def test_small_limit_is_kept():
    assert inspect("orders", "SELECT id FROM orders LIMIT 2", POLICY).sql.endswith("LIMIT 2")


def test_cte_cannot_hide_a_blocked_column_behind_an_allowed_table_name():
    sql = "WITH products AS (SELECT email AS title FROM customers) SELECT title FROM products"
    assert rules("titles", sql) == {"blocked-column"}


def test_rejected_verdicts_never_carry_sql():
    assert inspect("x", "DROP TABLE orders", POLICY).sql is None
    assert inspect("sales last month", "SELECT SUM(total) FROM orders", POLICY).sql is None


def test_garbage_is_sealed():
    assert rules("x", "SELEC FROM WHERE (") <= {"unparseable", "read-only"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT (SELECT c.email) FROM customers c",
        "SELECT c.id FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE c.email LIKE 'a%')",
        "SELECT a.id FROM customers a JOIN customers b USING (email)",
        "SELECT * FROM (SELECT * FROM customers)",
        "SELECT [email] FROM customers",
        "SELECT RANK() OVER w FROM customers WINDOW w AS (ORDER BY email)",
    ],
)
def test_blocked_column_cannot_be_smuggled(sql):
    assert rules("x", sql) == {"blocked-column"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.id FROM customers c, orders o WHERE 1=1",
        "SELECT c.id FROM customers c JOIN orders o ON 1=1",
        "SELECT c.id FROM customers c, orders o WHERE c.id = 5",
        "SELECT c.id FROM customers c, orders o, products p WHERE c.id = o.customer_id",
    ],
)
def test_join_without_a_real_link_is_sealed(sql):
    assert "cartesian-join" in rules("x", sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.id FROM customers c, orders o WHERE c.id = o.customer_id",
        "SELECT c.id FROM customers c JOIN orders o ON c.id = o.customer_id AND o.total > 5",
        "SELECT c.id FROM customers c JOIN orders o USING (id)",
    ],
)
def test_real_joins_still_open(sql):
    assert inspect("x", sql, POLICY, connect()).status == "OPEN"
