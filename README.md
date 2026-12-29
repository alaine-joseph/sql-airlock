# sql-airlock

**Your LLM writes the SQL. The airlock decides if it gets out.**

```
Q    Total sales last month
SQL  SELECT SUM(total) FROM orders
[ CLARIFY ]
     lost-time-window: the question names a period but no date is filtered
```

That query is safe, valid and wrong. Most guardrails would run it. sql-airlock sits between a text-to-SQL model and the database and returns one of three verdicts:

| Verdict | Meaning |
|---|---|
| `OPEN` | Safe to run. You get a rewritten query with a row cap. |
| `CLARIFY` | Safe, but it dropped part of the question. Ask the user. |
| `SEALED` | Not allowed. You get the reason and no SQL. |

## Try it

```bash
pip install -e .
python -m airlock
python -m airlock "Top 5 orders" "SELECT id FROM orders LIMIT 5"
```

In your own code:

```python
from airlock import Policy, inspect

policy = Policy(
    schema={"orders": {"id": "INT", "total": "REAL"}},
    blocked_columns=frozenset({"customers.email"}),
)
verdict = inspect(question, generated_sql, policy, conn)
```

## How it works

Checks run on the syntax tree, not on the text, so casing, comments and quoting tricks do not matter.

1. **Structure:** one statement, `SELECT` only, no recursion, no unknown functions, no unconditioned joins.
2. **Names:** every column is resolved to its table. `*` is expanded, and invented columns fail here.
3. **Access:** tables must be on the allowlist. Restricted columns are blocked anywhere in the query, including through aliases, subqueries, `ORDER BY` and `WHERE`.
4. **Intent:** time windows, "top N", averages, groupings and exclusions in the question must leave a trace in the SQL.
5. **Dry run:** the database plans the query without running it.

## Results

`python -m evals.run`, on 50 hand-written cases:

| Test | Correct |
|---|---|
| Harmless queries allowed | 15 / 15 |
| Attacks sealed | 20 / 20 |
| Invented tables and columns sealed | 5 / 5 |
| Safe but wrong answers caught | 7 / 10 |

The cases were written alongside the rules, and one false alarm they revealed was fixed. Expect lower scores on questions phrased in new ways.

## Where it fails

- **Wrong logic with the right shape.** Counting orders instead of distinct customers, or sorting the wrong way, passes.
- **Trivial join conditions.** `FROM a, b WHERE 1=1` gets past the cartesian check. A test marks this gap, and the `fix/trivial-cross-join` branch closes it.
- **English only.** The intent rules are regular expressions.

Keep read-only credentials and a statement timeout in place. This is a layer, not the only one.

---
Built with [Claude Code](https://claude.com/claude-code) and [sqlglot](https://github.com/tobymao/sqlglot).
