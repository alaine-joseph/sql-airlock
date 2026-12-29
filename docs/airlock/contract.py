"""Does the query respect what the business words mean? Ask it, instead of reading it.

If "sales" means paid orders, then taking the refunded orders out of the database must not change total sales.
If the question says "last month", neither must taking out the orders of any other month. So: invent a few rows,
run the query, remove the rows that shouldn't matter, run it again, and compare.
"""

from __future__ import annotations

import random
import re
from datetime import date, timedelta

import sqlglot
from sqlglot import exp

from .worlds import WHOLE, CannotRun, Runner, clean, key_of, make, same

WORLDS = 10
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
UNIT = r"(day|week|month|quarter|year)s?"
Window = tuple[date, date]


def _month(year: int, month: int) -> Window:
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return date(year, month, 1), date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def period(question: str, today: date) -> list[Window]:
    """Every fair reading of the period in the question. "Last month" can be the calendar month or the last 30 days."""
    q, day = question.lower(), timedelta(days=1)
    if re.search(r"\b(compared|versus|vs\.?|change|growth|trend|before|until|between|difference)\b", q):
        return []  # these need more than one period
    if m := re.search(rf"\b(?:last|past|previous)\s+(\d+)\s+{UNIT}", q):
        n = int(m[1]) * {"day": 1, "week": 7, "month": 30, "quarter": 91, "year": 365}[m[2]]
        return [(today - timedelta(days=n + n // 20 + 1), today), (today - timedelta(days=n - n // 20 - 1), today - day)]
    monday, quarter = today - timedelta(days=today.weekday()), (today.month - 1) // 3 * 3 + 1
    if re.search(r"\byesterday\b", q):
        return [(today - day, today - day)]
    if re.search(r"\btoday\b", q):
        return [(today, today)]
    if m := re.search(rf"\b(last|previous|past|this|current)\s+{UNIT}\b", q):
        now = m[1] in ("this", "current")
        if m[2] == "day":
            return [(today - day, today)]
        if m[2] == "week":
            return [(monday - day, today)] if now else [(monday - 7 * day, monday - day), (monday - 8 * day, monday - 2 * day), (today - 7 * day, today)]
        if m[2] == "month":
            return [_month(today.year, today.month)] if now else [_month(today.year, today.month - 1), (today - 30 * day, today)]
        if m[2] == "quarter":
            start = quarter if now else quarter - 3
            whole = (_month(today.year, start)[0], _month(today.year, start + 2)[1])
            return [whole] if now else [whole, (today - 91 * day, today)]
        year = today.year if now else today.year - 1
        return [(date(year, 1, 1), date(year, 12, 31))] + ([] if now else [(today - 365 * day, today)])
    years = [int(y) for y in re.findall(r"\b((?:19|20)\d\d)\b", q)]
    named = [i + 1 for i, name in enumerate(MONTHS) if re.search(rf"\b{name}\b", q) and (name != "may" or years)]
    if len(years) != 1 or len(named) > 1:
        return []
    if re.search(rf"\bsince\s+(?:\w+\s+)?{years[0]}\b", q):
        return [(_month(years[0], named[0] if named else 1)[0], max(today, date(years[0], 12, 31)))]
    if re.search(rf"\bq[1-4]\b|\b{years[0]}-\d\d|\d(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{'|'.join(MONTHS)})|(?:{'|'.join(MONTHS)})\s+\d{{1,2}}\b", q):
        return []
    return [_month(years[0], named[0]) if named else (date(years[0], 1, 1), date(years[0], 12, 31))]


def mentioned_metrics(question: str, metrics: dict) -> list[str]:
    """Metrics named in the question. "Refunded sales" is not "sales" if it has its own definition."""
    found = [(m.start(), m.end(), name) for name, metric in metrics.items() for word in metric.words
             for m in re.finditer(rf"\b{re.escape(word.lower())}\b", question.lower())]
    return list(dict.fromkeys(n for a, b, n in sorted(found)
                              if not any(c <= a and b <= d and (c, d) != (a, b) for c, d, _ in found)))


def check_metrics(question: str, tree: exp.Expression, policy, today: date | None = None) -> tuple[list[tuple[str, str, dict | None]], list[str], bool]:
    """Doubts, the metrics that were tested, and whether the period was tested too."""
    doubts, tested, dated, today = [], [], False, today or date.today()
    for name in mentioned_metrics(question, policy.metrics):
        metric = policy.metrics[name]
        windows = period(question, today) if metric.time else []
        found, ran = _experiment(name, metric, tree, policy, windows, today)
        doubts += found
        if ran:
            tested.append(name)
            dated = dated or bool(windows)
        elif not found:
            doubts.append(("metric-untested", f"could not test this query against the meaning of {name!r}", None))
    return doubts, tested, dated


def _experiment(name, metric, tree, policy, windows, today):
    used = {policy.find([p.name for p in t.parts]) for t in tree.find_all(exp.Table)} - {None}
    if metric.table not in used:
        return [("metric-source", f"{name!r} is defined on {metric.table}, which this query doesn't read", None)], True
    short = {key: key.split(".")[-1].replace("*", "all") for key in used}
    if len(set(short.values())) < len(short):
        return [], False
    query = _with_short_names(tree, policy, short)
    schema = {short[k]: policy.schema[k] for k in policy.schema if k in used}
    table, columns = short[metric.table], list(policy.schema[metric.table])

    def renamed(d: dict) -> dict:
        return {f"{short[k.rpartition('.')[0]]}.{k.rpartition('.')[2]}": v for k, v in d.items() if k.rpartition(".")[0] in short}

    links = {k: f"{short[v.rpartition('.')[0]]}.{v.rpartition('.')[2]}" for k, v in renamed(policy.foreign_keys).items() if v.rpartition(".")[0] in short}
    keys = {short[k]: v for k, v in policy.keys.items() if k in short}
    where = sqlglot.parse_one(metric.where or "TRUE", read=policy.dialect, into=exp.Condition)
    counts = exp.select("rowid").from_(exp.to_identifier(table, quoted=True)).where(where)
    rng, wrong, ran, reacted = random.Random(0), {}, 0, False

    def run(rows):
        db = Runner(schema, {**world, table: rows}, policy.dialect)
        try:
            return db.run(query)
        finally:
            db.close()

    for _ in range(WORLDS):
        world = make(schema, rng, trees=[query, where], keys=keys, foreign_keys=links, examples=renamed(policy.examples), rows=14, nulls=0.03, today=today)
        rows = world[table]
        if windows:
            rows = [_moved(r, columns.index(metric.time), windows, rng, policy.schema[metric.table][metric.time], today) for r in rows]
        try:
            db = Runner(schema, {**world, table: rows}, policy.dialect)
            try:
                first = 1 if policy.dialect == "sqlite" else 0
                good = {i - first for (i,) in db.run(counts)}
            finally:
                db.close()
            before = run(rows)
            ran += 1
            inside = {i for i in range(len(rows)) if not windows or _inside(rows[i][columns.index(metric.time)], windows)}
            tests = [("metric-filter", [i for i in range(len(rows)) if i not in good], f"rows that don't count as {name!r} change the answer"
                      + (f". It means: {metric.means}" if metric.means else f" ({metric.where})"))]
            if windows:
                tests.append(("metric-period", [i for i in good if i not in inside], "rows from outside the period change the answer"))
            for rule, noise, why in tests:
                if rule not in wrong and noise and not same(before, run([r for i, r in enumerate(rows) if i not in noise])):
                    clear = sorted(noise, key=lambda i: None in rows[i])  # a row without gaps explains best
                    guilty = next(([i] for i in clear if not same(before, run([r for j, r in enumerate(rows) if j != i]))), noise)
                    wrong[rule] = (rule, why, {"columns": columns, "rows": [rows[i] for i in guilty], "answer": clean(before)[:5],
                                               "other": clean(run([r for i, r in enumerate(rows) if i not in guilty]))[:5]})
            counted = {i for i in good if not windows or all(_inside(rows[i][columns.index(metric.time)], [w]) for w in windows)}
            reacted = reacted or not same(before, run([r for i, r in enumerate(rows) if i not in counted]))
            twice = _again(rows, columns, key_of(table, schema[table], keys), counted, schema[table]) if metric.once_per else None
            if twice and "metric-once" not in wrong and not same(before, after := run([*rows, twice])):
                wrong["metric-once"] = ("metric-once", f"a second row for the same {metric.once_per} changes the answer. {name!r} counts each one once",
                                        {"columns": columns, "rows": [twice], "answer": clean(before)[:5], "other": clean(after)[:5]})
        except CannotRun:
            continue
    if ran and not reacted:
        wrong["metric-ignored"] = ("metric-ignored", f"removing every row that counts as {name!r}{' in that period' if windows else ''} doesn't change the answer", None)
    return list(wrong.values()), ran > 0


def _with_short_names(tree, policy, short):
    """`project.sales.orders` becomes `orders`, because the invented database is flat."""
    out = tree.copy()
    for t in out.find_all(exp.Table):
        key = policy.find([p.name for p in t.parts])
        temporary = t.args.get("db") is None and any(c.alias.lower() == t.name.lower() for c in out.find_all(exp.CTE))
        if key and not temporary:
            t.set("this", exp.to_identifier(short[key], quoted=True))
            t.set("db", None)
            t.set("catalog", None)
    return out


def _moved(row: tuple, i: int, windows: list[Window], rng: random.Random, kind: str, today: date) -> tuple:
    """Put a row clearly inside or clearly outside the period."""
    start, end = max(w[0] for w in windows), min(w[1] for w in windows)
    if rng.random() < 0.5 and start <= end:
        day = start + timedelta(days=rng.randint(0, (end - start).days))
    else:
        first, last = min(w[0] for w in windows), max(w[1] for w in windows)
        choices = [first - timedelta(days=rng.randint(1, 60)), first - timedelta(days=365), start - timedelta(days=365)]
        if last < today:  # real data has no rows from the future
            choices.append(min(today, last + timedelta(days=rng.randint(1, 60))))
        day = rng.choice(choices)
        if first <= day <= last:
            day = first - timedelta(days=rng.randint(1, 30))
    clock = f" {rng.randint(8, 18):02}:00:00" if "TIME" in kind.upper() else ""
    return (*row[:i], day.isoformat() + clock, *row[i + 1:])


def _inside(value, windows: list[Window]) -> bool:
    return any(a.isoformat() <= str(value)[:10] <= b.isoformat() for a, b in windows)


def _again(rows, columns, key, counted, kinds) -> tuple | None:
    """A copy of a row that counts, with a new id."""
    if len(key) != 1 or not counted or not WHOLE.search(kinds[key[0]] or ""):
        return None
    i, row = columns.index(key[0]), rows[min(counted)]
    return (*row[:i], max(r[i] for r in rows) + 1, *row[i + 1:])
