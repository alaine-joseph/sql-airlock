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
- [Business words](#business-words)
- [The second opinion](#the-second-opinion)
- [Invented databases](#invented-databases)
- [Roles and row filters](#roles-and-row-filters)
- [Cost](#cost)
- [Agents](#agents)
- [The policy file](#the-policy-file)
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
| `python -m airlock` | Runs seven example queries against a demo shop |
| `python -m airlock "question" "SQL"` | Checks one query of yours against the demo shop |
| `python -m airlock "question" "SQL" --policy FILE --role NAME` | Checks a query against your own policy, without running it |
| `python -m evals.run` | Scores the 50 original cases and lists the misses |
| `python -m evals.metrics` | Scores 40 queries against the business words in `examples/shop.json` |
| `python -m evals.bird PATH` | Scores the queries of 13 AI systems from a clone of BIRD Mini-Dev, in about 20 seconds |
| `python -m evals.spider PATH` | Counts false alarms on expert queries from a clone of Spider 2.0 |
| `python -m evals.live --bigquery PROJECT --snowflake HOST` | Checks both planners on the real services, with dry runs only |
| `python build_docs.py` | Copies the package into `docs/` for the web pages |
| `pytest -q` | Runs the tests |
| `ruff check .` | Runs the linter |
| `python -m http.server -d docs` | Serves the game at `http://localhost:8000` |

Extras: `pip install -e ".[worlds]"` for business words and second opinions in dialects other than SQLite, `".[mcp]"` for the MCP server and `".[postgres]"` for the Postgres dry run.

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
| Structure | No hidden writes, recursion or unknown functions | `SEALED` |
| Resolve | Every column belongs to a known table | `SEALED` |
| Access | Tables are on the allowlist and in the role, and no restricted column or whole row is used | `SEALED` |
| Joins | Every join links two tables | `SEALED` |
| Estimate | The query reads less than the limit (only if the policy has one, and no `conn` is passed) | `SEALED` |
| Business words | Rows that shouldn't count don't change the answer | `CLARIFY` |
| Intent | The question's time window, "top N", average, grouping and exclusions left a trace | `CLARIFY` |
| Second opinion | Another query gives the same answers (only if you pass `second`) | `CLARIFY` |
| Row filter | The role's filter is put inside every table it applies to | `SEALED` if a value is missing |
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

Three forms name no column and still return one, so they are refused:

- **Whole rows.** In Postgres and BigQuery, `SELECT c FROM customers c` returns the full row.
- **New names.** `customers AS c(a, b, x)` turns the third column into `x`.
- **Positions.** In Snowflake, `$3` is the third column.

Restricted columns are blocked everywhere, not only in the output. `WHERE email LIKE 'a%'` returns no email, but repeated guesses would reveal one.

## Allow what is known

The gate lists what is allowed, not what is forbidden:

- Functions that sqlglot does not recognise are refused, except for a short list per database that only calculates. That covers `load_extension` today and functions nobody has thought of yet.
- Some known functions do more than calculate: they call an AI service, read a file or describe the server. Those are refused too.
- Tables must be in the schema. `sqlite_master` and `main.salaries` need no special rule.

Add your own harmless functions to `functions` in the policy.

## Joins

Two tables without a link multiply each other's rows. Each join needs `USING`, or a comparison between columns of two different tables, in `ON` or `WHERE`. So `WHERE 1=1` does not count as a link.

The check runs after names are resolved, so `ON customer_id = id` works. A link can also be a function, such as `ST_WITHIN(a.point, b.area)`. Three kinds of join can't multiply rows and need no link: a row's own array, a subquery that returns one row, and `LIMIT 1`.

## Intent lint

`airlock/intent.py` compares the question with the tree:

| Question contains | SQL must contain |
|---|---|
| "last month", "2026", "since" | a filter on a date-like column, a value per period, or the year itself |
| "top 5" | `LIMIT 5` and an `ORDER BY`, or the number 5 in a ranking |
| "average", "mean" | `AVG` or a division |
| "per country", "for each" | `GROUP BY` or a window function |
| "excluding", "without" | `NOT`, `<>`, `EXCEPT` or `IS` |

These rules check that something is present, not that it is right. A filter on the wrong month passes. The verdict is `CLARIFY` because the rules raise a doubt, and the user can settle it.

On real model output these rules catch little: 9 of the 161 wrong queries by GPT-4 Turbo that I used for development. That is why the next two checks exist.

## Business words

A metric says what a word means:

```json
"sales": {"words": ["sales", "revenue"], "table": "orders", "where": "status = 'paid'", "time": "ordered_at", "means": "paid orders only"}
```

When a question uses the word, `airlock/contract.py` runs up to four experiments on ten invented databases:

| Experiment | The answer must | Rule |
|---|---|---|
| Remove the rows that don't match `where` | stay the same | `metric-filter` |
| Remove the matching rows from outside the period | stay the same | `metric-period` |
| Remove the rows that count | change | `metric-ignored` |
| Add a second row for the same `once_per` value | stay the same | `metric-once` |

No correct query is needed for comparison, and none of this depends on how the query is written. `WHERE status = 'paid'`, a `CASE`, a `FILTER` and a CTE all pass.

**Periods have more than one fair reading.** "Last month" can mean the calendar month or the last 30 days. Rows count as outside only if they are outside every reading, and as inside only if they are inside all of them. Questions that compare periods aren't tested this way.

**If the experiment can't run, the verdict is `CLARIFY`** with the rule `metric-untested`. The longest name wins, so "refunded sales" uses its own definition.

## The second opinion

`differ(a, b, policy)` looks for a database on which two queries give different answers. It then removes rows as long as the answers still differ, so what remains is small enough to show a person:

```
SELECT COUNT(customer_id) ...            2
SELECT COUNT(DISTINCT customer_id) ...   1
orders: id=1, customer_id=3 ...
orders: id=2, customer_id=3 ...
```

Rows are compared in any order, and repeated rows count once, as in BIRD. An answer of 0, `NULL` or no rows all count as "nothing".

## Invented databases

`airlock/worlds.py` makes them. Random values would almost never match a filter, so it uses the values that the queries mention, and values just above and below. Keys are unique, foreign keys point at existing rows, and `examples` in the policy gives realistic values. SQLite queries run in SQLite. Other dialects are translated by sqlglot and run in DuckDB, without access to files. Your real data is never used.

## Roles and row filters

```json
"germany": {"tables": ["customers", "orders"], "blocked_columns": ["customers.name"], "row_filters": {"customers": "country = :country"}, "max_rows": 20}
```

The filter replaces the table: `customers` becomes `(SELECT * FROM customers WHERE country = 'DE')`. So no condition elsewhere in the query can go around it. `:country` comes from `user={"country": "DE"}` and is inserted as a value, never as text. A missing value, an unknown role, or no role when the policy has roles all seal the query.

A filter covers one table. If orders should be limited to German customers too, `orders` needs its own filter.

## Cost

`estimate` multiplies rows by column sizes from `stats`. BigQuery, Snowflake and DuckDB read only the columns used, while the others read whole rows. It ignores filters and partitions. A database can answer better:

| Planner | Uses | Tested on |
|---|---|---|
| `SqlitePlanner` | `EXPLAIN QUERY PLAN` | SQLite |
| `PostgresPlanner` | `EXPLAIN`, and the size of each table | Postgres 16 |
| `BigQueryPlanner` | a free dry run | a live project, December 2026 |
| `SnowflakePlanner` | `EXPLAIN USING JSON` | a live account, December 2026 |

Pass one as `conn`. Its figure is then used instead of the estimate, so the policy needs no table sizes. `BigQueryPlanner` refuses a job configuration that isn't a dry run.

## Agents

`airlock/agent.py` has two ways in. `guard` makes a new tool, and `adk_callback` protects a tool that a Google ADK agent already has. Role and user come from your code, so a model can't change them. In `guard` the model passes on the question, and could shorten it. Where you can, use the person's own words, as `adk_callback` does.

Tests run a real MCP client against the server, and a real ADK agent with a scripted model that first tries a restricted column.

## The policy file

`Policy.load` reads JSON with these names. See `examples/shop.json`.

| Name | Meaning |
|---|---|
| `schema` | Tables, columns and types. A table can be `orders` or `project.dataset.orders`, and may end in `*` |
| `blocked_columns` | `"table.column"`. A name that doesn't exist is an error, because it would protect nothing |
| `dialect`, `max_rows`, `max_gb`, `functions` | Limits and allowed functions |
| `metrics`, `roles`, `stats` | As above |
| `keys`, `foreign_keys`, `examples` | Help to invent realistic data. A column `id` is a key by default, and `customer_id` points to `customers.id` |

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
python build_docs.py
```

`docs/meaning.html` is the second page. `docs/lab.py` holds its three questions and calls the same `inspect`.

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
| `whole-row`, `renamed-columns`, `placeholder` | SEALED | A form that hides which column is read |
| `unknown-role`, `row-filter` | SEALED | The role or a value for its filter is missing |
| `too-expensive`, `unknown-cost` | SEALED | Reads more than the limit, or a table has no size |
| `dry-run` | SEALED | The database could not plan the query |
| `metric-source` | CLARIFY | The word is defined on a table that isn't read |
| `metric-filter`, `metric-period`, `metric-ignored`, `metric-once` | CLARIFY | An experiment failed |
| `metric-untested` | CLARIFY | The experiment could not run |
| `second-opinion` | CLARIFY | Another query gives a different answer |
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
| `Finding` | One problem: `rule`, `detail`, `severity`, and `evidence` with the rows that show it |
| `Verdict` | The outcome: `status`, `findings`, `sql`, `gb` and `tested` |
| `inspect` | The entry point. Runs every step and returns a `Verdict` |
| `_sealed` | Builds a `SEALED` verdict with one finding |
| `_resolve_tables` | Writes full table names into the query, in the spelling the database expects |
| `_structure_findings` | Hidden writes, recursion and unknown functions |
| `_join_findings` | Joins without a link |
| `_filter_rows` | Puts the role's filter inside each table |
| `_links_columns` | True when a comparison involves columns from two tables |
| `_access_findings` | Walks each scope and checks tables and restricted columns |
| `_cap_rows` | Keeps a literal limit at or below `max_rows`, and replaces anything else |

`_cap_rows` replaces expressions such as `LIMIT 50 + 5000` and `LIMIT -1`, because only a plain number can be compared safely.

### The other modules

| File | Main names |
|---|---|
| `airlock/policy.py` | `Policy`, `Role`, `Metric`, `Stats` |
| `airlock/contract.py` | `check_metrics`, `period` |
| `airlock/compare.py` | `differ`, `Difference` |
| `airlock/worlds.py` | `make`, `Runner`, `same` |
| `airlock/cost.py` | `estimate` and the four planners |
| `airlock/agent.py` | `guard`, `adk_callback`, `explain` |
| `airlock/mcp_server.py` | The MCP server for a SQLite file |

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

The tests require perfect scores on the first three groups, but not on `wrong_answer`. They also cover row caps, smuggled columns, real and fake joins, all six guards, and 25 break-in attempts on the last one, attacks on each database, every business-word case, roles, costs and agents. GitHub Actions runs the linter and tests, with a real Postgres server and Google ADK, on every push and pull request (`.github/workflows/tests.yml`).

**Outside benchmarks.** BIRD and Spider 2.0 questions are split in two by a hash of their id. Rules were changed only on the first half. The README reports the second half. It was scored once, and again after the security fixes, which weren't based on it. In that second run, BIRD's numbers stayed the same. In Spider 2.0, one more BigQuery query opened and one fewer Snowflake query.

To add a case, append `["question", "SQL"]` to a group in `evals/cases.json`.

## Design decisions

| Decision | Alternative | Reason |
|---|---|---|
| Rules on a syntax tree | Ask a second model whether the SQL is safe | A model can be persuaded, and gives different answers on different days |
| Three verdicts | Allow or block | A doubtful query should lead to a question, not a refusal |
| Refuse unknown functions | List dangerous functions | A list of dangers is never complete |
| Reject the query | Remove the restricted column and run the rest | A silently changed query gives a misleading answer |
| Test business words by experiment | Compare with one reference query | There are many correct ways to write a query |
| No SQL on rejection | Return it with a warning | Prevents running it by mistake |

## Files

| Path | Contents |
|---|---|
| `airlock/` | The package, described above |
| `examples/shop.json` | A complete policy |
| `evals/` | My cases and the scripts for the outside benchmarks |
| `tests/` | See above |

## Limits

- **Without a definition or a second query, wrong logic with the right shape passes.** See the results in the README.
- **Invented data can miss a difference** that only shows up in rare data.
- **The rules about wording and periods are in English.**
- **The live tests on BigQuery and Snowflake are small:** 13 checks each on public example tables. CI doesn't repeat them, because they need an account.
- **The MCP server only serves SQLite.**
- **Names that differ only in upper and lower case are treated as the same.** Snowflake allows two such tables, and the policy can't tell them apart.
- **It is no replacement for database permissions.** Keep a statement timeout and read-only credentials.

## What I would add next

1. BIRD's own databases, to count wrong answers exactly as BIRD does.
2. A suggestion for new business words, based on the questions people ask and the doubts they get.
