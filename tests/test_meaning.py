import json
from datetime import date
from pathlib import Path

import pytest

from airlock import Metric, Policy, Role, Stats, differ, inspect
from airlock.contract import mentioned_metrics, period
from airlock.demo import POLICY, connect
from airlock.intent import lint_intent
from evals.metrics import POLICY as SHOP
from evals.metrics import RIGHT, TODAY, WRONG

SHOP_FILE = Path(__file__).parent.parent / "examples/shop.json"


def ask(question, sql, **more):
    return inspect(question, sql, SHOP, role="analyst", today=TODAY, **more)


@pytest.mark.parametrize("question,sql", RIGHT)
def test_every_correct_way_to_write_it_opens(question, sql):
    verdict = ask(question, sql)
    assert verdict.status == "OPEN", verdict.findings
    assert verdict.tested


@pytest.mark.parametrize("question,sql", WRONG)
def test_a_query_that_breaks_the_definition_is_questioned(question, sql):
    assert ask(question, sql).status == "CLARIFY"


def test_the_evidence_is_a_row_that_should_not_matter():
    verdict = ask("Sales last month", "SELECT SUM(total) FROM orders WHERE status = 'paid' AND strftime('%m', ordered_at) = '04'")
    proof = verdict.findings[0].evidence
    row = dict(zip(proof["columns"], proof["rows"][0]))
    assert row["ordered_at"][5:7] == "04" and row["ordered_at"][:4] != "2026" and proof["answer"] != proof["other"]


def test_the_check_is_repeatable():
    assert ask("Total sales", "SELECT SUM(total) FROM orders") == ask("Total sales", "SELECT SUM(total) FROM orders")


def test_the_longest_name_wins():
    assert mentioned_metrics("Refunded sales in 2025", SHOP.metrics) == ["refunds"]
    assert mentioned_metrics("Sales and refunds", SHOP.metrics) == ["sales", "refunds"]
    assert mentioned_metrics("Wholesales", SHOP.metrics) == []


@pytest.mark.parametrize("question,want", [
    ("sales yesterday", [(date(2026, 1, 14), date(2026, 1, 14))]),
    ("sales last month", [(date(2025, 12, 1), date(2025, 12, 31)), (date(2025, 12, 16), date(2026, 1, 15))]),
    ("sales last quarter", [(date(2025, 10, 1), date(2025, 12, 31)), (date(2025, 10, 16), date(2026, 1, 15))]),
    ("sales in 2024", [(date(2024, 1, 1), date(2024, 12, 31))]),
    ("sales in February 2024", [(date(2024, 2, 1), date(2024, 2, 29))]),
    ("sales since 2025", [(date(2025, 1, 1), date(2026, 1, 15))]),
    ("sales this year compared to last year", []),
    ("total sales", []),
    ("who may see sales", []),
])
def test_periods(question, want):
    assert period(question, date(2026, 1, 15)) == want


def test_two_queries_that_differ_come_with_a_small_example():
    found = differ("SELECT COUNT(customer_id) FROM orders", "SELECT COUNT(DISTINCT customer_id) FROM orders", SHOP)
    assert len(found.world["orders"]) == 2 and found.first == [(2,)] and found.second == [(1,)]


@pytest.mark.parametrize("a,b", [
    ("SELECT id FROM orders WHERE total > 5", "SELECT o.id FROM orders AS o WHERE NOT o.total <= 5"),
    ("SELECT name FROM customers WHERE id IN (SELECT customer_id FROM orders)", "SELECT DISTINCT c.name FROM customers c JOIN orders o ON o.customer_id = c.id"),
])
def test_two_queries_that_mean_the_same_are_not_separated(a, b):
    assert differ(a, b, SHOP) is None


def test_a_second_opinion():
    first, second = "SELECT name FROM customers WHERE id > 3", "SELECT name FROM customers WHERE id >= 3"
    assert ask("Names of customers from number 3", first, second=first).status == "OPEN"
    verdict = ask("Names of customers from number 3", first, second=second)
    assert [f.rule for f in verdict.findings] == ["second-opinion"] and verdict.findings[0].evidence["rows"]["customers"]
    assert ask("Names", first, second="SELECT email FROM customers").status == "CLARIFY"


def test_metrics_work_in_other_dialects():
    pytest.importorskip("duckdb")
    long = Policy({"acme.shop.orders": {"id": "INT64", "status": "STRING", "total": "FLOAT64", "day": "DATE"}}, dialect="bigquery",
                  metrics={"sales": Metric("acme.shop.orders", ("sales",), "status = 'paid'", "day")})
    good = "SELECT SUM(total) FROM shop.orders WHERE status = 'paid' AND DATE_TRUNC(day, YEAR) = '2025-01-01'"
    assert inspect("sales in 2025", good, long, today=TODAY).status == "OPEN"
    bad = inspect("sales in 2025", good.replace("status = 'paid' AND ", ""), long, today=TODAY)
    assert [f.rule for f in bad.findings] == ["metric-filter"]


