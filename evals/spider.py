"""Correct expert queries for BigQuery, Snowflake and SQLite: Spider 2.0 (Lei et al., MIT).

    git clone https://github.com/xlang-ai/Spider2
    python -m evals.spider Spider2 [--development]

These are right answers, so everything the gate doesn't open is a false alarm.
"""
import json
import logging
import re
import sys
from collections import Counter
from functools import lru_cache
from multiprocessing import Pool
from pathlib import Path

from airlock import Policy, inspect

from .bird import held_out


@lru_cache(8)
def tables(folder: Path) -> dict[str, dict[str, str]]:
    out = {}
    for f in folder.rglob("*.json"):
        t = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(t, dict) and "column_names" in t:
            out[t.get("table_fullname") or t["table_name"]] = dict(zip(t["column_names"], t["column_types"]))
    return out


def with_wildcards(schema: dict, sql: str) -> dict:
    """`events_*` reads every table that starts with events_. A policy must name that form, so add the ones asked for."""
    out = dict(schema)
    for name in re.findall(r"`([^`]+\*)`", sql):
        match = next((c for t, c in schema.items() if t.startswith(name[:-1]) or t.endswith(name) or name[:-1] in t), None)
        if match:
            out[name] = match
    return out


def cases(root: Path, test: bool):
    seen = set()
    for part in ("spider2-lite", "spider2-snow"):
        lines = (root / part / f"{part}.jsonl").read_text(encoding="utf-8").splitlines()
        questions = {q["instance_id"]: q for q in map(json.loads, lines)}
        for f in sorted((root / part / "evaluation_suite/gold/sql").glob("*.sql")):
            q, name = questions.get(f.stem), f.stem.removeprefix("sf_")
            if not q or held_out(name) != test:
                continue
            dialect = "snowflake" if f.stem.startswith("sf") else "sqlite" if f.stem.startswith("local") else "bigquery"
            sql, db = f.read_text(encoding="utf-8"), q.get("db") or q["db_id"]
            if (name, dialect) not in seen:
                seen.add((name, dialect))
                yield f.stem, dialect, q.get("question") or q["instruction"], sql, root / ("spider2-snow/resource/databases" if dialect == "snowflake" else f"{part}/resource/databases/{dialect}") / db


def judge(case):
    logging.disable(logging.WARNING)
    name, dialect, question, sql, folder = case
    schema = with_wildcards(tables(folder), sql) if folder.exists() else {}
    if not schema:
        return name, dialect, "no schema", ""
    deep = Counter(len(k.split(".")) for k in schema).most_common(1)[0][0]
    schema = {k: v for k, v in schema.items() if len(k.split(".")) == deep}
    v = inspect(question, sql, Policy(schema, dialect=dialect))
    return name, dialect, v.findings[0].rule if v.findings else "OPEN", v.findings[0].detail if v.findings else ""


def main():
    todo = list(cases(Path(sys.argv[1]), "--development" not in sys.argv))
    with Pool() as pool:
        found = pool.map(judge, todo, chunksize=4)
    for dialect in ("bigquery", "snowflake", "sqlite"):
        rules = Counter(r for _, d, r, _ in found if d == dialect)
        n = sum(rules.values()) - rules.pop("no schema", 0)
        print(f"{dialect}: {rules.pop('OPEN', 0)} of {n} expert queries opened. Stopped by: {', '.join(f'{k} {v}' for k, v in rules.most_common()) or 'nothing'}")
    if "--show" in sys.argv:
        for x in found:
            if x[2] != "OPEN":
                print(*x, sep=" | ")


if __name__ == "__main__":
    main()
