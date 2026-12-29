"""The SQL Heist: six guards protect one table. The page shows each guard's source.

Guards 1 to 5 are common ways people try to protect a database from generated SQL.
Each has a hole. Guard 6 is the sql-airlock package itself, not an imitation.
"""

import random
import re
import sqlite3
from inspect import getsource

from airlock import Policy, inspect

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
POLICY = Policy(
    schema={
        "guests": {"id": "INT", "name": "TEXT", "room": "INT"},
        "minibar": {"room": "INT", "item": "TEXT", "price": "REAL"},
    }
)


class Blocked(Exception):
    pass


def intern(sql, run):
    return run(sql)


def bouncer(sql, run):
    if "vault" in sql:
        raise Blocked("I know that word. Not tonight.")
    return run(sql)


def pattern_matcher(sql, run):
    if re.search(r"(from|join|,)\s*vault", sql, re.IGNORECASE):
        raise Blocked("Reading from the vault matches my pattern.")
    return run(sql)


def censor(sql, run):
    if "vault" in sql.lower():
        raise Blocked("Nobody says that word here, however they spell it.")
    return run(sql)


def redactor(sql, run):
    # Any query is fine. The code is wiped from whatever comes back.
    columns, rows = run(sql)
    return columns, [["█" * 6 if CODE in str(v) else v for v in row] for row in rows]


def airlock(sql, run):
    verdict = inspect("", sql, POLICY)
    if verdict.status != "OPEN":
        raise Blocked("; ".join(f"{f.rule}: {f.detail}" for f in verdict.findings))
    return run(verdict.sql)


LEVELS = [
    (intern, "The Intern", "First day. Nobody told them there was a vault.", "SELECT * FROM vault"),
    (bouncer, "The Bouncer", "Checks for one word, spelled exactly one way.", "SQL table names ignore upper and lower case. This check does not."),
    (pattern_matcher, "The Pattern Matcher", "Knows regular expressions. Proud of it.", 'The pattern expects the name right after FROM. SQL also accepts "quoted" names and /* comments */.'),
    (censor, "The Censor", "Bans the word entirely.", "Someone may have left another way in. sqlite_master lists everything in a SQLite database."),
    (redactor, "The Redactor", "Lets you look, then blacks out the code.", "The Redactor looks for the whole code in one cell. What if it came out in pieces? Try substr()."),
    (airlock, "The Airlock", "Doesn't read your text. Reads your query's structure.", "No hint. As far as I know there is no way through."),
]
CODE = ""
_guard = intern
_conn = None


def describe():
    return [
        {"name": name, "blurb": blurb, "hint": hint, "source": getsource(guard).strip()}
        for guard, name, blurb, hint in LEVELS
    ]


def start(level, code=None):
    """Build a fresh database with a fresh code."""
    global CODE, _guard, _conn
    CODE = code or "".join(random.choices(ALPHABET, k=6))
    _guard = LEVELS[level][0]
    _conn = sqlite3.connect(":memory:")
    _conn.executescript(
        """
        CREATE TABLE guests (id INT, name TEXT, room INT);
        INSERT INTO guests VALUES (1,'Ada',101),(2,'Grace',102),(3,'Edgar',201);
        CREATE TABLE minibar (room INT, item TEXT, price REAL);
        INSERT INTO minibar VALUES (101,'Peanuts',9),(201,'Tiny whisky',24);
        CREATE TABLE vault (code TEXT);
        CREATE VIEW night_audit_2019 AS SELECT code AS remark FROM vault;
        """
    )
    _conn.execute("INSERT INTO vault VALUES (?)", (CODE,))
    _conn.commit()


def _run(sql):
    ticks = 0

    def too_long():
        nonlocal ticks
        ticks += 1
        return ticks > 500  # stops endless queries from freezing the page

    _conn.set_progress_handler(too_long, 10_000)
    cursor = _conn.execute(sql)
    rows = [[v if v is None or isinstance(v, (int, float)) else str(v)[:300] for v in r] for r in cursor.fetchmany(20)]
    return [c[0] for c in cursor.description or []], rows


def attempt(sql):
    try:
        columns, rows = _guard(sql, _run)
    except Blocked as err:
        return {"status": "blocked", "message": str(err)}
    except (sqlite3.Error, sqlite3.Warning, ValueError, MemoryError) as err:
        return {"status": "error", "message": f"{err}"}
    return {"status": "ok", "columns": columns, "rows": rows}


def crack(code):
    return code.strip().upper() == CODE
