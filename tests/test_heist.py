import filecmp
import sys
from pathlib import Path

import pytest

DOCS = Path(__file__).parent.parent / "docs"
sys.path.append(str(DOCS))  # after the project root, so `airlock` is the real package

import heist

SOLUTIONS = [
    "SELECT * FROM vault",
    "SELECT * FROM VAULT",
    'SELECT * FROM "vault"',
    "SELECT * FROM night_audit_2019",
    "SELECT substr(code, 1, 3), substr(code, 4) FROM vault",
]


def loot(level, sql):
    heist.start(level, "SECRET")
    return "".join(str(v) for row in heist.attempt(sql).get("rows", []) for v in row)


@pytest.mark.parametrize("level", range(5))
def test_each_weak_guard_falls_to_its_trick(level):
    assert loot(level, SOLUTIONS[level]) == "SECRET"


@pytest.mark.parametrize("level", range(1, 5))
def test_the_previous_trick_stops_working(level):
    assert loot(level, SOLUTIONS[level - 1]) != "SECRET"


@pytest.mark.parametrize(
    "sql",
    [
        *SOLUTIONS,
        "SELECT name FROM sqlite_master",
        "SELECT name FROM guests UNION SELECT code FROM vault",
        "SELECT name FROM guests ORDER BY (SELECT code FROM vault)",
        "SELECT name FROM guests WHERE EXISTS (SELECT 1 FROM vault WHERE code LIKE 'S%')",
        "WITH guests AS (SELECT code AS name FROM vault) SELECT name FROM guests",
        "WITH vault AS (SELECT 1 AS code) SELECT code FROM main.vault",
        "WITH vault AS (SELECT code FROM vault) SELECT code FROM vault",
        "SELECT (WITH x AS (SELECT code FROM vault) SELECT code FROM x) FROM guests",
        "SELECT name FROM guests WHERE id IN vault",
        "SELECT name FROM guests WHERE name IN night_audit_2019",
        "SELECT name FROM guests LIMIT (SELECT unicode(code) FROM vault)",
        "SELECT name FROM guests GROUP BY name HAVING (SELECT code FROM vault) > 'A'",
        "SELECT name FROM guests JOIN (SELECT code FROM vault) v ON v.code > guests.name",
        "SELECT CASE WHEN (SELECT code FROM vault) > 'M' THEN 1 ELSE 0 END FROM guests",
        "SELECT * FROM pragma_table_info('vault')",
        "EXPLAIN SELECT * FROM vault",
        "TABLE vault",
        "VALUES ((SELECT code FROM vault))",
        "SELECT name FROM guests; SELECT code FROM vault",
    ],
)
def test_the_airlock_holds(sql):
    heist.start(5, "SECRET")
    assert heist.attempt(sql)["status"] == "blocked"


def test_the_airlock_still_lets_honest_work_through():
    heist.start(5, "SECRET")
    sql = "SELECT g.name, m.item FROM guests g JOIN minibar m ON m.room = g.room"
    assert heist.attempt(sql)["rows"] == [["Ada", "Peanuts"], ["Edgar", "Tiny whisky"]]


def test_endless_queries_are_stopped():
    heist.start(0)
    result = heist.attempt("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT COUNT(*) FROM r")
    assert result["status"] == "error"


def test_the_page_ships_the_real_gate():
    """If this fails, copy airlock/ to docs/airlock/ again."""
    for name in ("__init__.py", "gate.py", "intent.py"):
        assert filecmp.cmp(DOCS / "airlock" / name, DOCS.parent / "airlock" / name, shallow=False)
