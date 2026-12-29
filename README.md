# sql-airlock

**Your LLM writes the SQL. The airlock decides if it gets out.**

```
Q    Sales last month
SQL  SELECT SUM(total) FROM orders WHERE status = 'paid' AND strftime('%m', ordered_at) = '04'
[ CLARIFY ]
     metric-period: rows from outside the period change the answer
       row     id=9, customer_id=7, status=paid, total=2.0, ordered_at=2025-04-20
```

That query is safe, valid and wrong: it checks the month and forgets the year. Most guardrails would run it. sql-airlock sits between a text-to-SQL model and the database, and it can show you the row that proves the mistake.

| Verdict | Meaning |
|---|---|
| `OPEN` | Safe to run. You get a rewritten query with a row cap. |
| `CLARIFY` | Safe, but it dropped part of the question. Ask the user. |
| `SEALED` | Not allowed. You get the reason and no SQL. |

## See it in your browser

**[Safe SQL, wrong answer](https://alaine-joseph.github.io/sql-airlock/meaning.html)**: write a wrong query and see the row that proves it.

**[The SQL Heist](https://alaine-joseph.github.io/sql-airlock/)**: six guards protect a secret code, and you have a SQL prompt. Five guards use checks people really rely on, and each has a hole. The sixth is this package, running unmodified in your browser. If you get past it, please open an issue.

To run the game locally: `python -m http.server -d docs`, then open `http://localhost:8000`.

## Try it

```bash
pip install -e .
python -m airlock
python -m airlock "Sales" "SELECT SUM(total) FROM orders" --policy examples/shop.json --role analyst
```

In your own code:

```python
from airlock import Policy, inspect

policy = Policy.load("examples/shop.json")
verdict = inspect(question, generated_sql, policy, conn, role="analyst")
```

## What it checks

1. **Structure:** one `SELECT`, no recursion, no unknown functions, no joins without a link.
2. **Names and access:** every column is resolved to its table. Unlisted tables and restricted columns are blocked wherever they appear.
3. **Roles:** each role has its own tables, columns, row filters and limits. Your code chooses the role, never the model.
4. **Cost:** an estimate from table sizes, or the database's own dry run. Above your limit it doesn't run.
5. **Business words:** you write down once that "sales" means paid orders. The airlock invents a small database, runs the query, removes rows that shouldn't matter and runs it again. If the answer changes, the query is wrong, however it is written.
6. **A second opinion:** give it a query from another model. If the two disagree, it finds the smallest example that shows how.
7. **The question's wording:** periods, "top 5", averages and groupings must leave a trace in the SQL.

It reads SQLite, Postgres, BigQuery, Snowflake and DuckDB.

## Put it between an agent and the database

```python
from airlock.agent import guard, adk_callback

query_database = guard(policy, run=lambda sql: conn.execute(sql).fetchall(), role="analyst")
```

`query_database` is a plain function that most agent frameworks accept as a tool. A refusal tells the model whether to fix the query, ask the person or stop.

- **Google ADK:** `LlmAgent(..., before_tool_callback=adk_callback(policy, lambda c: c.state["question"]))` protects a SQL tool you already have.
- **MCP clients,** such as Claude Code and Cursor: `python -m airlock.mcp_server policy.json shop.db --role analyst`, after `pip install -e ".[mcp]"`.

## Does it work?

### On SQL that AI models really wrote

[BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) has 500 questions, an expert's query for each, and the queries of 13 AI systems. I chose the rules on half of the questions. This is the other half, scored once: 258 questions and 3,354 queries.

| | Wrong queries stopped | Right queries stopped |
|---|---|---|
| Version 0.1 | 32% | 6% |
| This version, one query | 27% | 2% |
| **This version, with a second opinion** | **82%** | **15%** |

- **One query alone isn't enough.** Most of the 27% are invented names. Without a definition or a second query, the airlock can't know what you meant.
- The second opinion came from the best model in the set, GPT-4o. GPT-4o itself was checked by GPT-4 Turbo, which stopped 60% of its wrong queries and 17% of its right ones. The better the model, the harder its mistakes are to catch.
- BIRD's databases are a separate download that I couldn't reach. So "wrong" here means that the answer differs from the expert's on one of 24 invented databases. That is stricter than BIRD's own score: 32% count as right, and BIRD's scores for the same systems run from 22% to 63%. Both put the systems in nearly the same order.

### On queries that are right

Expert queries, so everything it stops is a false alarm:

| Benchmark, untouched half | Opened |
|---|---|
| BIRD, SQLite | 248 of 258 |
| [Spider 2.0](https://github.com/xlang-ai/Spider2), BigQuery | 55 of 62 |
| Spider 2.0, Snowflake | 48 of 63 |
| Spider 2.0, SQLite | 10 of 12 |

These are false-alarm tests, not Spider 2.0 scores. Its queries are long and full of nested data.

### On my own cases

- **Attacks:** all 20 original ones are sealed, and so are 80 more for Postgres, BigQuery and Snowflake.
- **Business words:** 20 of 20 correct queries pass and 20 of 20 wrong ones are caught. On the first run it was 18 and 20, and then I fixed the two false alarms.

- **Live services:** all 13 checks pass on a real BigQuery project, and all 13 on a real Snowflake account. In each, five normal queries open with the service's own cost figure. Five queries that would show a restricted column are accepted by the service and sealed by the airlock. The first live run also found a bug: with a cost limit but no table sizes in the policy, every query was refused. That is fixed.

I wrote these together with the rules, so expect lower numbers on yours. Run everything yourself: `python -m evals.bird PATH`, `python -m evals.spider PATH`, `python -m evals.live`, `python -m evals.metrics` and `python -m evals.run`.

## A hole I found in version 0.1

Version 0.1 let you set the dialect to Postgres or BigQuery, though I had only tested SQLite. There, `SELECT c FROM customers c` returns the whole row, **including restricted columns**, and 0.1 let it through. Renamed columns, as in `customers AS c(a, b, x)`, got past it too. Both are sealed now and have tests. SQLite was not affected.

## Where it fails

- **No definition and no second query means weak protection against wrong answers.** See the 27% above.
- Two models can make the same mistake. Then nobody disagrees.
- A second opinion costs one more model call and questions about one right query in seven.
- "No difference found" isn't proof that two queries are the same.
- On BigQuery and Snowflake I ran 13 live checks each, on small public tables. Large tables and unusual types are untested there.
- The estimate ignores filters and partitions, so it is often too high.
- The rules about wording and periods are English only.

Keep read-only credentials and a statement timeout in place. This is a layer, not the only one.

---
Full explanation of the design, code and tests: [documentation](DOCUMENTATION.md).

Built with [Claude Code](https://claude.com/claude-code) and [sqlglot](https://github.com/tobymao/sqlglot). BIRD Mini-Dev is CC BY-SA 4.0 and Spider 2.0 is MIT. Neither is copied here.
