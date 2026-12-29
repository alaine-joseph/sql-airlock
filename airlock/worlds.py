"""Small invented databases for asking "what if?".

A world is a few rows for each table. Keys are unique, foreign keys point at rows that exist, and values that the
queries mention appear in the data, so a filter usually matches something. Queries run in SQLite when the policy
uses that dialect, and in DuckDB otherwise.
"""

from __future__ import annotations

import random
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlglot import exp

World = dict[str, list[tuple]]

WORDS = ("amber", "birch", "cedar", "delta")
WHOLE = re.compile(r"INT|SERIAL", re.IGNORECASE)
FRACTION = re.compile(r"REAL|FLOAT|DOUB|DEC|NUM", re.IGNORECASE)
DAY = re.compile(r"DATE|TIME", re.IGNORECASE)
DAY_NAME = re.compile(r"(^|_)(date|day|time|timestamp)$|_(at|on)$|date$", re.IGNORECASE)


class CannotRun(Exception):
    """The query failed or took too long in a world."""


def key_of(table: str, columns: dict[str, str], keys: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    """The declared key, or a column called `id`."""
    if table in keys:
        return keys[table]
    return tuple(c for c in columns if c.lower() == "id")


def parents(schema, foreign_keys: dict[str, str]) -> dict[str, str]:
    """{"orders.customer_id": "customers.id"}: the declared links, and `customer_id` when there is a table `customers`."""
    out = {}
    for table, columns in schema.items():
        for column in columns:
            name = f"{table}.{column}"
            if name in foreign_keys:
                out[name] = foreign_keys[name]
            elif column.lower().endswith("_id"):
                stem = column[:-3].lower()
                for other in schema:
                    if other != table and other.lower() in (stem, stem + "s", stem + "es") and "id" in schema[other]:
                        out[name] = f"{other}.id"
    return out


def mentioned(trees: list[exp.Expression]) -> dict[str, list]:
    """Values the queries compare a column with, by lower-case column name. "" holds every literal."""
    out = defaultdict(list)
    for tree in trees:
        for literal in tree.find_all(exp.Literal):
            value = literal.this if literal.is_string else _number(literal.this)
            out[""].append(value)
            predicate = literal.find_ancestor(exp.Predicate, exp.Case, exp.Select)
            if isinstance(predicate, exp.Predicate):
                for column in predicate.find_all(exp.Column):
                    out[column.name.lower()].append(value)
    return dict(out)


def _number(text: str):
    try:
        return int(text)
    except ValueError:
        return float(text)


def make(schema, rng: random.Random, *, trees=(), keys=None, foreign_keys=None, examples=None, rows: int = 10,
         nulls: float = 0.08, today: date | None = None) -> World:
    """One random world. `examples` holds known values: {"orders.status": ["paid", "refunded"]}."""
    keys, examples = keys or {}, {k.lower(): v for k, v in (examples or {}).items()}
    links, said, today = {k: v for k, v in parents(schema, foreign_keys or {}).items() if v.rpartition(".")[0] in schema}, mentioned(list(trees)), today or date.today()
    world: World = {}
    values: dict[str, list] = {}

    def fill(table: str, busy: tuple[str, ...]) -> None:
        if table in world or table in busy:
            return
        for name, target in links.items():
            if name.startswith(table + "."):
                fill(target.rpartition(".")[0], (*busy, table))
        columns, key = schema[table], key_of(table, schema[table], keys)
        made, seen = [], set()
        for i in range(rng.randint(rows // 2, rows)):
            row = []
            for column, kind in columns.items():
                name = f"{table}.{column}"
                parent = values.get(links.get(name, ""))
                if parent:
                    row.append(rng.choice(parent))
                elif key == (column,) and WHOLE.search(kind or ""):
                    row.append(i + 1)
                elif column not in key and rng.random() < nulls:
                    row.append(None)
                else:
                    row.append(_value(rng, kind or "", column, examples.get(name.lower(), []), said, today))
            _agree(list(columns), row)
            mark = tuple(v for c, v in zip(columns, row) if c in key)
            if not key or mark not in seen:
                seen.add(mark)
                made.append(tuple(row))
        world[table] = made
        for i, column in enumerate(columns):
            values[f"{table}.{column}"] = [r[i] for r in made if r[i] is not None]

    for table in schema:
        fill(table, ())
    return world


def _value(rng, kind, column, examples, said, today):
    here, everywhere = said.get(column.lower(), []), said.get("", [])
    if WHOLE.search(kind) or FRACTION.search(kind):
        near = [x for x in here if isinstance(x, (int, float))]
        if near and rng.random() < 0.6:
            x = rng.choice(near) + rng.choice((-1, 0, 0, 1))
        elif examples and rng.random() < 0.4:
            x = rng.choice(examples)
        else:
            x = rng.randint(1, 9)
        if not isinstance(x, (int, float)):
            return x
        return int(x) if WHOLE.search(kind) else float(x)
    if DAY.search(kind) or DAY_NAME.search(column) and not any(isinstance(x, str) and not re.match(r"\d{4}-", x) for x in examples):
        return _day(rng, kind, here, everywhere, today, examples)
    texts = [_plain(x) for x in here if isinstance(x, str) and _plain(x)]
    if texts and rng.random() < 0.55:
        return rng.choice(texts)
    if examples and rng.random() < 0.8:
        return rng.choice(examples)
    return rng.choice(WORDS)


def _plain(pattern: str) -> str:
    return pattern.replace("%", "").replace("_", "x") if "%" in pattern else pattern


def _day(rng, kind, here, everywhere, today, examples):
    exact = [day for x in here if isinstance(x, str) and (day := _parsed(x))]
    years = [int(m[0]) for x in [*here, *everywhere] if (m := re.match(r"(?:19|20)\d\d", str(x)))]
    if exact and rng.random() < 0.5:
        day = rng.choice(exact) + timedelta(days=rng.choice((-1, 0, 0, 1)))
    elif years and rng.random() < 0.7:
        months = [int(x) for x in everywhere if re.fullmatch(r"0?[1-9]|1[0-2]", str(x))] or [rng.randint(1, 12)]
        day = date(rng.choice(years), rng.choice(months) if rng.random() < 0.6 else rng.randint(1, 12), rng.randint(1, 28))
    elif examples and rng.random() < 0.5:
        return rng.choice(examples)
    else:
        day = today - timedelta(days=int(rng.random() ** 2 * 800))
    clock = f" {rng.randint(0, 23):02}:{rng.randint(0, 59):02}:00"
    long = any(isinstance(x, str) and len(x) > 10 for x in examples) or "TIME" in kind.upper()
    return day.isoformat() + (clock if long else "")


def _agree(columns: list[str], row: list) -> None:
    """A row has one year: `year` follows the date next to it."""
    names = [c.lower() for c in columns]
    if "year" in names and "date" in names and isinstance(row[names.index("date")], str):
        year = row[names.index("date")][:4]
        row[names.index("year")] = int(year) if isinstance(row[names.index("year")], int) else year


def _parsed(text: str) -> date | None:
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        return None
    return day if day.year > 1 else None


class Runner:
    """Holds one world in a real database, so several queries can run on it."""

    def __init__(self, schema, world: World, dialect: str = "sqlite", steps: int = 200_000):
        self.dialect, self.left, self.steps = dialect, 10**9, steps
        self.lite = dialect == "sqlite"
        if self.lite:
            self.db = sqlite3.connect(":memory:")
            self.db.set_progress_handler(self._tick, 1000)
        else:
            try:
                import duckdb
            except ImportError as err:
                raise ImportError(f'Checks for the {dialect} dialect run in DuckDB. Install it with: pip install "sql-airlock[worlds]"') from err
            self.db = duckdb.connect(config={"enable_external_access": "false"})
        for table, columns in schema.items():
            cols = ", ".join(f"{_quote(c)} {self._kind(k)}" for c, k in columns.items())
            self.db.execute(f"CREATE TABLE {_quote(table)} ({cols})")
            if world.get(table):
                self.db.executemany(f"INSERT INTO {_quote(table)} VALUES ({', '.join('?' * len(columns))})", world[table])

    def _kind(self, kind: str) -> str:
        if self.lite:
            return kind if re.fullmatch(r"[\w ]*(\(\d+(,\s*\d+)?\))?", kind or "") else "TEXT"
        return exp.DataType.build(kind or "TEXT", dialect=self.dialect).sql("duckdb")

    def _tick(self) -> int:
        self.left -= 1000
        return int(self.left < 0)

    def run(self, tree: exp.Expression | str) -> list[tuple]:
        self.left = self.steps
        sql = tree if isinstance(tree, str) else tree.sql("sqlite" if self.lite else "duckdb")
        try:
            return self.db.execute(sql).fetchmany(5000)
        except Exception as err:  # each engine has its own errors, and a bad query must not stop the check
            raise CannotRun(str(err).splitlines()[0]) from err

    def close(self) -> None:
        self.db.close()


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def clean(rows: list[tuple]) -> list[tuple]:
    """Round numbers, so that 0.1 + 0.2 equals 0.3."""
    def one(v):
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, (int, float)) or type(v).__name__ == "Decimal":
            return round(float(v), 6)
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat() if isinstance(v, date) else v
    return [tuple(one(v) for v in r) for r in rows]


def same(a: list[tuple], b: list[tuple]) -> bool:
    """Same rows in any order. Repeated rows count once, as in the BIRD benchmark, and 0, NULL and no rows all mean nothing."""
    a, b = clean(a), clean(b)
    if all(not v for r in (*a, *b) for v in r):
        return True
    return set(map(repr, a)) == set(map(repr, b))
