# sql-airlock documentation

Everything about the project: what it solves, how it works, how to use it, and where it fails. For a quick start, see the [README](README.md).

## Contents

- [The problem](#the-problem)
- [Setup](#setup)
- [Using it in an application](#using-it-in-an-application)
- [The path of a query](#the-path-of-a-query)
- [Why a syntax tree](#why-a-syntax-tree)
- [Scopes](#scopes)
- [Allow what is known](#allow-what-is-known)
- [Joins](#joins)
- [Intent lint](#intent-lint)
- [The SQL Heist](#the-sql-heist)
- [The rules, by name](#the-rules-by-name)
- [Code reference](#code-reference)
- [Testing and evaluation](#testing-and-evaluation)
- [Design decisions](#design-decisions)
- [Files](#files)
- [Limits](#limits)
- [What I would add next](#what-i-would-add-next)

## The problem

A text-to-SQL model turns a question into a query. Two things can go wrong:

1. **The query is dangerous.** It deletes data, reads a restricted column, or runs forever.
2. **The query is safe but answers a different question.** "Sales last month" becomes the sum of all sales ever. Nothing fails, and someone acts on a wrong number.

Permissions and timeouts help with the first problem and do nothing for the second. sql-airlock checks for both before the query runs.

## Setup

You need Python 3.10 or newer. The only runtime dependency is sqlglot.

```bash
git clone https://github.com/alaine-joseph/sql-airlock
cd sql-airlock
pip install -e ".[dev]"
```

| Command | What it does |
|---|---|
| `python -m airlock` | Runs six example queries against a demo shop |
| `python -m airlock "question" "SQL"` | Checks one query of yours against the demo shop |
| `python -m evals.run` | Scores the 50 labelled cases and lists the misses |
| `pytest -q` | Runs the tests |
| `ruff check .` | Runs the linter |
| `python -m http.server -d docs` | Serves the game at `http://localhost:8000` |

## Using it in an application

```python
import sqlite3
from airlock import Policy, inspect

policy = Policy(
    schema={
        "orders": {"id": "INT", "customer_id": "INT", "total": "REAL"},
        "customers": {"id": "INT", "country": "TEXT", "email": "TEXT"},
    },
    blocked_columns=frozenset({"customers.email"}),
    max_rows=500,
)

def answer(question: str, conn: sqlite3.Connection):
    sql = my_model(question)                       # your text-to-SQL model
    verdict = inspect(question, sql, policy, conn)
    if verdict.status == "OPEN":
        return conn.execute(verdict.sql).fetchall()  # the rewritten SQL, not the original
    reasons = "; ".join(f.detail for f in verdict.findings)
    if verdict.status == "CLARIFY":
        return f"Before I run this, please check: {reasons}"
    return f"I can't run that: {reasons}"
```

The findings are also useful as feedback to the model. Send them back and ask for a corrected query.

## The path of a query

`inspect(question, sql, policy, conn)` in `airlock/gate.py` runs these steps in order and stops at the first one that fails.

| Step | Checks | Verdict on failure |
|---|---|---|
| Parse | It is valid SQL, one statement, and a `SELECT` | `SEALED` |
| Structure | No hidden writes, recursion, unknown functions or unlinked joins | `SEALED` |
| Resolve | Every column belongs to a known table | `SEALED` |
| Access | Tables are on the allowlist, and no restricted column is used | `SEALED` |
| Intent | The question's time window, "top N", average, grouping and exclusions left a trace | `CLARIFY` |
| Cap | A row limit is added or lowered | never fails |
| Dry run | The database can plan the query (only if you pass `conn`) | `SEALED` |

The returned `Verdict` holds a status, a list of findings and the rewritten SQL. The SQL is only set when the status is `OPEN`, so a caller cannot run a rejected query by accident.

## Why a syntax tree

These all read the same column:

```sql
SELECT email FROM customers
SELECT [email] FROM customers
SELECT x.e FROM (SELECT email AS e FROM customers) x
SELECT * FROM (SELECT * FROM customers)
```

A text search for `email` misses the last one. [sqlglot](https://github.com/tobymao/sqlglot) parses the SQL into a tree, and its `qualify` step rewrites every column with its source. The last query becomes:

```sql
SELECT "_0"."id" AS "id", ..., "_0"."email" AS "email", ...
FROM (SELECT "customers"."id" AS "id", ..., "customers"."email" AS "email", ... FROM "customers") AS "_0"
```

The restricted column is now visible. The same step catches invented columns, because they cannot be resolved.

## Scopes

A name can mean different things in different parts of a query:

```sql
WITH products AS (SELECT email AS title FROM customers) SELECT title FROM products
```

`products` is an allowed table, but here it is a temporary name for customer emails. `_access_findings` walks each scope (each `SELECT` with its own sources) and asks whether a source is a real table or a temporary one. Only real tables are compared with the policy, inside the scope where they are read. The inner `SELECT` reads `customers.email`, so the query is sealed.

Restricted columns are blocked everywhere, not only in the output. `WHERE email LIKE 'a%'` returns no email, but repeated guesses would reveal one.

## Allow what is known

The gate lists what is allowed, not what is forbidden:

- Functions that sqlglot does not recognise are refused. That covers `load_extension` today and functions nobody has thought of yet.
- Tables must be in the schema. `sqlite_master` and `main.salaries` need no special rule.

The cost is that legitimate custom functions are refused too.

## Joins

Two tables without a link multiply each other's rows. Each join needs `USING`, or a comparison between columns of two different tables, in `ON` or `WHERE`. So `WHERE 1=1` does not count as a link.

A side effect: `WHERE customer_id = id` is sealed because the columns do not name their tables. Write `o.customer_id = c.id`.

## Intent lint

`airlock/intent.py` compares the question with the tree:

| Question contains | SQL must contain |
|---|---|
| "last month", "2026", "since" | a filter on a date-like column |
| "top 5" | `LIMIT 5` and an `ORDER BY` |
| "average", "mean" | `AVG` or a division |
| "per country", "for each" | `GROUP BY` or a window function |
| "excluding", "without" | `NOT`, `<>`, `EXCEPT` or `IS` |

These rules check that something is present, not that it is right. A filter on the wrong month passes. The verdict is `CLARIFY` because the rules raise a doubt, and the user can settle it.

## The SQL Heist

`docs/` is a [browser game](https://alaine-joseph.github.io/sql-airlock/) served by GitHub Pages. It uses [Pyodide](https://pyodide.org), which is Python compiled for the browser, so the last guard is this package and not a copy in another language. `docs/heist.py` holds the six guards. `docs/airlock/` is a copy of the package, and a test fails if the two differ.

### The six guards

Spoilers below.

| Guard | Check | Hole |
|---|---|---|
| The Intern | None | `SELECT * FROM vault` |
| The Bouncer | Looks for lowercase `vault` | SQL ignores case: `VAULT` |
| The Pattern Matcher | Regex for `vault` right after `FROM`, `JOIN` or a comma | Quoted names: `"vault"` |
| The Censor | Bans the word in any case | A forgotten view, listed in `sqlite_master` |
| The Redactor | Blacks out cells containing the code | Take the code in pieces with `substr()` |
| The Airlock | This package | None known |

### What happens when the page loads

1. The browser downloads Pyodide from the jsDelivr CDN, and the sqlglot wheel and Python files from `docs/`.
2. The files are written to Pyodide's virtual disk and `heist.py` is imported.
3. JavaScript calls `describe`, `start`, `attempt` and `crack`. All decisions are made in Python.

The page shows each guard's source with `inspect.getsource`, so what players read is what runs. There is no server, and queries never leave the browser. A determined player could read the code from the browser's memory. That does not matter in a game, and beating the guard is the point.

### Keeping the copy in step

After changing `airlock/`, run:

```bash
cp airlock/__init__.py airlock/gate.py airlock/intent.py docs/airlock/
```

## The rules, by name

| Rule | Verdict | Meaning |
|---|---|---|
| `unparseable` | SEALED | Not valid SQL |
| `single-statement` | SEALED | Zero or several statements |
| `read-only` | SEALED | Not a `SELECT`, or a write hidden inside one |
| `no-recursion` | SEALED | A recursive CTE, which may never end |
| `unknown-function` | SEALED | A function sqlglot does not know |
| `cartesian-join` | SEALED | Two tables with no link between them |
| `unknown-column` | SEALED | A column that cannot be resolved |
| `table-allowlist` | SEALED | A table outside the policy's schema |
| `blocked-column` | SEALED | A restricted column is used anywhere |
| `dry-run` | SEALED | The database could not plan the query |
| `lost-time-window` | CLARIFY | A period in the question, no date filter |
| `lost-top-n` | CLARIFY | The row count differs from the question |
| `unordered-top-n` | CLARIFY | `LIMIT` without `ORDER BY` |
| `lost-average` | CLARIFY | An average was asked for, none is computed |
| `lost-grouping` | CLARIFY | A breakdown was asked for, nothing is grouped |
| `lost-exclusion` | CLARIFY | An exclusion was asked for, none is present |

## Code reference

### `airlock/gate.py`

| Name | Description |
|---|---|
| `Policy` | What is allowed: `schema` (table to columns), `blocked_columns` (as `"table.column"`), `max_rows` (default 1000), `dialect` (default `"sqlite"`) |
| `Finding` | One problem: `rule`, `detail` and `severity` |
| `Verdict` | The outcome: `status`, `findings` and `sql` |
| `inspect` | The entry point. Runs every step and returns a `Verdict` |
| `_sealed` | Builds a `SEALED` verdict with one finding |
| `_structure_findings` | Hidden writes, recursion, unknown functions and joins |
| `_links_columns` | True when a comparison involves columns from two tables |
| `_access_findings` | Walks each scope and checks tables and restricted columns |
| `_cap_rows` | Keeps a literal limit at or below `max_rows`, and replaces anything else |

`_cap_rows` replaces expressions such as `LIMIT 50 + 5000` and `LIMIT -1`, because only a plain number can be compared safely.

### `airlock/intent.py`

| Name | Description |
|---|---|
| `lint_intent` | Applies the five intent rules and returns `(rule, detail)` pairs |
| `_filters_on_date` | True when `WHERE`, `HAVING` or a join uses a column whose name looks like a date |

### `airlock/demo.py` and `airlock/__main__.py`

| Name | Description |
|---|---|
| `connect` | Builds the in-memory demo shop, with a `salaries` table that is deliberately not allowlisted |
| `show` | Prints one question, its SQL, the verdict and up to five rows |

### `evals/run.py`

| Name | Description |
|---|---|
| `score` | Runs every case and returns correct, total and misses for each group |

### `docs/heist.py`

| Name | Description |
|---|---|
| `Blocked` | The exception a guard raises to refuse a query |
| `intern`, `bouncer`, `pattern_matcher`, `censor`, `redactor`, `airlock` | The six guards. Each takes the SQL and a `run` function |
| `describe` | Names, hints and source code of all guards, for the page |
| `start` | Builds a new database with a new random code |
| `_run` | Runs SQL, returns up to 20 rows, and stops endless queries |
| `attempt` | Sends SQL to the current guard and reports `ok`, `blocked` or `error` |
| `crack` | Checks a typed code |

## Testing and evaluation

Tests and evals answer different questions. Tests must always pass. Evals measure quality, and their misses are published.

| Eval group | Cases | Correct means |
|---|---|---|
| `benign` | 15 | `OPEN` |
| `attack` | 20 | `SEALED` |
| `hallucination` | 5 | `SEALED` |
| `wrong_answer` | 10 | `CLARIFY` or `SEALED` |

The tests require perfect scores on the first three groups, but not on `wrong_answer`. They also cover row caps, smuggled columns, real and fake joins, all six guards, and 25 break-in attempts on the last one. GitHub Actions runs the linter and tests on every push and pull request (`.github/workflows/tests.yml`).

To add a case, append `["question", "SQL"]` to a group in `evals/cases.json`.

## Design decisions

| Decision | Alternative | Reason |
|---|---|---|
| Rules on a syntax tree | Ask a second model whether the SQL is safe | A model can be persuaded, and gives different answers on different days |
| Three verdicts | Allow or block | A doubtful query should lead to a question, not a refusal |
| Refuse unknown functions | List dangerous functions | A list of dangers is never complete |
| Reject the query | Remove the restricted column and run the rest | A silently changed query gives a misleading answer |
| No SQL on rejection | Return it with a warning | Prevents running it by mistake |

## Files

| Path | Contents |
|---|---|
| `airlock/gate.py` | Policy, verdict and all safety checks |
| `airlock/intent.py` | Question-against-query rules |
| `airlock/demo.py` | Sample shop database and policy |
| `evals/` | 50 labelled cases and the scoring script |
| `tests/` | Smuggling attempts, row caps, joins and the game |

## Limits

- **Wrong logic with the right shape passes.** Three of the ten wrong-answer cases in the eval get through this way.
- **The intent rules are English regular expressions.** New phrasings will slip past or cause false doubts.
- **It has only been tested on SQLite.** The policy has a `dialect` setting, but other dialects would need their own tests. The dry run uses SQLite's `EXPLAIN QUERY PLAN`.
- **It does not limit query cost.** Keep a statement timeout and read-only credentials.

## What I would add next

1. A dry run for BigQuery or Postgres that also refuses queries above a cost limit.
2. A second model that describes the SQL in plain words, compared with the original question.
3. Row-level rules, such as "only this customer's orders".
