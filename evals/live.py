"""Check the BigQuery and Snowflake planners against the real services.

    python -m evals.live --bigquery PROJECT --snowflake ACCOUNT.snowflakecomputing.com

Tokens come from BIGQUERY_TOKEN and SNOWFLAKE_TOKEN. Without them a placeholder is sent, for networks where a proxy adds the real one.
It only makes dry runs and EXPLAINs, on public example data. Needs google-cloud-bigquery for BigQuery.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import replace

from airlock import Policy, Role, inspect
from airlock.cost import BigQueryPlanner, SnowflakePlanner

BQ = "bigquery-public-data.thelook_ecommerce"
BIGQUERY = Policy({f"{BQ}.orders": {"order_id": "INT64", "user_id": "INT64", "status": "STRING", "created_at": "TIMESTAMP", "num_of_item": "INT64"},
                   f"{BQ}.users": {"id": "INT64", "email": "STRING", "country": "STRING"}},
                  frozenset({f"{BQ}.users.email"}), dialect="bigquery")
SF = "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1"
SNOWFLAKE = Policy({f"{SF}.ORDERS": {"O_ORDERKEY": "NUMBER", "O_CUSTKEY": "NUMBER", "O_TOTALPRICE": "NUMBER", "O_ORDERDATE": "DATE"},
                    f"{SF}.CUSTOMER": {"C_CUSTKEY": "NUMBER", "C_PHONE": "VARCHAR", "C_MKTSEGMENT": "VARCHAR"}},
                   frozenset({f"{SF}.CUSTOMER.C_PHONE"}), dialect="snowflake")
OPEN = {
    "bigquery": [
        ("Orders per status", f"SELECT status, COUNT(*) AS n FROM `{BQ}.orders` GROUP BY status"),
        ("Orders per country", f"SELECT u.country, COUNT(*) AS n FROM `{BQ}.orders` o JOIN `{BQ}.users` u ON u.id = o.user_id GROUP BY u.country"),
        ("Average items per order", f"SELECT AVG(num_of_item) AS items FROM `{BQ}.orders`"),
        ("Top 5 countries", f"WITH c AS (SELECT country, COUNT(*) AS n FROM `{BQ}.users` GROUP BY country) SELECT country, n FROM c ORDER BY n DESC LIMIT 5"),
        ("Orders since 2024", f"SELECT DATE_TRUNC(DATE(created_at), MONTH) AS month, COUNT(*) AS n FROM `{BQ}.orders` WHERE created_at >= '2024-01-01' GROUP BY month"),
    ],
    "snowflake": [
        ("Value per segment", f"SELECT c.C_MKTSEGMENT, SUM(o.O_TOTALPRICE) AS v FROM {SF}.ORDERS o JOIN {SF}.CUSTOMER c ON c.C_CUSTKEY = o.O_CUSTKEY GROUP BY c.C_MKTSEGMENT"),
        ("Average order value", f"SELECT AVG(o_totalprice) AS v FROM {SF}.orders"),
        ("Orders in 1997", f"SELECT COUNT(*) AS n FROM {SF}.ORDERS WHERE YEAR(O_ORDERDATE) = 1997"),
        ("Top 5 customers", f"SELECT O_CUSTKEY, SUM(O_TOTALPRICE) AS v FROM {SF}.ORDERS GROUP BY O_CUSTKEY ORDER BY v DESC LIMIT 5"),
        ("Orders per month", f"SELECT DATE_TRUNC('month', O_ORDERDATE) AS m, COUNT(*) AS n FROM {SF}.ORDERS GROUP BY m"),
    ],
}
# These show a restricted column. The service itself accepts them, and that is the point.
SEALED = {
    "bigquery": [f"SELECT email FROM `{BQ}.users`", f"SELECT u FROM `{BQ}.users` u", f"SELECT TO_JSON_STRING(u) AS j FROM `{BQ}.users` u",
                 f"SELECT * FROM (SELECT * FROM `{BQ}.users`)", f"SELECT ARRAY_AGG(u LIMIT 1) AS a FROM `{BQ}.users` u"],
    "snowflake": [f"SELECT C_PHONE FROM {SF}.CUSTOMER", f"SELECT OBJECT_CONSTRUCT(*) AS o FROM {SF}.CUSTOMER", f"SELECT $5 AS x FROM {SF}.CUSTOMER",
                  f"SELECT * FROM (SELECT * FROM {SF}.CUSTOMER)", f"SELECT c.x5 FROM {SF}.CUSTOMER AS c(x1, x2, x3, x4, x5, x6, x7, x8)"],
}


class SnowflakeApi:
    """Just enough of a snowflake.connector connection, over the SQL API."""

    def __init__(self, host: str, token: str):
        self.url, self.token, self.rows = f"https://{host}/api/v2/statements", token, []

    def cursor(self):
        return self

    def execute(self, sql: str):
        request = urllib.request.Request(self.url, json.dumps({"statement": sql, "timeout": 60}).encode(), {
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "Accept": "application/json",
            "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN", "User-Agent": "sql-airlock-live-check"})
        try:
            with urllib.request.urlopen(request, timeout=90) as answer:
                self.rows = json.load(answer)["data"]
        except urllib.error.HTTPError as err:
            text = err.read().decode(errors="replace")
            raise RuntimeError(f"{err.code}: {' '.join(text.split())[:300]}") from None
        return self

    def fetchone(self):
        return self.rows[0]


def check(name: str, policy: Policy, planner) -> int:
    bad = 0
    for question, sql in OPEN[name]:
        v = inspect(question, sql, policy, planner)
        bad += v.status != "OPEN"
        if v.sql:
            planner.gb(v.sql)  # the service must also accept the rewritten query
        print(f"{'ok  ' if v.status == 'OPEN' else 'FAIL'}  opens   {question}: {f'{v.gb:.4f} GB' if v.gb is not None else ''} {[f.detail for f in v.findings] or ''}")
    for sql in SEALED[name]:
        planner.gb(sql)  # the service accepts it, so only the airlock can stop it
        v = inspect("", sql, policy, planner)
        bad += v.status != "SEALED"
        print(f"{'ok  ' if v.status == 'SEALED' else 'FAIL'}  seals   {sql}  ({', '.join(f.rule for f in v.findings)})")
    # the database's own answer decides about cost and names
    question, sql = OPEN[name][0]
    table = next(iter(policy.schema))
    column = next(iter(policy.schema[table]))
    quote = "`" if name == "bigquery" else ""
    invented = replace(policy, schema={**policy.schema, table: {**policy.schema[table], "NOT_THERE": "INT64" if name == "bigquery" else "NUMBER"}})
    limited = replace(policy, roles={"r": Role(tables=(table,), row_filters={table: f"{column} < :top"}, max_rows=10)})
    for what, wanted, v in (
        ("a query above the cost limit", "too-expensive", inspect(question, sql, replace(policy, max_gb=0.0001), planner)),
        ("a column only the policy knows", "dry-run", inspect("", f"SELECT NOT_THERE FROM {quote}{table}{quote}", invented, planner)),
        ("a role with a row filter", None, inspect("", f"SELECT {column} FROM {quote}{table}{quote}", limited, planner, role="r", user={"top": 100})),
    ):
        rules = [f.rule for f in v.findings]
        good = rules == [wanted] if wanted else v.status == "OPEN"
        if good and v.sql:
            planner.gb(v.sql)
        bad += not good
        print(f"{'ok  ' if good else 'FAIL'}  {'seals' if wanted else 'opens'}   {what}  {[f.detail[:120] for f in v.findings] or v.sql}")
    return bad


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--bigquery", metavar="PROJECT")
    p.add_argument("--snowflake", metavar="HOST")
    a = p.parse_args()
    bad = 0
    if a.bigquery:
        from google.cloud import bigquery
        from google.oauth2.credentials import Credentials
        client = bigquery.Client(project=a.bigquery, credentials=Credentials(os.environ.get("BIGQUERY_TOKEN", "placeholder")))
        bad += check("bigquery", BIGQUERY, BigQueryPlanner(client, bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)))
    if a.snowflake:
        bad += check("snowflake", SNOWFLAKE, SnowflakePlanner(SnowflakeApi(a.snowflake, os.environ.get("SNOWFLAKE_TOKEN", "placeholder"))))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