def test_a_metric_it_cannot_test_is_not_waved_through(monkeypatch):
    monkeypatch.setattr("airlock.contract._experiment", lambda *a: ([], False))
    assert [f.rule for f in ask("Total sales", RIGHT[0][1]).findings] == ["metric-untested"]


def test_roles():
    def germany(sql, **user):
        return inspect("x", sql, SHOP, connect(), role="germany", user=user)

    assert germany("SELECT name FROM customers", country="DE").findings[0].rule == "blocked-column"
    assert germany("SELECT id FROM products", country="DE").findings[0].rule == "table-allowlist"
    assert germany("SELECT id FROM customers").findings[0].rule == "row-filter"
    db = connect()
    for sql in ("SELECT country FROM customers", "SELECT c.country FROM orders o JOIN customers c ON c.id = o.customer_id",
                "WITH c AS (SELECT * FROM (SELECT id, country FROM customers)) SELECT country FROM c",
                "SELECT country FROM customers WHERE country = 'IN' UNION SELECT country FROM customers"):
        assert set(db.execute(germany(sql, country="DE").sql).fetchall()) == {("DE",)}
    assert db.execute(germany("SELECT id FROM customers WHERE country = 'IN'", country="DE").sql).fetchall() == []
    assert db.execute(germany("SELECT id FROM customers", country="x' OR '1'='1").sql).fetchall() == []
    assert inspect("x", "SELECT id FROM orders", SHOP).findings[0].rule == "unknown-role"
    assert inspect("x", "SELECT id FROM orders", SHOP, role="boss").findings[0].rule == "unknown-role"
    assert "LIMIT 20" in germany("SELECT id FROM orders", country="DE").sql


def test_cost():
    wide = Policy({"t": {"a": "INT", "b": "TEXT"}}, dialect="bigquery", stats={"t": Stats(2**30, {"a": 1, "b": 99})}, max_gb=10)
    assert inspect("x", "SELECT a FROM t", wide).gb == 1
    assert inspect("x", "SELECT b FROM t", wide).findings[0].rule == "too-expensive"
    rows = Policy({"t": {"a": "INT", "b": "TEXT"}}, stats={"t": Stats(2**30, {"a": 1, "b": 99})})
    assert inspect("x", "SELECT a FROM t", rows).gb == 100  # a row store reads the whole row
    assert inspect("x", "SELECT x.a FROM t x JOIN t y ON x.a = y.a", wide).gb == 2
    assert inspect("x", "SELECT a FROM t", Policy({"t": {"a": "INT"}}, max_gb=1)).findings[0].rule == "unknown-cost"


@pytest.mark.parametrize("broken", [
    {"dialect": "oracle"}, {"blocked_columns": ["customers.e_mail"]}, {"metrics": {"m": {"table": "orders", "words": ["m"], "time": "day"}}},
    {"roles": {"r": {"tables": ["ordrs"]}}}, {"row_filters": {}},
])
def test_a_policy_with_a_typo_is_refused(tmp_path, broken):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({**json.loads(SHOP_FILE.read_text()), **broken}))
    with pytest.raises(ValueError):
        Policy.load(f)


@pytest.mark.parametrize("question,sql", [
    ("Total of 2019 and 2020", "SELECT SUM(CASE WHEN status = '2019' THEN 1 WHEN status = '2020' THEN 2 END) FROM orders"),
    ("Top 3 orders per customer", "SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY total) AS n FROM orders) WHERE n <= 3"),
])
def test_false_alarms_found_by_the_benchmarks_stay_fixed(question, sql):
    assert inspect(question, sql, POLICY).status == "OPEN"


def test_intent_still_catches_what_it_did():
    assert lint_intent and inspect("Sales per country", "SELECT SUM(total) FROM orders", POLICY).status == "CLARIFY"
    assert Role().tables is None


class Planner:
    def __init__(self, gb):
        self.answer = gb

    def gb(self, sql):
        return self.answer


@pytest.mark.parametrize("measured,stats,rule", [
    (0.5, {}, None),                                     # the database knows, so no sizes are needed
    (5, {}, "too-expensive"),
    (0.5, {"t": Stats(10**12)}, None),                   # its answer beats the estimate, which ignores partitions
    (None, {}, "unknown-cost"),                          # SQLite gives no figure
    (None, {"t": Stats(10**12)}, "too-expensive"),
])
def test_the_database_has_the_last_word_on_cost(measured, stats, rule):
    v = inspect("x", "SELECT a FROM t", Policy({"t": {"a": "INT"}}, max_gb=1, stats=stats), Planner(measured))
    assert (v.findings[0].rule if v.findings else None) == rule
